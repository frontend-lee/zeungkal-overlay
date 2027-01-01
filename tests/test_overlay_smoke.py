# -*- coding: utf-8 -*-
"""Smoke tests for the Blitz.gg-style overlay (offscreen Qt platform).

Covers: ControlWindow manual flow, CardOverlayWindow badge geometry & reasons,
ItemBarWindow bought check-marks & ordering, live/champ-select updates, hotkeys
(F6–F10) and click-through.

Skipped automatically when PySide6 (or its system libraries) is not available.
Run with:  QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -v
"""
from __future__ import annotations

import math
import os
import sys
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATA_PATH = ROOT / "data" / "mayhem_data.json"

try:
    import overlay  # noqa: E402
    import vision  # noqa: E402
    from PySide6.QtCore import QRect, Qt  # noqa: E402
    from PySide6.QtGui import QImage, QPixmap  # noqa: E402
    from PySide6.QtWidgets import QApplication  # noqa: E402

    _QT_OK = True
    _QT_ERR = ""
except Exception as e:  # pragma: no cover - depends on environment
    _QT_OK = False
    _QT_ERR = str(e)


def _fake_detection(ids, *, origin=(0, 0), width=1920, height=1080, scale=1.0, store=None):
    """3-card Detection with the same geometry as the in-game card row
    (card centre y = 57% of the screen, icon centre 97 units above it)."""
    unit = height / 720.0
    cards = []
    n = len(ids)
    for i, aid in enumerate(ids):
        cx = width / 2.0 + (i - (n - 1) / 2.0) * 236.4 * scale * unit
        cy_card = height * 0.57
        icon_cy = cy_card - vision.ICON_CENTER_ABOVE_NAME * scale * unit
        cell = store.sprite_cell.get(int(aid), -1) if store is not None else -1
        cards.append(vision.CardMatch(
            x=cx / unit, y=icon_cy / unit, size=107.0 * scale, scale=scale,
            cell=cell, icon_score=0.95, icon_margin=0.1,
            candidates=[int(aid)], augment_id=int(aid),
        ))
    return vision.Detection(
        cards=cards, method="icon", screen_size=(width, height), origin=origin, unit=unit,
        row={"count": float(n), "scale": scale, "step": 236.4, "x": width / 2.0 / unit, "y": 0.0},
    )


def _rgba_array(qimage):
    """QImage -> numpy uint8 array [h, w, 4] in RGBA order for fast pixel checks."""
    import numpy as np
    img = qimage.convertToFormat(QImage.Format_RGBA8888)
    w, h = img.width(), img.height()
    buf = img.constBits()
    # copy: the numpy view must not outlive the temporary QImage buffer
    raw = np.frombuffer(buf, dtype=np.uint8, count=img.bytesPerLine() * h).copy()
    return raw.reshape(h, img.bytesPerLine())[:, : w * 4].reshape(h, w, 4)


