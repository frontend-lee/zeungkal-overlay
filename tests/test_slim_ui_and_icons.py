# -*- coding: utf-8 -*-
"""Offscreen tests for the slim UI round:

  * page 1 exposes ONLY the 3 manual menus (조우자 / 챔피언 / 증강), the old
    `이미 고른 증강` section + `설정·도구` section + 랜덤 뽑기 are gone
  * selected-augment chips (individual remove + 전체 초기화) and the ONE unified
    search box live together inside the 증강 menu
  * tiny ⚙ button opens the hidden 설정 page (모니터 설정 + onnj.gg 최신 데이터
    가져오기) and closes it back to the previous page; `상점 세트 반영` is gone
    from the panel AND the tray menu
  * ControlWindow / ItemBarWindow minimum sizes: default width never clips the
    top-bar right buttons; drag-resize stops at the real content minimum
  * font sharpness: Malgun Gothic first, full hinting + quality antialiasing,
    integer pixel sizes, brighter dim text, pixel-aligned text rects
  * ChampionIconStore / ItemIconStore: ThreadPoolExecutor parallel downloads,
    permanent disk cache reuse (0 network calls on the 2nd run), validation

Run with:  QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import threading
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
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPoint, QRect, QRectF, Qt  # noqa: E402
    from PySide6.QtGui import QColor, QFont, QImage, QPixmap  # noqa: E402
    from PySide6.QtWidgets import (  # noqa: E402
        QApplication, QLabel, QLineEdit, QPushButton, QToolButton,
    )

    _QT_OK = True
    _QT_ERR = ""
except Exception as e:  # pragma: no cover - depends on environment
    _QT_OK = False
    _QT_ERR = str(e)


def _tiny_png_bytes(size: int = 8) -> bytes:
    """A real, decodable PNG (definitely >= 64 bytes)."""
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(QColor(80, 160, 240, 255))
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    return bytes(ba)


@unittest.skipUnless(_QT_OK, f"PySide6 not available: {_QT_ERR}")
class IconStoreParallelCacheTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.png = _tiny_png_bytes()
        assert cls.png[:8] == b"\x89PNG\r\n\x1a\n" and len(cls.png) >= 64

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self._stores = []

    def tearDown(self):
        for s in self._stores:
            try:
                s.stop()
            except Exception:
                pass
        self._tmp.cleanup()

    def _item_store(self, version="16.24.1"):
        st = overlay.ItemIconStore(self.dir, version)
        self._stores.append(st)
        return st

    def _champ_store(self, version="16.24.1"):
        st = overlay.ChampionIconStore(self.dir, version)
        self._stores.append(st)
        return st

    # -- 1. parallel downloads ------------------------------------------------
    def test_item_icons_download_in_parallel_and_cache_to_disk(self):
        lock = threading.Lock()
        active = [0]
        peak = [0]
        calls = []
        png = self.png

        def fake_get(url, timeout=0.0):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
                calls.append(url)
            time.sleep(0.06)
            with lock:
                active[0] -= 1
            return png

        st = self._item_store()
        self.assertGreaterEqual(st.MAX_WORKERS, 8)
        self.assertLessEqual(st.MAX_WORKERS, 12)
        ids = list(range(6001, 6013))   # 12 icons
        got = []
        st.updated.connect(lambda i: got.append(int(i)))
        with mock.patch.object(overlay, "_http_get_bytes", side_effect=fake_get):
            for i in ids:
                st.request(i)
            self.assertTrue(st.wait_idle(10.0), "parallel downloads did not finish")
        # 12 icons with a 60ms fake latency and 10 workers → clearly concurrent
        self.assertGreaterEqual(peak[0], 3, f"peak concurrency was only {peak[0]}")
        self.assertEqual(len(calls), len(ids))     # one request per icon, no retries
        for i in ids:
            path = self.dir / "item_icons" / f"{i}.png"
            self.assertTrue(path.is_file(), path)
            self.assertEqual(path.read_bytes(), png)
            pm = st.pixmap(i)
            self.assertIsNotNone(pm)
            self.assertFalse(pm.isNull())
        # memory cache: a second pixmap() call is served from RAM
        self.assertIs(st.pixmap(ids[0]), st.pixmap(ids[0]))

    def test_champion_icons_use_champion_urls_and_parallel_prefetch(self):
        calls = []
        png = self.png

        def fake_get(url, timeout=0.0):
            calls.append(url)
            time.sleep(0.03)
            return png

        st = self._champ_store()
        ids = ["Garen", "Lux", "Jinx", "Ahri", "Ezreal", "Sona"]
        with mock.patch.object(overlay, "_http_get_bytes", side_effect=fake_get):
            st.prefetch_all(ids)
            self.assertTrue(st.wait_idle(10.0))
        self.assertTrue(all("champion" in u and "ddragon" in u for u in calls))
        self.assertEqual(len(calls), 6)
        for cid in ids:
            self.assertTrue((self.dir / "champion_icons" / f"{cid}.png").is_file())
            self.assertIsNotNone(st.pixmap(cid))

    # -- 2. permanent disk cache: 2nd run makes ZERO network calls -----------
    def test_second_run_reads_disk_cache_with_zero_network_requests(self):
        png = self.png
        st = self._item_store()
        with mock.patch.object(overlay, "_http_get_bytes", return_value=png):
            for i in (3006, 3031, 3089):
                st.request(i)
            self.assertTrue(st.wait_idle(10.0))
        st.stop()

        # brand-new store instance on the same folder = app restart
        calls = []

        def no_net(url, timeout=0.0):
            calls.append(url)
            raise AssertionError("network must not be touched for cached icons")

        st2 = self._item_store()
        with mock.patch.object(overlay, "_http_get_bytes", side_effect=no_net):
            for i in (3006, 3031, 3089):
                pm = st2.pixmap(i)           # valid disk file → loaded immediately
                self.assertIsNotNone(pm)
                self.assertFalse(pm.isNull())
                st2.request(i)               # already valid on disk → no download
            st2.prefetch_all([3006, 3031, 3089])
            self.assertTrue(st2.wait_idle(2.0))
        self.assertEqual(calls, [], "cached icons triggered network requests")

    def test_prefetch_only_downloads_missing_icons(self):
        calls = []
        png = self.png

        def fake_get(url, timeout=0.0):
            calls.append(url)
            return png

        # pre-seed 4 of 10 icons on disk
        d = self.dir / "item_icons"
        d.mkdir(parents=True, exist_ok=True)
        for i in range(1001, 1005):
            (d / f"{i}.png").write_bytes(png)
        st = self._item_store()
        with mock.patch.object(overlay, "_http_get_bytes", side_effect=fake_get):
            st.prefetch_all(list(range(1001, 1011)))
            self.assertTrue(st.wait_idle(10.0))
        self.assertEqual(len(calls), 6)      # only the 6 missing ones
        for i in range(1001, 1011):
            self.assertTrue((d / f"{i}.png").is_file())

    # -- 3. validation: HTML / tiny / failed responses are never cached ------
    def test_rejects_html_and_tiny_responses_and_never_retries(self):
        calls = []

        def bad_get(url, timeout=0.0):
            calls.append(url)
            if "166" in url:
                return b"<html><body>404 not found</body></html>".ljust(200, b" ")
            if "167" in url:
                return b"\x89PNG\r\n\x1a\n" + b"\x00" * 10   # too tiny / broken
            return None

        st = self._item_store()
        with mock.patch.object(overlay, "_http_get_bytes", side_effect=bad_get):
            st.request(166)
            st.request(167)
            st.request(168)
            self.assertTrue(st.wait_idle(10.0))
            # requesting again later must NOT retry (failed set remembers)
            before = len(calls)
            st.request(166)
            st.request(167)
            st.request(168)
            self.assertTrue(st.wait_idle(2.0))
            self.assertEqual(len(calls), before)
        # two URL candidates (ddragon → onnj.gg) per icon, nothing saved for failures
        self.assertEqual(len(calls), 6)
        for i in (166, 167, 168):
            self.assertFalse((self.dir / "item_icons" / f"{i}.png").exists())
            self.assertIsNone(st.pixmap(i))

    def test_corrupt_existing_file_is_replaced_by_a_valid_download(self):
        d = self.dir / "item_icons"
        d.mkdir(parents=True, exist_ok=True)
        path = d / "2222.png"
        path.write_bytes(b"<html>broken cache</html>".ljust(120, b" "))
        st = self._item_store()
        self.assertIsNone(st.pixmap(2222))   # corrupt file is not trusted
        with mock.patch.object(overlay, "_http_get_bytes", return_value=self.png) as m:
            st.request(2222)
            self.assertTrue(st.wait_idle(10.0))
            self.assertEqual(m.call_count, 1)
        self.assertEqual(path.read_bytes(), self.png)
        self.assertIsNotNone(st.pixmap(2222))

    def test_image_validation_helper(self):
        self.assertTrue(overlay._looks_like_image(self.png))
        self.assertFalse(overlay._looks_like_image(None))
        self.assertFalse(overlay._looks_like_image(b""))
        self.assertFalse(overlay._looks_like_image(b"<html>" + b"x" * 200))
        self.assertFalse(overlay._looks_like_image(b"\x89PNG\r\n\x1a\n" + b"x" * 10))
        self.assertTrue(overlay._looks_like_image(b"\xff\xd8\xff" + b"x" * 100))


@unittest.skipUnless(_QT_OK, f"PySide6 not available: {_QT_ERR}")
@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class SlimUiRoundTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._app_dir_patch = mock.patch.object(overlay, "_app_dir", lambda: Path(cls._tmp.name))
        cls._app_dir_patch.start()
        cls._icon_patch = mock.patch.object(overlay.ItemIconStore, "request", lambda self, iid: None)
        cls._icon_patch.start()
        cls._champ_icon_patch = mock.patch.object(overlay.ChampionIconStore, "request", lambda self, cid: None)
        cls._champ_icon_patch.start()
        cls.app = QApplication.instance() or QApplication([])
        overlay._apply_app_font(cls.app)
        cls.app.setStyleSheet(overlay.QSS)
        cls.store = overlay.engine.DataStore.load()

    @classmethod
    def tearDownClass(cls):
        cls.app.processEvents()
        for p in (cls._champ_icon_patch, cls._icon_patch, cls._app_dir_patch):
            try:
                p.stop()
            except Exception:
                pass
        cls._tmp.cleanup()

    def setUp(self):
        sp = Path(self._tmp.name) / "data" / "settings.json"
        if sp.exists():
            sp.unlink()
        self._wins = []
        self.app.processEvents()

    def tearDown(self):
        for w in self._wins:
            try:
                w.close()
            except Exception:
                pass
        self._wins = []
        self._pump()

    def _pump(self, n: int = 4) -> None:
        for _ in range(n):
            self.app.processEvents()

    def _window(self, settings=None, show=True):
        w = overlay.ControlWindow(
            self.store, monitor=1, roi=None, start_manual=False,
            start_capture=False, start_live=False, settings=settings,
        )
        self._wins.append(w)
        if show:
            w.show_panel()
            self._pump()
        return w

    def _texts(self, w):
        out = []
        for cls in (QLabel, QPushButton, QToolButton):
            for x in w.findChildren(cls):
                out.append(x.text() or "")
                out.append(x.toolTip() or "")
        return out

    # -- page 1: only the 3 manual menus --------------------------------------
    def test_page1_only_three_manual_menus_and_no_removed_controls(self):
        w = self._window()
        panel = w.panel
        self.assertEqual(list(panel.step_chips.keys()), ["encounter", "champion", "offers"])
        self.assertEqual([c.text() for c in panel.step_chips.values()], ["조우자", "챔피언", "증강"])
        # every removed control is really gone from the widget tree & attributes
        for gone in ("setup_quickpick", "monitor_combo", "btn_item_bar", "btn_capture",
                     "btn_click", "btn_push", "setup_status"):
            if gone == "monitor_combo":
                continue   # moved to the hidden 설정 page (checked below)
            self.assertFalse(hasattr(w, gone), gone)
        for gone in ("random_btn", "quick_have", "page_have", "have_btn_offers"):
            self.assertFalse(hasattr(panel, gone), gone)
        texts = self._texts(w)
        joined = "\n".join(texts)
        for banned in ("아이템 바 F6", "캡처 F8", "통과 F9", "상점 세트 반영",
                       "상점 세트 지금 반영", "랜덤 뽑기", "설정 · 도구", "이미 고른 증강"):
            self.assertNotIn(banned, joined, banned)
        # the plain `동기화` label is gone too (renamed and moved to 설정)
        self.assertNotIn("동기화", [t.strip() for t in texts])
        # no toggle buttons / hotkeys remain for item bar / capture / click-through
        for fn in ("toggle_item_bar", "toggle_capture", "toggle_click_through"):
            self.assertFalse(hasattr(w, fn), fn)
        hot = {v[0] for v in overlay.HOTKEY_DEFS.values()}
        self.assertNotIn("F6", hot)
        self.assertNotIn("F8", hot)
        self.assertNotIn("F9", hot)
        # page 1 (초기 세팅) only has the manual panel + recommendation strip
        from PySide6.QtWidgets import QComboBox
        setup_page = w.page_stack.widget(0)
        inner = setup_page.widget()
        self.assertIsNotNone(inner.findChild(overlay.ManualPanel))
        self.assertEqual(inner.findChildren(QComboBox), [])   # monitor combo moved to 설정

    # -- 증강 menu: chips + clear + ONE search --------------------------------
    def test_augment_menu_has_pick_chips_clear_and_single_search(self):
        w = self._window()
        w.choose_encounter("none")
        w.choose_champion("Garen")
        self._pump()
        panel = w.panel
        self.assertEqual(panel.stack.currentIndex(), panel.page_index["offers"])
        page = panel.page_offers
        self.assertEqual(len(page.findChildren(QLineEdit)), 1)   # exactly ONE search box
        from PySide6.QtWidgets import QWidget
        self.assertIs(page.findChild(QLineEdit), panel.aug_search)
        self.assertIsNotNone(panel.btn_clear_picks)
        self.assertEqual(panel.btn_clear_picks.text(), "전체 초기화")
        self.assertIsNotNone(panel.pick_chips_host)
        self.assertTrue(any(c is panel.pick_chips_host for c in page.findChildren(QWidget)))
        # add an augment directly to picks → chip appears with ✕ and can be removed
        pool = w.store.pool_for_rarity(2)
        a1, a2 = int(pool[0]), int(pool[1])
        w.add_pick(a1, notify=False)
        self._pump()
        self.assertEqual(len(panel.pick_chip_buttons), 1)
        self.assertIn("✕", panel.pick_chip_buttons[0].text())
        self.assertIn(w.store.augment_name(a1), panel.pick_chip_buttons[0].text())
        panel.pick_chip_buttons[0].click()
        self._pump()
        self.assertEqual(w.state["picks"], [])
        w.add_pick(a1, notify=False)
        w.add_pick(a2, notify=False)
        self._pump()
        self.assertEqual(len(panel.pick_chip_buttons), 2)
        panel.btn_clear_picks.click()
        self._pump()
        self.assertEqual(w.state["picks"], [])
        # unified search: crosses rarities, max 10 results
        panel.aug_search.setText("의")
        self._pump()
        self.assertTrue(1 <= len(panel.aug_results) <= 10)
        self.assertLessEqual(len(panel.aug_result_buttons), 10)
        self.assertGreaterEqual(len({int(r["rarity"]) for r in panel.aug_results}), 2)
        w.toast.finish_now()

    # -- hidden 설정 page + ⚙ toggle ------------------------------------------
    def test_settings_page_hidden_by_default_and_toggled_by_small_button(self):
        w = self._window()
        self.assertEqual(w.page_stack.count(), 3)
        self.assertEqual(w.current_page, 0)
        self.assertFalse(w.btn_settings.isChecked())
        self.assertEqual(w.btn_settings.toolTip(), "설정")
        self.assertEqual(w.btn_settings.text(), "⚙")
        # settings widgets live on page 2, which is NOT the current page
        self.assertIsNot(w.page_stack.currentWidget(), w.page_stack.widget(2))
        self.assertFalse(w.btn_sync.isVisible())
        self.assertFalse(w.monitor_combo.isVisible())
        # the settings page holds exactly: monitor setting + onnj.gg latest data
        self.assertEqual(w.btn_sync.text(), "onnj.gg 최신 데이터 가져오기")
        settings_page = w.page_stack.widget(2).widget()
        self.assertIsNotNone(settings_page.findChild(type(w.monitor_combo)))
        self.assertIn(w.monitor_combo, settings_page.findChildren(type(w.monitor_combo)))
        self.assertIn(w.btn_sync, settings_page.findChildren(QPushButton))
        labels = [l.text() for l in settings_page.findChildren(QLabel)]
        self.assertIn("모니터 설정", labels)
        # click ⚙ → 설정 page visible; click again → back to 초기 세팅
        w.btn_settings.click()
        self._pump()
        self.assertEqual(w.current_page, 2)
        self.assertEqual(w.page_stack.currentIndex(), 2)
        self.assertTrue(w.btn_settings.isChecked())
        self.assertTrue(w.btn_sync.isVisible())
        self.assertTrue(w.monitor_combo.isVisible())
        w.btn_settings.click()
        self._pump()
        self.assertEqual(w.current_page, 0)
        self.assertEqual(w.page_stack.currentIndex(), 0)
        self.assertFalse(w.btn_settings.isChecked())
        self.assertFalse(w.btn_sync.isVisible())
        # from the 인게임 뷰 tab it returns there as well
        w.show_page(1)
        self._pump()
        w.btn_settings.click()
        self._pump()
        self.assertEqual(w.current_page, 2)
        w.btn_settings.click()
        self._pump()
        self.assertEqual(w.current_page, 1)
        # back button on the settings page also closes it
        w.show_page(0)
        w.toggle_settings(True)
        w.btn_settings_back.click()
        self._pump()
        self.assertEqual(w.current_page, 0)

    def test_no_shop_set_push_anywhere_and_tray_menu_is_minimal(self):
        w = self._window()
        self.assertFalse(hasattr(w, "btn_push"))
        # build a real QMenu through the tray setup (tray availability faked offscreen)
        from PySide6.QtWidgets import QSystemTrayIcon
        with mock.patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=True):
            w._setup_tray()
        try:
            self.assertIsNotNone(w._tray_menu)
            actions = [a.text() for a in w._tray_menu.actions() if a.text()]
            joined = "\n".join(actions)
            self.assertNotIn("상점 세트", joined)
            self.assertNotIn("상점 세트 지금 반영", actions)
            self.assertNotIn("아이템 바", joined)
            self.assertNotIn("클릭 통과", joined)
            self.assertIn("onnj.gg 최신 데이터 가져오기", actions)
            self.assertIn("이번 판 초기화 (F10)", actions)
            self.assertIn("종료 (Ctrl+Q)", actions)
            self.assertTrue(any("제어 패널" in a for a in actions))
        finally:
            if getattr(w, "tray", None) is not None:
                w.tray.hide()

    # -- font sharpness -------------------------------------------------------
    def test_font_settings_are_crisp(self):
        f = overlay._ui_font(11, True)
        self.assertEqual(f.pixelSize(), 11)
        self.assertEqual(f.families()[0], "Malgun Gothic")
        self.assertIn("맑은 고딕", f.families())
        self.assertEqual(f.hintingPreference(), QFont.HintingPreference.PreferFullHinting)
        self.assertTrue(bool(f.styleStrategy() & QFont.StyleStrategy.PreferAntialias))
        self.assertTrue(bool(f.styleStrategy() & QFont.StyleStrategy.PreferQuality))
        self.assertEqual(f.weight(), QFont.Weight.Bold)
        # non-bold = Medium (not thin) so small dark-background labels stay readable
        f2 = overlay._ui_font(10, False)
        self.assertEqual(f2.pixelSize(), 10)
        self.assertEqual(f2.weight(), QFont.Weight.Medium)
        # fractional px gets rounded to an integer pixel size
        self.assertEqual(overlay._ui_font(10.4, False).pixelSize(), 10)
        self.assertEqual(overlay._ui_font(10.6, False).pixelSize(), 11)
        # app-wide font helper applies the same quality settings
        app_f = overlay._app_font()
        self.assertEqual(app_f.families()[0], "Malgun Gothic")
        self.assertEqual(app_f.hintingPreference(), QFont.HintingPreference.PreferFullHinting)
        overlay._apply_app_font(self.app)
        self.assertEqual(self.app.font().families()[0], "Malgun Gothic")
        self.assertEqual(self.app.font().hintingPreference(), QFont.HintingPreference.PreferFullHinting)
        # high-dpi rounding policy API is present & callable without an app crash
        try:
            overlay._configure_high_dpi()
        except Exception as e:  # pragma: no cover
            self.fail(f"_configure_high_dpi raised: {e}")

    def test_qss_has_integer_sizes_and_readable_dim_colors(self):
        qss = overlay.QSS
        # no fractional font sizes
        self.assertEqual(re.findall(r"font-size\s*:\s*\d+\.\d+px", qss), [])
        sizes = [float(x) for x in re.findall(r"font-size\s*:\s*(\d+(?:\.\d+)?)px", qss)]
        self.assertTrue(sizes)
        self.assertGreaterEqual(min(sizes), 10.0)       # nothing below 10px any more
        # dark dim greys were brightened for contrast on the navy glass
        for old_dim in ("#64748b", "#7e87a0", "#8a93ab", "#8f98b0", "#9aa4bd"):
            self.assertNotIn(old_dim, qss)
        self.assertIn("Malgun Gothic", qss)
        self.assertIn("font-weight: 500", qss)

    def test_aligned_rect_helper_snaps_to_whole_pixels(self):
        r = overlay._aligned(QRectF(1.4, 2.6, 10.2, 4.1))
        self.assertIsInstance(r, QRect)
        self.assertLessEqual(r.left(), 1.4)
        self.assertLessEqual(r.top(), 2.6)
        self.assertGreaterEqual(r.right() + 1, 1.4 + 10.2)
        self.assertGreaterEqual(r.bottom() + 1, 2.6 + 4.1)
        self.assertTrue(all(isinstance(v, int) for v in (r.x(), r.y(), r.width(), r.height())))
        # painters still render cleanly with the snapped text rects
        bar = overlay.ItemBarWindow(None)
        self._wins.append(bar)
        items = [
            {"id": 6631, "name": "발걸음 분쇄기", "owned": True},
            {"id": 3031, "name": "무한의 대검", "order": 1},
            {"id": 6676, "name": "징수의 총", "order": 2},
        ]
        directions = [
            {"id": "default", "label": "기본", "auto": True},
            {"id": "tank", "label": "탱커", "auto": False},
        ]
        bar.set_build(items, 4, owned_ids={6631}, directions=directions,
                      selected="default", auto="default")
        bar.show()
        self._pump()
        pm = QPixmap(bar.width(), bar.height())
        pm.fill(Qt.transparent)
        bar.render(pm)
        self.assertGreater(pm.toImage().pixelColor(bar.width() // 2, bar.height() // 2).alpha(), 0)
        toast = overlay.ToastWindow()
        self._wins.append(toast)
        toast.show_message("✓ 증강 인식됨: 테스트 (현재 1개)", kind="pick", duration_ms=500)
        self._pump()
        pm2 = QPixmap(toast.width(), toast.height())
        pm2.fill(Qt.transparent)
        toast.render(pm2)
        self.assertGreater(pm2.toImage().pixelColor(toast.width() // 2, toast.height() // 2).alpha(), 0)

    # -- minimum size / no right-side clipping --------------------------------
    def test_control_window_default_width_never_clips_top_bar_buttons(self):
        w = self._window()
        bar = w.top_bar
        buttons = bar.findChildren(QPushButton)
        self.assertEqual([b.text() for b in buttons], ["초기 세팅", "인게임 뷰", "⚙", "—", "✕"])
        # default width leaves room: >= header hint + margins, >= minimumSizeHint
        self.assertGreaterEqual(w.width(), w.minimumWidth())
        self.assertGreaterEqual(w.width(), bar.sizeHint().width() + (w.width() - bar.width()))
        self.assertGreaterEqual(w.width(), w.minimumSizeHint().width())
        self.assertGreaterEqual(w.width(), w.minimumWidth() + 20)   # Windows font slack
        self.assertLessEqual(w.width(), 340)                        # still a compact panel
        bar_right = bar.rect().right()
        for b in buttons:
            g = b.geometry()
            # every top-bar button is fully inside the bar (zero clipping on the right)
            self.assertLessEqual(g.right(), bar_right, f"{b.text()} clipped: {g.getRect()} vs {bar.rect().getRect()}")
            self.assertGreaterEqual(g.width(), min(b.sizeHint().width(), 26), b.text())
            self.assertTrue(b.isVisible())
        # the ⚙ button is at least as wide as its own glyph hint (never squeezes to 24)
        gear = w.btn_settings
        self.assertGreaterEqual(gear.geometry().width(), gear.sizeHint().width())
        # forcing a tiny resize cannot go below the measured minimum
        w.resize(80, 80)
        self._pump()
        self.assertEqual(w.width(), w.minimumWidth())
        self.assertEqual(w.height(), w.minimumHeight())
        self.assertGreaterEqual(w.minimumWidth(), 232)
        self.assertGreaterEqual(w.minimumHeight(), 300)

    def test_saved_narrow_control_rect_is_restored_to_new_min_size(self):
        w = self._window(settings={"control_rect": {"x": 5, "y": 5, "w": 180, "h": 150}})
        self.assertGreaterEqual(w.width(), w.minimumWidth())
        self.assertGreaterEqual(w.height(), w.minimumHeight())
        self.assertEqual((w.x(), w.y()), (5, 5))

    def test_item_bar_min_size_keeps_buttons_and_slots_intact(self):
        bar = overlay.ItemBarWindow(None)
        self._wins.append(bar)
        directions = [
            {"id": "default", "label": "기본", "auto": True},
            {"id": "tank", "label": "탱커", "auto": False},
            {"id": "hp", "label": "높은체력대응", "auto": False},
            {"id": "shield", "label": "보호막대응", "auto": False},
            {"id": "burst", "label": "순간폭딜", "auto": False},
        ]
        items = [
            {"id": 6631, "name": "발걸음 분쇄기", "owned": True},
            {"id": 3046, "name": "유령 무희", "owned": True},
            {"id": 3036, "name": "도미닉 경의 인사", "order": 1},
            {"id": 3031, "name": "무한의 대검", "order": 2},
            {"id": 6676, "name": "징수의 총", "order": 3},
            {"id": 3083, "name": "경계의 와드", "order": 4},
        ]
        bar.set_build(items, 4, owned_ids={6631, 3046}, directions=directions,
                      selected="default", auto="default")
        design = bar._calc_size()
        self.assertEqual((bar.width(), bar.height()), (design.width(), design.height()))
        self.assertGreaterEqual(bar.minimumWidth(), int(design.width() * bar.MIN_SCALE) - 1)
        self.assertGreaterEqual(bar.minimumHeight(), int(design.height() * bar.MIN_SCALE) - 1)
        # user tries to drag the corner far below the minimum → stops at the minimum
        bar._begin_edge_resize(Qt.RightEdge | Qt.BottomEdge,
                               QPoint(bar.x() + bar.width(), bar.y() + bar.height()))
        bar._apply_edge_resize(QPoint(bar.x() - 2000, bar.y() - 2000))
        self.assertEqual((bar.width(), bar.height()), (bar.minimumWidth(), bar.minimumHeight()))
        self.assertGreaterEqual(bar.minimumWidth(), 120)   # compact 6 slots + paddings at 75%
        self.assertGreaterEqual(bar.minimumHeight(), 40)   # button row + slot row at 75%
        # at the minimum size nothing overflows the window
        for b in bar.direction_buttons_state():
            r = b["rect"]
            self.assertGreaterEqual(r.left(), 0.0)
            self.assertLessEqual(r.right(), bar.width() + 0.01)
            self.assertGreater(r.width(), 20.0)
            # label still fits inside its button
            fm = overlay.QFontMetrics(bar._button_font())
            self.assertGreaterEqual(r.width(), fm.horizontalAdvance(b["label"]) - 0.5)
        for i in range(6):
            r = bar._slot_rect(i)
            self.assertGreaterEqual(r.left(), 0.0)
            self.assertLessEqual(r.right(), bar.width() + 0.01)
            self.assertLessEqual(r.bottom(), bar.height() + 0.01)
            self.assertGreater(r.width(), 10.0)
        # a plain resize() below the minimum is ignored/clamped by Qt
        bar.resize(10, 10)
        self.assertGreaterEqual(bar.width(), bar.minimumWidth())
        self.assertGreaterEqual(bar.height(), bar.minimumHeight())
        bar.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
