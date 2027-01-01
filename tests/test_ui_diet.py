# -*- coding: utf-8 -*-
"""Offscreen Qt tests for the UI-diet & window-customisation feedback round.

Covers (이준성님 6가지 요청 + '화면 밖으로 못 나가게' 추가 요청):

  1. 가로·세로 크기 직접 조절 (테두리/모서리 드래그 + 커서 모양) + 큰/작은 오버레이
     위치·크기(`control_rect` / `item_bar_rect`) settings.json 저장·재실행 복구 + 클램프
     + 드래그/리사이즈 중 모니터 경계 실시간 클램프 (멀티 모니터 포함)
  2. 초기 세팅 `조우자` 2컬럼 그리드
  3. 챔피언: 초상화만 있는 그리드(텍스트 라벨 없음) · tooltip 은 한글명만 ·
     검색어를 입력했을 때만 작은 결과 목록, 비면 초상화 그리드
  4. `등급` 메뉴 제거 → `증강` 통합 (등급 무관 통합 검색 + 등급 색 배지)
  5. 하단 상태바/푸터 문구 전부 삭제 (LoL 게임 대기중, Windows OCR, F6 단축키 줄 …)
  6. 상단 제목/연결 배너 삭제 (ARAM MAYHEM, LoL 클라이언트 연결됨 …) — 탭 + 접기/닫기만

Skipped automatically when PySide6 (or its system libraries) is not available.
Run with:  QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import sys
import tempfile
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
    from PySide6.QtCore import QPoint, QRect, QRectF, Qt  # noqa: E402
    from PySide6.QtGui import QPixmap  # noqa: E402
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QToolButton  # noqa: E402

    _QT_OK = True
    _QT_ERR = ""
except Exception as e:  # pragma: no cover - depends on environment
    _QT_OK = False
    _QT_ERR = str(e)


@unittest.skipUnless(_QT_OK, f"PySide6 not available: {_QT_ERR}")
@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class UiDietTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # settings.json / icon caches go to a throw-away folder, never data/
        cls._tmp = tempfile.TemporaryDirectory()
        cls._app_dir_patch = mock.patch.object(overlay, "_app_dir", lambda: Path(cls._tmp.name))
        cls._app_dir_patch.start()
        cls._icon_patch = mock.patch.object(overlay.ItemIconStore, "request", lambda self, iid: None)
        cls._icon_patch.start()
        cls._champ_icon_patch = mock.patch.object(overlay.ChampionIconStore, "request", lambda self, cid: None)
        cls._champ_icon_patch.start()
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyleSheet(overlay.QSS)
        cls.store = overlay.engine.DataStore.load()
        cls._wins: list = []

    @classmethod
    def tearDownClass(cls):
        for w in cls._wins:
            try:
                w.close()
            except Exception:
                pass
        cls.app.processEvents()
        for p in (cls._champ_icon_patch, cls._icon_patch, cls._app_dir_patch):
            try:
                p.stop()
            except Exception:
                pass
        cls._tmp.cleanup()

    def setUp(self):
        self._wins = []
        # every test starts from a clean settings.json in the temp folder
        sp = Path(self._tmp.name) / "data" / "settings.json"
        if sp.exists():
            sp.unlink()
        self.app.processEvents()

    def tearDown(self):
        for w in self._wins:
            try:
                w.close()
            except Exception:
                pass
        self._wins = []
        self._pump()

    # -- helpers ---------------------------------------------------------------
    def _pump(self, n: int = 4) -> None:
        for _ in range(n):
            self.app.processEvents()

    def _new_window(self, settings=None, show: bool = False):
        w = overlay.ControlWindow(
            self.store, monitor=1, roi=None, start_manual=False,
            start_capture=False, start_live=False, settings=settings,
        )
        self._wins.append(w)
        if show:
            w.show_panel()
            self._pump()
        return w

    def _screen_size(self):
        screens = overlay._screen_rects()
        self.assertTrue(screens, "offscreen platform should expose at least one screen")
        s = screens[0]
        return s

    # ======================================================================== 1
    # 크기 조절 + 위치·크기 저장/복구 + 화면 밖 클램프
    # ======================================================================== 1
    def test_pure_clamp_multi_monitor(self):
        screens = [QRect(0, 0, 1920, 1040), QRect(1920, 0, 1920, 1040)]
        # negative coordinates (off the top-left of monitor 1) → pushed inside
        self.assertEqual(
            overlay._clamp_rect_to_screens(-5000, -400, 400, 300, screens), (0, 0, 400, 300))
        screens = [QRect(0, 0, 1920, 1040), QRect(1920, 0, 1920, 1040), QRect(-1920, 0, 1920, 1040)]
        # past the right/bottom edge of monitor 1 (mostly on monitor 1) → clamped to monitor 1
        self.assertEqual(
            overlay._clamp_rect_to_screens(1700, 100, 400, 300, screens), (1520, 100, 400, 300))
        # the same rect straddling the border but mostly on monitor 2 → snaps onto monitor 2
        self.assertEqual(
            overlay._clamp_rect_to_screens(1800, 900, 400, 300, screens), (1920, 740, 400, 300))
        # monitor placed to the LEFT of the primary (negative x) stays there
        self.assertEqual(
            overlay._clamp_rect_to_screens(-2400, 100, 400, 300, screens), (-1920, 100, 400, 300))
        # a rect bigger than the screen is capped to the screen size
        self.assertEqual(
            overlay._clamp_rect_to_screens(0, 0, 4000, 3000, screens), (0, 0, 1920, 1040))
        # min size is respected when there is room…
        self.assertEqual(
            overlay._clamp_rect_to_screens(10, 10, 50, 20, screens, 200, 120), (10, 10, 200, 120))
        # …but never beyond the screen itself
        self.assertEqual(
            overlay._clamp_rect_to_screens(0, 0, 300, 200, [QRect(0, 0, 150, 100)], 160, 120),
            (0, 0, 150, 100))
        # no screens at all → only the minimum size applies
        self.assertEqual(overlay._clamp_rect_to_screens(-9, -9, 10, 10, [], 120, 80), (-9, -9, 120, 80))

    def test_screen_rects_use_full_geometry_including_taskbar_area(self):
        """Bounds use geometry() (whole monitor, taskbar included), never availableGeometry()."""
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        self.assertIsNotNone(app)
        screens = overlay._screen_rects()
        geos = [s.geometry() for s in app.screens()]
        self.assertTrue(screens)
        self.assertEqual(
            [(r.x(), r.y(), r.width(), r.height()) for r in screens],
            [(g.x(), g.y(), g.width(), g.height()) for g in geos],
        )
        # a window can be placed right down to the monitor's bottom edge (the
        # taskbar strip) and is still clamped so it cannot leave the monitor
        scr = screens[0]
        x, y, w, h = overlay._clamp_rect_to_screens(
            scr.x() + 30, scr.y() + scr.height() - 15, 200, 120, screens)
        self.assertEqual((x, w, h), (scr.x() + 30, 200, 120))
        self.assertEqual(y + h, scr.y() + scr.height())
        x2, y2, _w2, _h2 = overlay._clamp_rect_to_screens(
            scr.x() + 30, scr.y() + scr.height() + 5000, 200, 120, screens)
        self.assertEqual(y2 + h, scr.y() + scr.height())

    def test_rect_from_setting_parses_dict_list_and_rejects_garbage(self):
        self.assertEqual(overlay._rect_from_setting({"x": 1, "y": 2, "w": 3, "h": 4}), (1, 2, 3, 4))
        self.assertEqual(overlay._rect_from_setting([5, 6, 7, 8]), (5, 6, 7, 8))
        self.assertIsNone(overlay._rect_from_setting(None))
        self.assertIsNone(overlay._rect_from_setting({"x": 1, "y": 2}))
        self.assertIsNone(overlay._rect_from_setting("nope"))
        self.assertIsNone(overlay._rect_from_setting([1, 2, 3]))

    def test_control_rect_saved_to_settings_and_restored(self):
        w = self._new_window()
        w.setGeometry(40, 50, 380, 640)
        w._save_settings()
        data = overlay.load_settings()
        self.assertEqual(data["control_rect"], {"x": 40, "y": 50, "w": 380, "h": 640})
        # restart with the saved settings → exact x / y / w / h comes back
        w2 = self._new_window(settings=data)
        self.assertEqual((w2.x(), w2.y(), w2.width(), w2.height()), (40, 50, 380, 640))
        # the old 260px maximum width is gone; a narrow minimum remains
        self.assertGreater(w2.maximumWidth(), 1000)
        self.assertEqual((w2.minimumWidth(), w2.minimumHeight()), (w2._min_w, w2._min_h))
        # the chatty child widgets really follow: the outer page stack fills the new width
        w2.resize(420, 520)
        self._pump()
        self.assertGreaterEqual(w2.page_stack.width(), 380)

    def test_control_rect_restore_clamps_offscreen_coordinates(self):
        scr = self._screen_size()
        # saved rect completely off-screen (negative) → pushed into the screen
        w = self._new_window(settings={"control_rect": {"x": -900, "y": -800, "w": 300, "h": 500}})
        self.assertEqual((w.x(), w.y()), (scr.x(), scr.y()))
        self.assertEqual((w.width(), w.height()), (300, 500))
        # saved rect past the bottom-right corner → clamped so it stays fully visible
        w2 = self._new_window(settings={"control_rect": {"x": 9000, "y": 9000, "w": 300, "h": 500}})
        self.assertEqual(w2.x() + w2.width(), scr.x() + scr.width())
        self.assertEqual(w2.y() + w2.height(), scr.y() + scr.height())
        # bigger than the screen → capped to the screen
        w3 = self._new_window(settings={"control_rect": {"x": 0, "y": 0, "w": 5000, "h": 4000}})
        self.assertEqual((w3.width(), w3.height()), (scr.width(), scr.height()))
        # garbage value in settings.json is ignored → default size, on-screen
        w4 = self._new_window(settings={"control_rect": {"x": "oops"}})
        self.assertGreaterEqual(w4.x(), scr.x())
        self.assertGreaterEqual(w4.y(), scr.y())
        self.assertGreaterEqual(w4.width(), w4._min_w)

    def test_item_bar_rect_saved_and_restored_via_apply_monitor(self):
        w = self._new_window()
        w.apply_monitor({"left": 0, "top": 0, "width": 800, "height": 800})
        bar = w.item_bar
        # user dragged the bar bigger & moved it
        bar.setGeometry(60, 600, 320, 90)
        bar._user_resized = True
        w._save_settings()
        data = overlay.load_settings()
        self.assertEqual(data["item_bar_rect"], {"x": 60, "y": 600, "w": 320, "h": 90})
        # restart: apply_monitor restores the exact rect for the small overlay
        w2 = self._new_window(settings=data)
        w2.apply_monitor({"left": 0, "top": 0, "width": 800, "height": 800})
        bar2 = w2.item_bar
        self.assertEqual((bar2.x(), bar2.y(), bar2.width(), bar2.height()), (60, 600, 320, 90))
        self.assertTrue(bar2._user_resized)
        # …and a rebuild no longer snaps the user's size back to the design size
        w2.choose_champion("Garen")
        self._pump()
        self.assertEqual((bar2.width(), bar2.height()), (320, 90))

    def test_legacy_item_bar_rect_migrates_to_compact_design(self):
        # settings saved before the compact layout (no item_bar_layout key, old
        # 34px-slot size): the bar keeps its position but switches once to the
        # new compact design size instead of scaling the old size up
        legacy = {"item_bar_rect": {"x": 120, "y": 700, "w": 342, "h": 79}}
        w = self._new_window(settings=legacy)
        w.apply_monitor({"left": 0, "top": 0, "width": 1920, "height": 1080})
        bar = w.item_bar
        design = bar._calc_size()
        self.assertEqual((bar.width(), bar.height()), (design.width(), design.height()))
        self.assertFalse(bar._user_resized)
        self.assertEqual(bar.x(), 120)
        self.assertEqual(bar.y() + bar.height(), 700 + 79)   # bottom edge kept
        # saving now records the new layout generation
        w._save_settings()
        self.assertEqual(overlay.load_settings()["item_bar_layout"], 2)

    def test_item_bar_restore_clamps_offscreen_rect(self):
        scr = self._screen_size()
        w = self._new_window()
        bar = w.item_bar
        bar.place(QRect(0, 0, scr.width(), scr.height()), 1.0, None,
                  saved_rect={"x": -500, "y": 99999, "w": 300, "h": 80})
        self.assertGreaterEqual(bar.x(), scr.x())
        self.assertLessEqual(bar.x() + bar.width(), scr.x() + scr.width())
        self.assertLessEqual(bar.y() + bar.height(), scr.y() + scr.height())
        self.assertEqual((bar.width(), bar.height()), (300, 80))
        # legacy position-only settings (`item_bar_pos`) still place the bar
        bar.place(QRect(0, 0, 1920, 1080), 1.0, [100, 700])
        self.assertEqual(bar.relative_pos(), [100, 700])

    def test_geometry_change_is_debounced_into_one_save(self):
        w = self._new_window(show=True)
        with mock.patch.object(w, "_save_settings") as save:
            w.move(30, 40)
            w.resize(300, 500)
            self._pump()
            self.assertTrue(w._geom_save_timer.isActive())
            self.assertEqual(save.call_count, 0)       # not written on every event
            w._commit_geometry()
            self.assertEqual(save.call_count, 1)       # one debounced save
        # the small overlay notifies the owner through the same debounce
        with mock.patch.object(w, "_save_settings") as save:
            w.item_bar._on_geometry_committed()
            self._pump()
            self.assertTrue(w._geom_save_timer.isActive())
            w._commit_geometry()
            self.assertEqual(save.call_count, 1)

    def test_drag_clamped_inside_monitor(self):
        scr = self._screen_size()
        w = self._new_window()
        w.setGeometry(100, 100, 300, 400)
        self._pump()
        w._begin_window_drag(QPoint(110, 110))
        # drag far past the top-left → pinned at the screen's top-left corner
        w._drag_to(QPoint(-800, -600))
        self.assertEqual((w.x(), w.y()), (scr.x(), scr.y()))
        # drag far past the bottom-right → pinned so the whole window stays visible
        w._drag_to(QPoint(5000, 5000))
        self.assertEqual(w.x() + w.width(), scr.x() + scr.width())
        self.assertEqual(w.y() + w.height(), scr.y() + scr.height())
        w._end_window_drag()
        self.assertIsNone(w._drag_offset)

    def test_item_bar_drag_and_resize_clamped_inside_monitor(self):
        scr = self._screen_size()
        w = self._new_window()
        bar = w.item_bar
        bar.setGeometry(400, 600, 240, 79)
        # --- drag ---
        bar._drag = QPoint(5, 5)
        bar._drag_to(QPoint(-900, -900))
        self.assertEqual((bar.x(), bar.y()), (scr.x(), scr.y()))
        bar._drag_to(QPoint(9000, 9000))
        self.assertEqual(bar.x() + bar.width(), scr.x() + scr.width())
        self.assertEqual(bar.y() + bar.height(), scr.y() + scr.height())
        bar._drag = None
        # --- resize: bottom-right corner dragged far past the screen edge ---
        bar.setGeometry(scr.x() + 200, scr.y() + 200, 240, 79)
        bar._begin_edge_resize(Qt.RightEdge | Qt.BottomEdge,
                               QPoint(bar.x() + bar.width(), bar.y() + bar.height()))
        bar._apply_edge_resize(QPoint(9000, 9000))
        self.assertEqual(bar.x() + bar.width(), scr.x() + scr.width())
        self.assertEqual(bar.y() + bar.height(), scr.y() + scr.height())
        self.assertTrue(bar._user_resized)
        # --- resize: left edge dragged past the screen's left border → x pinned ---
        bar.setGeometry(scr.x() + 100, scr.y() + 200, 240, 79)
        bar._begin_edge_resize(Qt.LeftEdge, QPoint(bar.x(), bar.y() + 30))
        bar._apply_edge_resize(QPoint(scr.x() - 500, bar.y() + 30))
        self.assertEqual(bar.x(), scr.x())
        self.assertGreater(bar.width(), 240)           # grew to the right, stayed on-screen
        # --- minimum size is respected ---
        bar._begin_edge_resize(Qt.RightEdge, QPoint(bar.x() + bar.width(), bar.y() + 30))
        bar._apply_edge_resize(QPoint(bar.x() - 200, bar.y() + 30))
        self.assertEqual(bar.width(), bar.minimumWidth())

    def test_edge_hit_test_and_cursor_shapes(self):
        w = self._new_window()
        w.setGeometry(50, 60, 320, 500)
        self._pump()
        # corners & edges give the matching resize cursor
        self.assertEqual(overlay._edge_cursor(w._edges_at(QPoint(1, 1))), Qt.SizeFDiagCursor)
        self.assertEqual(overlay._edge_cursor(w._edges_at(QPoint(318, 498))), Qt.SizeFDiagCursor)
        self.assertEqual(overlay._edge_cursor(w._edges_at(QPoint(318, 1))), Qt.SizeBDiagCursor)
        self.assertEqual(overlay._edge_cursor(w._edges_at(QPoint(1, 498))), Qt.SizeBDiagCursor)
        self.assertEqual(overlay._edge_cursor(w._edges_at(QPoint(2, 250))), Qt.SizeHorCursor)
        self.assertEqual(overlay._edge_cursor(w._edges_at(QPoint(160, 498))), Qt.SizeVerCursor)
        # the middle of the window is NOT a resize zone
        self.assertEqual(w._edges_at(QPoint(160, 250)), Qt.Edge(0))
        self.assertIsNone(overlay._edge_cursor(w._edges_at(QPoint(160, 250))))
        # hovering an edge sets the cursor; leaving the middle unsets it
        w._update_hover_cursor(QPoint(160, 498))
        self.assertEqual(w.cursor().shape(), Qt.SizeVerCursor)
        w._update_hover_cursor(QPoint(160, 250))
        self.assertEqual(w.cursor().shape(), Qt.ArrowCursor)
        # resize through the edge handler grows the window and sets _user_resized
        w._begin_edge_resize(Qt.RightEdge, QPoint(370, 300))
        w._apply_edge_resize(QPoint(470, 300))
        self.assertEqual(w.width(), 420)
        self.assertEqual(w.x(), 50)                    # left edge stays put
        self.assertTrue(w._user_resized)

    # ======================================================================== 2
    def test_encounter_buttons_are_two_columns(self):
        w = self._new_window(show=True)
        w.reset_all()
        self._pump()
        # 조우자 lives inside the ⚙ 설정 page now (2-column grid)
        self.assertEqual(len(w.enc_buttons), len(overlay.engine.encounter_list()))
        self.assertEqual(w.enc_grid.columnCount(), 2)
        encs = overlay.engine.encounter_list()
        self.assertEqual(w.enc_grid.rowCount(), (len(encs) + 1) // 2)
        for i, enc in enumerate(encs[:6]):
            btn = w.enc_buttons[enc["id"]]
            idx = w.enc_grid.indexOf(btn)
            self.assertGreaterEqual(idx, 0)
            row, col, _rs, _cs = w.enc_grid.getItemPosition(idx)
            self.assertEqual((row, col), (i // 2, i % 2), enc["name"])
        # single row per pair used to be 14 rows; now it is 7
        self.assertLess(w.enc_grid.rowCount(), len(encs))
        # choosing an encounter updates the state + active highlight
        w.enc_buttons["maestro"].click()
        self._pump()
        self.assertEqual(w.state["encounter"], "maestro")
        self.assertEqual(w.enc_buttons["maestro"].property("active"), "true")
        self.assertEqual(w.enc_buttons["none"].property("active"), "false")

    # ======================================================================== 3
    def test_champion_grid_is_portrait_only_with_korean_tooltip(self):
        w = self._new_window(show=True)
        w.reset_all()
        w.jump_step("champion")
        self._pump()
        picker = w.champ_picker
        self.assertTrue(picker.isVisible())
        self.assertEqual(len(picker.cells), len(self.store.champions))
        # no text labels at all inside the portrait grid host
        self.assertEqual(picker.grid_host.findChildren(QLabel), [])
        for cid, cell in picker.cells.items():
            self.assertIsInstance(cell, QToolButton)
            self.assertEqual(cell.text(), "", cid)          # portrait only — no name text
            korean = self.store.champion(cid)["name"]
            self.assertEqual(cell.toolTip(), korean)        # tooltip = Korean name ONLY
            self.assertNotIn("·", cell.toolTip())
            self.assertNotIn(cid, cell.toolTip())
            self.assertFalse(cell.icon().isNull())
        self.assertEqual(picker.cells["Garen"].toolTip(), "가렌")
        # the grid is laid out in several columns (not a single vertical list)
        self.assertGreaterEqual(picker._cols, 2)
        self.assertEqual(picker.grid.count(), len(picker.cells))
        # clicking the champion area opens the picker (hidden by default)
        picker.close_picker()
        self._pump()
        self.assertTrue(picker.isHidden())
        w.ingame_view.champ_portrait.clicked.emit()
        self._pump()
        self.assertTrue(picker.isVisible())

    def test_champion_search_small_list_only_while_typing(self):
        w = self._new_window(show=True)
        w.reset_all()
        w.jump_step("champion")
        self._pump()
        picker = w.champ_picker
        # empty search → portrait grid visible, small list hidden
        self.assertEqual(picker.search.text(), "")
        self.assertTrue(picker.scroll.isVisible())
        self.assertFalse(picker.results.isVisible())
        # typing → small result list appears, the portrait grid hides
        picker.search.setText("ㄱㄹ")
        self._pump()
        self.assertTrue(picker.results.isVisible())
        self.assertFalse(picker.scroll.isVisible())
        self.assertGreater(picker.results.count(), 0)
        first = picker.results.item(0)
        self.assertEqual(first.text(), "가렌")               # Korean name only
        self.assertEqual(first.data(Qt.UserRole), "Garen")
        self.assertLessEqual(picker.results.maximumHeight(), 200)   # "작게"
        # a query with no match leaves the list empty (no `검색 결과 없음` row);
        # clicking nothing does not choose a champion
        picker.search.setText("ㅋㅋㅋㅋㅋ")
        self._pump()
        self.assertEqual(picker.results.count(), 0)
        self._pump()
        self.assertIsNone(w.state["champion"])
        # clearing the search hides the list and brings the portrait grid back
        picker.search.setText("")
        self._pump()
        self.assertFalse(picker.results.isVisible())
        self.assertTrue(picker.scroll.isVisible())
        self.assertEqual(picker.grid.count(), len(picker.cells))
        # picking a search result chooses the champion, clears the box and closes the popup
        picker.search.setText("ㄱㄹ")
        self._pump()
        picker._item_clicked(picker.results.item(0))
        self._pump()
        self.assertEqual(w.state["champion"], "Garen")
        self.assertEqual(picker.search.text(), "")
        self.assertFalse(picker.isVisible())

    def test_champion_portrait_click_selects(self):
        w = self._new_window(show=True)
        w.reset_all()
        w.jump_step("champion")
        self._pump()
        picker = w.champ_picker
        picker.cells["Jinx"].click()
        self._pump()
        self.assertEqual(w.state["champion"], "Jinx")
        self.assertEqual(w.view["step"], "offers")
        self.assertFalse(picker.isVisible())   # picker closes right after choosing

    # ======================================================================== 4
    def test_rarity_menu_removed_and_merged_into_augments(self):
        w = self._new_window(show=True)
        w.reset_all()
        self._pump()
        # no `등급` step and no manual step-panel anywhere in the single main view
        self.assertFalse(hasattr(w, "panel"))
        for gone in ("page_rarity", "rarity_buttons", "have_btn_rarity", "step_chips"):
            self.assertFalse(hasattr(w, gone), gone)
        # champion → straight to the 증강 offers step (no grade question in between)
        w.choose_encounter("none")
        w.choose_champion("Garen")
        self._pump()
        self.assertEqual(w.view["step"], "offers")
        # the main view search spans every rarity at once, with a colour badge per row
        ing = w.ingame_view
        ing.aug_search.setText("의")
        self._pump()
        rows = ing.aug_results
        self.assertTrue(1 <= len(rows) <= ing.AUG_MAX_RESULTS)
        self.assertEqual(len(ing.aug_result_buttons), len(rows))
        self.assertGreaterEqual(len({int(r["rarity"]) for r in rows}), 2)
        for btn, row in zip(ing.aug_result_buttons, rows):
            self.assertEqual(btn.property("rarity"), str(int(row["rarity"])))
            self.assertIn(overlay.engine.rarity_label(int(row["rarity"])), btn.text())
            self.assertIn(row["name"], btn.text())
        # clicking the first result adds it straight to picks and clears the search
        top = rows[0]
        ing.aug_result_buttons[0].click()
        self._pump()
        self.assertEqual(w.state["picks"], [int(top["id"])])
        self.assertEqual(ing.aug_search.text(), "")
        # Enter adds the top result as well → no grade question was ever asked
        ing.aug_search.setText("의")
        self._pump()
        ing.aug_search.returnPressed.emit()
        self._pump()
        self.assertEqual(len(w.state["picks"]), 2)

    def test_random_draw_and_offers_work_without_choosing_a_rarity(self):
        w = self._new_window(show=True)
        w.reset_all()
        w.choose_encounter("none")
        w.choose_champion("Garen")
        self.assertEqual(w.state["rarity"], 0)
        w.random_draw()
        self._pump()
        self.assertEqual(len(w.state["slots"]), 3)
        self.assertEqual(w.state["rarity"], 2)     # default gold when nothing is known yet
        self.assertEqual(w.view["step"], "verdict")
        self.assertEqual(len(w.view["cards"]), 3)
        # detecting cards from the screen needs no rarity either
        w.reset_all()
        w.choose_encounter("none")
        w.choose_champion("Lux")
        pool = self.store.pool_for_rarity(3)
        ids = [int(pool[0]), int(pool[1]), int(pool[2])]
        det_ids = ids
        from tests.test_overlay_smoke import _fake_detection
        w.on_detected(_fake_detection(det_ids, store=self.store))
        self._pump()
        self.assertEqual(w.view["step"], "verdict")
        self.assertEqual(w.state["rarity"], 3)

    # ======================================================================== 5,6
    def _all_visible_texts(self, w):
        texts = []
        for cls in (QLabel, QPushButton, QToolButton):
            for x in w.findChildren(cls):
                texts.append(x.text() or "")
                texts.append(x.toolTip() or "")
        return texts

    def test_no_title_connection_or_footer_texts_anywhere(self):
        w = self._new_window(show=True)
        forbidden = [
            "ARAM MAYHEM", "ARAM Mayhem",
            "LoL 클라이언트 연결됨", "LoL 대기 중", "LoL 게임 대기", "게임 대기중",
            "Windows OCR", "인식 엔진", "아이콘 보조", "게임 중:",
            "F6 아이템바", "Ctrl+Q 종료", "화면 캡처 켜짐", "증강 대기 중",
            "OCR:", "상점 세트:",
        ]

        def assert_clean(tag):
            joined = "\n".join(self._all_visible_texts(w))
            for bad in forbidden:
                self.assertNotIn(bad, joined, f"{tag}: '{bad}' still shown")

        assert_clean("idle")
        # drive every state that used to fill the top banner / bottom footer
        w.apply_live_update({"in_game": False, "lcu": True, "champ_select_champion": 86})
        self._pump()
        assert_clean("lcu connected")
        w.toggle_manual(True)
        self._pump()
        assert_clean("lcu connected, panel open")
        w.on_capture_status("인식 엔진: Windows OCR + 아이콘 보조")
        self._pump()
        assert_clean("ocr status")
        w.on_capture_status("LoL 게임 대기 중 (게임 시작 시 자동 동작) · Windows OCR + 아이콘 보조")
        self._pump()
        assert_clean("capture waiting")
        w.apply_live_update({
            "in_game": True, "champion_name": "Garen", "raw_champion_name": "",
            "level": 12, "game_time": 100.0, "game_mode": "ARAM", "owned_item_ids": [],
        })
        self._pump()
        w.toggle_manual(True)
        self._pump()
        assert_clean("in game")
        # internal state is still tracked (just no longer painted)
        self.assertIn("가렌", w._live_chip)
        self.assertEqual(w.ocr_status, "Windows OCR + 아이콘 보조")
        # no footer labels exist at all
        names = [x.objectName() for x in w.findChildren(QLabel)]
        self.assertNotIn("footer", names)
        self.assertNotIn("footerWarn", names)
        self.assertNotIn("appTitle", names)

    def test_top_bar_has_only_tabs_and_window_controls(self):
        w = self._new_window(show=True)
        self._pump()
        bar = w.top_bar
        self.assertIsNotNone(bar)
        # no title/status QLabel inside the top bar
        self.assertEqual(bar.findChildren(QLabel), [])
        texts = [b.text() for b in bar.findChildren(QPushButton)]
        self.assertEqual(texts, ["⚙", "—", "✕"])
        # — collapses to the header only (no taskbar minimize); clicking again restores
        h0 = w.height()
        self.assertIn("접기", w.btn_min.toolTip())
        w.btn_min.click()
        self._pump()
        self.assertFalse(w.isMinimized())
        self.assertTrue(w.isVisible())
        self.assertTrue(w.is_collapsed())
        self.assertFalse(w.page_stack.isVisible())
        self.assertEqual(w.height(), w._header_only_height())
        self.assertLess(w.height(), h0)
        self.assertTrue(bool(w.windowFlags() & Qt.WindowStaysOnTopHint))
        self.assertIn("펼치기", w.btn_min.toolTip())
        self.assertFalse(w._quitting)
        w.btn_min.click()
        self._pump()
        self.assertFalse(w.is_collapsed())
        self.assertTrue(w.page_stack.isVisible())
        self.assertEqual(w.height(), h0)
        self.assertIn("접기", w.btn_min.toolTip())
        # the item bar paints only buttons + 6 slots (no footer/hint row either)
        bar_w = w.item_bar
        for gone in ("hint_text", "hint_state", "pick_count", "set_hint"):
            self.assertFalse(hasattr(bar_w, gone), gone)

    # ======================================================================== extra
    def test_item_bar_scales_buttons_and_slots_with_window_size(self):
        bar = overlay.ItemBarWindow(None)
        self._wins.append(bar)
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
            {"id": "crit", "label": "치명타", "auto": False},
            {"id": "tank", "label": "탱커", "auto": False},
        ]
        bar.set_build(items, 4, owned_ids={6631, 3046}, directions=directions,
                      selected="default", auto="default")
        design = bar._calc_size()
        self.assertEqual((bar.width(), bar.height()), (design.width(), design.height()))
        self.assertEqual(design.height(), bar.SLOT)
        self.assertEqual(design.width(), 6 * bar.SLOT + 5 * bar.GAP)   # tight, no padding
        self.assertEqual(bar.direction_buttons_state(), [])            # no mini-bar buttons
        self.assertAlmostEqual(bar._metrics()["slot"], bar.SLOT, delta=0.5)

        # drag the bottom-right corner: the bar doubles in both directions
        bar._begin_edge_resize(Qt.RightEdge | Qt.BottomEdge,
                               QPoint(bar.x() + bar.width(), bar.y() + bar.height()))
        bar._apply_edge_resize(QPoint(bar.x() + design.width() * 2, bar.y() + design.height() * 2))
        self.assertEqual((bar.width(), bar.height()), (design.width() * 2, design.height() * 2))
        big = bar._metrics()
        self.assertGreater(big["slot"], bar.SLOT * 1.5)       # slots scale up
        self.assertEqual(bar.direction_buttons_state(), [])
        slots = [bar._slot_rect(i) for i in range(6)]
        for i, r in enumerate(slots):
            self.assertGreaterEqual(r.left(), 0.0)
            self.assertLessEqual(r.right(), bar.width() + 0.01)
            self.assertLessEqual(r.bottom(), bar.height() + 0.01)
            self.assertEqual(bar.slot_at(r.center()), i)
            if i:
                self.assertGreaterEqual(r.left(), slots[i - 1].right())
        # paints cleanly at the enlarged size
        pm = QPixmap(bar.width(), bar.height())
        pm.fill(Qt.transparent)
        bar.render(pm)
        self.assertGreater(pm.toImage().pixelColor(bar.width() // 2, bar.height() // 2).alpha(), 0)

        # a later set_build keeps the user's chosen size (no snap-back to design)
        bar.set_build(items[:3], 2, owned_ids={6631}, directions=directions[:2],
                      selected="default", auto="default")
        self.assertEqual((bar.width(), bar.height()), (design.width() * 2, design.height() * 2))
        # shrinking to the minimum keeps slots legible / inside the window
        bar._begin_edge_resize(Qt.RightEdge | Qt.BottomEdge,
                               QPoint(bar.x() + bar.width(), bar.y() + bar.height()))
        bar._apply_edge_resize(QPoint(bar.x() - 1000, bar.y() - 1000))
        self.assertEqual((bar.width(), bar.height()), (bar.minimumWidth(), bar.minimumHeight()))
        r = bar._slot_rect(5)
        self.assertLessEqual(r.right(), bar.width() + 0.01)
        self.assertGreater(r.width(), 3.0)
        # the icon scale is capped so resizing never balloons the portraits
        bar._user_resized = False
        bar.resize(design.width() * 4, design.height() * 4)
        self._pump()
        capped = bar._metrics()
        self.assertLessEqual(capped["slot"], bar.SLOT * bar.MAX_SCALE + 0.01)
        self.assertGreater(capped["slot"], bar.SLOT * 1.2)
        bar.close()

    def test_item_bar_main_slots_compact_left_aligned_and_right_alts(self):
        bar = overlay.ItemBarWindow(None)
        self._wins.append(bar)
        items = [
            {"id": 3031, "name": "무한의 대검", "order": 1},
            {"id": 6676, "name": "징수의 총", "order": 2},
            {"id": 3085, "name": "루난의 허리케인", "order": 3},
            {"id": 3036, "name": "도미닉 경의 인사", "order": 4},
            {"id": 3032, "name": "수은 탈출구", "order": 5},
            {"id": 3153, "name": "몰락한 왕의 검", "order": 6},
        ]
        directions = [
            {"id": "default", "label": "기본", "auto": True},
            {"id": "crit", "label": "치명타", "auto": False},
            {"id": "lethality", "label": "방관", "auto": False},
        ]
        alts = [
            {"id": 3156, "name": "맬모셔스의 아귀", "short": "럭스",
             "reason": "적 AP 위협이 커요 — 마법 방어", "axis": "ap_threat"},
            {"id": 3139, "name": "헤르메스의 시미터", "short": "제라스",
             "reason": "적 AP 위협이 커요 — 마법 방어", "axis": "ap_threat"},
        ]
        # compact slot ratio: 34px before → 24px now (smaller, but legible)
        self.assertLess(bar.SLOT, 28)
        self.assertGreaterEqual(bar.SLOT, 20)
        bar.set_build(items, 6, owned_ids=set(), directions=directions,
                      selected="default", auto="default", alternatives=alts)
        self.assertEqual((bar.width(), bar.height()), (bar._calc_size().width(), bar._calc_size().height()))
        # main 6 slots share one compact square size and start at the left padding
        m = bar._metrics()
        self.assertAlmostEqual(m["slot"], bar.SLOT, delta=0.01)
        slots = [bar._slot_rect(i) for i in range(6)]
        self.assertAlmostEqual(slots[0].left(), m["pad_x"], delta=0.01)
        self.assertLess(slots[0].left(), 10.0)
        for i in range(1, 6):
            self.assertAlmostEqual(slots[i].width(), slots[0].width(), delta=0.01)
            self.assertAlmostEqual(slots[i].left(), slots[i - 1].right() + bar.GAP, delta=0.01)
        # widening the window keeps the slots left-anchored and the same size
        x0 = slots[0].left()
        w0 = slots[0].width()
        bar.resize(bar.width() + 220, bar.height())
        self._pump()
        self.assertAlmostEqual(bar._slot_rect(0).left(), x0, delta=0.01)
        self.assertAlmostEqual(bar._slot_rect(0).width(), w0, delta=0.01)
        self.assertGreater(bar._slot_rect(5).right(), 0)
        self.assertLess(bar._slot_rect(5).right(), bar.width() - 200)
        # no direction buttons in the mini bar — only the large InGameView has them
        self.assertEqual(bar.direction_buttons_state(), [])
        # alternatives sit to the RIGHT of the main 6 slots with a visible gap
        alts_state = bar.alt_state()
        self.assertEqual([a["id"] for a in alts_state], [3156, 3139])
        for a in alts_state:
            self.assertGreater(a["icon_rect"].left(), bar._slot_rect(5).right() + bar.DIV_GAP)
            self.assertLessEqual(a["icon_rect"].right(), bar.width() + 0.01)
            self.assertNotIn("↑", a["short"])
            self.assertIn("적 AP 위협", a["reason"])
        self.assertEqual([a["short"] for a in alts_state], ["럭스", "제라스"])
        # reason labels are drawn beside the alt icons and the tooltip shows name + reason
        self.assertEqual(bar.tooltip_for_alt(0), "맬모셔스의 아귀 — 적 AP 위협이 커요 — 마법 방어")
        bar._update_hover(alts_state[0]["text_rect"].center())
        self.assertEqual(bar._hover_alt, 0)
        self.assertIn("적 AP 위협", bar._last_tooltip)
        # main slot hover stays name-only
        bar._update_hover(bar._slot_rect(1).center())
        self.assertEqual(bar._hover_item, 1)
        self.assertEqual(bar._last_tooltip, "징수의 총")
        # paints cleanly with the alt area
        pm = QPixmap(bar.width(), bar.height())
        pm.fill(Qt.transparent)
        bar.render(pm)
        self.assertGreater(pm.toImage().pixelColor(alts_state[0]["icon_rect"].center().toPoint()).alpha(), 0)
        # no alternatives → main-only, compact tight height, no 대안 area
        bar.set_build(items, 6, owned_ids=set(), directions=directions,
                      selected="default", auto="default", alternatives=[])
        self.assertEqual(bar.alt_state(), [])
        self.assertEqual(bar._calc_size().height(), bar.SLOT)
        self.assertEqual(bar._calc_size().width(), 6 * bar.SLOT + 5 * bar.GAP)
        bar.close()

    def test_item_bar_main_slots_stay_fixed_while_window_grows_and_shrinks_with_alts(self):
        bar = overlay.ItemBarWindow(None)
        self._wins.append(bar)
        items = [
            {"id": 3031 + i, "name": str(i), "order": i + 1} for i in range(6)
        ]
        alts = [
            {"id": 3156, "name": "맬모셔스의 아귀", "short": "럭스",
             "reason": "적 AP 위협이 커요 — 마법 방어", "axis": "ap_threat"},
            {"id": 3139, "name": "헤르메스의 시미터", "short": "제라스",
             "reason": "적 AP 위협이 커요 — 마법 방어", "axis": "ap_threat"},
        ]
        # no alternatives → exactly the tight 6-slot size
        bar.set_build(items, 6, owned_ids=set(), alternatives=[])
        tight = (bar.width(), bar.height())
        self.assertEqual(tight, (6 * bar.SLOT + 5 * bar.GAP, bar.SLOT))
        base_slots = [QRectF(bar._slot_rect(i)) for i in range(6)]

        # 1 alt → window grows to the right, height unchanged, 6 slots untouched
        bar.set_build(items, 6, owned_ids=set(), alternatives=alts[:1])
        self.assertGreater(bar.width(), tight[0])
        self.assertEqual(bar.height(), tight[1])
        self.assertEqual([QRectF(bar._slot_rect(i)) for i in range(6)], base_slots)
        one_alt_w = bar.width()

        # 2 alts → same width, height grows for the second alt row, 6 slots untouched
        bar.set_build(items, 6, owned_ids=set(), alternatives=alts)
        self.assertEqual(bar.width(), one_alt_w)
        self.assertGreater(bar.height(), tight[1])
        self.assertEqual([QRectF(bar._slot_rect(i)) for i in range(6)], base_slots)
        two_alt_size = (bar.width(), bar.height())

        # alts disappear → back to the exact 6-slot tight size, slots still identical
        bar.set_build(items, 6, owned_ids=set(), alternatives=[])
        self.assertEqual((bar.width(), bar.height()), tight)
        self.assertEqual([QRectF(bar._slot_rect(i)) for i in range(6)], base_slots)

        # near the right screen edge: window shifts left so 6 slots + alts stay on-screen
        bar._screen_geo = QRect(0, 0, 400, 300)
        bar.setGeometry(300, 250, tight[0], tight[1])
        bar.set_build(items, 6, owned_ids=set(), alternatives=alts)
        self.assertEqual((bar.width(), bar.height()), two_alt_size)
        self.assertLessEqual(bar.x() + bar.width(), 400)
        self.assertGreaterEqual(bar.x(), 0)
        self.assertLessEqual(bar.y() + bar.height(), 300)
        self.assertGreaterEqual(bar.y(), 0)
        self.assertEqual(bar._slot_rect(0).width(), base_slots[0].width())

        # a user-resized (scaled) bar also keeps the 6-slot icon size fixed:
        # alts grow the window instead of squeezing the main slots
        bar2 = overlay.ItemBarWindow(None)
        self._wins.append(bar2)
        bar2.set_build(items, 6, owned_ids=set(), alternatives=[])
        bar2.setGeometry(50, 400, 318, 48)
        bar2._user_resized = True
        slot_before = bar2._metrics()["slot"]
        self.assertGreater(slot_before, bar2.SLOT * 1.5)
        bar2.set_build(items, 6, owned_ids=set(), alternatives=alts)
        self.assertAlmostEqual(bar2._metrics()["slot"], slot_before, delta=0.01)
        self.assertGreater(bar2.width(), 318)
        bar2.set_build(items, 6, owned_ids=set(), alternatives=[])
        self.assertAlmostEqual(bar2._metrics()["slot"], slot_before, delta=0.01)
        self.assertLess(bar2.width(), 318)

    def test_control_window_content_reflows_when_resized(self):
        w = self._new_window(show=True)
        w.reset_all()
        w.jump_step("champion")
        self._pump()
        picker = w.champ_picker
        cols_narrow = picker._cols
        self.assertGreaterEqual(cols_narrow, 2)
        # widen the window → more portrait columns fit (fluid reflow, no clipping)
        w.resize(620, 760)
        self._pump()
        picker._relayout_grid(force=True)
        self._pump()
        cols_wide = picker._cols
        self.assertGreater(cols_wide, cols_narrow)
        r_last = picker.grid_host.geometry()
        # every grid cell stays inside the scroll content width
        self.assertLessEqual(r_last.width(), picker.scroll.viewport().width() + 2 * picker.CHAMP_CELL)
        # in-game view follows the width too and never exceeds the window
        picker.close_picker()
        w.in_game = True
        w._render_main_view()
        self._pump()
        self.assertTrue(w.ingame_view.isVisible())
        self.assertLessEqual(w.ingame_view.width(), w.width())
        self.assertGreater(w.ingame_view.width(), w.width() - 40)
        # back to the minimum size: still lays out without crashing or losing widgets
        w.resize(w.minimumWidth(), w.minimumHeight())
        self._pump()
        self.assertEqual(w.width(), w.minimumWidth())
        self.assertEqual(w.page_stack.count(), 2)        # single main view + ⚙ 설정
        self.assertTrue(picker.cells)
        pm = QPixmap(w.width(), w.height())
        pm.fill(Qt.transparent)
        w.render(pm)
        self.assertGreater(pm.toImage().pixelColor(w.width() // 2, w.height() // 3).alpha(), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
