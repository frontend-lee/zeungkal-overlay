# -*- coding: utf-8 -*-
"""Offscreen tests for the single-instance guard and the tray-hide toast.

  * SingleInstanceGuard: first acquire() listens; a second acquire() notifies
    the running instance ('activate' callback) and returns False; closing the
    second guard must not remove the first's server; after the first closes a
    new instance can listen again.
  * ControlWindow.activate_from_second_instance(): shows the hidden control
    window and brings it to the front.
  * Hiding to the tray (—, ✕, F7 hide) calls tray.showMessage with the toast;
    real quit (Ctrl+Q / tray 종료 = quit_app()) never shows the toast; a tray
    with supportsMessages() False or no tray at all is ignored safely.

Run with:  QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -v
"""
from __future__ import annotations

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
    from PySide6.QtWidgets import QApplication  # noqa: E402

    _QT_OK = True
    _QT_ERR = ""
except Exception as e:  # pragma: no cover - depends on environment
    _QT_OK = False
    _QT_ERR = str(e)


class _FakeTray:
    def __init__(self, supports: bool = True):
        self.supports = supports
        self.messages: list[tuple] = []
        self.hidden = False

    def supportsMessages(self) -> bool:
        return self.supports

    def showMessage(self, *args) -> None:
        self.messages.append(tuple(args))

    def hide(self) -> None:
        self.hidden = True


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


@unittest.skipUnless(_QT_OK, f"PySide6 not available: {_QT_ERR}")
@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class TrayToastAndActivationTests(unittest.TestCase):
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

    def test_minimize_button_hides_to_tray_with_toast(self):
        w = self._window()
        tray = _FakeTray(True)
        w.tray = tray
        self.assertTrue(w.isVisible())
        w.btn_min.click()
        self._pump()
        self.assertFalse(w.isVisible())
        self.assertEqual(len(tray.messages), 1)
        title, msg, *_rest = tray.messages[0]
        self.assertEqual(title, overlay.TRAY_HIDE_TITLE)
        self.assertIn("트레이로 숨겨졌어요", msg)
        self.assertIn("F7", msg)
        self.assertIn(3000, tray.messages[0])

    def test_close_button_hides_to_tray_with_toast(self):
        w = self._window()
        tray = _FakeTray(True)
        w.tray = tray
        w.btn_quit.click()
        self._pump()
        self.assertFalse(w.isVisible())
        self.assertEqual(len(tray.messages), 1)
        self.assertIn("트레이로 숨겨졌어요", tray.messages[0][1])

    def test_f7_toggle_hide_shows_toast(self):
        w = self._window()
        tray = _FakeTray(True)
        w.tray = tray
        w.toggle_manual(False)
        self._pump()
        self.assertEqual(len(tray.messages), 1)
        # toggling open again never shows the hide toast
        w.toggle_manual(True)
        self._pump()
        self.assertEqual(len(tray.messages), 1)

    def test_real_quit_does_not_show_toast(self):
        w = self._window()
        tray = _FakeTray(True)
        w.tray = tray
        w.quit_app()
        self._pump()
        self.assertEqual(tray.messages, [])
        self.assertTrue(tray.hidden)

    def test_tray_without_message_support_or_missing_is_ignored(self):
        w = self._window()
        tray = _FakeTray(False)
        w.tray = tray
        w.btn_min.click()
        self._pump()
        self.assertFalse(w.isVisible())
        self.assertEqual(tray.messages, [])
        w.toggle_manual(True)
        self._pump()
        w.tray = None
        w.hide_to_tray()
        self._pump()
        self.assertFalse(w.isVisible())

    def test_activate_from_second_instance_shows_hidden_window(self):
        w = self._window(show=False)
        self.assertFalse(w.isVisible())
        w.activate_from_second_instance()
        self._pump()
        self.assertTrue(w.isVisible())
        self.assertTrue(w.manual_open)


if __name__ == "__main__":
    unittest.main(verbosity=2)
