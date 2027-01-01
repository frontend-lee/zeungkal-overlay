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
    from PySide6.QtCore import QPoint, QRect, Qt  # noqa: E402
    from PySide6.QtGui import QColor, QImage, QPixmap  # noqa: E402
    from PySide6.QtWidgets import QApplication, QLabel, QScrollArea  # noqa: E402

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
        # keep tests offline: no Data Dragon item/champion icon downloads
        cls._icon_patch = mock.patch.object(overlay.ItemIconStore, "request", lambda self, iid: None)
        cls._icon_patch.start()
        cls._champ_icon_patch = mock.patch.object(overlay.ChampionIconStore, "request", lambda self, cid: None)
        cls._champ_icon_patch.start()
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
        try:
            cls._champ_icon_patch.stop()
        except Exception:
            pass

    def setUp(self):
        w = self.win
        # isolate lifecycle state between tests (single-view waiting/HUD toggle)
        w.in_game = False
        w.live_info = {}
        w._last_live_key = None
        w._reset_round_state(champion=None, enemies=[], owned=[], refresh=False)
        w.reset_all()
        w.owned_item_ids = set()
        w.last_detection = None
        w.card_overlay.clear()
        try:
            w.toast.finish_now()
        except Exception:
            pass
        w.close_champion_picker()
        w.toggle_settings(False)
        w.show_page(0)
        w.manual_open = True
        w._panel_user_opened = True
        if not w.isVisible():
            w.show()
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
        # 등급 step removed → the champion goes straight to the 증강 (offers) step
        self.assertEqual(w.view["step"], "offers")
        self.assertFalse(hasattr(w, "panel"))     # old multi-step ManualPanel is gone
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
        # recommended build + mini item bar show the build
        self.assertGreaterEqual(len(w.view["recommended"]["builds"][0]["items"]), 1)
        self.assertTrue(any(c["id"] is not None for c in w.ingame_view.build_cells))
        # take the recommended card -> picks += 1 and offers reset
        v = w.view["verdict"]
        target = v["take"] if v["take"] is not None else v["reroll"][0]
        w.take(target)
        self._pump()
        self.assertEqual(w.state["picks"], [target])
        self.assertEqual(w.state["slots"], [])
        self.assertFalse(w.card_overlay.isVisible())
        # the picked augment shows up in the view model, directions and item bar
        self.assertEqual([p["id"] for p in w.view["picks"]], [target])
        self.assertIsNotNone(w.directions)
        self.assertGreaterEqual(len(w.item_bar.items_state()), 1)
        self.assertEqual(w.item_bar.items_state()[0]["id"], w.directions["slots"][0]["id"])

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
        self.assertEqual(w.state["replacing"], idx)
        self.assertEqual(len(w.state["slots"]), 3)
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
        self.assertTrue(w.view["upgrade"])              # automatic, no manual toggle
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
            self.assertTrue(any(k in ("tier", "tier_none", "tier_global") for k in kinds))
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
        # colour badge already says synergy: compact (+n) form, no word / arrow
        self.assertRegex(syn["text"], r"\(\+\d+\)$")
        for banned in ("시너지", "역시너지", "단계", "→", "↗", "↘", "↑", "↓", "▲", "▼"):
            self.assertNotIn(banned, syn["text"], syn["text"])
        risky_cards = [c for c in view_cards if any(r["kind"] == "risky" for r in c["reasons"])]
        if risky_cards:
            rec = next(r for r, c in zip(ov.layout_records, view_cards) if c["id"] == risky_cards[0]["id"])
            risky = next(r for r in rec["reasons"] if r["kind"] == "risky")
            self.assertTrue(risky["text"].startswith("다음 증강에서"))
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
        w = self.win
        w.reset_all()
        w.choose_champion("Jinx")
        w.choose_rarity(2)
        self._pump()
        store = w.store
        # no enemy data yet: still several selectable direction buttons, every
        # label <= 6 chars without spaces (#4)
        self.assertEqual(w.directions["selected"], "default")
        self.assertEqual(w.directions["auto"], "default")
        labels = [o["label"] for o in w.directions["options"]]
        # onnj.gg archetypes only: 기본 + the champion's builds[].type (Jinx: 치명타, 방관)
        self.assertEqual(labels[0], "기본")
        self.assertGreaterEqual(len(labels), 1)
        self.assertLessEqual(len(labels), 5)
        self.assertEqual(labels[1:], ["치명타", "방관"])
        for lab in labels:
            self.assertLessEqual(len(lab), 6)
            self.assertNotIn(" ", lab)
            self.assertNotIn("대응", lab)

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
        self.assertFalse(overlay.engine.exclusive_conflict([3036] + picked_ids, ignore_duplicates=True))
        self.assertLessEqual(len(picked_ids), 3)

        # #2/#4/#8: direction options + dynamic build (owned 3036 pinned front,
        # 3033 excluded from EVERY direction, all labels <= 6 chars)
        rec = w.directions
        self.assertEqual(rec["slots"][0]["id"], 3036)
        self.assertTrue(rec["slots"][0]["owned"])
        self.assertEqual(len(rec["slots"]), 6)
        for opt in rec["options"]:
            self.assertLessEqual(len(opt["label"]), 6)
            self.assertNotIn(" ", opt["label"])
            self.assertNotIn("대응", opt["label"])
            self.assertNotIn(3036, opt["items"])
            self.assertNotIn(3033, opt["items"])
            self.assertFalse(overlay.engine.exclusive_conflict(
                [3036] + list(opt["items"]), ignore_duplicates=True), opt["label"])
        # archetypes are 기본 + Jinx's onnj.gg builds only (no rule-based ~대응)
        self.assertEqual([o["id"] for o in rec["options"]], ["default", "crit", "lethality"])
        for opt in rec["options"]:
            self.assertIn(opt["label"], ("기본", "치명타", "방관", "AP", "AD", "공속", "탱커"))
        # owned 3036 points at Jinx's crit build → auto/selected crit
        self.assertEqual(rec["auto"], "crit")
        self.assertEqual(rec["selected"], rec["auto"])
        bar = w.item_bar
        # the mini bar has NO direction buttons — they live only in InGameView
        self.assertEqual(bar.direction_buttons_state(), [])
        self.assertEqual(bar._pad(), 0)
        self.assertEqual(w.ingame_view.arch_buttons and [b.text() for b in w.ingame_view.arch_buttons],
                         [o["label"] for o in rec["options"]])
        # 6 compact main slots (left aligned, zero padding) + right-side 대안 = champ names only
        self.assertEqual(len(bar.items_state()), 6)
        self.assertLessEqual(bar.SLOT, 25)
        self.assertEqual(bar._slot_rect(0).left(), 0.0)
        self.assertEqual(bar._slot_rect(0).top(), 0.0)
        self.assertTrue(bar.items_state()[0]["bought"])
        self.assertEqual(bar.items_state()[0]["id"], 3036)
        self.assertEqual(bar.tooltip_for_slot(0), "도미닉 경의 인사")
        alts = bar.alt_state()
        self.assertTrue(alts, "expected right-side 대안 recommendations")
        self.assertLessEqual(len(alts), 2)
        for a in alts:
            self.assertTrue(a["reason"])
            self.assertTrue(a["short"])
            # champion names only — no reason wording like 'AD 높음 - …'
            self.assertNotIn(" - ", a["short"])
            self.assertNotIn("높음", a["short"])
            self.assertNotIn("필요", a["short"])
            for line in a["lines"]:
                self.assertNotIn("높음", line)
            self.assertGreater(a["icon_rect"].left(), bar._slot_rect(5).right())
            self.assertIn(a["reason"], bar.tooltip_for_alt(alts.index(a)))
        # the bar height is just the slot band (stacked alt rows may make it taller)
        self.assertEqual(bar.height(), max(bar.SLOT,
                                            len(alts) * bar.SLOT + (len(alts) - 1) * bar.ALT_ROW_GAP))

        # user presses another archetype button (InGameView chip) → selection persists,
        # ONLY the remaining slots are recalculated (#4/#8)
        before = [(s["id"], s["owned"], s["order"]) for s in rec["slots"]]
        alt = next(o for o in rec["options"] if o["slots"] != [s["id"] for s in rec["slots"]])
        self.assertEqual(alt["id"], "lethality")
        sig_before, set_before = w._current_item_set()
        target_btn = next(b for b in w.ingame_view.arch_buttons if b.text() == alt["label"])
        target_btn.click()
        self._pump()
        self.assertEqual(w.directions["selected"], alt["id"])
        after = [(s["id"], s["owned"], s["order"]) for s in w.directions["slots"]]
        self.assertEqual(after[0], before[0])            # owned item stays pinned
        self.assertNotEqual(after[1:], before[1:])       # remaining slots recalculated
        self.assertEqual(len(after), 6)
        # the selected onnj.gg archetype also drives the LCU shop item set
        sig_after, set_after = w._current_item_set()
        self.assertNotEqual(sig_before, sig_after)
        self.assertIsNotNone(set_after)
        self.assertEqual(set_after["uid"], overlay.engine.ITEM_SET_UID)

        # #7 page 2 (인게임 뷰): visual dashboard — champion + build chips + 6 icons
        # + enemy threat bars + alternative item cards + short tip chips
        ing = w.ingame_view
        self.assertEqual(ing.champ_name.text(), store.champion("Jinx")["name"])
        self.assertTrue(ing.arch_buttons)
        self.assertIn(alt["label"], [b.text() for b in ing.arch_buttons])
        selected_btn = next(b for b in ing.arch_buttons if b.property("active") == "true")
        self.assertEqual(selected_btn.text(), overlay.situational.direction_label(w.directions["selected"]))
        self.assertEqual(len(ing.build_cells), 6)
        self.assertIn("도미닉 경의 인사", [c["name"] for c in ing.build_cells])
        owned_cell = next(c for c in ing.build_cells if c["owned"])
        self.assertEqual(owned_cell["name"], "도미닉 경의 인사")
        # enemy topic bars + contributor champion tags (no long sentence labels)
        self.assertTrue(all(0 <= b.value() <= 100 for b in ing.threat_bars))
        self.assertIsNotNone(ing.damage_split_bar)
        self.assertEqual(ing.damage_split_bar.ap_pct() + ing.damage_split_bar.ad_pct(), 100)
        self.assertGreater(ing.damage_split_bar.ap_pct(), 50)
        self.assertIsNotNone(ing.bulk_ratio_bar)
        self.assertEqual(ing.bulk_ratio_bar.total(), 100)
        self.assertGreater(ing.bulk_ratio_bar.pct_for("armor_tank"), 0)
        # 우선 제압 topic is gone from the HUD widgets
        self.assertFalse(hasattr(ing, "priority_rows"))
        self.assertIn("럭스", [t.text() for t in ing.threat_tag_labels])
        # alternative cards: icon + champion-name tag (no reason prefix), full reason only in tooltip
        self.assertTrue(ing.alt_cards)
        self.assertLessEqual(len(ing.alt_cards), 2)
        for card in ing.alt_cards:
            self.assertTrue(card["tag"])
            self.assertNotIn(" - ", card["tag"])
            self.assertNotIn("높음", card["tag"])
            self.assertIn(card["reason"], card["widget"].toolTip())
        self.assertTrue(ing.tip_chips)
        # the old long sentence threat summary is gone from the page
        ing_texts = [l.text() for l in ing.findChildren(QLabel)]
        for banned in ("피해 비중", "잘 큰 위협", "오른쪽 대안 추천의", "마저템으로 버티세요"):
            self.assertFalse(any(banned in t for t in ing_texts), banned)

        # live enemy change updates directions + page 2
        enemies2 = [enemy("Lux", 16, [3089, 6655, 3135, 4646], 12, 1, 4)]
        w.apply_live_update({**live, "game_time": 760.0, "enemies": enemies2})
        self._pump()
        self.assertEqual(len(w.enemies), 1)
        self.assertEqual(w.directions["threats"]["count"], 1)
        self.assertIn("럭스", [t.text() for t in w.ingame_view.threat_tag_labels])
        self.assertTrue(w.ingame_view.damage_split_bar or w.ingame_view.threat_bars)

        # leaving the game clears enemies and the main view returns to 대기 중
        w.apply_live_update({"in_game": False, "lcu": False, "champ_select_champion": None})
        self._pump()
        self.assertEqual(w.enemies, [])
        self.assertEqual(w.owned_item_ids, set())
        self.assertFalse(w.in_game)
        self.assertTrue(w.waiting_view.isVisible())
        self.assertFalse(w.ingame_view.isVisible())
        self.assertEqual(w.waiting_view.status_label.text(), "LoL 게임·픽창 대기 중")
        self.assertEqual(w.ingame_view.threat_bars, [])

        # in-game again without enemy data: only onnj.gg archetypes remain and
        # the right-side 대안 area disappears (no enemies → nothing situational)
        w.apply_live_update({**live, "owned_item_ids": [], "enemies": [], "game_time": 30.0})
        self._pump()
        self.assertTrue(w.in_game)
        self.assertTrue(w.ingame_view.isVisible())
        self.assertEqual(w.directions["auto"], "default")
        self.assertEqual(w.directions["selected"], w.directions["auto"])  # game start reset
        self.assertEqual([o["label"] for o in w.directions["options"]], ["기본", "치명타", "방관"])
        self.assertTrue(all("대응" not in o["label"] for o in w.directions["options"]))
        self.assertEqual(w.item_bar.alt_state(), [])
        self.assertEqual(w.item_bar.height(), w.item_bar.SLOT)
        self.assertEqual(w.item_bar.width(), 6 * w.item_bar.SLOT + 5 * w.item_bar.GAP)



    # ------------------------------------------------------------------ 05
    def test_05_item_bar_slots_order_dim_bought(self):
        bar = overlay.ItemBarWindow(None)
        items = [
            {"id": 6631, "name": "발걸음 분쇄기", "owned": True},
            {"id": 3046, "name": "유령 무희", "owned": True},
            {"id": 3036, "name": "도미닉 경의 인사", "order": 1},
            {"id": 3031, "name": "무한의 대검", "order": 2},
            {"id": 6676, "name": "징수의 총", "order": 3},
            {"id": 3083, "name": "경계의 와드", "order": 4},
        ]
        directions = [
            {"id": "default", "label": "기본", "auto": True},
            {"id": "tank", "label": "탱커", "auto": False},
            {"id": "ad", "label": "AD", "auto": False},
        ]
        bar.set_build(items, 4, owned_ids={6631, 3046}, directions=directions,
                      selected="default", auto="default")
        self.assertEqual(bar.items_state(), [
            {"id": 6631, "name": "발걸음 분쇄기", "order": None, "dim": False, "bought": True},
            {"id": 3046, "name": "유령 무희", "order": None, "dim": False, "bought": True},
            {"id": 3036, "name": "도미닉 경의 인사", "order": 1, "dim": False, "bought": False},
            {"id": 3031, "name": "무한의 대검", "order": 2, "dim": False, "bought": False},
            {"id": 6676, "name": "징수의 총", "order": 3, "dim": False, "bought": False},
            {"id": 3083, "name": "경계의 와드", "order": 4, "dim": False, "bought": False},
        ])
        # the mini bar draws ONLY the 6-slotted item band — no direction buttons,
        # no padding: it hugs the icons on all four sides
        for gone in ("hint_text", "hint_state", "pick_count", "lcu_status", "set_hint", "set_lcu_status"):
            self.assertFalse(hasattr(bar, gone), gone)
        self.assertEqual(bar.height(), bar.SLOT)
        self.assertEqual(bar.width(), 6 * bar.SLOT + 5 * bar.GAP)
        self.assertEqual(bar._pad(), 0)
        self.assertEqual(bar.direction_buttons_state(), [])
        # clicking inside the bar never emits a direction (buttons live in InGameView)
        connected = []
        bar.direction_clicked.connect(lambda did: connected.append(did))
        from PySide6.QtCore import QEvent, QPointF
        from PySide6.QtGui import QMouseEvent
        ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(5, 5), QPointF(5, 5),
                         Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        bar.mousePressEvent(ev)
        self.assertEqual(connected, [])
        # tooltips: exact Korean item name ONLY (no 순번/보유/추천 text)
        self.assertTrue(bar.hasMouseTracking())
        self.assertEqual(bar.tooltip_for_slot(0), "발걸음 분쇄기")
        self.assertEqual(bar.tooltip_for_slot(2), "도미닉 경의 인사")
        for i in range(4):
            tip = bar.tooltip_for_slot(i)
            self.assertNotIn("순번", tip)
            self.assertNotIn("추천", tip)
            self.assertNotIn("보유", tip)
        self.assertNotIn("자동 추천", bar.tooltip_for_button("default"))
        self.assertNotIn("1순위", bar.tooltip_for_button("default"))
        slot2 = bar._slot_rect(2)
        bar._update_hover(slot2.center())
        self.assertEqual(bar._hover_item, 2)
        self.assertEqual(bar._last_tooltip, "도미닉 경의 인사")
        self.assertIsNone(bar.button_at(slot2.center()))
        self.assertEqual(bar.tooltip_for_button("default"), "")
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
        self.assertIsNone(bar.items_state()[2]["order"])
        # click-through flag
        bar.set_click_through(True)
        self.assertTrue(bool(bar.windowFlags() & Qt.WindowTransparentForInput))
        bar.set_click_through(False)
        self.assertFalse(bool(bar.windowFlags() & Qt.WindowTransparentForInput))
        # paints without crash and puts pixels on the bar (slots)
        pm = QPixmap(bar._calc_size())
        pm.fill(Qt.transparent)
        bar.render(pm)
        img = pm.toImage()
        self.assertGreater(img.pixelColor(4, 4).alpha(), 0)
        self.assertGreater(img.pixelColor(bar.width() // 2, bar.height() // 2).alpha(), 0)
        self.assertGreater(img.pixelColor(bar.SLOT + 4, bar.SLOT // 2).alpha(), 0)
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
        self.assertIn("가렌", w._live_chip)
        self.assertIn("12레벨", w._live_chip)
        self.assertEqual(w.owned_item_ids, {3046})
        # owned items are pinned at the FRONT of the 6 slots as bought (#8)
        slot0 = w.item_bar.items_state()[0]
        self.assertEqual(slot0["id"], 3046)
        self.assertTrue(slot0["bought"])
        self.assertTrue(w.item_bar.isVisible())

        # live client reports a different champion → auto-switch & reset picks
        w.apply_live_update({
            "in_game": True, "champion_name": "Lux", "raw_champion_name": "",
            "level": 3, "game_time": 20.0, "game_mode": "ARAM", "owned_item_ids": [],
        })
        self._pump()
        self.assertEqual(w.state["champion"], "Lux")
        self.assertEqual(w.state["picks"], [])
        self.assertEqual(w.directions["role"], "ap_mage")
        self.assertEqual(w.item_bar.items_state()[0]["id"], w.directions["slots"][0]["id"])

        # idle: LCU champ-select pre-game detection
        w.apply_live_update({"in_game": False, "lcu": True, "champ_select_champion": 86})
        self._pump()
        self.assertEqual(w.state["champion"], "Garen")
        self.assertIn("챔피언 선택", w._live_chip)
        w.apply_live_update({"in_game": False, "lcu": False, "champ_select_champion": None})
        self._pump()
        self.assertEqual(w._live_chip, "LoL 대기 중")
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

        # game start never auto-hides the control panel: it stays visible as-is
        # and the single main view switches to the in-game HUD (0)
        w.apply_live_update({"in_game": False, "lcu": False, "champ_select_champion": None})
        w.show_panel()
        w.show_page(0)
        w._panel_user_opened = False
        self.assertTrue(w.isVisible())
        self.assertEqual(w.current_page, 0)
        w.apply_live_update({
            "in_game": True, "champion_name": "Garen", "raw_champion_name": "",
            "level": 4, "game_time": 20.0, "game_mode": "ARAM", "owned_item_ids": [],
        })
        self._pump()
        self.assertTrue(w.manual_open)
        self.assertTrue(w.isVisible())
        self.assertEqual(w.current_page, 0)
        self.assertEqual(w.page_stack.currentIndex(), 0)
        self.assertTrue(w.in_game)
        self.assertTrue(w.ingame_view.isVisible())
        self.assertFalse(w.waiting_view.isVisible())
        # game start auto-returns from ⚙ 설정 to the HUD as well
        w.apply_live_update({"in_game": False, "lcu": False, "champ_select_champion": None})
        w.toggle_settings(True)
        self.assertEqual(w.current_page, 1)
        w.apply_live_update({
            "in_game": True, "champion_name": "Garen", "raw_champion_name": "",
            "level": 4, "game_time": 25.0, "game_mode": "ARAM", "owned_item_ids": [],
        })
        self._pump()
        self.assertEqual(w.current_page, 0)
        self.assertTrue(w.ingame_view.isVisible())
        self.assertTrue(w.isVisible())
        w.toggle_settings(False)
        self.assertEqual(w.current_page, 0)
        w.toggle_manual(True)          # panel stays reachable with F7 too
        self.assertTrue(w.manual_open)
        self.assertTrue(w.isVisible())

    # ------------------------------------------------------------------ 07
    def test_07_always_on_item_bar_and_hotkeys(self):
        w = self.win
        self._verdict_garen(2)
        # the mini item bar is always on while a build exists (no F6 toggle any more)
        self.assertTrue(w.item_bar_visible)
        self.assertTrue(w.item_bar.isVisible())
        # F6 / F8 / F9 toggles were removed: only F7 / F10 / Ctrl+Q remain
        self.assertEqual(sorted(overlay.HOTKEY_DEFS.values(), key=lambda x: x[0]),
                         sorted([("F7", 0x0000, 0x76), ("F10", 0x0000, 0x79), ("Ctrl+Q", 0x0002, 0x51)],
                                key=lambda x: x[0]))
        w.on_hotkey("F6")
        w.on_hotkey("F8")
        w.on_hotkey("F9")
        self.assertTrue(w.item_bar_visible)
        self.assertTrue(w.item_bar.isVisible())
        self.assertFalse(w.capture_on)
        if not w.item_bar.isVisible():
            w.item_bar.show()

        # F7 toggles the control panel visibility
        before = w.manual_open
        w.on_hotkey("F7")
        self.assertNotEqual(w.manual_open, before)
        w.on_hotkey("F7")
        self.assertEqual(w.manual_open, before)
        if not w.isVisible():
            w.show()

        # the card overlay is ALWAYS click-through; panel + item bar stay clickable
        self.assertTrue(bool(w.card_overlay.windowFlags() & Qt.WindowTransparentForInput))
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
        w.toast.finish_now()
        before_toast = w.toast.toast_text()
        w.push_item_set_now()
        self.assertEqual(w.lcu_status, "pending")
        self.assertIn("LCU", w._note or "")
        # shop-set reflection is SILENT: no ToastWindow notification
        self.assertFalse(w.toast.isVisible())
        self.assertEqual(w.toast.toast_text(), before_toast)
        # worker results drive the internal status only (no toast either)
        w._on_push_result(True, "LCU 상점 세트 반영됨")
        self.assertEqual(w.lcu_status, "ok")
        self.assertIn("반영됨", w._note or "")
        self.assertFalse(w.toast.isVisible())
        w._on_push_result(False, "LoL 클라이언트를 찾지 못했습니다")
        self.assertEqual(w.lcu_status, "idle")
        self.assertFalse(w.toast.isVisible())
        w._on_push_result(False, "상점 세트 쓰기 실패 (HTTP 500)")
        self.assertEqual(w.lcu_status, "fail")
        self.assertIn("실패", w._note or "")
        self.assertFalse(w.toast.isVisible())
        self.assertEqual(w.toast.toast_text(), before_toast)
        self.assertFalse(hasattr(w, "lcu_label"))
        self.assertFalse(hasattr(w, "footer"))
        # no champion → no item set (still no toast)
        w.reset_all()
        self.assertEqual(w._current_item_set(), (None, None))
        w.push_item_set_now()
        self.assertIn("챔피언", w._note or "")
        self.assertFalse(w.toast.isVisible())
    # ------------------------------------------------------------------ 11
    def test_11_single_main_view_and_hidden_settings(self):
        from PySide6.QtWidgets import QComboBox, QGridLayout, QLineEdit, QPushButton
        w = self.win
        w.reset_all()
        self._pump()
        # freely resizable: the default width fits the top bar (min + slack)
        self.assertGreater(w.maximumWidth(), 1000)
        self.assertGreaterEqual(w.width(), w.minimumWidth())
        self.assertGreaterEqual(w.width(), w.top_bar.sizeHint().width())
        # two pages only: 0 = single main view, 1 = ⚙ 설정 (hidden by default)
        self.assertEqual(w.page_stack.count(), 2)
        self.assertFalse(hasattr(w, "btn_tab_setup"))
        self.assertFalse(hasattr(w, "btn_tab_ingame"))
        self.assertFalse(hasattr(w, "panel"))
        self.assertEqual(w.btn_settings.toolTip(), "설정")
        w.show_page(0)
        self._pump()
        self.assertEqual(w.current_page, 0)
        self.assertEqual(w.page_stack.currentIndex(), 0)
        self.assertFalse(w.btn_settings.isChecked())
        # main page = single main view: waiting + in-game HUD + hidden picker
        main_page = w.page_stack.widget(0)
        main_inner = main_page.widget()
        self.assertIsNotNone(main_inner.findChild(overlay.WaitingView))
        self.assertIsNotNone(main_inner.findChild(overlay.InGameView))
        self.assertTrue(w.champ_picker.isHidden())
        self.assertTrue(w.waiting_view.isVisible())
        self.assertFalse(w.ingame_view.isVisible())
        self.assertEqual(main_inner.findChildren(QComboBox), [])
        for gone in ("setup_quickpick", "setup_status", "btn_item_bar",
                     "btn_capture", "btn_click", "btn_push", "main_build"):
            self.assertFalse(hasattr(w, gone), gone)
        self.assertIsNotNone(w.monitor_combo)   # lives on the hidden 설정 page
        # ⚙ 설정 page holds 조우자 + 모니터 설정 + onnj.gg 최신 데이터 가져오기
        self.assertEqual(w.btn_sync.text(), "onnj.gg 최신 데이터 가져오기")
        self.assertGreaterEqual(w.monitor_combo.count(), 1)
        settings_page = w.page_stack.widget(1).widget()
        settings_buttons = settings_page.findChildren(QPushButton)
        self.assertIn(w.btn_sync, settings_buttons)
        for eid, b in w.enc_buttons.items():
            self.assertIn(b, settings_buttons, eid)
        self.assertEqual(len(w.enc_buttons), len(overlay.engine.encounter_list()))
        self.assertIsInstance(w.enc_grid, QGridLayout)
        self.assertEqual(w.enc_grid.columnCount(), 2)
        labels = [l.text() for l in settings_page.findChildren(QLabel)]
        self.assertIn("조우자", labels)
        self.assertIn("모니터 설정", labels)
        # old bottom texts are gone
        for gone in ("hotkey_label", "ocr_label", "lcu_label", "footer", "live_chip"):
            self.assertFalse(hasattr(w, gone), gone)
        self.assertIn("접기", w.btn_min.toolTip())
        self.assertIn("종료", w.btn_quit.toolTip())

        # small ⚙ button shows ⚙ 설정; pressing it again returns to the main view
        w.btn_settings.click()
        self._pump()
        self.assertEqual(w.current_page, 1)
        self.assertEqual(w.page_stack.currentIndex(), 1)
        self.assertTrue(w.btn_settings.isChecked())
        self.assertTrue(w.btn_sync.isVisible())
        self.assertTrue(w.enc_buttons["none"].isVisible())
        w.btn_settings.click()
        self._pump()
        self.assertEqual(w.current_page, 0)
        self.assertEqual(w.page_stack.currentIndex(), 0)
        self.assertFalse(w.btn_settings.isChecked())

        # fill the single main view: champion + picked augments
        w.choose_champion("Jinx")
        pool = w.store.pool_for_rarity(2)
        a1, a2 = int(pool[0]), int(pool[1])
        w.add_pick(a1, notify=False)
        w.add_pick(a2, notify=False)
        self._pump()
        ing = w.ingame_view
        chip_texts = [b.text() for b in ing.pick_chip_buttons]
        self.assertEqual(len(chip_texts), 2)
        self.assertTrue(any(w.store.augment_name(a1) in t for t in chip_texts))
        self.assertTrue(any(w.store.augment_name(a2) in t for t in chip_texts))
        self.assertTrue(ing.btn_clear_picks.isEnabled())
        self.assertTrue(ing.arch_buttons)
        self.assertTrue(any(b.property("active") == "true" for b in ing.arch_buttons))
        self.assertEqual(len(ing.build_cells), 6)
        self.assertTrue(any(c["order"] == 1 for c in ing.build_cells if not c["owned"]))
        # no enemy data → enemy/alt/tip sections hidden (no empty-state text)
        self.assertEqual(ing.tip_chips, [])
        self.assertTrue(ing.tip_row.isHidden())
        self.assertTrue(ing.enemy_card.isHidden())
        self.assertTrue(ing.enemy_empty_label.isHidden())
        self.assertTrue(ing.alt_empty_label.isHidden())

        # waiting screen with LCU-detected pick champion → portrait + name + 대기 문구
        w.apply_live_update({"in_game": False, "lcu": True, "champ_select_champion": 86})
        self._pump()
        self.assertEqual(w.state["champion"], "Garen")
        self.assertTrue(w.waiting_view.isVisible())
        self.assertFalse(w.ingame_view.isVisible())
        self.assertEqual(w.waiting_view.status_label.text(), "게임 시작 대기 중")
        self.assertEqual(w.waiting_view.champ_name.text(), w.store.champion("Garen")["name"])

        # in-game: HUD visible, enemy topics rendered (single AP lux enemy)
        lux = {"champion_key": "Lux", "champion_name": "Lux", "raw_champion_name": "", "level": 15,
               "items": [3089, 6655, 3135], "kills": 10, "deaths": 1, "assists": 5,
               "creep_score": 0.0, "team": "CHAOS"}
        w.apply_live_update({
            "in_game": True, "champion_name": "Jinx", "raw_champion_name": "", "level": 13,
            "game_time": 500.0, "owned_item_ids": [3031], "enemies": [lux],
        })
        self._pump()
        self.assertTrue(w.in_game)
        self.assertTrue(w.ingame_view.isVisible())
        self.assertFalse(w.waiting_view.isVisible())
        self.assertIn("럭스", [t.text() for t in w.ingame_view.threat_tag_labels])
        self.assertIsNotNone(w.ingame_view.damage_split_bar)
        self.assertEqual(w.ingame_view.damage_split_bar.ap_pct(), 100)
        self.assertEqual(w.ingame_view.damage_split_bar.ad_pct(), 0)
        # no tank data for a lone Lux → 맷집 section hidden (never a broken 0% bar)
        self.assertIsNone(w.ingame_view.bulk_section)
        self.assertFalse(hasattr(w.ingame_view, "priority_rows"))
        self.assertTrue(any(c["owned"] and c["name"] == "무한의 대검" for c in w.ingame_view.build_cells))
        self.assertTrue(w.ingame_view.tip_chips)
        # the single main view has exactly ONE visible augment search box
        self.assertEqual(w.ingame_view.findChildren(QLineEdit), [w.ingame_view.aug_search])
        self.assertEqual([le for le in main_inner.findChildren(QLineEdit) if le.isVisible()],
                         [w.ingame_view.aug_search])
        w.show_page(0)
        self._pump()

    # ------------------------------------------------------------------ 12
    def test_12_direction_buttons_live_in_ingame_view_not_mini_bar(self):
        w = self.win
        w.reset_all()
        w.choose_champion("Garen")
        self._pump()
        bar = w.item_bar
        self.assertTrue(bar.isVisible())
        # the mini item bar shows only the 6-slot band (no direction buttons)
        self.assertEqual(bar.direction_buttons_state(), [])
        self.assertEqual(bar.height(), bar.SLOT)
        # direction buttons (기본/탱커/AP …) exist only in the large InGameView
        w.in_game = True
        w._render_main_view()
        self._pump()
        ing = w.ingame_view
        btns = ing.arch_buttons
        self.assertGreaterEqual(len(btns), 4)
        self.assertLessEqual(len(btns), 5)
        for b in btns:
            self.assertLessEqual(len(b.text()), 6)
            self.assertNotIn(" ", b.text())
        target = next(b for b in btns if b.property("active") != "true")
        target_id = next(o["id"] for o in w.directions["options"] if o["label"] == target.text())
        target.click()
        self._pump()
        self.assertEqual(w.directions["selected"], target_id)
        self.assertEqual(w.selected_direction, target_id)
        selected_btn = next(b for b in ing.arch_buttons if b.property("active") == "true")
        self.assertEqual(selected_btn.text(), target.text())
        # the choice survives unrelated refreshes (e.g. adding an augment)
        w.add_pick(int(w.store.pool_for_rarity(2)[0]), notify=False)
        self._pump()
        self.assertEqual(w.directions["selected"], target_id)
        # hover tooltip on an item slot shows the exact Korean item name
        st = bar.items_state()
        idx = next(i for i, s in enumerate(st) if s["id"] is not None)
        bar._update_hover(bar._slot_rect(idx).center())
        tip = bar._last_tooltip
        self.assertEqual(tip, st[idx]["name"], (tip, st[idx]))
        self.assertNotIn("순번", tip)
        self.assertNotIn("추천", tip)
        self.assertNotIn("보유", tip)
        bar.leaveEvent(None)
        self.assertIsNone(bar._hover_item)

    # ------------------------------------------------------------------ 13
    def test_13_toast_feedback_on_pick_and_tooltip(self):
        w = self.win
        w.reset_all()
        w.choose_champion("Jinx")
        self._pump()
        w.toast.finish_now()
        pool = w.store.pool_for_rarity(2)
        a1, a2 = int(pool[0]), int(pool[1])
        # click-inferred pick → toast: ✓ 증강 인식됨: [name] (현재 1개)
        w._on_auto_picked(a1)
        self._pump()
        self.assertEqual(w.state["picks"], [a1])
        self.assertTrue(w.toast.isVisible())
        txt = w.toast.toast_text()
        self.assertIn("증강 인식됨", txt)
        self.assertIn(w.store.augment_name(a1), txt)
        self.assertIn("현재 1개", txt)
        # the toast never blocks clicks
        self.assertTrue(w.toast.is_click_through())
        self.assertTrue(bool(w.toast.windowFlags() & Qt.WindowTransparentForInput))
        self.assertTrue(w.toast._hide_timer.isActive())
        # duplicate click is ignored silently (no second toast / no count change)
        w._on_auto_picked(a1)
        self.assertEqual(w.state["picks"], [a1])
        self.assertIn("현재 1개", w.toast.toast_text())
        # #5 Tab tooltip recognition path gives the same toast feedback
        w._on_tooltip_picked(a2)
        self._pump()
        self.assertEqual(w.state["picks"], [a1, a2])
        self.assertIn("증강 인식됨", w.toast.toast_text())
        self.assertIn(w.store.augment_name(a2), w.toast.toast_text())
        self.assertIn("현재 2개", w.toast.toast_text())
        # duplicate tooltip detection is ignored
        before = w.toast.toast_text()
        w._on_tooltip_picked(a2)
        self.assertEqual(w.state["picks"], [a1, a2])
        self.assertEqual(w.toast.toast_text(), before)
        # the single main view chips reflect the additions immediately
        ing_chips = [b.text() for b in w.ingame_view.pick_chip_buttons]
        self.assertEqual(len(ing_chips), 2)
        self.assertTrue(any(w.store.augment_name(a1) in t for t in ing_chips))
        self.assertTrue(any(w.store.augment_name(a2) in t for t in ing_chips))
        # toast finishes cleanly
        w.toast.finish_now()
        self.assertFalse(w.toast.isVisible())

    # ------------------------------------------------------------------ 14
    def test_14_main_view_augment_edit_unified_search(self):
        from PySide6.QtWidgets import QLineEdit
        w = self.win
        w.reset_all()
        w.choose_encounter("none")
        w.choose_champion("Garen")
        self._pump()
        # the old multi-step ManualPanel is gone; augment editing lives in the main view
        self.assertFalse(hasattr(w, "panel"))
        self.assertFalse(hasattr(w, "setup_quickpick"))
        ing = w.ingame_view
        # exactly ONE augment search box in the in-game view (unified across rarities)
        self.assertEqual(ing.findChildren(QLineEdit), [ing.aug_search])
        self.assertEqual(ing.pick_chip_buttons, [])
        self.assertFalse(ing.btn_clear_picks.isEnabled())
        # no `아직 인식된 증강이 없어요` empty-state label is shown
        self.assertFalse(ing.picks_label.isVisible())
        # typing filters instantly, across rarities, capped at 8 rows
        ing.aug_search.setText("무한")
        self._pump()
        rows = ing.aug_results
        self.assertTrue(1 <= len(rows) <= ing.AUG_MAX_RESULTS)
        self.assertEqual(len(ing.aug_result_buttons), len(rows))
        self.assertGreaterEqual(len({int(r.get("rarity", 0)) for r in rows}), 2)
        for btn, row in zip(ing.aug_result_buttons, rows):
            label = overlay.engine.rarity_label(int(row["rarity"]))
            self.assertIn(label, btn.text())
            self.assertIn(row["name"], btn.text())
            self.assertEqual(btn.property("rarity"), str(int(row["rarity"])))
        # Enter adds the top result straight into picks and clears the search box
        top_id = int(rows[0]["id"])
        ing.aug_search.returnPressed.emit()
        self._pump()
        self.assertEqual(w.state["picks"], [top_id])
        self.assertEqual(ing.aug_search.text(), "")
        self.assertEqual(len(ing.pick_chip_buttons), 1)
        self.assertIn("✕", ing.pick_chip_buttons[0].text())
        self.assertTrue(ing.btn_clear_picks.isEnabled())
        # clicking a chip removes ONLY that augment
        picked_id = int(w.state["picks"][0])
        ing.pick_chip_buttons[0].click()
        self._pump()
        self.assertEqual(w.state["picks"], [])
        self.assertEqual(ing.pick_chip_buttons, [])
        # add two picks, then 전체 초기화 clears all at once
        pool = w.store.pool_for_rarity(2)
        w.add_pick(int(pool[0]), notify=False)
        w.add_pick(int(pool[1]), notify=False)
        self._pump()
        self.assertEqual(len(ing.pick_chip_buttons), 2)
        ing.btn_clear_picks.click()
        self._pump()
        self.assertEqual(w.state["picks"], [])
        self.assertEqual(ing.pick_chip_buttons, [])
        w.toast.finish_now()

    # ------------------------------------------------------------------ 15
    def test_15_capture_worker_tab_tooltip_poll(self):
        import numpy as np
        from unittest import mock
        w = self.win
        store = w.store
        aug = next(a for a in store.listed_augments if len(a["name"]) >= 2)
        aid, name = int(aug["id"]), str(aug["name"])
        names = [(int(a["id"]), str(a["name"])) for a in store.listed_augments]

        class FakeOcr:
            available = True

            def is_available(self):
                return True

            def recognize_tooltip(self, crop):
                return f"{name}\n어떤 설명 문장입니다."

        worker = overlay.CaptureWorker(store)
        got = []
        worker.tooltip_detected.connect(lambda a: got.append(int(a)))
        img = np.zeros((400, 400, 3), dtype=np.uint8)
        reg = {"left": 0, "top": 0, "width": 400, "height": 400}
        with mock.patch.object(overlay, "_win_tab_and_cursor", lambda: (200, 200)):
            # frame 1: streak 1 → nothing yet
            worker._last_tooltip_poll = 0.0
            worker._poll_tab_tooltip(img, reg, FakeOcr(), names)
            self.assertEqual(got, [])
            # frame 2: same augment consecutively → emitted exactly once
            worker._last_tooltip_poll = 0.0
            worker._poll_tab_tooltip(img, reg, FakeOcr(), names)
            self.assertEqual(got, [aid])
            # frame 3: no spam
            worker._last_tooltip_poll = 0.0
            worker._poll_tab_tooltip(img, reg, FakeOcr(), names)
            self.assertEqual(got, [aid])
            # already picked → ignored entirely
            worker.set_picked([aid])
            worker._last_tooltip_poll = 0.0
            worker._poll_tab_tooltip(img, reg, FakeOcr(), names)
            worker._last_tooltip_poll = 0.0
            worker._poll_tab_tooltip(img, reg, FakeOcr(), names)
            self.assertEqual(got, [aid])
            worker.set_picked([])
        # Tab released → watcher resets; needs two fresh frames again
        with mock.patch.object(overlay, "_win_tab_and_cursor", lambda: None):
            worker._last_tooltip_poll = 0.0
            worker._poll_tab_tooltip(img, reg, FakeOcr(), names)
        with mock.patch.object(overlay, "_win_tab_and_cursor", lambda: (200, 200)):
            worker._last_tooltip_poll = 0.0
            worker._poll_tab_tooltip(img, reg, FakeOcr(), names)
            self.assertEqual(got, [aid])   # only streak 1 again

        # OCR unavailable → no crash, no signal, watcher reset
        class NoOcr:
            def is_available(self):
                return False

        worker._tab_watcher.reset_all()
        with mock.patch.object(overlay, "_win_tab_and_cursor", lambda: (200, 200)):
            worker._last_tooltip_poll = 0.0
            worker._poll_tab_tooltip(img, reg, NoOcr(), names)
        self.assertEqual(got, [aid])

        # cursor outside the captured frame → no crash
        worker._tab_watcher.reset_all()
        with mock.patch.object(overlay, "_win_tab_and_cursor", lambda: (5000, 5000)):
            worker._last_tooltip_poll = 0.0
            worker._poll_tab_tooltip(img, reg, FakeOcr(), names)
        self.assertEqual(got, [aid])

    # ------------------------------------------------------------------ 16
    def test_16_exhausted_rerolls_only_top_card_shows_pick_badge(self):
        w = self.win
        self._verdict_garen()
        self.assertEqual(len(w.state["slots"]), 3)
        # spend every slot's reroll → all left == 0
        w.state["slots"] = [{**s, "left": 0} for s in w.state["slots"]]
        w.state["rerolled_slots"] = [True] * len(w.state["slots"])
        w.refresh()
        self._pump()
        cards = w.view["cards"]
        top_id = w.view["verdict"]["ranked"][0]["id"]
        top = next(c for c in cards if c["id"] == top_id)
        self.assertEqual(top["action"], "pick")
        self.assertEqual(top["action_label"], "★ 고르세요")
        for c in cards:
            if c["id"] != top_id:
                self.assertIsNone(c["action"])
                self.assertIsNone(c["action_label"])
        # the card overlay draws exactly one 고르세요 pill — on the top card only
        w.last_detection = _fake_detection([c["id"] for c in cards], store=w.store)
        w._render_card_overlay()
        self._pump()
        ov = w.card_overlay
        self.assertEqual(len(ov.layout_records), 3)
        seen = []
        for rec, ent in zip(ov.layout_records, ov.entries):
            pill_kinds = [p["kind"] for p in rec["pills"]]
            pick_pills = [p for p in rec["pills"] if p["kind"] == "action_pick"]
            if ent["card"]["id"] == top_id:
                self.assertEqual(len(pick_pills), 1)
                self.assertEqual(pick_pills[0]["text"], "★ 고르세요")
                seen.append(ent["card"]["id"])
            else:
                self.assertFalse(any(k.startswith("action_") for k in pill_kinds))
                self.assertEqual(pick_pills, [])
        self.assertEqual(seen, [top_id])
        # a card that explicitly carries `action_label: None` never gets a verdict pill
        specs = overlay.CardOverlayWindow._panel_specs(
            {"tier": "A", "action": "pick", "action_label": None}
        )
        self.assertEqual([s[0] for s in specs], ["tier"])

    # ------------------------------------------------------------------ 17
    def test_17_global_tier_pill_for_unranked_and_clean_card_for_unlisted(self):
        w = self.win
        s = w.store
        eng = overlay.engine
        garen = s.champion("Garen")
        known = s.tier_set(garen)
        unranked = next(int(a["id"]) for a in s.listed_augments if int(a["id"]) not in known)
        blank = next(
            int(a["id"]) for a in s.augments
            if not s.global_augment_stats(int(a["id"])) and not (a.get("text") or "").strip()
        )
        rarity = s.rarity_of(unranked) or 2
        others = [x for x in s.pool_for_rarity(rarity) if x not in (unranked, blank)][:2]
        w.reset_all()
        w.choose_encounter("none")
        w.choose_champion("Garen")
        st = eng.empty_state(encounter="none", champion="Garen", rarity=rarity)
        for x in [unranked] + others:
            st = eng.pick_offer_augment(s, st, x)
        w.state = st
        w.refresh()
        self._pump()
        stats = s.global_augment_stats(unranked)
        card = next(c for c in w.view["cards"] if c["id"] == unranked)
        self.assertIsNone(card["tier"])
        self.assertEqual(card["global_tier"], stats["avg_tier"])
        self.assertEqual(card["reasons"], [
            {"kind": eng.REASON_TIER, "text": f"전체 기준 평균 {stats['avg_tier']}티어예요."}
        ])
        # the badge shows the whole-roster average confidently — no "표본 부족" wording
        specs = overlay.CardOverlayWindow._panel_specs(card)
        tier_pills = [sp for sp in specs if sp[0] == "tier_global"]
        self.assertEqual(len(tier_pills), 1)
        self.assertEqual(tier_pills[0][1], f"전체 평균 {stats['avg_tier']}")
        self.assertFalse(any("표본" in str(sp[1]) or "부족" in str(sp[1]) for sp in specs))

        # an unlisted augment with neither stats nor description → no reason line, no panel
        blank_card = {
            "name": s.augment_name(blank), "tier": None, "global_tier": None,
            "action": None, "action_label": None, "must": False, "reasons": [],
        }
        self.assertEqual(overlay.CardOverlayWindow._panel_specs(blank_card), [])
        ov = overlay.CardOverlayWindow(w.icons)
        det = _fake_detection([blank], store=s)
        ov.configure({"left": 0, "top": 0, "width": 1920, "height": 1080}, QRect(0, 0, 1920, 1080), 1.0)
        ov.set_cards(det, [blank_card], s)
        self.assertEqual(len(ov.layout_records), 1)
        self.assertIsNone(ov.layout_records[0]["panel"])
        self.assertEqual(ov.layout_records[0]["pills"], [])
        ov.clear()

    # ------------------------------------------------------------------ 18
    def test_18_control_window_labels_wrap_and_scroll_areas_never_overflow(self):
        w = self.win
        self._verdict_garen(2)
        self._pump()
        # every text label in the control panel wraps
        for lbl in w.findChildren(QLabel):
            pm = lbl.pixmap()
            if pm is not None and not pm.isNull():
                continue
            if lbl.objectName() in ("numBadge", "numBadgeOff"):
                continue
            if lbl.minimumWidth() == lbl.maximumWidth() and lbl.minimumWidth() > 0:
                continue          # fixed-size badge / icon cell
            self.assertTrue(lbl.wordWrap(), f"{lbl.objectName() or lbl.text()!r} does not wrap")
        # in-game view labels wrap for long content too (all 5 visual sections)
        ing = w.ingame_view
        long_name = "아주아주 긴 이름의 증강 테스트 케이스입니다 정말로 깁니다"
        w.show_page(0)
        self._pump()
        ing.set_content({
            "champion": {"id": "Garen", "name": long_name},
            "champion_key": "Garen",
            "role_label": long_name,
            "build_label": long_name,
            "build_title": long_name,
            "auto_label": long_name,
            "arch_options": [{"id": "default", "label": long_name, "title": long_name, "auto": True, "selected": True}],
            "picks": [
                {"id": 1, "name": long_name, "cell": -1, "rarity": 2},
                {"id": 2, "name": long_name, "cell": -1, "rarity": 2},
                {"id": 3, "name": long_name, "cell": -1, "rarity": 2},
            ],
            "synergy": [{"text": long_name + " + " + long_name, "kind": "synergy"}],
            "slots": [{"id": 1, "name": long_name, "owned": True, "order": None},
                      {"id": 2, "name": long_name, "owned": False, "order": 1}] * 3,
            "enemy_topics": {
                "has_data": True, "count": 2,
                "damage": {"ap_pct": 60, "ad_pct": 40, "label": "혼합", "crit_pct": 35,
                           "ap_champs": [long_name], "ad_champs": [long_name],
                           "crit_champs": [long_name], "crit_strong": False},
                "bulk": [
                    {"key": "hp_tank", "label": "체력 높음", "color": "#34d399", "pct": 50, "champs": [long_name]},
                    {"key": "armor_tank", "label": "방어 높음", "color": "#93c5fd", "pct": 40, "champs": []},
                    {"key": "mr_stack", "label": "마저 높음", "color": "#7dd3fc", "pct": 10, "champs": []},
                ],
                "has_bulk": True, "bulk_total": 12.0,
                "utility": [
                    {"key": "heal_threat", "label": "치유 많음", "color": "#10b981", "pct": 100, "champs": [long_name, long_name]},
                ],
                "has_utility": True,
                "hints": {"damage": "AP+AD 합계 100% · 치명타는 피해 위협 대비 %",
                          "bulk": "체력+방어+마저 합계 100%",
                          "utility": "치유+보호막 합계 100%"},
            },
            "alternatives": [
                {"id": 3156, "name": long_name, "short": "치감 필요 - " + long_name, "reason": long_name, "axis": "heal_threat"},
            ],
            "tip_chips": [{"kind": "threat", "label": long_name, "text": long_name}],
        })
        self._pump()
        for lbl in (ing.champ_name, ing.picks_label, ing.aug_hint,
                    ing.enemy_empty_label, ing.alt_empty_label):
            self.assertTrue(lbl.wordWrap(), lbl.objectName())
        for lbl in ing.findChildren(QLabel):
            pm = lbl.pixmap()
            if pm is not None and not pm.isNull():
                continue
            if lbl.minimumWidth() == lbl.maximumWidth() and lbl.minimumWidth() > 0:
                continue
            self.assertTrue(lbl.wordWrap(), repr(lbl.text()[:30]))
        self.assertEqual(w.current_page, 0)
        # at the default (narrow) width no scroll page overflows horizontally
        for width in (w.width(), w.minimumWidth()):
            w.resize(width, w.height())
            self._pump()
            for i in range(w.page_stack.count()):
                page = w.page_stack.widget(i)
                if not isinstance(page, QScrollArea):
                    continue
                inner = page.widget()
                self.assertIsNotNone(inner)
                self.assertLessEqual(inner.width(), page.viewport().width() + 1, (i, width))
                self.assertLessEqual(inner.minimumSizeHint().width(), page.viewport().width() + 1, (i, width))
                self.assertEqual(page.horizontalScrollBar().maximum(), 0, (i, width))
                for lbl in inner.findChildren(QLabel):
                    if not lbl.isVisible():
                        continue
                    g = lbl.mapTo(inner, QPoint(0, 0))
                    self.assertLessEqual(g.x() + lbl.width(), inner.width() + 2, (i, width, lbl.text()[:30]))


    # ------------------------------------------------------------------ 19
    def test_19_ingame_view_visual_sections_bars_and_tags(self):
        from PySide6.QtWidgets import QFrame
        w = self.win
        w.reset_all()
        store = w.store

        def enemy(champ, level, items, k, d, a):
            c = store.champion(champ)
            return {
                "champion_key": c["id"] if c else champ, "champion_name": c["id"] if c else champ,
                "raw_champion_name": "", "level": level, "items": items,
                "kills": k, "deaths": d, "assists": a, "creep_score": 0.0, "team": "CHAOS",
            }

        enemies = [
            enemy("Fiora", 15, [3072], 10, 1, 5),          # heal
            enemy("Lux", 15, [3089, 6655, 3135], 9, 2, 4),  # AP
            enemy("Jinx", 14, [3031, 3046, 3036, 3085], 8, 2, 4),  # crit
            enemy("Malphite", 13, [3110, 3075, 3143, 3742], 3, 2, 7),  # armor
        ]
        w.apply_live_update({
            "in_game": True, "champion_name": "Jinx", "raw_champion_name": "", "level": 13,
            "game_time": 520.0, "owned_item_ids": [3031], "enemies": enemies,
        })
        self._pump()
        w.show_page(0)
        self._pump()
        self.assertEqual(w.current_page, 0)
        self.assertTrue(w.ingame_view.isVisible())
        ing = w.ingame_view

        # ①–⑤ section order & content
        cards = [c for c in ing.findChildren(QFrame) if c.objectName() == "ingameCard" and c.parent() is ing]
        self.assertEqual(len(cards), 5)
        self.assertTrue(cards[0].isAncestorOf(ing.champ_name))
        self.assertTrue(cards[1].isAncestorOf(ing.aug_search))
        self.assertTrue(cards[2].isAncestorOf(ing.arch_row))
        self.assertTrue(cards[3].isAncestorOf(ing.threat_host))
        self.assertTrue(cards[4].isAncestorOf(ing.alt_host))
        self._pump()
        ys = [c.mapTo(ing, QPoint(0, 0)).y() for c in cards]
        self.assertEqual(ys, sorted(ys))

        # ① champion portrait + build-type tags + small 변경 button
        self.assertEqual(ing.champ_name.text(), store.champion("Jinx")["name"])
        tag_texts = [l.text() for l in ing.champ_tags_row.findChildren(QLabel)]
        self.assertEqual(tag_texts, [overlay.situational.direction_label(w.directions["selected"])])
        self.assertTrue(ing.btn_champ_change.isVisible())
        # ③ 6 core slots with owned ✓
        self.assertEqual(len(ing.build_cells), 6)
        owned_cells = [c for c in ing.build_cells if c["owned"]]
        self.assertTrue(owned_cells)
        self.assertEqual(owned_cells[0]["name"], "무한의 대검")
        self.assertTrue(any(c["order"] == 1 for c in ing.build_cells if not c["owned"]))

        # ④ grouped enemy topics ------------------------------------------------
        self.assertTrue(ing.threat_host.isVisible())
        # ① 피해 구성: AP+AD stacked 100% + crit contributor tag
        self.assertIsNotNone(ing.damage_split_bar)
        self.assertEqual(ing.damage_split_bar.ap_pct() + ing.damage_split_bar.ad_pct(), 100)
        self.assertEqual(ing.damage_ap_label.text(), f"AP {ing.damage_split_bar.ap_pct()}%")
        self.assertEqual(ing.damage_ad_label.text(), f"AD {ing.damage_split_bar.ad_pct()}%")
        self.assertEqual(ing.damage_ad_label.alignment() & Qt.AlignRight, Qt.AlignRight)
        self.assertEqual(ing.damage_ap_label.alignment() & Qt.AlignLeft, Qt.AlignLeft)
        self.assertIn("징크스", [t.text() for t in ing.crit_tag_labels])
        self.assertTrue(ing.crit_tag_labels[0].toolTip())
        # split bar paints both segments inside its own bounds
        pm = QPixmap(ing.damage_split_bar.width(), ing.damage_split_bar.height())
        pm.fill(Qt.transparent)
        ing.damage_split_bar.render(pm)
        self.assertGreater(pm.toImage().pixelColor(
            max(1, int(ing.damage_split_bar.ap_rect().width() / 2)), ing.damage_split_bar.height() // 2).alpha(), 0)
        self.assertLessEqual(ing.damage_split_bar.ap_rect().right(), ing.damage_split_bar.width() + 0.01)
        # ② 맷집: 체력/방어/마저 3분할 비율 바 (합계 100%) + 항목별 챔피언 태그
        self.assertIsNotNone(ing.bulk_ratio_bar)
        self.assertEqual(ing.bulk_ratio_bar.keys(), ["hp_tank", "armor_tank", "mr_stack"])
        self.assertEqual(ing.bulk_ratio_bar.total(), 100)
        self.assertGreater(ing.bulk_ratio_bar.pct_for("armor_tank"), 0)
        bulk = {r["key"]: r for r in ing.bulk_rows}
        self.assertEqual(set(bulk), {"hp_tank", "armor_tank", "mr_stack"})
        self.assertEqual([r["label"] for r in ing.bulk_rows], ["체력 높음", "방어 높음", "마저 높음"])
        self.assertEqual(sum(r["pct"] for r in ing.bulk_rows), 100)
        self.assertGreater(bulk["armor_tank"]["pct"], 0)
        self.assertEqual(bulk["armor_tank"]["pct_label"].text(), f"{bulk['armor_tank']['pct']}%")
        self.assertEqual(bulk["armor_tank"]["pct"], ing.bulk_ratio_bar.pct_for("armor_tank"))
        self.assertIn("말파이트", bulk["armor_tank"]["champs"])
        # ③ 변수: 치유 많음 / 보호막 많음 (present axes only)
        util = {r["key"]: r for r in ing.utility_rows}
        self.assertEqual(set(util), {"heal_threat", "shield_threat"})
        self.assertEqual(util["heal_threat"]["label"], "치유 많음")
        self.assertEqual(util["shield_threat"]["label"], "보호막 많음")
        self.assertIn("피오라", util["heal_threat"]["champs"])
        self.assertIn("럭스", util["shield_threat"]["champs"])
        self.assertTrue(ing.utility_section.isVisible())
        # ④ 우선 제압 is completely removed
        self.assertFalse(hasattr(ing, "priority_rows"))
        all_text = " ".join(l.text() for l in ing.findChildren(QLabel))
        self.assertNotIn("우선 제압", all_text)
        # bars stay inside their bounds
        for bar in ing.threat_bars:
            self.assertIsInstance(bar, overlay.ThreatBar)
            self.assertLessEqual(bar.bar_rect().width(), bar.width() + 0.01)
        seg = ing.bulk_ratio_bar
        self.assertLessEqual(max(r.right() for r in seg.segment_rects() if not r.isNull()), seg.width() + 0.01)
        # short 100%-basis hints + tooltips
        hint_texts = " ".join(h.text() for h in ing.topic_hints)
        self.assertIn("AP+AD 합계 100%", hint_texts)
        self.assertIn("체력+방어+마저 합계 100%", hint_texts)
        self.assertTrue(ing.topic_hints[0].toolTip())
        # contributor champion tags exist across topics
        tags = [t.text() for t in ing.threat_tag_labels]
        self.assertIn("피오라", tags)
        self.assertIn("럭스", tags)
        self.assertIn("징크스", tags)

        # ⑤ alternatives: icon + `이유 - 챔피언` tag, full reason only in tooltip
        self.assertTrue(w.situational and w.situational["items"])
        self.assertTrue(ing.alt_cards)
        for card, it in zip(ing.alt_cards, w.situational["items"][:len(ing.alt_cards)]):
            self.assertEqual(card["name"], it["name"])
            # 대안 label = champion names only (no '치명타 높음 - …' reason prefix)
            self.assertEqual(card["tag"], overlay._alt_champ_names(it))
            self.assertTrue(card["tag"])
            self.assertNotIn(" - ", card["tag"])
            self.assertNotIn("높음", card["tag"])
            self.assertNotIn("필요", card["tag"])
            self.assertNotIn("↑", card["tag"])
            self.assertNotIn("↓", card["tag"])
            self.assertTrue(any(n in card["tag"] for n in ("피오라", "럭스", "징크스", "말파이트")))
            self.assertIn(it["reason"], card["widget"].toolTip())
        # tip chips: short keyword labels, full sentence only in the tooltip
        self.assertTrue(ing.tip_chips)
        for chip in ing.tip_chips:
            self.assertLessEqual(len(chip.text()), 16, chip.text())
            self.assertTrue(chip.toolTip())
            self.assertNotIn("↑", chip.text())
            self.assertNotIn("↓", chip.text())
            self.assertNotIn("↑", chip.toolTip())
            self.assertNotIn("↓", chip.toolTip())
        # no long threat sentences / empty-state text / arrows in the in-game view
        texts = [l.text() for l in ing.findChildren(QLabel)]
        joined = "\n".join(texts)
        for banned in ("피해 비중", "잘 큰 위협", "오른쪽 대안 추천의", "마저템으로 버티세요", "먼저 올리세요",
                       "시너지 없음", "대안 없음", "특이사항 없음", "팁 없음", "↑", "↓"):
            self.assertNotIn(banned, joined)

    # ------------------------------------------------------------------ 20
    def test_20_ingame_view_augment_search_add_remove_clear_sync(self):
        w = self.win
        w.reset_all()
        w.apply_live_update({
            "in_game": True, "champion_name": "Jinx", "raw_champion_name": "", "level": 13,
            "game_time": 480.0, "owned_item_ids": [3031], "enemies": [],
        })
        self._pump()
        w.show_page(0)
        self._pump()
        self.assertEqual(w.current_page, 0)
        ing = w.ingame_view
        self.assertEqual(w.state["picks"], [])
        self.assertFalse(ing.btn_clear_picks.isEnabled())
        # unified rarity-agnostic search in the in-game view
        self.assertTrue(ing.aug_search.isVisible())
        ing.aug_search.setText("무한")
        self._pump()
        rows = ing.aug_results
        self.assertTrue(1 <= len(rows) <= ing.AUG_MAX_RESULTS)
        self.assertEqual(len(ing.aug_result_buttons), len(rows))
        self.assertFalse(ing.aug_results_scroll.isHidden())
        for btn, row in zip(ing.aug_result_buttons, rows):
            self.assertEqual(btn.property("rarity"), str(int(row["rarity"])))
            self.assertIn(row["name"], btn.text())
        # clicking a result adds it straight to state['picks'] (and clears the query)
        sig_before, _ = w._current_item_set()
        target = int(rows[0]["id"])
        ing.aug_result_buttons[0].click()
        self._pump()
        self.assertEqual(w.state["picks"], [target])
        self.assertEqual(ing.aug_search.text(), "")
        self.assertTrue(ing.aug_results_scroll.isHidden())
        self.assertEqual(len(ing.pick_chip_buttons), 1)
        self.assertIn(w.store.augment_name(target), ing.pick_chip_buttons[0].text())
        self.assertIn("✕", ing.pick_chip_buttons[0].text())
        self.assertTrue(ing.btn_clear_picks.isEnabled())
        # synced to the item bar + LCU shop item-set signature
        sig_after, item_set = w._current_item_set()
        self.assertNotEqual(sig_before, sig_after)
        self.assertIsNotNone(item_set)
        self.assertEqual(w._last_queued_sig, sig_after)
        # already-picked augment is excluded from the next search
        picked_name = w.store.augment_name(target)
        ing.aug_search.setText(picked_name)
        self._pump()
        self.assertNotIn(target, [int(r["id"]) for r in ing.aug_results])
        # Enter adds the top result immediately
        ing.aug_search.setText("무한")
        self._pump()
        top_id = int(ing.aug_results[0]["id"])
        ing.aug_search.returnPressed.emit()
        self._pump()
        self.assertIn(top_id, w.state["picks"])
        self.assertEqual(len(ing.pick_chip_buttons), 2)
        # clicking a chip removes ONLY that augment
        removed = int(w.state["picks"][0])
        ing.pick_chip_buttons[0].click()
        self._pump()
        self.assertNotIn(removed, w.state["picks"])
        self.assertEqual(len(ing.pick_chip_buttons), 1)
        # 전체 초기화 clears every pick and updates the item bar/shop signature
        sig_before_clear, _ = w._current_item_set()
        ing.btn_clear_picks.click()
        self._pump()
        self.assertEqual(w.state["picks"], [])
        self.assertEqual(ing.pick_chip_buttons, [])
        self.assertFalse(ing.btn_clear_picks.isEnabled())
        # no empty-state `아직 인식된 증강이 없어요` label is shown
        self.assertTrue(ing.picks_label.isHidden())
        sig_after_clear, _ = w._current_item_set()
        self.assertNotEqual(sig_before_clear, sig_after_clear)
        # external state writes also show up in the in-game chips
        pool = w.store.pool_for_rarity(2)
        w.add_pick(int(pool[0]), notify=False)
        self._pump()
        self.assertEqual(len(ing.pick_chip_buttons), 1)
        ing.btn_clear_picks.click()
        self._pump()
        # no horizontal overflow even while search results are open
        ing.aug_search.setText("무한")
        self._pump()
        w.show_page(0)
        self._pump()
        for width in (w.width(), w.minimumWidth()):
            w.resize(width, w.height())
            self._pump()
            page = w.page_stack.widget(0)
            inner = page.widget()
            self.assertLessEqual(inner.width(), page.viewport().width() + 1, width)
            self.assertLessEqual(inner.minimumSizeHint().width(), page.viewport().width() + 1, width)
            self.assertEqual(page.horizontalScrollBar().maximum(), 0, width)
        ing.aug_search.setText("")
        w.toast.finish_now()

    # ------------------------------------------------------------------ 21
    def test_21_item_bar_alt_label_wraps_champion_reasons(self):
        bar = overlay.ItemBarWindow(None)
        items = [{"id": 3036 + i, "name": str(i), "order": i + 1} for i in range(6)]
        directions = [{"id": "default", "label": "기본", "auto": True}]
        alts = [
            {"id": 3033, "name": "필멸자의 운명", "short": "치감 필요 - 문도 박사, 피오라",
             "reason": "적 치유가 강해요 — 고통스러운 상처 - 문도 박사, 피오라", "axis": "heal_threat"},
            {"id": 3036, "name": "도미닉 경의 인사", "short": "방어 높음 - 말파이트",
             "reason": "적 방어력이 높아요 — 방어구 관통 - 말파이트", "axis": "armor_tank"},
        ]
        bar.set_build(items, 6, owned_ids=set(), directions=directions,
                      selected="default", auto="default", alternatives=alts)
        st = bar.alt_state()
        self.assertEqual([a["short"] for a in st], ["치감 필요 - 문도 박사, 피오라", "방어 높음 - 말파이트"])
        for a in st:
            self.assertNotIn("↑", a["short"])
            self.assertNotIn("↓", a["short"])
        fm = overlay.QFontMetrics(overlay._ui_font(int(bar._metrics()["alt_font_px"]), False))
        for a in st:
            self.assertTrue(1 <= len(a["lines"]) <= bar.ALT_MAX_LINES)
            for line in a["lines"]:
                self.assertLessEqual(fm.horizontalAdvance(line), a["text_rect"].width() + 1)
            self.assertLessEqual(a["icon_rect"].right() + bar.ALT_ICON_GAP + a["text_rect"].width(),
                                 bar.width() + 0.01)
        self.assertIn("문도 박사", bar.tooltip_for_alt(0))
        self.assertIn("피오라", bar.tooltip_for_alt(0))
        self.assertIn("고통스러운 상처", bar.tooltip_for_alt(0))
        # paints cleanly with wrapped alt labels
        pm = QPixmap(bar.width(), bar.height())
        pm.fill(Qt.transparent)
        bar.render(pm)
        self.assertGreater(pm.toImage().pixelColor(st[0]["icon_rect"].center().toPoint()).alpha(), 0)
        bar.close()


    # ------------------------------------------------------------------ 22
    def test_22_single_build_hides_default_row_and_redundant_texts(self):
        from PySide6.QtWidgets import QWidget
        w = self.win
        store = w.store
        banned = ("자동 추천 1순위", "자동 추천", "보유 완료", "다음 추천", "추천 1순번")

        def scan_banned(ing):
            texts = [l.text() for l in ing.findChildren(QLabel)]
            widgets = [ing] + list(ing.findChildren(QWidget))
            tips = [wd.toolTip() for wd in widgets]
            for b in banned:
                self.assertFalse(any(b in t for t in texts), (b, texts))
                self.assertFalse(any(b in t for t in tips), (b, tips))

        # --- single-build champion (Lux: only the default onnj.gg build) ---
        w.reset_all()
        w.choose_champion("Lux")
        self._pump()
        self.assertFalse(w.directions["show_directions"])
        self.assertEqual(w.directions["options"], [])
        bar = w.item_bar
        self.assertEqual(bar.direction_buttons_state(), [])
        self.assertEqual(bar._layout_buttons(), [])
        # no button row in the bar: the 6-slot band hugs the icons with ZERO padding
        self.assertEqual(bar._pad(), 0)
        self.assertEqual(bar._calc_size().height(), bar.SLOT)
        self.assertEqual(bar._calc_size().width(), 6 * bar.SLOT + 5 * bar.GAP)
        bar._user_resized = False
        w._update_item_bar()
        self._pump()
        self.assertEqual(bar.height(), bar._calc_size().height())
        self.assertEqual(bar._slot_rect(0).left(), 0.0)
        self.assertEqual(bar._slot_rect(0).top(), 0.0)
        self.assertEqual(bar._slot_rect(5).right(), float(bar.width()))
        self.assertEqual(bar._slot_rect(5).bottom(), float(bar.height()))
        self.assertEqual(len(bar.items_state()), 6)
        self.assertTrue(any(s["id"] is not None for s in bar.items_state()))
        # in-game view: no arch row / no `기본` label, 6-slot tree only
        w.in_game = True
        w._render_main_view()
        self._pump()
        ing = w.ingame_view
        self.assertEqual(ing.arch_buttons, [])
        self.assertTrue(ing.arch_row.isHidden())
        self.assertEqual(len(ing.build_cells), 6)
        self.assertFalse(any("기본" in l.text() for l in ing.champ_tags_row.findChildren(QLabel)))
        self.assertNotIn("기본", [l.text() for l in ing.findChildren(QLabel)])
        scan_banned(ing)

        # --- multi-build champion (Garen: 기본 + 치명타/탱커/AD) keeps the row ---
        w.reset_all()
        w.choose_champion("Garen")
        self._pump()
        self.assertTrue(w.directions["show_directions"])
        self.assertEqual(len(w.directions["options"]), 4)
        labels = [o["label"] for o in w.directions["options"]]
        self.assertEqual(labels[0], "기본")
        # the mini bar never draws direction buttons (only the large view does)
        self.assertEqual(w.item_bar.direction_buttons_state(), [])
        self.assertEqual(w.item_bar.height(), w.item_bar.SLOT)
        self.assertEqual(w.item_bar.tooltip_for_button("default"), "")
        w.in_game = True
        w._render_main_view()
        self._pump()
        ing = w.ingame_view
        self.assertEqual([b.text() for b in ing.arch_buttons], labels)
        self.assertFalse(ing.arch_row.isHidden())
        scan_banned(ing)

        # --- icon-only item chips: exact Korean name in hover tooltip only ---
        chip = overlay.ItemChip({"id": 3036, "name": "도미닉 경의 인사", "order": 1}, None)
        self.assertEqual(chip.toolTip(), "도미닉 경의 인사")
        self.assertEqual(chip.badge.text(), "1")
        lab_texts = [l.text() for l in chip.findChildren(QLabel)]
        self.assertFalse(any("도미닉" in t for t in lab_texts), lab_texts)
        owned_chip = overlay.ItemChip({"id": 3036, "name": "도미닉 경의 인사", "owned": True}, None)
        self.assertEqual(owned_chip.badge.text(), "✓")
        self.assertEqual(owned_chip.toolTip(), "도미닉 경의 인사")
        self.assertFalse(any("보유" in l.text() for l in owned_chip.findChildren(QLabel)))
        chip.close()
        owned_chip.close()

        # main view build cells are icon-only: exact Korean item name in hover tooltip only
        w.show_page(0)
        self._pump()
        w.refresh()
        self._pump()
        self.assertFalse(hasattr(w, "main_build"))
        self.assertEqual(len(ing.build_cells), 6)
        for cell in ing.build_cells:
            if cell["id"] is None:
                continue
            self.assertTrue(cell["name"])
            tips = [wd.toolTip() for wd in [cell["widget"]] + list(cell["widget"].findChildren(QWidget))]
            self.assertIn(cell["name"], tips)
        self.assertFalse(any("번호는 올리는 순서" in l.text() for l in ing.findChildren(QLabel)))
        self.assertFalse(any("보유 완료" in l.text() or "다음 추천" in l.text() for l in ing.findChildren(QLabel)))

    # ------------------------------------------------------------------ 23
    def test_23_capture_hysteresis_keeps_overlay_on_brief_misses(self):
        w = self.win
        store = w.store
        pool = [int(x) for x in store.pool_for_rarity(2)[:6]]
        det_a = _fake_detection(pool[:3], store=store)
        det_b = _fake_detection(pool[1:4], store=store)
        det_partial = _fake_detection(pool[:2], store=store)

        worker = overlay.CaptureWorker(store)
        got_det, got_clear, got_pick = [], [], []
        worker.detected.connect(lambda d: got_det.append(d))
        worker.cleared.connect(lambda: got_clear.append(1))
        worker.picked.connect(lambda a: got_pick.append(int(a)))

        # first appearance needs 2 consistent frames
        self.assertEqual(worker.on_frame(det_a, 0.0), "pending")
        self.assertEqual(worker.on_frame(det_a, 0.1), "detected")
        self.assertEqual(len(got_det), 1)
        self.assertEqual(got_clear, [])

        # 1–3 missed frames: overlay is KEPT (no cleared signal)
        for i in range(3):
            self.assertEqual(worker.on_frame(None, 0.2 + i * 0.2), "grace")
            self.assertEqual(got_clear, [])
            self.assertTrue(worker._had_cards)

        # cards come back before the grace expires → nothing re-emitted/cleared
        self.assertEqual(worker.on_frame(det_a, 0.8), "same")
        self.assertEqual(worker.on_frame(det_a, 0.9), "same")
        self.assertEqual(len(got_det), 1)
        self.assertEqual(got_clear, [])

        # single-frame partial match (3 cards → 2 cards for 1 frame) is ignored
        self.assertEqual(worker.on_frame(det_partial, 1.0), "pending")
        self.assertEqual(worker.on_frame(det_a, 1.1), "same")
        self.assertEqual(len(got_det), 1)
        self.assertEqual(got_clear, [])

        # a real change (reroll) becomes visible after 2 consistent frames
        self.assertEqual(worker.on_frame(det_b, 1.2), "pending")
        self.assertEqual(worker.on_frame(det_b, 1.3), "detected")
        self.assertEqual(len(got_det), 2)
        self.assertEqual([c.augment_id for c in got_det[-1].cards], pool[1:4])

        # 5 consecutive misses → cleared normally
        for i in range(4):
            self.assertEqual(worker.on_frame(None, 2.0 + i * 0.2), "grace")
        self.assertEqual(worker.on_frame(None, 2.8), "cleared")
        self.assertEqual(len(got_clear), 1)
        self.assertFalse(worker._had_cards)
        self.assertEqual(worker.on_frame(None, 3.0), "idle")

        # time-based grace (~1.2 s) clears even with fewer frames
        t0 = time.monotonic()
        self.assertEqual(worker.on_frame(det_a, t0), "pending")
        self.assertEqual(worker.on_frame(det_a, t0 + 0.05), "detected")
        worker._pending_pick = (0, pool[0], t0)
        self.assertEqual(worker.on_frame(None, t0 + 0.1), "grace")
        self.assertEqual(worker.on_frame(None, t0 + 1.4), "cleared")
        self.assertEqual(len(got_clear), 2)
        # the click recorded right before the card vanished is still emitted as a pick
        self.assertEqual(got_pick, [pool[0]])

        # --- immediate clear: auto-pick / manual new game / game end ---
        w.reset_all()
        w.choose_encounter("none")
        w.choose_champion("Garen")
        self._pump()
        det = _fake_detection(pool[:3], store=store)
        w.on_detected(det)
        self._pump()
        self.assertTrue(w.card_overlay.entries)
        w._on_auto_picked(pool[0])
        self._pump()
        self.assertEqual(w.card_overlay.entries, [])
        self.assertIsNone(w.last_detection)

        w.on_detected(det)
        self._pump()
        self.assertTrue(w.card_overlay.entries)
        w.new_game()
        self._pump()
        self.assertEqual(w.card_overlay.entries, [])
        self.assertIsNone(w.last_detection)

        w.on_detected(det)
        self._pump()
        w.apply_live_update({
            "in_game": True, "champion_name": "Garen", "raw_champion_name": "",
            "level": 3, "game_time": 10.0, "owned_item_ids": [], "enemies": [],
        })
        self._pump()
        w.on_detected(det)
        self._pump()
        self.assertTrue(w.card_overlay.entries)
        w.apply_live_update({"in_game": False, "lcu": False, "champ_select_champion": None})
        self._pump()
        self.assertEqual(w.card_overlay.entries, [])
        self.assertIsNone(w.last_detection)
        w.toast.finish_now()

    # ------------------------------------------------------------------ 24
    def test_24_three_rerolls_exhausted_keeps_recommendation_visible(self):
        """🐛 '3개 다 리롤하면 추천이 사라져' 회귀 테스트.

        라운드 시작(리롤 버튼 3개) → 슬롯 0 → 슬롯 1 → 슬롯 2 리롤(버튼 0개,
        빈 OCR, 아이콘 점수 0.76)까지 실제 인식 파이프라인으로 통과시켜도
        오버레이가 사라지지 않고 ★ 고르세요 배지 1장이 유지돼야 한다.
        """
        w = self.win
        store = w.store
        garen = store.champion("Garen")
        tier_set = store.tier_set(garen)

        def pool_for(r):
            return [
                int(a["id"]) for a in store.listed_augments
                if int(a.get("rarity") or 0) == r and int(a["id"]) in tier_set
                and len(store.cell_augments[store.sprite_cell[int(a["id"])]]) == 1
            ]

        chosen = None
        for r in (2, 3, 1, 4):
            p = pool_for(r)
            if len(p) >= 6:
                chosen = p[:6]
                break
        self.assertIsNotNone(chosen, "no rarity has 6 unique-icon tiered augments for Garen")
        u0, u1, u2, v0, v1, v2 = chosen
        names = [(int(a["id"]), str(a.get("name", ""))) for a in store.listed_augments]
        bank = vision.IconBank.from_store(store)
        listed = [int(a["id"]) for a in store.listed_augments]
        matcher = vision.TextMatcher(store)

        class _Ocr:
            def __init__(self, texts):
                self.texts = list(texts)

            def is_available(self):
                return True

            def recognize_name_crops(self, crops):
                return [self.texts[i] if i < len(self.texts) else "" for i in range(len(crops))]

        def detect(ids, flags, ocr_texts, check_ids=True):
            arr = vision.make_synthetic_screen(store, ids, reroll_buttons=flags)
            det = vision.detect_cards(
                arr, bank, text_matcher=matcher, all_listed_ids=listed,
                ocr_engine=_Ocr(ocr_texts), augment_names=names,
            )
            self.assertIsNotNone(det, f"detect failed for {ids} flags={flags}")
            if check_ids:
                self.assertEqual(det.ids(), list(ids))
            return det

        w.reset_all()
        w.choose_encounter("none")
        w.choose_champion("Garen")
        self._pump()

        # round start: 3 cards, 3 reroll buttons
        det0 = detect([u0, u1, u2], [True, True, True], [store.augment_name(x) for x in (u0, u1, u2)])
        self.assertTrue(vision.has_reroll_buttons(det0.cards))
        w.on_detected(det0)
        self._pump()
        self.assertEqual([int(s["id"]) for s in w.state["slots"]], [u0, u1, u2])
        self.assertEqual([int(s["left"]) for s in w.state["slots"]], [1, 1, 1])
        self.assertEqual(len(w.card_overlay.entries), 3)

        # slot 0 rerolled → 2 reroll buttons remain
        det1 = detect([v0, u1, u2], [False, True, True], [store.augment_name(x) for x in (v0, u1, u2)])
        self.assertEqual([c.has_reroll for c in det1.cards], [False, True, True])
        w.on_detected(det1)
        self._pump()
        self.assertEqual([int(s["id"]) for s in w.state["slots"]], [v0, u1, u2])
        self.assertEqual([int(s["left"]) for s in w.state["slots"]], [0, 1, 1])

        # slot 1 rerolled → 1 reroll button remains
        det2 = detect([v0, v1, u2], [False, False, True], [store.augment_name(x) for x in (v0, v1, u2)])
        self.assertEqual([c.has_reroll for c in det2.cards], [False, False, True])
        w.on_detected(det2)
        self._pump()
        self.assertEqual([int(s["id"]) for s in w.state["slots"]], [v0, v1, u2])
        self.assertEqual([int(s["left"]) for s in w.state["slots"]], [0, 0, 1])

        # slot 2 rerolled → 0 reroll buttons, OCR reads nothing, icons dip to 0.72–0.80
        det3 = detect([v0, v1, v2], [False, False, False], ["", "", ""], check_ids=False)
        self.assertEqual(det3.count, 3)
        self.assertTrue(all(i is not None for i in det3.ids()), det3.ids())
        self.assertEqual(det3.ids()[0], v0)
        self.assertEqual(det3.ids()[2], v2)
        final_ids = det3.ids()
        for c in det3.cards:
            c.icon_score = 0.76
            c.ocr_text = ""
            c.has_reroll = False
        self.assertFalse(vision.has_reroll_buttons(det3.cards))
        # the anvil filter must keep the 3-card row (previously dropped below 0.85)
        self.assertEqual(len(vision.filter_anvil_cards(det3.cards, names)), 3)

        # capture hysteresis keeps the overlay: no 'cleared' across the 4 detections
        worker = overlay.CaptureWorker(store)
        events = []
        worker.detected.connect(lambda d: events.append("detected"))
        worker.cleared.connect(lambda: events.append("cleared"))
        for i, det in enumerate((det0, det1, det2, det3)):
            self.assertEqual(worker.on_frame(det, i * 1.0), "pending")
            self.assertEqual(worker.on_frame(det, i * 1.0 + 0.1), "detected")
        self.assertNotIn("cleared", events)
        self.assertTrue(worker._had_cards)

        # overlay shows all 3 cards with exactly one ★ 고르세요 badge on the top card
        w.on_detected(det3)
        self._pump()
        self.assertEqual([int(s["id"]) for s in w.state["slots"]], final_ids)
        self.assertEqual([int(s["left"]) for s in w.state["slots"]], [0, 0, 0])
        self.assertEqual(w.state["rerolled_slots"], [True, True, True])
        cards = w.view["cards"]
        top_id = w.view["verdict"]["ranked"][0]["id"]
        picks = [c for c in cards if c.get("action") == "pick"]
        self.assertEqual([c["id"] for c in picks], [top_id])
        self.assertEqual(picks[0]["action_label"], "★ 고르세요")
        self.assertIn("고르세요", w.view["headline"])
        self.assertEqual(w.view["subline"], "더 이상 리롤할 수 없어요")
        ov = w.card_overlay
        self.assertEqual(len(ov.entries), 3)
        self.assertEqual(len(ov.layout_records), 3)
        self.assertTrue(ov.isVisible())
        pick_pills = [p for rec in ov.layout_records for p in rec["pills"] if p["kind"] == "action_pick"]
        self.assertEqual(len(pick_pills), 1)
        self.assertEqual(pick_pills[0]["text"], "★ 고르세요")
        w.card_overlay.clear()


if __name__ == "__main__":
    unittest.main(verbosity=2)
