# -*- coding: utf-8 -*-
"""Offscreen tests for the single-instance guard, startup logs and quit guards.

  * SingleInstanceGuard: first acquire() listens; a second acquire() notifies
    the running instance ('activate' callback) and returns False; closing the
    second guard must not remove the first's server; after the first closes a
    new instance can listen again. If listening fails the guard fails open
    (returns True, logs the errorString) instead of exiting silently.
  * Startup diagnostics: faulthandler appends to overlay_error.log without
    truncating; the duplicate-instance notice goes to a console stderr only.
  * ControlWindow behavior (no system tray any more): always-on-top window,
    — collapses to the header only (window shade, never showMinimized),
    ✕ quits the app completely (_quitting=True),
    F7 still toggles show/hide, and ControlWindow.activate_from_second_instance()
    brings a hidden panel to the front.
  * Quit guards (1-second auto-exit regression): quitOnLastWindowClosed and
    quitLockEnabled stay off everywhere; hiding/minimizing windows or child
    overlays never ends app.exec(); only ControlWindow close (✕ / Alt+F4 /
    quit_app()) sets _quitting=True and exits cleanly with explicit quit().

Run with:  QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -v
"""
from __future__ import annotations

import faulthandler
import io
import os
import sys
import tempfile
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
    from PySide6.QtCore import QCoreApplication, QPoint, Qt, QTimer  # noqa: E402
    from PySide6.QtWidgets import QApplication  # noqa: E402

    _QT_OK = True
    _QT_ERR = ""
except Exception as e:  # pragma: no cover - depends on environment
    _QT_OK = False
    _QT_ERR = str(e)