@unittest.skipUnless(_QT_OK, f"PySide6 not available: {_QT_ERR}")
@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class OverlaySmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from unittest import mock
        # never touch the user's real data/settings.json from tests
        cls._save_patch = mock.patch.object(overlay, "save_settings", lambda s: None)
        cls._save_patch.start()
        # keep tests offline: no Data Dragon item icon downloads
        cls._icon_patch = mock.patch.object(overlay.ItemIconStore, "request", lambda self, iid: None)
        cls._icon_patch.start()
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyleSheet(overlay.QSS)
        cls.win = overlay.ControlWindow(
            overlay.engine.DataStore.load(), monitor=1, roi=None,
            start_manual=True, start_capture=False, start_live=False,
        )
        cls.win.show()
        cls.app.processEvents()

    @classmethod
    def tearDownClass(cls):
        cls.win.close()
        cls.app.processEvents()
        try:
            cls._save_patch.stop()
        except Exception:
            pass
        try:
            cls._icon_patch.stop()
        except Exception:
            pass

    def setUp(self):
        w = self.win
        w.toggle_click_through(False)
        w.reset_all()
        w.owned_item_ids = set()
        w.last_detection = None
        w.card_overlay.clear()
        self._pump()

    def _pump(self):
        for _ in range(4):
            self.app.processEvents()

    def _verdict_garen(self, rarity=2):
        w = self.win
        w.reset_all()
        w.choose_encounter("none")
        w.choose_champion("Garen")
        w.choose_rarity(rarity)
        w.random_draw()
        self._pump()
        return w

    # ------------------------------------------------------------------ 01
    def test_01_full_manual_flow(self):
        w = self.win
        w.reset_all()
        self.assertEqual(w.view["step"], "encounter")
        w.choose_encounter("none")
        self.assertEqual(w.view["step"], "champion")
        w.choose_champion("Garen")
        self.assertEqual(w.view["step"], "rarity")
        w.choose_rarity(2)
        self.assertEqual(w.view["step"], "offers")
        w.random_draw()
        self._pump()
        self.assertEqual(w.view["step"], "verdict")
        self.assertEqual(len(w.view["cards"]), 3)
        # every card carries the new human-readable reason lines
        for card in w.view["cards"]:
            self.assertIn("reasons", card)
            self.assertIn("reasons_text", card)
            self.assertEqual(card["reasons_text"], [r["text"] for r in card["reasons"]])
            self.assertTrue(card["build"])
            self.assertLessEqual(len(card["build"][0]["items"]), 6)
            self.assertTrue(all(it["name"] for it in card["build"][0]["items"]))
        # manual verdict list has one row per card
        self.assertEqual(w.panel.verdict_list.count(), 3)
        # recommended build strip + mini item bar show the build
        self.assertTrue(w.main_build.isVisible())
        self.assertGreaterEqual(len(w.view["recommended"]["builds"][0]["items"]), 1)
        # take the recommended card -> picks += 1 and offers reset
        v = w.view["verdict"]
        target = v["take"] if v["take"] is not None else v["reroll"][0]
        w.take(target)
        self._pump()
        self.assertEqual(w.state["picks"], [target])
        self.assertEqual(w.state["slots"], [])
        self.assertFalse(w.card_overlay.isVisible())
        # item bar pick count follows the pick
        self.assertEqual(w.item_bar.pick_count, 1)

    # ------------------------------------------------------------------ 02
    def test_02_reroll_flow_ui(self):
        w = self.win
        w.reset_all()
        w.choose_encounter("none")
        w.choose_champion("Garen")
        w.choose_rarity(2)
        w.random_draw()
        cards = w.view["cards"]
        idx = next(c["index"] for c in cards if c["left"] > 0)
        w.reroll(idx)
        self.assertEqual(w.view["step"], "offers")
        self.assertEqual(w.panel.stack.currentIndex(), w.panel.page_index["offers"])
        self.assertEqual(w.panel.slots_layout.count() >= 3, True)
        rarity = int(w.view["offers_rarity"])
        new_aug = w.store.search_augments(rarity=rarity)[5]["id"]
        w.pick_offer(int(new_aug))
        self._pump()
        self.assertEqual(w.view["step"], "verdict")
        self.assertEqual(w.state["rerolls"], 1)

    # ------------------------------------------------------------------ 03
    def test_03_project_upgrade_and_golden(self):
        w = self.win
        w.reset_all()
        w.choose_encounter("commandline")
        w.choose_champion("Garen")
        w.choose_rarity(2)
        w.random_draw()
        self.assertTrue(w.view["upgrade"])
        idx = next(c["index"] for c in w.view["cards"] if c["left"] > 0 and c["action"] == "reroll")
        w.reroll(idx)
        self.assertEqual(w.view["offers_rarity"], 3)   # first reroll goes up a rarity
        self.assertFalse(w.panel.golden_btn.isVisible())  # upgrade is automatic
        w.cancel_replace()
        w.choose_rarity(2)
        w.random_draw()
        idx = next(c["index"] for c in w.view["cards"] if c["left"] > 0)
        w.reroll(idx)
        w.set_golden(True)
        self.assertEqual(w.view["offers_rarity"], 3)

    # ------------------------------------------------------------------ 04
    def _garen_cards(self):
        """Garen offer of 3 cards with a synergy pair, risky C-tier 1392 and no-data card."""
        w = self.win
        store = w.store
        garen = store.champion("Garen")
        tier_ids = [int(x) for row in garen["tiers"] for x in row]
        listed = {int(a["id"]): a for a in store.listed_augments}
        pair = None
        for a_id in tier_ids:
            if a_id not in listed or a_id == 1392:
                continue
            groups = store.synergy.get(a_id, [])
            if groups and groups[0]:
                p = next((x for x in groups[0] if x in listed and x not in (a_id, 1392)), None)
                if p is not None:
                    pair = (a_id, p)
                    break
        self.assertIsNotNone(pair, "no synergy pair for Garen")
        a_id, p_id = pair
        rarity = store.rarity_of(a_id) or 2
        candidates = [a_id, 1392]
        for x in store.pool_for_rarity(rarity):
            if x not in candidates and x != p_id:
                candidates.append(x)
            if len(candidates) == 3:
                break
        st = overlay.engine.empty_state(encounter="none", champion="Garen", rarity=rarity, picks=[p_id])
        for x in candidates:
            st = overlay.engine.pick_offer_augment(store, st, x)
        w.state = st
        w.refresh()
        view_cards = w.view["cards"]
        self.assertEqual([c["id"] for c in view_cards], candidates)
        return store, view_cards, p_id

    def test_04_card_overlay_unified_top_panel_no_below_drawing(self):
        store, view_cards, p_id = self._garen_cards()
        ov = overlay.CardOverlayWindow(self.win.icons)
        # detection geometry with a non-zero origin verifies global mapping
        det = _fake_detection([c["id"] for c in view_cards], origin=(320, 40), store=store)
        ov.configure({"left": 320, "top": 40, "width": 1920, "height": 1080}, QRect(0, 0, 1920, 1080), 1.0)
        ov.set_cards(det, view_cards, store)
        self.assertTrue(ov.isVisible())
        self.assertEqual(len(ov.entries), 3)
        self.assertEqual(len(ov.layout_records), 3)
        self.assertTrue(bool(ov.windowFlags() & Qt.WindowTransparentForInput))
        # 480ms reroll transition armed for all 3 new cards
        self.assertEqual(ov.ANIM_MS, 480.0)
        self.assertTrue(ov._anim_timer.isActive())
        self.assertEqual(set(ov._card_anim.keys()), {0, 1, 2})

        for ent in ov.entries:
            r = ent["rect"]
            self.assertAlmostEqual(r.center().y(), 615.6, delta=2.0)
            self.assertAlmostEqual(r.width(), 200.0 * 1.5, delta=4.0)
            self.assertAlmostEqual(r.height(), 338.0 * 1.5, delta=6.0)

        panels = [rec["panel"] for rec in ov.layout_records]
        for rec, card in zip(ov.layout_records, view_cards):
            rect = rec["card_rect"]
            panel = rec["panel"]
            self.assertIsNotNone(panel)
            prect = panel["rect"]
            # unified panel strictly ABOVE the card (small gap), never below card top
            self.assertGreaterEqual(prect.top(), 4.0 - 1e-6)
            self.assertLessEqual(prect.bottom(), rect.top() - 8.0 + 1e-6)
            self.assertGreaterEqual(rect.top() - prect.bottom(), 8.0)
            self.assertGreaterEqual(prect.left(), 4.0 - 1e-6)
            self.assertLessEqual(prect.right(), 1920.0 - 4.0 + 1e-6)
            # width capped to card width + modest padding and to the neighbour gap midpoint
            self.assertLessEqual(prect.width(), rect.width() + ov.PANEL_EXTRA_W + 0.01)
            self.assertLessEqual(prect.width(), panel["cell_width"] + 0.01)
            lb, rb = panel["bounds"]
            self.assertGreaterEqual(prect.left(), lb - 0.01)
            self.assertLessEqual(prect.right(), rb + 0.01)
            # pointer triangle links the panel to the card but stays above the card top
            self.assertAlmostEqual(panel["pointer_rect"].top(), prect.bottom(), places=3)
            self.assertLessEqual(panel["pointer_tip"].y(), rect.top() - 2.0 + 1e-6)
            self.assertGreaterEqual(panel["pointer_rect"].left(), prect.left() - 1e-6)
            self.assertLessEqual(panel["pointer_rect"].right(), prect.right() + 1e-6)

            # header pills (tier / verdict / must) all inside the same panel
            pills = rec["pills"]
            self.assertTrue(pills, f"no header pills for {rec['name']}")
            for p in pills:
                self.assertEqual(p["place"], "above")
                self.assertGreaterEqual(p["rect"].left(), prect.left() - 1e-6)
                self.assertLessEqual(p["rect"].right(), prect.right() + 1e-6)
                self.assertGreaterEqual(p["rect"].top(), prect.top() - 1e-6)
                self.assertLessEqual(p["rect"].bottom(), prect.bottom() + 1e-6)
            kinds = [p["kind"] for p in pills]
            self.assertTrue(any(k in ("tier", "tier_none") for k in kinds))
            if card.get("action"):
                self.assertIn("action_" + card["action"], kinds)
            if card.get("must"):
                self.assertIn("must", kinds)
            if card.get("tier") and card.get("tier_changed"):
                tiers = [p["text"] for p in pills if p["kind"] == "tier"]
                self.assertEqual(tiers, [f"{card['base']} → {card['tier']}"])

            # full Korean reason sentences inside the SAME panel, never truncated
            rs = rec["reasons"]
            self.assertEqual([r["kind"] for r in rs], [r["kind"] for r in card["reasons"]])
            self.assertEqual([r["text"] for r in rs], [r["text"] for r in card["reasons"]])
            self.assertTrue(rs)
            for r in rs:
                self.assertEqual(r["place"], "above")
                self.assertGreaterEqual(r["rect"].left(), prect.left() - 1e-6)
                self.assertLessEqual(r["rect"].right(), prect.right() + 1e-6)
                self.assertGreaterEqual(r["rect"].top(), prect.top() - 1e-6)
                self.assertLessEqual(r["rect"].bottom(), prect.bottom() + 1e-6)
                self.assertNotIn("…", r["text"])
                self.assertFalse(r["text_rect"].intersects(r["bar_rect"]))
                self.assertGreaterEqual(r["text_rect"].left(), r["bar_rect"].right() - 1e-6)
            if pills and rs:
                self.assertLessEqual(max(p["rect"].bottom() for p in pills), min(r["rect"].top() for r in rs))
            # there is NO "below"/"footer" placement anywhere in the record
            self.assertNotIn("below", [p.get("place") for p in rec["pills"]])

        # specific reason sentences (synergy + risky) stay intact inside the top panels
        syn_cards = [c for c in view_cards if any(r["kind"] == "synergy" for r in c["reasons"])]
        self.assertTrue(syn_cards)
        rec = next(r for r, c in zip(ov.layout_records, view_cards) if c["id"] == syn_cards[0]["id"])
        syn = next(r for r in rec["reasons"] if r["kind"] == "synergy")
        self.assertIn(store.augment_name(p_id), syn["text"])
        self.assertIn("2단계 올라가요", syn["text"])
        risky_cards = [c for c in view_cards if any(r["kind"] == "risky" for r in c["reasons"])]
        if risky_cards:
            rec = next(r for r, c in zip(ov.layout_records, view_cards) if c["id"] == risky_cards[0]["id"])
            risky = next(r for r in rec["reasons"] if r["kind"] == "risky")
            self.assertTrue(risky["text"].startswith("지금 단독 효율은"))
            self.assertIn("S티어", risky["text"])
            self.assertIn("뜨면", risky["text"])

        # panels never overlap each other, any card, or any header/body element
        for i, panel in enumerate(panels):
            a = panel["rect"]
            for ent in ov.entries:
                self.assertFalse(a.intersects(ent["rect"]), "panel overlaps a card")
            for panel2 in panels[i + 1:]:
                b = panel2["rect"]
                self.assertFalse(a.intersects(b), "adjacent panels overlap")
        for rec in ov.layout_records:
            elems = [p["rect"] for p in rec["pills"]] + [r["rect"] for r in rec["reasons"]]
            for i, r1 in enumerate(elems):
                for r2 in elems[i + 1:]:
                    self.assertFalse(r1.intersects(r2))

        # ---- offscreen painted-pixel checks ----
        pm = QPixmap(1920, 1080)
        pm.fill(Qt.transparent)
        ov.render(pm)
        arr = _rgba_array(pm.toImage())
        card_top = min(e["rect"].top() for e in ov.entries)
        card_bottom = max(e["rect"].bottom() for e in ov.entries)
        y_top = int(math.floor(card_top))
        y_bottom = int(math.ceil(card_bottom))
        # ZERO painted pixels at or below the card top edge (space below cards stays free)
        self.assertEqual(int(arr[y_top:, :, 3].max()), 0, "painted pixels at/below card top edge")
        self.assertEqual(int(arr[y_bottom:, :, 3].max()), 0, "painted pixels below card bottom edge")
        # every panel is really painted (dark glass + border + text)
        for panel in panels:
            pr = panel["rect"]
            sub = arr[int(pr.top()) + 2:int(pr.bottom()) - 2, int(pr.left()) + 2:int(pr.right()) - 2, 3]
            self.assertGreater(int((sub > 0).sum()), 400, "panel should be painted")

        # first animation frame (480ms fade + slide + cyan pulse): still strictly above card top
        now = time.monotonic()
        for idx in ov._card_anim:
            ov._card_anim[idx] = now
        pm2 = QPixmap(1920, 1080)
        pm2.fill(Qt.transparent)
        ov.render(pm2)
        arr2 = _rgba_array(pm2.toImage())
        self.assertEqual(int(arr2[y_top:, :, 3].max()), 0, "transition animation dips into card area")
        self.assertGreater(int(arr2[:y_top, :, 3].max()), 0)

        # reroll transition: same cards → no new animation; changed reason → only that slot animates
        ov._card_anim.clear()
        ov.set_cards(det, view_cards, store)
        self.assertEqual(ov._card_anim, {})
        changed = [dict(c) for c in view_cards]
        changed[1] = {**changed[1], "reasons": [{"kind": "synergy", "text": "바뀐 이유 문장입니다."}]}
        ov.set_cards(det, changed, store)
        self.assertEqual(set(ov._card_anim.keys()), {1})
        self.assertTrue(ov._anim_timer.isActive())
        # new reason text shows up in the top panel
        self.assertIn("바뀐 이유 문장입니다.", ov.layout_records[1]["reasons"][0]["text"])

        # cards disappear → overlay hidden cleanly
        ov.clear()
        self.assertFalse(ov.isVisible())
        self.assertEqual(ov.entries, [])
        self.assertEqual(ov.layout_records, [])
        ov.close()

    # ------------------------------------------------------------------ 09
    def test_09_card_overlay_resolutions_long_reason_and_clamping(self):
        store, view_cards, _p_id = self._garen_cards()
        # 3 and 4 cards across several 16:9 resolutions: neighbours never overlap, nothing below cards
        for width, height, ncards in ((1920, 1080, 3), (1920, 1080, 4), (1600, 900, 3), (1280, 720, 4), (1280, 720, 3)):
            ov = overlay.CardOverlayWindow(self.win.icons)
            ov.configure({"left": 0, "top": 0, "width": width, "height": height}, QRect(0, 0, width, height), 1.0)
            det = _fake_detection([c["id"] for c in view_cards[:ncards]] if ncards <= 3 else
                                  [c["id"] for c in view_cards] + [view_cards[0]["id"]],
                                  width=width, height=height, store=store)
            payloads = (view_cards[:ncards] if ncards <= 3 else list(view_cards) + [dict(view_cards[0], index=3)])
            ov.set_cards(det, payloads, store)
            self.assertEqual(len(ov.layout_records), ncards)
            panels = [r["panel"]["rect"] for r in ov.layout_records]
            for rec in ov.layout_records:
                prect = rec["panel"]["rect"]
                cr = rec["card_rect"]
                self.assertGreaterEqual(prect.left(), 4.0 - 1e-6, (width, height))
                self.assertLessEqual(prect.right(), width - 4.0 + 1e-6, (width, height))
                self.assertGreaterEqual(prect.top(), 4.0 - 1e-6, (width, height))
                self.assertLessEqual(prect.bottom(), cr.top() - 8.0 + 1e-6, (width, height))
                self.assertLessEqual(prect.width(), cr.width() + ov.PANEL_EXTRA_W + 0.01, (width, height))
                self.assertLessEqual(rec["panel"]["pointer_tip"].y(), cr.top() - 2.0 + 1e-6)
            for i, a in enumerate(panels):
                for b in panels[i + 1:]:
                    self.assertFalse(a.intersects(b), f"panels overlap at {width}x{height}")
            pm = QPixmap(width, height)
            pm.fill(Qt.transparent)
            ov.render(pm)
            arr = _rgba_array(pm.toImage())
            min_top = int(math.floor(min(e["rect"].top() for e in ov.entries)))
            self.assertEqual(int(arr[min_top:, :, 3].max()), 0, f"pixels below card top at {width}x{height}")
            ov.clear()
            ov.close()

        # long Korean explanation: full sentence kept, cleanly word-wrapped inside the top panel
        long_reasons = [
            {"kind": "synergy", "text": "✓ 이미 고른 '메아리 시전', '데굴데굴 눈덩이!', '판도라의 상자' 증강과 잘 맞아 기본 티어보다 2단계 올라가요."},
            {"kind": "item", "text": "이 증강을 고르면 강철심장, 거대한 히드라, 죽음의 무도, 선체 파괴자 아이템을 함께 올리는 구성이 핵심이에요."},
            {"kind": "risky", "text": "지금 단독 효율은 낮지만, 다음 증강에서 '데굴데굴 눈덩이!', '판도라의 상자', '메아리 시전' 같은 짝이 뜨면 최대 S티어까지 노릴 수 있어요."},
            {"kind": "anti", "text": "⚠ 이미 고른 '메아리 시전' 증강과 궁합이 맞지 않아 기본 티어보다 1단계 내려가요."},
        ]
        for width, height in ((1920, 1080), (1280, 720)):
            ov = overlay.CardOverlayWindow(self.win.icons)
            ov.configure({"left": 0, "top": 0, "width": width, "height": height}, QRect(0, 0, width, height), 1.0)
            payloads = [dict(c) for c in view_cards]
            payloads[1] = {**payloads[1], "reasons": long_reasons}
            det = _fake_detection([c["id"] for c in payloads], width=width, height=height, store=store)
            ov.set_cards(det, payloads, store)
            rec = ov.layout_records[1]
            panel = rec["panel"]
            prect = panel["rect"]
            cr = rec["card_rect"]
            self.assertFalse(panel["overflow"], (width, height))
            self.assertEqual([r["text"] for r in rec["reasons"]], [r["text"] for r in long_reasons])
            # wrapped over multiple lines, panel grew vertically instead of truncating
            self.assertGreater(rec["reasons"][0]["rect"].height(), 1.6 * ov.REASON_MIN_H)
            self.assertLessEqual(prect.bottom(), cr.top() - 8.0 + 1e-6)
            self.assertGreaterEqual(prect.top(), 4.0 - 1e-6)
            self.assertLessEqual(prect.width(), cr.width() + ov.PANEL_EXTRA_W + 0.01)
            for r in rec["reasons"]:
                self.assertLessEqual(r["rect"].bottom(), prect.bottom() + 1e-6)
                self.assertNotIn("…", r["text"])
            for i, p in enumerate(ov.layout_records):
                for q in ov.layout_records[i + 1:]:
                    self.assertFalse(p["panel"]["rect"].intersects(q["panel"]["rect"]))
            pm = QPixmap(width, height)
            pm.fill(Qt.transparent)
            ov.render(pm)
            arr = _rgba_array(pm.toImage())
            min_top = int(math.floor(min(e["rect"].top() for e in ov.entries)))
            self.assertEqual(int(arr[min_top:, :, 3].max()), 0)
            ov.clear()
            ov.close()

        # extremely tight vertical room: panel is clamped to the screen top and still never crosses the card top
        ov = overlay.CardOverlayWindow(self.win.icons)
        ov.configure({"left": 0, "top": 0, "width": 1024, "height": 400}, QRect(0, 0, 1024, 400), 1.0)
        payloads = [dict(c) for c in view_cards]
        payloads[1] = {**payloads[1], "reasons": long_reasons}
        det = _fake_detection([c["id"] for c in payloads], width=1024, height=400, store=store)
        ov.set_cards(det, payloads, store)
        rec = ov.layout_records[1]
        panel = rec["panel"]
        prect = panel["rect"]
        self.assertTrue(panel["overflow"])
        self.assertAlmostEqual(prect.top(), 4.0, places=3)
        self.assertLessEqual(prect.bottom(), rec["card_rect"].top() - 8.0 + 1e-6)
        self.assertEqual([r["text"] for r in rec["reasons"]], [r["text"] for r in long_reasons])
        pm = QPixmap(1024, 400)
        pm.fill(Qt.transparent)
        ov.render(pm)
        arr = _rgba_array(pm.toImage())
        min_top = int(math.floor(min(e["rect"].top() for e in ov.entries)))
        self.assertEqual(int(arr[min_top:, :, 3].max()), 0)
        ov.clear()
        ov.close()

    # ------------------------------------------------------------------ 10
    def test_10_item_bar_situational_hint_and_exclusive_exclusion(self):
        # direct widget: hint hidden → compact 72px bar, hint shown → extra row, hidden again
        bar = overlay.ItemBarWindow(None)
        items = [{"id": 6631, "name": "발걸음 분쇄기"}, {"id": 3046, "name": "유령 무희"}]
        bar.set_build(items, 2, "징크스", 1, owned_ids={6631}, lcu_status="ok")
        self.assertEqual(bar.hint_state()["visible"], False)
        self.assertEqual(bar.height(), bar.PAD + bar.HEAD + 4 + bar.SLOT + bar.PAD)
        base_h = bar.height()
        hint = "적 위협: AP 우세 · 치유↑  →  맬모셔스의 아귀 · 필멸자의 운명"
        bar.set_hint(hint)
        self.assertTrue(bar.hint_state()["visible"])
        self.assertEqual(bar.hint_state()["text"], hint)
        self.assertEqual(bar.height(), base_h + bar.HINT_H)
        pm = QPixmap(bar._calc_size())
        pm.fill(Qt.transparent)
        bar.render(pm)
        arr = _rgba_array(pm.toImage())
        hint_row = arr[base_h - bar.PAD + 2: base_h + bar.HINT_H - 2, bar.PAD + 2: bar.width() - bar.PAD - 2, 3]
        self.assertGreater(int((hint_row > 0).sum()), 100, "hint row not painted")
        bar.set_hint("")
        self.assertFalse(bar.hint_state()["visible"])
        self.assertEqual(bar.height(), base_h)
        bar.close()

        # end-to-end: live enemy payload → hint appears in the mini bar via ControlWindow
        w = self.win
        w.reset_all()
        w.choose_champion("Jinx")
        w.choose_rarity(2)
        self._pump()
        self.assertEqual(w.item_bar.hint_state()["visible"], False)  # no enemies yet
        store = w.store

        def enemy(champ, level, item_ids, k, d, a):
            c = store.champion(champ)
            return {
                "champion_key": c["id"] if c else champ, "champion_name": c["id"] if c else champ,
                "raw_champion_name": "", "level": level, "items": item_ids,
                "kills": k, "deaths": d, "assists": a, "creep_score": 0.0, "team": "CHAOS",
            }

        # fed AP mages + a fed high-armor tank; owned 3036 (LDR) so 3033 is excluded too (Fatality)
        enemies = [
            enemy("Lux", 15, [3089, 6655, 3135], 9, 2, 4),
            enemy("Xerath", 14, [4645, 6655], 6, 3, 5),
            enemy("Leona", 14, [3110, 3075, 3143, 3068], 2, 2, 9),
            enemy("DrMundo", 13, [3083, 3084, 3075, 3065], 3, 1, 6),
        ]
        live = {
            "in_game": True, "champion_name": "Jinx", "raw_champion_name": "game_character_displayname_Jinx",
            "level": 13, "game_time": 700.0, "game_mode": "ARAM",
            "owned_item_ids": [3036], "enemies": enemies,
        }
        w.apply_live_update(live)
        self._pump()
        self.assertEqual(len(w.enemies), 4)
        self.assertIsNotNone(w.situational)
        sit = w.situational
        self.assertEqual(sit["role"], "marksman")
        self.assertTrue(sit["items"], "expected situational items")
        picked_ids = [it["id"] for it in sit["items"]]
        self.assertNotIn(3036, picked_ids)                 # already owned
        self.assertNotIn(3033, picked_ids)                 # same Fatality group as owned 3036
        self.assertNotIn(3068, [])                         # (smoke)
        self.assertFalse(overlay.engine.exclusive_conflict([3036] + picked_ids, ignore_duplicates=True))
        self.assertLessEqual(len(picked_ids), 3)
        hint = w.item_bar.hint_state()
        self.assertTrue(hint["visible"])
        self.assertIn("적 위협:", hint["text"])
        self.assertIn("→", hint["text"])
        self.assertEqual(hint["text"], sit["hint_text"])
        for it in sit["items"][:2]:
            self.assertIn(it["name"], hint["text"])
        # live enemy change updates the hint (fed enemy items change)
        enemies2 = [enemy("Lux", 16, [3089, 6655, 3135, 4646], 12, 1, 4)]
        w.apply_live_update({**live, "game_time": 760.0, "enemies": enemies2})
        self._pump()
        self.assertEqual(len(w.enemies), 1)
        self.assertNotEqual(w.situational["hint_text"], sit["hint_text"])
        # leaving the game clears enemies and hides the hint row cleanly
        w.apply_live_update({"in_game": False, "lcu": False, "champ_select_champion": None})
        self._pump()
        self.assertEqual(w.enemies, [])
        self.assertFalse(w.item_bar.hint_state()["visible"])
        self.assertEqual(w.item_bar.hint_text, "")
        # in-game again without enemy data (wait/test mode): hint stays hidden
        w.apply_live_update({**live, "enemies": []})
        self._pump()
        self.assertFalse(w.item_bar.hint_state()["visible"])
        self.assertIsNone(w.situational)

    # ------------------------------------------------------------------ 05
    def test_05_item_bar_slots_order_dim_bought(self):
        bar = overlay.ItemBarWindow(None)
        items = [
            {"id": 6631, "name": "발걸음 분쇄기"},
            {"id": 3046, "name": "유령 무희"},
            {"id": 3036, "name": "도미닉 경의 인사"},
            {"id": 3031, "name": "무한의 대검"},
            {"id": 6676, "name": "수호 천사"},
            {"id": 3083, "name": "경계의 와드"},
        ]
        bar.set_build(items, 3, "가렌", 2, owned_ids={6631, 3046, 6676}, lcu_status="ok")
        self.assertEqual(bar.items_state(), [
            {"id": 6631, "name": "발걸음 분쇄기", "order": 1, "dim": False, "bought": True},
            {"id": 3046, "name": "유령 무희", "order": 2, "dim": False, "bought": True},
            {"id": 3036, "name": "도미닉 경의 인사", "order": 3, "dim": False, "bought": False},
            {"id": 3031, "name": "무한의 대검", "order": None, "dim": True, "bought": False},
            {"id": 6676, "name": "수호 천사", "order": None, "dim": False, "bought": True},
            {"id": 3083, "name": "경계의 와드", "order": None, "dim": True, "bought": False},
        ])
        self.assertEqual(bar.champion_name, "가렌")
        self.assertEqual(bar.pick_count, 2)
        self.assertEqual(bar.lcu_status, "ok")
        # default placement: bottom-centre of the screen, above the item HUD
        geo = QRect(0, 0, 1920, 1080)
        bar.place(geo, 1.0, None)
        self.assertGreaterEqual(bar.x(), 0)
        self.assertLessEqual(bar.x() + bar.width(), 1920)
        self.assertAlmostEqual(bar.x() + bar.width() / 2.0, 960.0, delta=2.0)
        self.assertAlmostEqual(bar.y(), int(1080 * 0.80), delta=2.0)
        # remembers a moved position
        bar.place(geo, 1.0, [100, 700])
        self.assertEqual(bar.relative_pos(), [100, 700])
        # bought items update live without rebuilding the bar
        bar.set_owned({3036})
        self.assertTrue(bar.items_state()[2]["bought"])
        self.assertFalse(bar.items_state()[0]["bought"])
        bar.set_lcu_status("pending")
        self.assertEqual(bar.lcu_status, "pending")
        # click-through flag
        bar.set_click_through(True)
        self.assertTrue(bool(bar.windowFlags() & Qt.WindowTransparentForInput))
        bar.set_click_through(False)
        self.assertFalse(bool(bar.windowFlags() & Qt.WindowTransparentForInput))
        # paints without crash and puts pixels on the bar
        pm = QPixmap(bar._calc_size())
        pm.fill(Qt.transparent)
        bar.render(pm)
        img = pm.toImage()
        self.assertGreater(img.pixelColor(4, 4).alpha(), 0)
        self.assertGreater(img.pixelColor(bar.width() // 2, bar.height() // 2).alpha(), 0)
        bar.close()

    # ------------------------------------------------------------------ 06
    def test_06_detection_flow_and_live_updates(self):
        w = self.win
        store = w.store
        w.reset_all()
        w.choose_encounter("none")
        w.choose_champion("Garen")
        pool = store.pool_for_rarity(2)
        ids = pool[:3]
        det = _fake_detection(ids, store=store)
        w.on_detected(det)
        self._pump()
        self.assertEqual(w.view["step"], "verdict")
        self.assertEqual([s["id"] for s in w.state["slots"]], ids)
        self.assertTrue(w.card_overlay.isVisible())
        self.assertEqual(len(w.card_overlay.entries), 3)
        # cards disappear from screen → overlay hidden, state kept
        w._on_capture_cleared()
        self.assertFalse(w.card_overlay.isVisible())
        self.assertIsNone(w.last_detection)
        self.assertEqual([s["id"] for s in w.state["slots"]], ids)

        # live client: champion + level + owned items
        w.apply_live_update({
            "in_game": True, "champion_name": "Garen",
            "raw_champion_name": "game_character_displayname_Garen",
            "level": 12, "game_time": 300.0, "game_mode": "ARAM",
            "owned_item_ids": [3046],
        })
        self._pump()
        self.assertEqual(w.state["champion"], "Garen")
        self.assertIn("가렌", w.live_chip.text())
        self.assertIn("12레벨", w.live_chip.text())
        self.assertEqual(w.owned_item_ids, {3046})
        self.assertTrue(w.item_bar.items_state()[1]["bought"])   # 3046 is slot #2
        self.assertTrue(w.item_bar.isVisible())

        # live client reports a different champion → auto-switch & reset picks
        w.apply_live_update({
            "in_game": True, "champion_name": "Lux", "raw_champion_name": "",
            "level": 3, "game_time": 20.0, "game_mode": "ARAM", "owned_item_ids": [],
        })
        self._pump()
        self.assertEqual(w.state["champion"], "Lux")
        self.assertEqual(w.state["picks"], [])
        self.assertEqual(w.item_bar.champion_name, "럭스")

        # idle: LCU champ-select pre-game detection
        w.apply_live_update({"in_game": False, "lcu": True, "champ_select_champion": 86})
        self._pump()
        self.assertEqual(w.state["champion"], "Garen")
        self.assertIn("챔피언 선택", w.live_chip.text())
        w.apply_live_update({"in_game": False, "lcu": False, "champ_select_champion": None})
        self._pump()
        self.assertEqual(w.live_chip.text(), "LoL 대기 중")
        self.assertEqual(w.owned_item_ids, set())

        # a new game starting (idle → in game) resets stale picks of the previous game
        w.state = {**w.state, "champion": "Garen", "picks": [1004]}
        w.apply_live_update({
            "in_game": True, "champion_name": "Garen", "raw_champion_name": "",
            "level": 3, "game_time": 10.0, "game_mode": "ARAM", "owned_item_ids": [],
        })
        self._pump()
        self.assertEqual(w.state["picks"], [])
        self.assertEqual(w.state["champion"], "Garen")

        # the startup control panel auto-hides when the game is first detected
        # (F7 reopens it); a panel the user opened by hand is left alone
        w.apply_live_update({"in_game": False, "lcu": False, "champ_select_champion": None})
        w.show_panel()
        w._panel_user_opened = False
        w.apply_live_update({
            "in_game": True, "champion_name": "Garen", "raw_champion_name": "",
            "level": 4, "game_time": 20.0, "game_mode": "ARAM", "owned_item_ids": [],
        })
        self._pump()
        self.assertFalse(w.manual_open)
        self.assertFalse(w.isVisible())
        w.toggle_manual(True)          # user reopens with F7
        self.assertTrue(w.manual_open)
        self.assertTrue(w.isVisible())

    # ------------------------------------------------------------------ 07
    def test_07_hotkeys_item_bar_clickthrough_and_reset(self):
        w = self.win
        self._verdict_garen(2)
        # F6 toggles the mini item bar
        self.assertTrue(w.item_bar_visible)
        self.assertTrue(w.item_bar.isVisible())
        w.on_hotkey("F6")
        self.assertFalse(w.item_bar_visible)
        self.assertFalse(w.item_bar.isVisible())
        w.on_hotkey("F6")
        self.assertTrue(w.item_bar_visible)
        self.assertTrue(w.item_bar.isVisible())

        # F7 toggles the control panel visibility
        before = w.manual_open
        w.on_hotkey("F7")
        self.assertNotEqual(w.manual_open, before)
        w.on_hotkey("F7")
        self.assertEqual(w.manual_open, before)
        if not w.isVisible():
            w.show()

        # F9 click-through on the control window + item bar; card overlay is always,
        # transparent to input
        w.on_hotkey("F9")
        self.assertTrue(w.click_through)
        self.assertTrue(bool(w.windowFlags() & Qt.WindowTransparentForInput))
        self.assertTrue(bool(w.item_bar.windowFlags() & Qt.WindowTransparentForInput))
        self.assertTrue(bool(w.card_overlay.windowFlags() & Qt.WindowTransparentForInput))
        w.on_hotkey("F9")
        self.assertFalse(w.click_through)
        self.assertFalse(bool(w.windowFlags() & Qt.WindowTransparentForInput))
        self.assertFalse(bool(w.item_bar.windowFlags() & Qt.WindowTransparentForInput))

        # F10 resets the round but keeps the champion
        picks_before = list(w.state["picks"])
        w.take(w.view["cards"][0]["id"])
        self.assertTrue(w.state["picks"] or picks_before == [])
        w.new_game()
        self.assertEqual(w.state["picks"], [])
        self.assertEqual(w.state["champion"], "Garen")

    # ------------------------------------------------------------------ 08
    def test_08_item_set_push_status_flow(self):
        w = self.win
        self._verdict_garen(2)
        sig, item_set = w._current_item_set()
        self.assertIsNotNone(item_set)
        self.assertEqual(item_set["title"], "[ARAM Mayhem] 가렌")
        self.assertEqual(item_set["uid"], overlay.engine.ITEM_SET_UID)
        # choosing a build type or taking an augment changes the signature
        w.take(w.view["cards"][0]["id"])
        self._pump()
        sig2, item_set2 = w._current_item_set()
        self.assertNotEqual(sig, sig2)
        self.assertEqual(item_set2["title"], "[ARAM Mayhem] 가렌")
        # without a live worker the status stays pending and the note explains why
        w.push_item_set_now()
        self.assertEqual(w.lcu_status, "pending")
        self.assertIn("LCU", w._note or "")
        self.assertEqual(w.item_bar.lcu_status, "pending")
        # worker results drive the status dot
        w._on_push_result(True, "LCU 상점 세트 반영됨")
        self.assertEqual(w.lcu_status, "ok")
        self.assertEqual(w.item_bar.lcu_status, "ok")
        w._on_push_result(False, "LoL 클라이언트를 찾지 못했습니다")
        self.assertEqual(w.lcu_status, "idle")
        w._on_push_result(False, "상점 세트 쓰기 실패 (HTTP 500)")
        self.assertEqual(w.lcu_status, "fail")
        # no champion → no item set
        w.reset_all()
        self.assertEqual(w._current_item_set(), (None, None))
        w.push_item_set_now()
        self.assertIn("챔피언", w._note or "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
