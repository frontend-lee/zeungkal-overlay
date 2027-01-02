# -*- coding: utf-8 -*-
"""Single-bar overlay UI regression tests (2027-01-02 개편).

Covers the 이준성님 request:
  * 큰 제어판 창은 절대 뜨지 않는다 — 작은 `ItemBarWindow` 하나만 화면에 남는다.
  * 6칸 아이템은 33px 그대로, 높이는 43px 고정, 오른쪽으로 늘어나며
    템 컨셉(빌드 방향) 버튼 · `증강` · `⚙` · `✕` 가 붙는다.
  * 방향 버튼을 누르면 6칸 빌드가 즉시 바뀐다.
  * `증강` 버튼을 누르면 바 위로 팝오버가 떠서 검색(`최상급조준경`)으로
    증강을 추가/제거할 수 있고 상태·상점 세트·카드 추천이 갱신된다.
  * `✕` 는 즉시 종료한다 (트레이/최소화 없음).
  * 전체 평균 티어 배지는 알파벳 한 글자만 표시한다.

Run with:  QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATA_PATH = ROOT / "data" / "mayhem_data.json"

try:
    import overlay  # noqa: E402
    from PySide6.QtCore import QPoint, QRect, Qt  # noqa: E402
    from PySide6.QtWidgets import QApplication  # noqa: E402

    _QT_OK = True
    _QT_ERR = ""
except Exception as e:  # pragma: no cover - depends on environment
    _QT_OK = False
    _QT_ERR = str(e)


class _FakeLiveWorker:
    """Captures LCU item-set pushes without starting the background thread."""

    def __init__(self):
        self.pushes: list = []

    def set_item_set(self, sig, item_set):
        self.pushes.append((sig, item_set))

    def push_now(self):
        pass


@unittest.skipUnless(_QT_OK, f"PySide6 not available: {_QT_ERR}")
@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class SingleBarUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._save_patch = mock.patch.object(overlay, "save_settings", lambda s: None)
        cls._save_patch.start()
        cls._icon_patch = mock.patch.object(overlay.ItemIconStore, "request", lambda self, iid: None)
        cls._icon_patch.start()
        cls._champ_icon_patch = mock.patch.object(overlay.ChampionIconStore, "request", lambda self, cid: None)
        cls._champ_icon_patch.start()
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyleSheet(overlay.QSS)
        cls.store = overlay.engine.DataStore.load()

    @classmethod
    def tearDownClass(cls):
        cls.app.processEvents()
        for p in (cls._champ_icon_patch, cls._icon_patch, cls._save_patch):
            try:
                p.stop()
            except Exception:
                pass

    def setUp(self):
        self._wins: list = []

    def tearDown(self):
        for w in self._wins:
            try:
                w._quitting = True
                w.close()
            except Exception:
                pass
        self._wins = []
        self._pump()

    def _pump(self, n: int = 5) -> None:
        for _ in range(n):
            self.app.processEvents()

    def _window(self, settings=None):
        w = overlay.ControlWindow(
            self.store, monitor=1, roi=None, start_manual=False,
            start_capture=False, start_live=False, settings=dict(settings or {}),
        )
        self._wins.append(w)
        return w

    def _start_game(self, w, champion="Garen", **kw):
        info = {
            "in_game": True, "champion_name": champion, "raw_champion_name": "",
            "level": 12, "game_time": 100.0, "game_mode": "ARAM",
            "owned_item_ids": [], "enemies": [],
        }
        info.update(kw)
        w.apply_live_update(info)
        self._pump()

    # ------------------------------------------------------------ no big panel
    def test_no_large_control_window_shown_on_startup_or_in_game(self):
        w = self._window()
        # startup path (main() calls show_panel()): ONLY the item bar appears
        w.show_panel()
        self._pump()
        self.assertFalse(w.isVisible())
        self.assertTrue(w.item_bar.isVisible())
        visible_tops = [x for x in QApplication.topLevelWidgets() if x.isVisible()]
        self.assertIn(w.item_bar, visible_tops)
        self.assertNotIn(w, visible_tops)
        # champion select (LCU) keeps the big window hidden
        w.apply_live_update({"in_game": False, "lcu": True, "champ_select_champion": 86})
        self._pump()
        self.assertEqual(w.state["champion"], "Garen")
        self.assertFalse(w.isVisible())
        self.assertFalse(w.card_overlay.isVisible())
        self.assertTrue(w.item_bar.isVisible())
        # in-game: still no big panel, the single bar expands for the 6 slots
        self._start_game(w, champion="Garen")
        self.assertFalse(w.isVisible())
        self.assertTrue(w.item_bar.isVisible())
        self.assertEqual(w.item_bar.mode, "build")
        # game end: bar shrinks to the compact waiting pill instead of vanishing
        w.apply_live_update({"in_game": False, "lcu": False, "champ_select_champion": None})
        self._pump()
        self.assertFalse(w.isVisible())
        self.assertTrue(w.item_bar.isVisible())
        self.assertEqual(w.item_bar.mode, "waiting")
        # single-instance activation focuses the bar, never the big window
        w.item_bar.hide()
        w.activate_from_second_instance()
        self._pump()
        self.assertTrue(w.item_bar.isVisible())
        self.assertFalse(w.isVisible())

    # ---------------------------------------------------- exact bar geometry
    def test_item_bar_geometry_exact_43px_height_and_horizontal_growth(self):
        w = self._window()
        w.show_panel()
        w.choose_champion("Garen")
        self._pump()
        bar = w.item_bar
        labels = [o["label"] for o in w.directions["options"]]
        self.assertGreaterEqual(len(labels), 4)
        spec = bar._layout_spec()
        # fixed 6 slots: 33px tiles, 4px gaps, 5px padding on all four sides
        self.assertEqual(bar.SLOT, 33)
        self.assertEqual(bar.GAP, 4)
        self.assertEqual(bar.PAD, 5)
        self.assertEqual(bar.height(), 43)
        self.assertEqual(bar.minimumHeight(), 43)
        self.assertEqual(bar.maximumHeight(), 43)
        self.assertEqual(bar.minimumWidth(), bar.width())
        self.assertEqual(bar.maximumWidth(), bar.width())
        slots = spec["slots"]
        self.assertEqual(len(slots), 6)
        self.assertEqual(slots[0].left(), 5.0)
        self.assertEqual(slots[0].top(), 5.0)
        self.assertEqual(slots[0].width(), 33.0)
        self.assertEqual(slots[0].height(), 33.0)
        for i in range(1, 6):
            self.assertEqual(slots[i].left() - slots[i - 1].right(), 4.0)
        self.assertEqual(slots[5].right(), 5.0 + 6 * 33 + 5 * 4)      # 223
        # right side: divider + direction pills + divider + 증강 + ⚙ + ✕
        self.assertEqual(len(spec["dividers"]), 2)
        self.assertEqual([d["label"] for d in spec["directions"]], labels)
        self.assertGreaterEqual(spec["directions"][0]["rect"].left(), slots[5].right() + bar.DIV_GAP)
        self.assertEqual(spec["directions"][0]["rect"].height(), float(bar.BTN_H))
        self.assertAlmostEqual(spec["directions"][0]["rect"].center().y(), 21.5, delta=0.5)
        btns = spec["buttons"]
        self.assertEqual(btns["settings"].width(), float(bar.ICON_BTN_W))
        self.assertEqual(btns["close"].width(), float(bar.ICON_BTN_W))
        self.assertEqual(btns["close"].right(), float(bar.width() - bar.PAD))   # symmetric 5px
        self.assertEqual(btns["settings"].left() - btns["aug"].right(), float(bar.BTN_GAP))
        self.assertEqual(btns["close"].left() - btns["settings"].right(), float(bar.BTN_GAP))
        for b in list(btns.values()) + [d["rect"] for d in spec["directions"]]:
            self.assertEqual(b.top(), float((43 - bar.BTN_H) / 2))
            self.assertEqual(b.bottom(), float((43 + bar.BTN_H) / 2))
            self.assertGreaterEqual(b.left(), float(bar.PAD))
            self.assertLessEqual(b.right(), float(bar.width() - bar.PAD))
        # exact width breakdown: PAD + slots + divider + pills + divider + 증강 + ⚙ + ✕ + PAD
        sep = bar.DIV_GAP + bar.DIV_W + bar.DIV_GAP
        pills_w = sum(bar._pill_w(lab) for lab in labels) + bar.BTN_GAP * (len(labels) - 1)
        expected = (bar.PAD + (6 * bar.SLOT + 5 * bar.GAP) + sep + pills_w + sep
                    + bar._pill_w(bar._aug_label()) + bar.BTN_GAP + bar.ICON_BTN_W
                    + bar.BTN_GAP + bar.ICON_BTN_W + bar.PAD)
        self.assertEqual(bar.width(), expected)
        self.assertEqual(spec["W"], float(expected))
        # child buttons really sit on those rects
        self.assertEqual(bar.btn_close.geometry(), btns["close"].toRect())
        self.assertEqual(bar.btn_settings.geometry(), btns["settings"].toRect())
        self.assertEqual(bar.btn_augments.geometry(), btns["aug"].toRect())
        self.assertEqual([b.geometry() for b in bar._dir_buttons],
                         [d["rect"].toRect() for d in spec["directions"]])
        # a single-build champion has no direction pills → only the divider +
        # 증강/⚙/✕ follow the 6 slots (width shrinks, height stays 43)
        garen_w = bar.width()
        w.choose_champion("Lux")
        self._pump()
        self.assertEqual(bar.direction_buttons_state(), [])
        self.assertEqual(len(bar._layout_spec()["dividers"]), 1)
        self.assertEqual(bar.height(), 43)
        self.assertLess(bar.width(), garen_w)
        lux_w = bar.width()
        sep = bar.DIV_GAP + bar.DIV_W + bar.DIV_GAP
        self.assertEqual(bar.width(), bar.PAD + (6 * bar.SLOT + 5 * bar.GAP) + sep
                         + bar._pill_w("증강") + bar.BTN_GAP + bar.ICON_BTN_W
                         + bar.BTN_GAP + bar.ICON_BTN_W + bar.PAD)
        self.assertGreater(lux_w, 228)
        # waiting pill (no champion): compact `대기 중` + divider + 증강 ⚙ ✕
        w.reset_all()
        self._pump()
        self.assertEqual(bar.mode, "waiting")
        self.assertEqual(bar.status_text, "대기 중")
        self.assertEqual(bar.height(), 43)
        self.assertLess(bar.width(), 228)
        spec = bar._layout_spec()
        self.assertEqual(spec["slots"], [])
        self.assertIsNotNone(spec["status"])
        self.assertEqual(spec["status"]["text"], "대기 중")
        self.assertEqual(spec["buttons"]["close"].right(), float(bar.width() - bar.PAD))
        self.assertGreater(spec["buttons"]["aug"].left(), spec["status"]["rect"].right())

    def test_bar_clamps_left_when_expanding_near_right_screen_edge(self):
        w = self._window()
        w.show_panel()
        self._pump()
        bar = w.item_bar
        scr = overlay._screen_rects()[0]
        # park the compact waiting pill right against the screen's right edge
        bar.place(scr, 1.0, saved_pos=[scr.width() - bar.width() - 4, scr.height() - 80])
        self._pump()
        self.assertEqual(bar.x() + bar.width(), scr.x() + scr.width() - 4)
        # champion detected → bar grows right; it must shift left to stay on-screen
        w.apply_live_update({"in_game": False, "lcu": True, "champ_select_champion": 86})
        self._pump()
        self.assertEqual(bar.mode, "build")
        self.assertGreater(bar.width(), 228)
        self.assertEqual(bar.height(), 43)
        self.assertEqual(bar.width(), bar._calc_size().width())
        self.assertGreaterEqual(bar.x(), scr.x())
        self.assertLessEqual(bar.x() + bar.width(), scr.x() + scr.width())
        self.assertLessEqual(bar.y() + bar.height(), scr.y() + scr.height())

    # ------------------------------------------------- direction pill click
    def test_direction_button_click_updates_six_slot_build_immediately(self):
        w = self._window()
        w.show_panel()
        live = _FakeLiveWorker()
        w.live_worker = live
        w._last_queued_sig = None
        self._start_game(w, champion="Garen")
        bar = w.item_bar
        cur_ids = [s["id"] for s in w.directions["slots"]]
        cur_sel = w.directions["selected"]
        alt = next(o for o in w.directions["options"] if o["slots"] != cur_ids)
        self.assertNotEqual(alt["id"], cur_sel)
        sig_before, _ = w._current_item_set()
        btn = next(b for b in bar._dir_buttons if b.text() == alt["label"])
        btn.click()          # immediate, no pump needed
        new_ids = [s["id"] for s in bar.items_state()]
        self.assertEqual(w.selected_direction, alt["id"])
        self.assertEqual(w.directions["selected"], alt["id"])
        self.assertEqual(new_ids, [int(x) for x in alt["slots"]])
        self.assertNotEqual(new_ids, cur_ids)
        self.assertEqual(len(new_ids), 6)
        self.assertEqual([d["label"] for d in bar.direction_buttons_state() if d["active"]],
                         [alt["label"]])
        self.assertEqual(btn.property("active"), "true")
        sig_after, item_set = w._current_item_set()
        self.assertNotEqual(sig_before, sig_after)
        self.assertIsNotNone(item_set)
        self._pump()
        # the LCU shop item-set push was queued with the new build
        self.assertTrue(live.pushes)
        self.assertEqual(live.pushes[-1][0], sig_after)
        self.assertEqual(bar.height(), 43)
        w.live_worker = None

    # ------------------------------------------------------ 증강 popover flow
    def test_augment_popover_opens_above_bar_search_add_and_remove(self):
        from tests.test_overlay_smoke import _fake_detection
        w = self._window()
        w.show_panel()
        self._start_game(w, champion="Garen")
        bar = w.item_bar
        pop = w.aug_popover
        self.assertFalse(pop.isVisible())
        self.assertEqual(pop.search.placeholderText().startswith("증강 검색"), True)
        # open the upward popover from the bar's `증강` button
        bar.btn_augments.click()
        self._pump()
        self.assertTrue(pop.isVisible())
        self.assertFalse(w.isVisible())                     # no big control panel
        self.assertEqual(bar.btn_augments.property("open"), "true")
        # strictly ABOVE the bar and inside the screen bounds
        self.assertLessEqual(pop.y() + pop.height(), bar.y())
        self.assertEqual(pop.width(), pop.POPOVER_W)
        scr = overlay._screen_rects()[0]
        self.assertGreaterEqual(pop.x(), scr.x())
        self.assertLessEqual(pop.x() + pop.width(), scr.x() + scr.width())
        self.assertGreaterEqual(pop.y(), scr.y())
        self.assertEqual(pop.chip_buttons, [])              # no picks → no chips
        self.assertTrue(pop.chips_host.isHidden())
        self.assertFalse(pop.results_scroll.isVisible())

        # make a card row visible so the card recommendation is live too
        store = w.store
        aug = next(a for a in store.augments if a["name"].replace(" ", "") == "최상급조준경부착")
        aid = int(aug["id"])
        pool = [int(x) for x in store.pool_for_rarity(store.rarity_of(aid) or 3) if int(x) != aid][:2]
        offered = [aid] + pool
        det = _fake_detection(offered, store=store)
        w.on_detected(det)
        self._pump()
        self.assertEqual(len(w.card_overlay.layout_records), 3)
        overlay_before = [(p["kind"], p["text"]) for p in w.card_overlay.layout_records[0]["pills"]]

        # search `최상급조준경`: offered-slot augment stays searchable (only picks excluded)
        pop.search.setText("최상급조준경")
        self._pump()
        self.assertEqual([r["id"] for r in pop.results], [aid])
        self.assertEqual(len(pop.result_buttons), 1)
        self.assertTrue(pop.results_scroll.isVisible())
        self.assertLessEqual(pop.y() + pop.height(), bar.y())    # still above the bar
        # multi-word choseong also finds it (초성: ㅊㅅㄱ · ㅈㅈㄱ · ㅂㅊ)
        pop.search.setText("ㅊㅅㄱㅈㅈㄱ")
        self._pump()
        self.assertIn(aid, [r["id"] for r in pop.results])

        # click the result → added to picks immediately, chips + bar count update
        live = _FakeLiveWorker()
        w.live_worker = live
        w._last_queued_sig = None
        sig_before, _ = w._current_item_set()
        pop.search.setText("최상급조준경")
        self._pump()
        pop.result_buttons[0].click()
        self._pump()
        self.assertEqual(w.state["picks"], [aid])
        self.assertEqual(pop.search.text(), "")
        self.assertEqual(len(pop.chip_buttons), 1)
        self.assertIn("최상급 조준경 부착", pop.chip_buttons[0].text())
        self.assertIn("✕", pop.chip_buttons[0].text())
        self.assertEqual(bar.btn_augments.text(), "증강 1")
        self.assertEqual(bar.pick_count, 1)
        self.assertEqual(bar.height(), 43)
        self.assertEqual([p["id"] for p in w.view["picks"]], [aid])
        # LCU shop item-set push queued with the new pick signature
        sig_after, _ = w._current_item_set()
        self.assertNotEqual(sig_before, sig_after)
        self._pump()
        self.assertEqual(live.pushes[-1][0], sig_after)
        # the card recommendation overlay was recalculated with the pick
        self.assertEqual(len(w.card_overlay.layout_records), 3)
        overlay_after = [(p["kind"], p["text"]) for p in w.card_overlay.layout_records[0]["pills"]]
        self.assertNotEqual(overlay_before, overlay_after)
        # already-picked augment is now excluded from search
        pop.search.setText("최상급조준경")
        self._pump()
        self.assertEqual(pop.results, [])
        self.assertFalse(pop.results_scroll.isVisible())

        # click the chip → removed immediately, bar count and overlay update back
        chip = pop.chip_buttons[0]
        chip.click()
        self._pump()
        self.assertEqual(w.state["picks"], [])
        self.assertEqual(pop.chip_buttons, [])
        self.assertEqual(bar.btn_augments.text(), "증강")
        self.assertTrue(pop.isVisible())                    # popover stays open for editing
        self.assertLessEqual(pop.y() + pop.height(), bar.y())

        # clicking the `증강` bar button again closes the popover
        bar.btn_augments.click()
        self._pump()
        self.assertFalse(pop.isVisible())
        self.assertEqual(bar.btn_augments.property("open"), "false")
        # clicking outside the popover (e.g. on the bar or the game) closes it
        from PySide6.QtCore import QEvent, QPointF
        from PySide6.QtGui import QMouseEvent
        bar.btn_augments.click()
        self._pump()
        self.assertTrue(pop.isVisible())
        gpos = bar.mapToGlobal(QPoint(2, 2))            # bar padding, outside popover
        ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(2, 2), QPointF(gpos),
                         Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(bar, ev)
        self._pump()
        self.assertFalse(pop.isVisible())
        self.assertEqual(bar.btn_augments.property("open"), "false")
        w.live_worker = None

    # ------------------------------------------------------ ⚙ settings popover
    def test_settings_popover_has_sync_status_and_detect_log_hint(self):
        w = self._window()
        w.show_panel()
        self._pump()
        bar = w.item_bar
        pop = w.settings_popover
        w.on_detect_status("OCR · 마지막 감지: 3장")
        bar.btn_settings.click()
        self._pump()
        self.assertTrue(pop.isVisible())
        self.assertFalse(w.isVisible())
        self.assertEqual(bar.btn_settings.property("open"), "true")
        self.assertLessEqual(pop.y() + pop.height(), bar.y())
        self.assertEqual(pop.btn_sync.text(), "최신 데이터 가져오기")
        self.assertEqual(pop.status_label.text(), "OCR · 마지막 감지: 3장")
        self.assertIn("overlay_detect.log", pop.log_hint.text())
        # only one popover open at a time: opening 증강 closes ⚙
        bar.btn_augments.click()
        self._pump()
        self.assertTrue(w.aug_popover.isVisible())
        self.assertFalse(pop.isVisible())
        self.assertEqual(bar.btn_settings.property("open"), "false")
        # settings popover closes on outside click / Escape via close_popover
        bar.btn_settings.click()
        self._pump()
        self.assertTrue(pop.isVisible())
        pop.close_popover()
        self._pump()
        self.assertFalse(pop.isVisible())
        self.assertEqual(bar.btn_settings.property("open"), "false")

    # ------------------------------------------------------------- ✕ quits
    def test_close_button_quits_immediately_no_tray_or_minimize(self):
        w = self._window()
        w.show_panel()
        self._pump()
        self.assertFalse(hasattr(w, "hide_to_tray"))
        self.assertFalse(hasattr(w, "_setup_tray"))
        w.item_bar.btn_close.click()
        self._pump()
        self.assertTrue(w._quitting)
        self.assertFalse(w.item_bar.isVisible())
        self.assertFalse(w.isVisible())

    # ------------------------------------------- tier letter only (평균 문구 제거)
    def test_global_average_tier_badge_shows_letter_only(self):
        s = self.store
        garen = s.champion("Garen")
        known = s.tier_set(garen)
        unranked = next(int(a["id"]) for a in s.listed_augments if int(a["id"]) not in known)
        stats = s.global_augment_stats(unranked)
        self.assertIsNotNone(stats)
        card = {"name": s.augment_name(unranked), "tier": None, "global_tier": stats["avg_tier"],
                "action": None, "action_label": None, "must": False, "reasons": []}
        specs = overlay.CardOverlayWindow._panel_specs(card)
        self.assertEqual(len(specs), 1)
        kind, text, style = specs[0]
        self.assertEqual(kind, "tier_global")
        self.assertEqual(text, stats["avg_tier"])
        self.assertRegex(text, r"^[SABCD]$")
        self.assertNotIn("평균", text)
        self.assertNotIn("전체", text)
        # display code carries no average-tier wording any more (letter only)
        src = Path(overlay.__file__).read_text(encoding="utf-8")
        self.assertNotIn('f"평균', src)
        self.assertNotIn('f"전체 평균', src)
        self.assertNotIn('"전체 평균 ', src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