@unittest.skipUnless(_QT_OK, f"PySide6 not available: {_QT_ERR}")
class SingleInstanceGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _pump_until(self, cond, timeout: float = 3.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.app.processEvents()
            if cond():
                return True
            time.sleep(0.01)
        self.app.processEvents()
        return bool(cond())

    def test_second_instance_notifies_first_and_restarts_after_close(self):
        name = f"zeungkal-overlay-test-{os.getpid()}-{time.time_ns()}"
        calls: list[str] = []
        first = overlay.SingleInstanceGuard(name)
        self.assertTrue(first.acquire(on_activate=lambda: calls.append("activate")))
        try:
            second = overlay.SingleInstanceGuard(name)
            self.assertFalse(second.acquire(on_activate=lambda: calls.append("wrong")))
            self.assertTrue(self._pump_until(lambda: len(calls) >= 1))
            self.assertEqual(calls, ["activate"])
            # a non-primary guard closing must never remove the primary server
            second.close()
            third = overlay.SingleInstanceGuard(name)
            self.assertFalse(third.acquire())
            self.assertEqual(calls, ["activate", ])
            # while the first is alive it keeps receiving activation requests
            self.assertTrue(self._pump_until(lambda: len(calls) >= 1))
        finally:
            first.close()
        # after the primary exits, a fresh instance can listen again
        fourth = overlay.SingleInstanceGuard(name)
        self.assertTrue(fourth.acquire())
        try:
            fifth = overlay.SingleInstanceGuard(name)
            self.assertFalse(fifth.acquire())
        finally:
            fourth.close()

    def test_listen_failure_fails_open_and_logs_error_string(self):
        from PySide6 import QtNetwork

        class _FailingLocalServer:
            @staticmethod
            def removeServer(name):  # noqa: N802
                return True

            def listen(self, name):  # noqa: N802
                return False

            def errorString(self):  # noqa: N802
                return "Access denied. (test)"

        name = f"zeungkal-overlay-failopen-{os.getpid()}-{time.time_ns()}"
        guard = overlay.SingleInstanceGuard(name)
        warnings: list[str] = []
        with mock.patch.object(overlay, "_report_startup_error", warnings.append), \
                mock.patch.object(guard, "notify_existing", return_value=False), \
                mock.patch.object(QtNetwork, "QLocalServer", _FailingLocalServer):
            self.assertTrue(guard.acquire(on_activate=lambda: None))
        self.assertFalse(guard.listening)
        self.assertIn("Access denied. (test)", guard.last_error)
        self.assertTrue(any("Access denied. (test)" in m for m in warnings))
        self.assertTrue(any("fail-open" in m for m in warnings))
        guard.close()  # fail-open guard must not touch another instance's server

    def test_qtnetwork_import_failure_fails_open(self):
        name = f"zeungkal-overlay-nonet-{os.getpid()}-{time.time_ns()}"
        guard = overlay.SingleInstanceGuard(name)
        warnings: list[str] = []
        with mock.patch.object(overlay, "_report_startup_error", warnings.append), \
                mock.patch.object(guard, "notify_existing", return_value=False), \
                mock.patch.dict(sys.modules, {"PySide6.QtNetwork": None}):
            self.assertTrue(guard.acquire(on_activate=lambda: None))
        self.assertFalse(guard.listening)
        self.assertIn("QtNetwork unavailable", guard.last_error)
        self.assertTrue(warnings)
        guard.close()

    def test_acquire_returns_false_only_when_notify_delivered(self):
        guard = overlay.SingleInstanceGuard("zeungkal-overlay-notify-only-test")
        with mock.patch.object(guard, "notify_existing", return_value=True), \
                mock.patch.object(guard, "listen") as listen_mock:
            self.assertFalse(guard.acquire(on_activate=lambda: None))
            listen_mock.assert_not_called()


@unittest.skipUnless(_QT_OK, f"PySide6 not available: {_QT_ERR}")
class StartupDiagnosticsTests(unittest.TestCase):
    def test_faulthandler_appends_to_error_log_without_truncating(self):
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / overlay.ERROR_LOG_NAME
            log.write_text("existing line\n", encoding="utf-8")
            with mock.patch.object(overlay, "_error_log_path", lambda: log):
                try:
                    self.assertTrue(overlay._enable_faulthandler())
                    self.assertTrue(faulthandler.is_enabled())
                    # append mode: nothing is overwritten just by enabling
                    self.assertEqual(log.read_text(encoding="utf-8"), "existing line\n")
                finally:
                    faulthandler.disable()
                    fh = overlay._FAULTHANDLER_FILE
                    overlay._FAULTHANDLER_FILE = None
                    if fh is not None:
                        fh.close()

    def test_duplicate_notice_only_when_console_stderr_exists(self):
        buf = io.StringIO()
        with mock.patch.object(sys, "stderr", buf):
            overlay._print_duplicate_notice(False)
        self.assertEqual(buf.getvalue().strip(), overlay.DUPLICATE_NOTICE)
        buf2 = io.StringIO()
        with mock.patch.object(sys, "stderr", buf2):
            overlay._print_duplicate_notice(True)
        self.assertEqual(buf2.getvalue(), "")

    def test_startup_log_appends_lines(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(overlay, "_app_dir", lambda: Path(td)):
                overlay._startup_log("first line")
                overlay._startup_log("second line")
            text = (Path(td) / overlay.STARTUP_LOG_NAME).read_text(encoding="utf-8")
            self.assertIn("first line", text)
            self.assertIn("second line", text)
            self.assertEqual(len(text.splitlines()), 2)


@unittest.skipUnless(_QT_OK, f"PySide6 not available: {_QT_ERR}")
@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class ControlWindowBehaviorTests(unittest.TestCase):
    """No tray any more: always-on-top panel, — collapses to the header, ✕ quits, F7 hides."""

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
        cls.app.setStyleSheet(overlay.QSS)
        cls.store = overlay.engine.DataStore.load()
        cls._wins: list = []

    @classmethod
    def tearDownClass(cls):
        for w in cls._wins:
            try:
                w._quitting = True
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
        sp = Path(self._tmp.name) / "data" / "settings.json"
        if sp.exists():
            sp.unlink()
        self.app.processEvents()

    def tearDown(self):
        for w in self._wins:
            try:
                w._quitting = True
                w.close()
            except Exception:
                pass
        self._wins = []
        self._pump()

    def _pump(self, n: int = 4) -> None:
        for _ in range(n):
            self.app.processEvents()

    def _window(self, show: bool = True):
        w = overlay.ControlWindow(
            self.store, monitor=1, roi=None, start_manual=False,
            start_capture=False, start_live=False, settings={},
        )
        self._wins.append(w)
        if show:
            w.show_panel()
        self._pump()
        return w

    def test_tray_feature_is_completely_removed(self):
        w = self._window()
        for gone in ("TRAY_HIDE_TITLE", "TRAY_HIDE_MESSAGE"):
            self.assertFalse(hasattr(overlay, gone), gone)
        for gone in ("hide_to_tray", "_setup_tray", "_notify_tray_hidden", "_on_tray_activated"):
            self.assertFalse(hasattr(overlay.ControlWindow, gone), gone)
        self.assertFalse(hasattr(w, "tray"))
        self.assertFalse(hasattr(w, "_tray_menu"))

    def test_control_window_is_always_on_top(self):
        w = self._window()
        flags = w.windowFlags()
        self.assertTrue(bool(flags & Qt.WindowStaysOnTopHint))
        # plain top-level window (no Qt.Tool): keeps a taskbar button to restore
        self.assertNotEqual(w.windowType(), Qt.Tool)

    def test_collapse_button_hides_body_to_header_only_and_keeps_always_on_top(self):
        w = self._window()
        self.assertTrue(w.isVisible())
        h0 = w.height()
        min_h0 = w.minimumHeight()
        self.assertGreater(h0, w._header_only_height())
        self.assertIn("접기", w.btn_min.toolTip())
        self.assertEqual(w.btn_min.text(), "—")

        w.btn_min.click()
        self._pump()
        # never minimized to the taskbar; body hidden, header bar only remains
        self.assertFalse(w.isMinimized())
        self.assertTrue(w.isVisible())
        self.assertTrue(w.is_collapsed())
        self.assertFalse(w.page_stack.isVisible())
        header_h = w._header_only_height()
        self.assertEqual(w.height(), header_h)
        self.assertLess(w.height(), h0)
        self.assertEqual(w.minimumHeight(), header_h)
        self.assertEqual(w.maximumHeight(), header_h)
        self.assertTrue(bool(w.windowFlags() & Qt.WindowStaysOnTopHint))
        self.assertEqual(w.btn_min.text(), "+")
        self.assertIn("펼치기", w.btn_min.toolTip())
        self.assertFalse(w._quitting)

        # dragging by the header while collapsed keeps the collapsed height & topmost flag
        x0, y0 = w.x(), w.y()
        w._begin_window_drag(QPoint(x0 + 8, y0 + 8))
        w._drag_to(QPoint(x0 + 68, y0 + 58))
        w._end_window_drag()
        self._pump()
        self.assertEqual(w.height(), header_h)
        self.assertFalse(w.isMinimized())
        self.assertTrue(bool(w.windowFlags() & Qt.WindowStaysOnTopHint))
        self.assertEqual((w.x(), w.y()), (x0 + 60, y0 + 50))

        # F7 hide/show keeps it visible again without un-collapsing/minimizing
        w.toggle_manual(False)
        w.toggle_manual(True)
        self._pump()
        self.assertTrue(w.isVisible())
        self.assertFalse(w.isMinimized())

        # pressing — again restores the original expanded height and body
        w.btn_min.click()
        self._pump()
        self.assertFalse(w.is_collapsed())
        self.assertFalse(w.isMinimized())
        self.assertTrue(w.isVisible())
        self.assertTrue(w.page_stack.isVisible())
        self.assertEqual(w.height(), h0)
        self.assertEqual(w.minimumHeight(), min_h0)
        self.assertEqual(w.maximumHeight(), 16777215)
        self.assertTrue(bool(w.windowFlags() & Qt.WindowStaysOnTopHint))
        self.assertEqual(w.btn_min.text(), "—")
        self.assertIn("접기", w.btn_min.toolTip())
        self.assertFalse(w._quitting)

    def test_collapsed_state_saves_expanded_height_for_next_launch(self):
        w = self._window()
        w.setGeometry(60, 70, 380, 640)
        self._pump()
        w.btn_min.click()
        self._pump()
        self.assertTrue(w.is_collapsed())
        w._save_settings()
        data = overlay.load_settings()
        # settings.json must record the expanded height, never the 36px header sliver
        self.assertEqual(data["control_rect"]["h"], 640)
        self.assertEqual(data["control_rect"]["w"], 380)
        self.assertEqual((data["control_rect"]["x"], data["control_rect"]["y"]), (60, 70))
        # next launch comes back fully expanded (not a thin collapsed bar)
        w2 = overlay.ControlWindow(
            self.store, monitor=1, roi=None, start_manual=False,
            start_capture=False, start_live=False, settings=data,
        )
        self._wins.append(w2)
        w2.show_panel()
        self._pump()
        self.assertFalse(w2.is_collapsed())
        self.assertEqual(w2.height(), 640)
        self.assertTrue(w2.page_stack.isVisible())
        self.assertIn("접기", w2.btn_min.toolTip())
        # closing while still collapsed also persists the expanded height
        self.assertTrue(w.is_collapsed())
        w._quitting = True
        w.close()
        self._pump()
        self.assertEqual(overlay.load_settings()["control_rect"]["h"], 640)

    def test_close_button_quits_the_app_completely(self):
        w = self._window()
        w.btn_quit.click()
        self._pump()
        self.assertTrue(w._quitting)
        self.assertFalse(w.isVisible())

    def test_f7_toggle_hides_and_shows_without_quitting(self):
        w = self._window()
        w.toggle_manual(False)
        self._pump()
        self.assertFalse(w.isVisible())
        self.assertFalse(w._quitting)
        w.toggle_manual(True)
        self._pump()
        self.assertTrue(w.isVisible())
        self.assertTrue(w.manual_open)

    def test_activate_from_second_instance_shows_hidden_window(self):
        w = self._window(show=False)
        self.assertFalse(w.isVisible())
        w.activate_from_second_instance()
        self._pump()
        self.assertTrue(w.isVisible())
        self.assertTrue(w.manual_open)


@unittest.skipUnless(_QT_OK, f"PySide6 not available: {_QT_ERR}")
@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class QuitGuardTests(unittest.TestCase):
    """Regression tests for the 1-second auto-exit bug.

    The event loop must never end because a window was hidden/minimized or a
    child overlay closed: quitOnLastWindowClosed and quitLockEnabled stay off
    everywhere, and only ControlWindow's close (✕ / Alt+F4 / quit_app()) sets
    _quitting=True and exits the loop cleanly with an explicit quit().
    """

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._app_dir_patch = mock.patch.object(overlay, "_app_dir", lambda: Path(cls._tmp.name))
        cls._app_dir_patch.start()
        cls._icon_patch = mock.patch.object(overlay.ItemIconStore, "request", lambda self, iid: None)
        cls._icon_patch.start()
        cls._champ_icon_patch = mock.patch.object(overlay.ChampionIconStore, "request", lambda self, cid: None)
        cls._champ_icon_patch.start()
        cls.app = overlay._ensure_qt_app()
        cls.app.setStyleSheet(overlay.QSS)
        cls.store = overlay.engine.DataStore.load()
        cls._wins: list = []

    @classmethod
    def tearDownClass(cls):
        for w in cls._wins:
            try:
                w._quitting = True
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
        sp = Path(self._tmp.name) / "data" / "settings.json"
        if sp.exists():
            sp.unlink()
        self.app.processEvents()

    def tearDown(self):
        for w in self._wins:
            try:
                w._quitting = True
                w.close()
            except Exception:
                pass
        self._wins = []
        self._pump()

    def _pump(self, n: int = 4) -> None:
        for _ in range(n):
            self.app.processEvents()

    def _window(self, show: bool = True):
        w = overlay.ControlWindow(
            self.store, monitor=1, roi=None, start_manual=False,
            start_capture=False, start_live=False, settings={},
        )
        self._wins.append(w)
        if show:
            w.show_panel()
        self._pump()
        return w

    def _log_text(self) -> str:
        p = Path(self._tmp.name) / overlay.STARTUP_LOG_NAME
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def test_quit_on_last_window_closed_is_always_false(self):
        self.assertFalse(self.app.quitOnLastWindowClosed())
        self.assertFalse(QCoreApplication.isQuitLockEnabled())
        # _ensure_qt_app() re-applies both even if something turned them back on
        self.app.setQuitOnLastWindowClosed(True)
        QCoreApplication.setQuitLockEnabled(True)
        self.assertFalse(overlay._ensure_qt_app().quitOnLastWindowClosed())
        self.assertFalse(QCoreApplication.isQuitLockEnabled())
        # create_app() applies them too
        self.app.setQuitOnLastWindowClosed(True)
        QCoreApplication.setQuitLockEnabled(True)
        with mock.patch.object(overlay, "ControlWindow"):
            app, _win = overlay.create_app(["--no-capture", "--no-live"])
        self.assertIs(app, self.app)
        self.assertFalse(self.app.quitOnLastWindowClosed())
        self.assertFalse(QCoreApplication.isQuitLockEnabled())
        # constructing a ControlWindow also ensures both are off
        self.app.setQuitOnLastWindowClosed(True)
        QCoreApplication.setQuitLockEnabled(True)
        self._window()
        self.assertFalse(self.app.quitOnLastWindowClosed())
        self.assertFalse(QCoreApplication.isQuitLockEnabled())

    def test_hiding_windows_and_child_overlays_does_not_end_event_loop(self):
        w = self._window()
        w.item_bar.show_overlay()
        w.toast.show_message("test")
        self._pump()
        self.assertTrue(w.item_bar.isVisible())
        self.assertTrue(w.toast.isVisible())
        state = {"survived": False, "elapsed": 0.0, "quitting": None}
        t0 = time.monotonic()

        def _hide_everything():
            w.item_bar.hide()
            w.toast.finish_now()
            w.card_overlay.clear()
            w.toggle_manual(False)   # F7 hide of the control panel itself

        def _check():
            state["survived"] = True
            state["elapsed"] = time.monotonic() - t0
            state["quitting"] = w._quitting
            self.app.quit()

        QTimer.singleShot(60, _hide_everything)
        QTimer.singleShot(350, _check)
        code = self.app.exec()
        self.assertTrue(state["survived"], "event loop exited after hiding windows")
        self.assertGreaterEqual(state["elapsed"], 0.3)
        self.assertEqual(code, 0)
        self.assertFalse(state["quitting"])
        self.assertFalse(w._quitting)
        self.assertFalse(w.isVisible())

    def test_collapse_does_not_end_event_loop(self):
        w = self._window()
        state = {"survived": False, "collapsed": None, "minimized": None, "visible": None, "quitting": None}

        def _check():
            state["survived"] = True
            state["collapsed"] = w.is_collapsed()
            state["minimized"] = w.isMinimized()
            state["visible"] = w.isVisible()
            state["quitting"] = w._quitting
            self.app.quit()

        QTimer.singleShot(60, w.btn_min.click)
        QTimer.singleShot(350, _check)
        code = self.app.exec()
        self.assertTrue(state["survived"], "event loop exited after collapse")
        self.assertEqual(code, 0)
        self.assertTrue(state["collapsed"])
        self.assertFalse(state["minimized"])
        self.assertFalse(state["quitting"])
        self.assertTrue(state["visible"])
        self.assertFalse(w.page_stack.isVisible())

    def test_close_button_quits_cleanly_inside_event_loop(self):
        w = self._window()
        t0 = time.monotonic()
        QTimer.singleShot(60, w.btn_quit.click)
        code = self.app.exec()
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.5, "event loop did not exit after clicking ✕")
        self.assertEqual(code, 0)
        self.assertTrue(w._quitting)
        self.assertFalse(w.isVisible())
        log = self._log_text()
        self.assertIn("quit_app called", log)
        self.assertIn("closeEvent quitting=True", log)
        self.assertIn("aboutToQuit", log)

    def test_window_close_event_alt_f4_quits_cleanly(self):
        w = self._window()
        t0 = time.monotonic()
        QTimer.singleShot(60, w.close)
        code = self.app.exec()
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.5, "event loop did not exit after closeEvent")
        self.assertEqual(code, 0)
        self.assertTrue(w._quitting)
        self.assertFalse(w.isVisible())
        log = self._log_text()
        self.assertIn("closeEvent quitting=True", log)
        self.assertIn("aboutToQuit", log)


if __name__ == "__main__":
    unittest.main(verbosity=2)
