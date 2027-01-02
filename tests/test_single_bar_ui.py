# -*- coding: utf-8 -*-
"""Single-bar hover-menu overlay UI regression tests (2027-01-02 개편).

Covers the 이준성님 requests:
  * 큰 제어판 창은 절대 뜨지 않는다 — 작은 `ItemBarWindow` 하나만 화면에 남는다.
  * 기본(휴지) 상태의 바는 **6칸 아이템만** (`228×43px`, 고정) 보여 주고 버튼이 없다.
  * 마우스를 올리면 바 **바로 위**로 `ItemHoverMenu`가 떠서
    왼쪽에 `기본`+빌드 방향(컨셉) 버튼, 오른쪽에 `증강`(또는 `증강 N`)만 보여 준다.
  * 바↔메뉴 사이 좁은 틈을 지날 때 사라지지 않는다(280ms 디바운스 + 커서 확인).
  * `증강` 팝오버는 hover 메뉴 **위**로 열리고, 열려 있는 동안 hover 메뉴는 숨지 않는다.
  * `✕`·`⚙` 버튼은 없다 — 우클릭 컨텍스트 메뉴에 모니터 선택 · 최신 데이터 가져오기 ·
    최근 인식 상태 · overlay_detect.log 안내 · `종료` 가 들어 있다.
  * 바는 작업 표시줄을 제외한 `availableGeometry` 안에 여유(16px)를 두고 클램프된다.
  * Windows 에서는 `HWND_TOPMOST`(SetWindowPos, NOACTIVATE)를 다시 세운다.
  * 전체 평균 티어 배지는 알파벳 한 글자만 표시한다.

Run with:  QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import sys
import time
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
    from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt  # noqa: E402
    from PySide6.QtGui import QContextMenuEvent, QMouseEvent  # noqa: E402
    from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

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

    def _wait(self, ms: int) -> None:
        """Pump the Qt event loop for `ms` milliseconds (timers included)."""
        end = time.monotonic() + ms / 1000.0
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.01)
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

    def _hover_enter(self, bar):
        """Send a real Qt Enter event to the bar (mouse entering it)."""
        QApplication.sendEvent(bar, QEvent(QEvent.Enter))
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
        # in-game: still no big panel, the bar is the fixed 6-slot strip
        self._start_game(w, champion="Garen")
        self.assertFalse(w.isVisible())
        self.assertTrue(w.item_bar.isVisible())
        self.assertEqual(w.item_bar.mode, "build")
        self.assertEqual((w.item_bar.width(), w.item_bar.height()), (228, 43))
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

    # ------------------------------------------------ resting state (6 items only)
    def test_resting_bar_is_exactly_228x43_with_only_six_item_slots(self):
        w = self._window()
        w.show_panel()
        w.choose_champion("Garen")
        self._pump()
        bar = w.item_bar
        hm = bar.hover_menu
        # fixed 6 slots: 33px tiles, 4px gaps, 5px padding on all four sides
        self.assertEqual(bar.SLOT, 33)
        self.assertEqual(bar.GAP, 4)
        self.assertEqual(bar.PAD, 5)
        self.assertEqual((bar.width(), bar.height()), (228, 43))
        self.assertEqual(bar.minimumSize().width(), 228)
        self.assertEqual(bar.maximumSize().width(), 228)
        self.assertEqual(bar.minimumHeight(), 43)
        self.assertEqual(bar.maximumHeight(), 43)
        spec = bar._layout_spec()
        slots = spec["slots"]
        self.assertEqual(len(slots), 6)
        self.assertEqual(slots[0].left(), 5.0)
        self.assertEqual(slots[0].top(), 5.0)
        self.assertEqual(slots[0].width(), 33.0)
        self.assertEqual(slots[0].height(), 33.0)
        for i in range(1, 6):
            self.assertEqual(slots[i].left() - slots[i - 1].right(), 4.0)
        self.assertEqual(slots[5].right(), 5.0 + 6 * 33 + 5 * 4)      # 223
        # NO buttons / dividers / concept pills on the bar itself
        self.assertEqual(spec["buttons"], {})
        self.assertEqual(spec["dividers"], [])
        self.assertEqual(spec["directions"], [])
        self.assertEqual(bar.findChildren(QPushButton), [])
        for gone in ("btn_augments", "btn_settings", "btn_close", "_dir_buttons"):
            self.assertFalse(hasattr(bar, gone), gone)
        # the hover menu is not shown while resting
        self.assertFalse(hm.isVisible())
        # waiting (no champion): compact pill, still 43px high, hover hidden menu
        w.reset_all()
        self._pump()
        self.assertEqual(bar.mode, "waiting")
        self.assertEqual(bar.status_text, "대기 중")
        self.assertEqual(bar.height(), 43)
        self.assertLess(bar.width(), 228)
        self.assertFalse(hm.isVisible())

    # -------------------------------------- hover menu layout: concepts L / 증강 R
    def test_hover_menu_positioned_above_bar_concepts_left_augment_right(self):
        w = self._window()
        w.show_panel()
        self._start_game(w, champion="Garen")
        bar = w.item_bar
        hm = bar.hover_menu
        before = QRect(bar.geometry())
        labels = [o["label"] for o in w.directions["options"]]
        self.assertGreaterEqual(len(labels), 4)
        self.assertIn("기본", labels)
        cursor = bar.frameGeometry().center()
        with mock.patch.object(overlay, "_cursor_global_pos", lambda: cursor):
            self._hover_enter(bar)
            self.assertTrue(hm.isVisible())
            # directly ABOVE the bar with a small gap, never clipped
            gap = bar.y() - (hm.y() + hm.height())
            self.assertGreaterEqual(gap, 1)
            self.assertLessEqual(gap, 10)
            self.assertEqual(hm.x(), bar.x())
            self.assertGreaterEqual(hm.width(), 228)
            self.assertGreaterEqual(hm.height(), 34)
            self.assertLessEqual(hm.height(), 38)
            scr = overlay._available_screen_rects()[0]
            self.assertGreaterEqual(hm.x(), scr.left())
            self.assertLessEqual(hm.x() + hm.width(), scr.left() + scr.width())
            # left side: 기본 + concept pills in order
            st = hm.direction_buttons_state()
            self.assertEqual([d["label"] for d in st], labels)
            self.assertEqual([d["label"] for d in st if d["active"]],
                             [overlay.engine.direction_label(w.directions["selected"])])
            # right side: ONLY `증강`, strictly right of every concept pill
            aug = hm.btn_augments
            self.assertEqual(aug.text(), "증강")
            aug_rect = aug.geometry()
            self.assertEqual(aug_rect.x() + aug_rect.width(), hm.width() - hm.PAD_X)
            self.assertEqual(aug_rect.height(), hm.BTN_H)
            for d in st:
                self.assertLess(d["rect"].right(), float(aug_rect.left()))
                self.assertLessEqual(d["rect"].right() - d["rect"].left(), 60)
            # no ⚙ / ✕ anywhere on bar or hover menu
            texts = [b.text() for b in hm.findChildren(QPushButton)]
            self.assertEqual(sorted(texts), sorted(labels + ["증강"]))
            self.assertNotIn("⚙", texts)
            self.assertNotIn("✕", texts)
            for gone in ("btn_settings", "btn_close"):
                self.assertFalse(hasattr(hm, gone), gone)
            # the bar itself never moved when the menu opened
            self.assertEqual(QRect(bar.geometry()), before)
            # opening a pick count updates `증강` → `증강 N` on the right
            aid = int(w.store.pool_for_rarity(2)[0])
            w.add_pick(aid, notify=False)
            self._pump()
            self.assertEqual(hm.btn_augments.text(), "증강 1")
            ag = hm.btn_augments.geometry()
            self.assertEqual(ag.x() + ag.width(), hm.width() - hm.PAD_X)
            for d in hm.direction_buttons_state():
                self.assertLess(d["rect"].right(), hm.btn_augments.geometry().left())
            w.remove_pick(aid)
            self._pump()
            self.assertEqual(hm.btn_augments.text(), "증강")
        # single-build champion (Lux): no direction pills, hover menu = 증강 only
        w.choose_champion("Lux")
        self._pump()
        self.assertEqual(hm.direction_buttons_state(), [])
        self.assertEqual(hm._layout_spec()["directions"], [])
        self.assertEqual(hm.width(), 228)           # never narrower than the bar
        ag = hm.btn_augments.geometry()
        self.assertEqual(ag.x() + ag.width(), hm.width() - hm.PAD_X)
        self.assertEqual(len(hm.findChildren(QPushButton)), 1)
        # waiting (no champion): no concepts, just 증강 on the right
        w.reset_all()
        self._pump()
        self.assertEqual(bar.mode, "waiting")
        with mock.patch.object(overlay, "_cursor_global_pos", lambda: bar.frameGeometry().center()):
            bar._on_hover_enter()
            self._pump()
            self.assertTrue(hm.isVisible())
            self.assertEqual(hm.direction_buttons_state(), [])
            ag = hm.btn_augments.geometry()
            self.assertEqual(ag.x() + ag.width(), hm.width() - hm.PAD_X)
            self.assertLessEqual(hm.y() + hm.height(), bar.y())

    def test_hover_menu_clamps_inside_screen_and_falls_back_below_at_top_edge(self):
        w = self._window()
        w.show_panel()
        w.choose_champion("Lux")            # single build: waiting pill is narrow
        self._pump()
        bar = w.item_bar
        hm = bar.hover_menu
        scr = overlay._available_screen_rects()[0]
        # park the compact waiting pill at the very top edge → no room above,
        # so the menu must fall back to BELOW the bar (and stay on-screen)
        bar.place(scr, 1.0, saved_pos=[100, 0])
        self._pump()
        self.assertLessEqual(bar.y(), scr.top() + 2)
        with mock.patch.object(overlay, "_cursor_global_pos", lambda: bar.frameGeometry().center()):
            bar._on_hover_enter()
            self._pump()
            self.assertTrue(hm.isVisible())
            self.assertGreaterEqual(hm.y(), bar.y() + bar.height())
            self.assertLessEqual(hm.y() + hm.height(), scr.top() + scr.height())
            self.assertEqual(hm.x(), 100)
        # park it at the right edge: the wider hover menu shifts left to fit
        bar.place(scr, 1.0, saved_pos=[scr.width() - bar.width() - 2, scr.height() - 200])
        self._pump()
        with mock.patch.object(overlay, "_cursor_global_pos", lambda: bar.frameGeometry().center()):
            bar._on_hover_enter()
            self._pump()
            self.assertGreaterEqual(hm.x(), scr.left())
            self.assertLessEqual(hm.x() + hm.width(), scr.left() + scr.width())
            self.assertLessEqual(hm.y() + hm.height(), bar.y())
            self.assertGreaterEqual(hm.y(), scr.top())

    # --------------------------------------- hover show/hide debounce across gap
    def test_hover_menu_survives_bar_menu_gap_and_hides_after_debounce(self):
        w = self._window()
        w.show_panel()
        self._start_game(w, champion="Garen")
        bar = w.item_bar
        hm = bar.hover_menu
        before = QRect(bar.geometry())
        bar_center = bar.frameGeometry().center()
        cursor = [bar_center]
        with mock.patch.object(overlay, "_cursor_global_pos", lambda: cursor[0]):
            # enter bar → menu appears immediately
            self._hover_enter(bar)
            self.assertTrue(hm.isVisible())
            gap_y = (hm.y() + hm.height() + bar.y()) // 2
            gap_pt = QPoint(bar.x() + 20, gap_y)
            # leave the bar → debounce starts; 100ms later move across the gap
            # and enter the hover menu → timer is cancelled, never flickers
            QApplication.sendEvent(bar, QEvent(QEvent.Leave))
            cursor[0] = gap_pt
            self._wait(100)
            self.assertTrue(hm.isVisible(), "closed too early while crossing the gap")
            cursor[0] = hm.frameGeometry().center()
            QApplication.sendEvent(hm, QEvent(QEvent.Enter))
            self._pump()
            self._wait(350)                        # past the 280ms debounce
            self.assertTrue(hm.isVisible(), "menu closed while the cursor is on it")
            # move onto a child button (emit Leave on menu) → still stays open
            QApplication.sendEvent(hm, QEvent(QEvent.Leave))
            cursor[0] = hm.btn_augments.mapToGlobal(hm.btn_augments.rect().center())
            QApplication.sendEvent(hm.btn_augments, QEvent(QEvent.Enter))
            self._wait(350)
            self.assertTrue(hm.isVisible(), "menu closed while hovering its button")
            # leave everything → hides after the debounce
            QApplication.sendEvent(hm, QEvent(QEvent.Leave))
            cursor[0] = QPoint(1, 1)
            self._wait(120)
            self.assertTrue(hm.isVisible(), "hid before the debounce elapsed")
            self._wait(350)
            self.assertFalse(hm.isVisible())
            # the bar's 6 items never moved the whole time
            self.assertEqual(QRect(bar.geometry()), before)
            self.assertTrue(bar.isVisible())
            # re-enter bar → menu reappears immediately
            cursor[0] = bar_center
            self._hover_enter(bar)
            self.assertTrue(hm.isVisible())
            # hide debounce triggered manually without entering anything else
            QApplication.sendEvent(bar, QEvent(QEvent.Leave))
            cursor[0] = QPoint(1, 1)
            self._wait(400)
            self.assertFalse(hm.isVisible())

    # -------------------------------------- popover above hover menu, no auto-hide
    def test_open_popover_prevents_auto_hide_and_sits_above_hover_menu(self):
        w = self._window()
        w.show_panel()
        self._start_game(w, champion="Garen")
        bar = w.item_bar
        hm = bar.hover_menu
        pop = w.aug_popover
        before = QRect(bar.geometry())
        cursor = [bar.frameGeometry().center()]
        with mock.patch.object(overlay, "_cursor_global_pos", lambda: cursor[0]):
            self._hover_enter(bar)
            self.assertTrue(hm.isVisible())
            hm.btn_augments.click()
            self._pump()
            self.assertTrue(pop.isVisible())
            self.assertTrue(hm.isVisible())
            self.assertEqual(hm.btn_augments.property("open"), "true")
            # popover opens strictly ABOVE the hover menu (aligned/clamped)
            self.assertLessEqual(pop.y() + pop.height(), hm.y())
            self.assertLess(hm.y() + hm.height(), bar.y())
            scr = overlay._available_screen_rects()[0]
            self.assertGreaterEqual(pop.x(), scr.left())
            self.assertLessEqual(pop.x() + pop.width(), scr.left() + scr.width())
            self.assertEqual(pop.width(), pop.POPOVER_W)
            # cursor leaves everything → popover keeps the hover menu visible
            cursor[0] = QPoint(1, 1)
            QApplication.sendEvent(bar, QEvent(QEvent.Leave))
            self._wait(600)
            self.assertTrue(pop.isVisible())
            self.assertTrue(hm.isVisible(), "hover menu hid while popover was open")
            # closing the popover lets the debounce hide the hover menu
            w.toggle_manual(False)
            self._pump()
            self.assertFalse(pop.isVisible())
            self._wait(450)
            self.assertFalse(hm.isVisible())
            self.assertTrue(bar.isVisible())
            self.assertEqual(QRect(bar.geometry()), before)
        # F7 hotkey path shows hover menu + popover, then closes both cleanly
        w.toggle_manual(True)
        self._pump()
        self.assertTrue(pop.isVisible())
        self.assertTrue(hm.isVisible())
        self.assertLessEqual(pop.y() + pop.height(), hm.y())
        w.toggle_manual(False)
        self._pump()
        self.assertFalse(pop.isVisible())
        with mock.patch.object(overlay, "_cursor_global_pos", lambda: QPoint(1, 1)):
            self._wait(450)
            self.assertFalse(hm.isVisible())

    # ------------------------------------------ right-click context menu (settings)
    def test_context_menu_holds_all_settings_and_quit_no_x_or_gear_buttons(self):
        w = self._window()
        w.show_panel()
        self._pump()
        bar = w.item_bar
        hm = bar.hover_menu
        # ✕ and ⚙ buttons are completely gone from bar and hover menu
        for obj in (bar, hm):
            texts = [b.text() for b in obj.findChildren(QPushButton)]
            self.assertFalse(any("✕" in t for t in texts), texts)
            self.assertFalse(any("⚙" in t for t in texts), texts)
            for gone in ("btn_close", "btn_settings"):
                self.assertFalse(hasattr(obj, gone), gone)
        self.assertFalse(hasattr(overlay, "SettingsPopover"))
        self.assertFalse(hasattr(w, "settings_popover"))
        self.assertFalse(hasattr(w, "toggle_settings_popover"))
        # recognition status comes from on_detect_status
        w.on_detect_status("OCR · 마지막 감지: 3장")
        menu = w.build_context_menu()              # bar.build_context_menu proxies here
        self.assertEqual(menu.objectName(), "barContextMenu")
        acts = menu.actions()
        texts = [a.text() for a in acts]
        self.assertIn("최신 데이터 가져오기", texts)
        self.assertIn("OCR · 마지막 감지: 3장", texts)
        self.assertIn("자세한 기록: overlay_detect.log", texts)
        self.assertEqual(texts[-1], "종료")
        sync_act = acts[texts.index("최신 데이터 가져오기")]
        self.assertTrue(sync_act.isEnabled())
        with mock.patch.object(w, "start_sync") as start_sync:
            sync_act.trigger()
            start_sync.assert_called_once()
        st_act = acts[texts.index("OCR · 마지막 감지: 3장")]
        self.assertFalse(st_act.isEnabled())
        log_act = acts[texts.index("자세한 기록: overlay_detect.log")]
        self.assertFalse(log_act.isEnabled())
        # while syncing the sync action is disabled and shows progress text
        w.sync_worker = object()
        try:
            acts2 = w.build_context_menu().actions()
            t2 = [a.text() for a in acts2]
            self.assertIn("동기화 중…", t2)
            self.assertFalse(acts2[t2.index("동기화 중…")].isEnabled())
        finally:
            w.sync_worker = None
        # one screen → no 모니터 선택 submenu
        with mock.patch.object(overlay, "_available_screen_rects",
                               lambda: [QRect(0, 0, 1920, 1040)]):
            self.assertNotIn("모니터 선택", [a.text() for a in w.build_context_menu().actions()])
        # 2+ screens → 모니터 선택 submenu with a checkmark on the current monitor
        two = [QRect(0, 0, 1920, 1040), QRect(1920, 0, 1920, 1080)]
        with mock.patch.object(overlay, "_available_screen_rects", lambda: two):
            menu3 = w.build_context_menu()
            first = menu3.actions()[0]
            self.assertEqual(first.text(), "모니터 선택")
            sub = first.menu()
            self.assertIsNotNone(sub)
            labels = [a.text() for a in sub.actions()]
            self.assertEqual(labels, ["1번 모니터", "2번 모니터"])
            self.assertTrue(sub.actions()[0].isCheckable())
            self.assertTrue(sub.actions()[0].isChecked())
            self.assertFalse(sub.actions()[1].isChecked())
            with mock.patch.object(w, "set_monitor") as set_mon:
                sub.actions()[1].trigger()
                set_mon.assert_called_once_with(2)
        # 종료 action calls quit_app
        quit_act = acts[-1]
        with mock.patch.object(w, "quit_app") as quit_app:
            quit_act.trigger()
            quit_app.assert_called_once()

    def test_right_click_never_drags_and_context_menu_releases_hover_cleanly(self):
        w = self._window()
        w.show_panel()
        self._start_game(w, champion="Garen")
        bar = w.item_bar
        hm = bar.hover_menu
        # right-button press on the bar does NOT start a drag
        gpos = bar.mapToGlobal(QPoint(10, 10))
        ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(10, 10), QPointF(gpos),
                         Qt.RightButton, Qt.RightButton, Qt.NoModifier)
        QApplication.sendEvent(bar, ev)
        self.assertIsNone(bar._drag)
        # bar right-click opens the context menu at the global click point
        with mock.patch.object(bar, "show_context_menu") as show_ctx:
            cev = QContextMenuEvent(QContextMenuEvent.Mouse, QPoint(10, 10), gpos)
            QApplication.sendEvent(bar, cev)
            show_ctx.assert_called_once()
            got = show_ctx.call_args[0][0]
            self.assertEqual((got.x(), got.y()), (gpos.x(), gpos.y()))
        # right-click on the hover menu opens the same context menu
        hm_gpos = hm.mapToGlobal(QPoint(12, 12)) if hm.isVisible() else bar.mapToGlobal(QPoint(12, 12))
        with mock.patch.object(bar, "show_context_menu") as show_ctx:
            cev = QContextMenuEvent(QContextMenuEvent.Mouse, QPoint(12, 12), hm_gpos)
            QApplication.sendEvent(hm, cev)
            show_ctx.assert_called_once()
        # show_context_menu with a stub menu does not leave the hover menu stuck
        class _StubMenu:
            def exec(self, _pos):
                return None

        cursor = [bar.frameGeometry().center()]
        with mock.patch.object(overlay, "_cursor_global_pos", lambda: cursor[0]):
            self._hover_enter(bar)
            self.assertTrue(hm.isVisible())
            with mock.patch.object(bar, "build_context_menu", lambda: _StubMenu()):
                cursor[0] = QPoint(1, 1)
                bar.show_context_menu(QPoint(1, 1))
            self._wait(450)
            self.assertFalse(hm.isVisible())
            self.assertTrue(bar.isVisible())

    # ------------------------------------------------- direction pill click
    def test_direction_button_click_updates_six_slot_build_immediately(self):
        w = self._window()
        w.show_panel()
        live = _FakeLiveWorker()
        w.live_worker = live
        w._last_queued_sig = None
        self._start_game(w, champion="Garen")
        bar = w.item_bar
        hm = bar.hover_menu
        before_geo = QRect(bar.geometry())
        cur_ids = [s["id"] for s in w.directions["slots"]]
        cur_sel = w.directions["selected"]
        alt = next(o for o in w.directions["options"] if o["slots"] != cur_ids)
        self.assertNotEqual(alt["id"], cur_sel)
        sig_before, _ = w._current_item_set()
        btn = next(b for b in hm._dir_buttons if b.text() == alt["label"])
        btn.click()          # immediate, no pump needed
        new_ids = [s["id"] for s in bar.items_state()]
        self.assertEqual(w.selected_direction, alt["id"])
        self.assertEqual(w.directions["selected"], alt["id"])
        self.assertEqual(new_ids, [int(x) for x in alt["slots"]])
        self.assertNotEqual(new_ids, cur_ids)
        self.assertEqual(len(new_ids), 6)
        self.assertEqual([d["label"] for d in hm.direction_buttons_state() if d["active"]],
                         [alt["label"]])
        self.assertEqual(btn.property("active"), "true")
        sig_after, item_set = w._current_item_set()
        self.assertNotEqual(sig_before, sig_after)
        self.assertIsNotNone(item_set)
        self._pump()
        self.assertTrue(live.pushes)
        self.assertEqual(live.pushes[-1][0], sig_after)
        # the bar stays the fixed 6-slot 228×43 strip and never moves
        self.assertEqual((bar.width(), bar.height()), (228, 43))
        self.assertEqual(QRect(bar.geometry()), before_geo)
        w.live_worker = None

    # ------------------------------------------------------ 증강 popover flow
    def test_augment_popover_opens_above_hover_menu_search_add_and_remove(self):
        from tests.test_overlay_smoke import _fake_detection
        w = self._window()
        w.show_panel()
        self._start_game(w, champion="Garen")
        bar = w.item_bar
        hm = bar.hover_menu
        pop = w.aug_popover
        self.assertFalse(pop.isVisible())
        self.assertEqual(pop.search.placeholderText().startswith("증강 검색"), True)
        # open from the hover menu's `증강` button
        hm.btn_augments.click()
        self._pump()
        self.assertTrue(pop.isVisible())
        self.assertTrue(hm.isVisible())
        self.assertFalse(w.isVisible())                     # no big control panel
        self.assertEqual(hm.btn_augments.property("open"), "true")
        # strictly ABOVE the hover menu (which is above the bar), inside screen
        self.assertLessEqual(pop.y() + pop.height(), hm.y())
        self.assertLessEqual(hm.y() + hm.height(), bar.y())
        self.assertEqual(pop.width(), pop.POPOVER_W)
        self.assertEqual(pop.chip_buttons, [])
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
        self.assertLessEqual(pop.y() + pop.height(), hm.y())    # still above the hover menu
        # multi-word choseong also finds it (초성: ㅊㅅㄱ · ㅈㅈㄱ · ㅂㅊ)
        pop.search.setText("ㅊㅅㄱㅈㅈㄱ")
        self._pump()
        self.assertIn(aid, [r["id"] for r in pop.results])

        # click the result → added to picks immediately, chips + hover menu count update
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
        self.assertIn("✕", pop.chip_buttons[0].text())        # chip remove glyph stays
        self.assertEqual(hm.btn_augments.text(), "증강 1")
        self.assertEqual(bar.pick_count, 1)
        self.assertEqual((bar.width(), bar.height()), (228, 43))
        self.assertEqual([p["id"] for p in w.view["picks"]], [aid])
        sig_after, _ = w._current_item_set()
        self.assertNotEqual(sig_before, sig_after)
        self._pump()
        self.assertEqual(live.pushes[-1][0], sig_after)
        self.assertEqual(len(w.card_overlay.layout_records), 3)
        overlay_after = [(p["kind"], p["text"]) for p in w.card_overlay.layout_records[0]["pills"]]
        self.assertNotEqual(overlay_before, overlay_after)
        # already-picked augment is excluded from search
        pop.search.setText("최상급조준경")
        self._pump()
        self.assertEqual(pop.results, [])
        self.assertFalse(pop.results_scroll.isVisible())

        # click the chip → removed immediately, count + overlay update back
        chip = pop.chip_buttons[0]
        chip.click()
        self._pump()
        self.assertEqual(w.state["picks"], [])
        self.assertEqual(pop.chip_buttons, [])
        self.assertEqual(hm.btn_augments.text(), "증강")
        self.assertTrue(pop.isVisible())                    # popover stays open for editing
        self.assertLessEqual(pop.y() + pop.height(), hm.y())

        # clicking the `증강` hover-menu button again closes the popover
        hm.btn_augments.click()
        self._pump()
        self.assertFalse(pop.isVisible())
        self.assertEqual(hm.btn_augments.property("open"), "false")
        # clicking outside the popover (on the bar) closes it
        hm.btn_augments.click()
        self._pump()
        self.assertTrue(pop.isVisible())
        gpos = bar.mapToGlobal(QPoint(2, 2))            # bar padding, outside popover
        ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(2, 2), QPointF(gpos),
                         Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(bar, ev)
        self._pump()
        self.assertFalse(pop.isVisible())
        self.assertEqual(hm.btn_augments.property("open"), "false")
        w.live_worker = None

    # ------------------------------------------------ taskbar clamp (availableGeometry)
    def test_saved_position_in_taskbar_zone_is_clamped_above_available_geometry(self):
        w = self._window()
        bar = w.item_bar
        full = QRect(0, 0, 1920, 1080)
        avail = QRect(0, 0, 1920, 1040)          # 40px Windows taskbar at the bottom
        with mock.patch.object(overlay, "_available_screen_rects", lambda: [QRect(avail)]):
            self.assertEqual(overlay.ItemBarWindow._available_for_screen(full), avail)
            sport = QRect(0, 0, 1920, 1080)
            # default placement stays above the taskbar with margin
            bar.place(sport, 1.0, None)
            self.assertEqual(bar.height(), 43)
            self.assertLessEqual(bar.y() + bar.height(), avail.y() + avail.height() - bar.BOTTOM_MARGIN)
            self.assertGreaterEqual(bar.y(), avail.top())
            # saved position inside/below the taskbar zone → pushed up above it
            bar.place(sport, 1.0, saved_pos=[100, 1050])
            self.assertEqual(bar.x(), 100)
            self.assertLessEqual(bar.y() + bar.height(), avail.y() + avail.height() - bar.BOTTOM_MARGIN)
            self.assertGreaterEqual(bar.y(), avail.top())
            # saved position exactly touching the taskbar top edge → also moved up
            bar.place(sport, 1.0, saved_pos=[100, 1000])
            self.assertLessEqual(bar.y() + bar.height(), avail.y() + avail.height() - bar.BOTTOM_MARGIN)
            # choose a champion (bar grows to 228 wide) → still clamped above taskbar
            w.choose_champion("Garen")
            self._pump()
            self.assertEqual(bar.width(), 228)
            self.assertLessEqual(bar.y() + bar.height(), avail.y() + avail.height() - bar.BOTTOM_MARGIN)
            self.assertLessEqual(bar.x() + bar.width(), avail.x() + avail.width())
            # legacy saved rect overlapping the taskbar → same clamp
            bar.place(sport, 1.0, None, saved_rect={"x": -50, "y": 1030, "w": 228, "h": 43})
            self.assertGreaterEqual(bar.x(), avail.left())
            self.assertLessEqual(bar.x() + bar.width(), avail.left() + avail.width())
            self.assertLessEqual(bar.y() + bar.height(), avail.y() + avail.height() - bar.BOTTOM_MARGIN)
            self.assertGreaterEqual(bar.y(), avail.top())
            # dragging the bar can never enter the taskbar zone either
            bar.place(sport, 1.0, saved_pos=[100, 500])
            bar._drag = QPoint(5, 5)
            bar._drag_to(QPoint(100, 5000))
            bar._drag = None
            self.assertLessEqual(bar.y() + bar.height(), avail.y() + avail.height() - bar.BOTTOM_MARGIN)

    # -------------------------------------------------- HWND_TOPMOST enforcement
    def test_enforce_topmost_is_called_for_bar_hover_menu_and_popover(self):
        w = self._window()
        seen: list = []

        def fake_top(widget):
            seen.append(widget)
            return False

        with mock.patch.object(overlay, "_enforce_topmost", side_effect=fake_top):
            w.show_panel()
            self._pump()
            self.assertIn(w.item_bar, seen)
            seen.clear()
            with mock.patch.object(overlay, "_cursor_global_pos",
                                   lambda: w.item_bar.frameGeometry().center()):
                w.item_bar._on_hover_enter()
                self._pump()
            self.assertIn(w.item_bar.hover_menu, seen)
            seen.clear()
            w.toggle_manual(True)
            self._pump()
            self.assertIn(w.aug_popover, seen)

    def test_enforce_topmost_windows_flags_no_activate(self):
        w = self._window()
        bar = w.item_bar
        calls: list = []
        fake_user32 = mock.Mock()
        fake_user32.SetWindowPos.side_effect = lambda *a: calls.append(a) or 1
        fake_ctypes = mock.Mock()
        fake_ctypes.windll.user32 = fake_user32
        with mock.patch.object(overlay.sys, "platform", "win32"), \
                mock.patch.dict(sys.modules, {"ctypes": fake_ctypes}):
            ok = overlay._enforce_topmost(bar)
        self.assertTrue(ok)
        self.assertEqual(len(calls), 1)
        hwnd, insert_after, x, y, cx, cy, flags = calls[0]
        self.assertEqual(int(insert_after), -1)              # HWND_TOPMOST
        self.assertEqual((x, y, cx, cy), (0, 0, 0, 0))
        self.assertEqual(flags, 0x0001 | 0x0002 | 0x0010)    # NOSIZE|NOMOVE|NOACTIVATE
        self.assertEqual(flags & 0x0010, 0x0010)             # never steals focus
        # non-Windows is a safe no-op
        with mock.patch.object(overlay.sys, "platform", "linux"):
            self.assertFalse(overlay._enforce_topmost(bar))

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
