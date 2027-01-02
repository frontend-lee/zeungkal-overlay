#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ARAM: Mayhem Blitz.gg-style 로컬 오버레이 (PySide6, Windows 친화).

단일 미니 바 UI 로 동작합니다.

  A. CardOverlayWindow  — 증강 3~4장이 화면에 뜬 순간에만 나타나는 투명 클릭통과
                          오버레이. 실제 게임 카드 바로 위의 통합 패널 하나에 티어·
                          판정(★ 선택/↻ 리롤/남기기/고르세요)·필수 배지와 짧은 이유
                          한 줄(시너지·역시너지·빌드 궁합·고정템·고점)을 전부 그립니다. 카드 아래
                          (카드 하단·리롤 버튼·Blitz.gg 영역)에는 아무것도 그리지 않으며
                          증강 화면이 없으면 완전히 사라집니다.
  B. ItemBarWindow      — 화면에 남는 유일한 항상 위 미니 바. 기본(휴지) 상태에서는
                          **6칸 아이템만** (33px 아이콘·4px 간격·사방 5px 여백 → 정확히
                          228×43px 고정, 버튼 없음) 보여 줍니다. 마우스를 올리면 바 바로
                          위로 `ItemHoverMenu`가 떠서 왼쪽에 `기본`+템 컨셉(빌드 방향)
                          버튼, 오른쪽에 `증강`(고른 개수 있으면 `증강 N`)만 보여 줍니다.
                          게임 밖에서는 `대기 중` 슬림 알약으로 줄어들고, 그 위에 마우스를
                          올리면 같은 hover 메뉴가 뜹니다.
                          구매한 아이템은 127.0.0.1:2999(Live Client Data)로 자동 체크,
                          드래그로만 이동하며 위치는 작업 표시줄을 뺀 사용 가능 화면
                          안(하단 16px 여유)으로 클램프됩니다.
                          `증강` 을 누르면 hover 메뉴 위로 증강 편집 팝오버(선택 칩 + 통합
                          검색)가 열립니다. 우클릭 컨텍스트 메뉴에는 모니터 선택(2대 이상)·
                          `최신 데이터 가져오기`·최근 인식 상태·overlay_detect.log 안내·
                          `종료` 가 들어 있습니다(별도 ⚙/✕ 버튼 없음).
  C. ControlWindow      — 상태·워커·LCU 오케스트레이션을 담당하는 숨겨진 컨트롤러.
                          큰 제어판 창은 화면에 절대 띄우지 않습니다(시작·픽창·인게임
                          모두 미니 바만 표시). 챔피언 자동 감지, LCU 상점 아이템 세트
                          자동 반영, 카드 인식, 설정 저장을 담당합니다.

로컬 Riot 엔드포인트만 사용합니다 (127.0.0.1:2999 Live Client Data, 로컬 LCU).
게임 메모리에는 절대 개입하지 않습니다.

조작:
  F7  증강 편집 팝오버 열기/닫기 (미니 바의 `증강` 버튼과 같음)
  F10 이번 판 초기화 (챔피언은 유지)
  Ctrl+Q 종료
"""
from __future__ import annotations

import argparse
import faulthandler
import http.client
import json
import math
import os
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

from PySide6.QtCore import (
    QAbstractNativeEventFilter, QCoreApplication, QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt,
    QThread, QTimer, Signal,
)
from PySide6.QtGui import (
    QColor, QCursor, QFont, QFontMetrics, QIcon, QImage, QKeySequence, QPainter,
    QPainterPath, QPen, QPixmap, QShortcut,
)
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFrame, QGraphicsOpacityEffect, QGridLayout, QHBoxLayout, QLabel, QLayout, QLineEdit,
    QListWidget, QListWidgetItem, QMenu, QPushButton, QScrollArea, QSizePolicy, QStackedWidget,
    QToolButton, QToolTip, QVBoxLayout, QWidget,
)

import numpy as np

import engine
import riot_api
import sync_data
import vision
import win_ocr

APP_NAME = "ARAM Mayhem Overlay"
APP_VERSION = "2.0"

_KEEP = object()     # sentinel: keep the current value when resetting round state

ROOT = Path(__file__).resolve().parent

SINGLE_INSTANCE_NAME = "zeungkal-overlay-single-instance"


class SingleInstanceGuard:
    """Prevent duplicate overlay processes.

    Uses only QtNetwork (QLocalServer / QLocalSocket, no extra dependency).
    The first instance listens on a fixed server name; a second launch sends
    `activate` to it (which brings the existing window to the foreground) and
    exits with code 0. A stale socket left by a crash is removed before listen.

    Fail-open: the process exits as a duplicate ONLY when `activate` was
    actually delivered to a running instance. If listening fails (Named Pipe,
    permissions, QtNetwork trouble) the reason is logged as a warning and the
    app still starts — it never closes silently with exit code 0.
    """

    MESSAGE = b"activate\n"

    def __init__(self, name: str = SINGLE_INSTANCE_NAME):
        self.name = str(name)
        self._server: Any = None
        self._on_activate: Any = None
        self._primary = False
        self.last_error = ""

    @property
    def listening(self) -> bool:
        """True only when the local server is actually bound and listening."""
        return bool(self._primary)

    def notify_existing(self) -> bool:
        """Send `activate` to a running primary instance; True only if it was delivered."""
        try:
            from PySide6.QtNetwork import QLocalSocket
            sock = QLocalSocket()
            sock.connectToServer(self.name)
            if not sock.waitForConnected(300):
                return False
            if sock.write(self.MESSAGE) <= 0:
                return False
            sock.flush()
            sock.waitForBytesWritten(300)
            sock.disconnectFromServer()
            try:
                # waitForDisconnected() warns (and is pointless) when already unconnected
                unconnected = getattr(QLocalSocket, "UnconnectedState", None)
                if unconnected is None:
                    unconnected = getattr(getattr(QLocalSocket, "LocalSocketState", object), "UnconnectedState", None)
                if unconnected is None or sock.state() != unconnected:
                    sock.waitForDisconnected(200)
            except Exception:
                pass
            return True
        except Exception:
            return False

    def _warn(self, message: str) -> None:
        self.last_error = message
        msg = f"[경고] single-instance: {message}"
        try:
            _report_startup_error(msg)
        except Exception:
            try:
                if sys.stderr is not None:
                    print(msg, file=sys.stderr)
            except Exception:
                pass

    def listen(self, on_activate=None) -> bool:
        """Start listening as the primary instance (fail-open).

        Returns True when the app should keep running: either the server is
        bound (`self.listening` True) or listening failed and we fail open
        (`self.listening` False, `self.last_error` holds the reason).
        """
        self._on_activate = on_activate
        try:
            from PySide6.QtNetwork import QLocalServer
        except Exception as e:
            self._server = None
            self._primary = False
            self._warn(f"QtNetwork unavailable ({e}); continuing without duplicate-instance guard (fail-open)")
            return True
        server = None
        try:
            # clean a leftover socket from a previous crash before binding
            QLocalServer.removeServer(self.name)
            server = QLocalServer()
            if not server.listen(self.name):
                reason = ""
                try:
                    reason = str(server.errorString() or "")
                except Exception:
                    reason = ""
                self._server = None
                self._primary = False
                self._warn(
                    f"listen('{self.name}') failed: {reason or 'unknown error'}; "
                    "continuing without duplicate-instance guard (fail-open)"
                )
                return True
            server.newConnection.connect(self._on_new_connection)
            self._server = server
            self._primary = True
            self.last_error = ""
            return True
        except Exception as e:
            self._server = None
            self._primary = False
            self._warn(
                f"listen('{self.name}') raised {e!r}; "
                "continuing without duplicate-instance guard (fail-open)"
            )
            return True

    def acquire(self, on_activate=None) -> bool:
        """True when this process should keep running as the primary instance.

        False only when an existing instance actually received `activate`
        (it brings its window forward and we exit 0). If no existing instance
        answered, listening failures fail open and still return True.
        """
        if self.notify_existing():
            return False
        return self.listen(on_activate)

    def _on_new_connection(self) -> None:
        server = self._server
        if server is None:
            return
        try:
            while server.hasPendingConnections():
                sock = server.nextPendingConnection()
                if sock is None:
                    break
                try:
                    if sock.waitForReadyRead(200):
                        data = bytes(sock.readAll()).decode("utf-8", "ignore")
                        if "activate" in data:
                            self._fire_activate()
                except Exception:
                    pass
                try:
                    sock.disconnectFromServer()
                except Exception:
                    pass
        except Exception:
            pass

    def _fire_activate(self) -> None:
        cb = self._on_activate
        if cb is None:
            return
        try:
            cb()
        except Exception:
            pass

    def close(self) -> None:
        if not self._primary:
            return
        self._primary = False
        if self._server is not None:
            try:
                self._server.close()
            except Exception:
                pass
            self._server = None
        try:
            from PySide6.QtNetwork import QLocalServer
            QLocalServer.removeServer(self.name)
        except Exception:
            pass


def _app_dir() -> Path:
    """Writable folder: next to the exe when frozen, else the script folder."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return ROOT


def _resource_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    return Path(meipass) if meipass else ROOT


ERROR_LOG_NAME = "overlay_error.log"
_ERROR_LOG_MAX_BYTES = 512 * 1024
STARTUP_LOG_NAME = "overlay_startup.log"
_STARTUP_LOG_MAX_BYTES = 128 * 1024
DETECT_LOG_NAME = "overlay_detect.log"
_DETECT_LOG_MAX_BYTES = 256 * 1024
_DETECT_LOG_MAX_LINES = 200
DUPLICATE_NOTICE = "already running; activated existing instance"

# Kept referenced for the whole process lifetime so faulthandler's file stays open.
_FAULTHANDLER_FILE: Any = None


def _error_log_path() -> Path:
    return _app_dir() / ERROR_LOG_NAME


def _startup_log_path() -> Path:
    return _app_dir() / STARTUP_LOG_NAME


def _startup_log(message: str) -> None:
    """Lightweight launch/exit diagnostic trace in overlay_startup.log.

    overlay_error.log stays reserved for real errors. Never raises: a
    diagnostic line must not be able to break startup.
    """
    try:
        path = _startup_log_path()
        try:
            if path.exists() and path.stat().st_size > _STARTUP_LOG_MAX_BYTES:
                path.unlink()
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("[%Y-%m-%d %H:%M:%S] ") + message + "\n")
    except Exception:
        pass


def _detect_log_path() -> Path:
    return _app_dir() / DETECT_LOG_NAME


def _detect_log(message: str) -> None:
    """Append one concise recognition line to overlay_detect.log (rotated).

    Only called when the recognition outcome changes (a card row appears,
    rerolls, or a miss reason changes), so the file stays quiet during normal
    play. Kept to the most recent ~200 lines / 256 KB. Never raises.
    """
    try:
        path = _detect_log_path()
        line = time.strftime("[%Y-%m-%d %H:%M:%S] ") + str(message).replace("\n", " ") + "\n"
        try:
            size = path.stat().st_size if path.exists() else 0
        except OSError:
            size = 0
        if size + len(line.encode("utf-8")) > _DETECT_LOG_MAX_BYTES:
            try:
                old = path.read_text(encoding="utf-8", errors="ignore").splitlines()
                path.write_text("\n".join(old[-100:]) + ("\n" if old else ""), encoding="utf-8")
            except OSError:
                pass
        elif size > 32 * 1024:
            try:
                old = path.read_text(encoding="utf-8", errors="ignore").splitlines()
                if len(old) >= _DETECT_LOG_MAX_LINES:
                    path.write_text(
                        "\n".join(old[-(_DETECT_LOG_MAX_LINES - 1):]) + "\n", encoding="utf-8")
            except OSError:
                pass
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception:
        pass


def _detect_reason_text(diag: dict[str, Any]) -> str:
    """Short Korean reason for the last missed recognition (diag stage)."""
    stage = str(diag.get("stage") or "")
    if stage == "no_row":
        return "카드 줄 없음"
    if stage == "icon_low":
        weak = diag.get("weak") or []
        scores = diag.get("scores") or []
        if weak and scores:
            try:
                i = int(weak[0])
                return f"아이콘 점수 미달 ({i + 1}/{len(scores)}장 {float(scores[i]):.2f})"
            except (TypeError, ValueError, IndexError):
                pass
        return "아이콘 점수 미달"
    if stage == "anvil":
        kind = str(diag.get("anvil_kind") or "")
        if kind == "no_reroll":
            return "모루 필터(리롤 없음)"
        if kind == "text":
            return "모루/능력치 화면"
        return "모루 필터"
    if stage == "row_mismatch":
        return "카드 위치 불일치"
    if stage == "too_small":
        return "화면 크기 부족"
    if stage == "no_frame":
        return "화면 없음"
    if stage == "error":
        return "인식 오류"
    return "대기 중"


def _detect_status_text(engine_short: str, diag: dict[str, Any]) -> str:
    """One-line recent recognition status shown ONLY on the ⚙ 설정 page.

    Examples: `OCR · 마지막 감지: 3장` / `OCR · 미감지: 모루 필터`.
    Avoids wording the slim main view bans (Windows OCR / 인식 엔진 …).
    """
    eng = str(engine_short or "OCR")
    stage = str(diag.get("stage") or "")
    if stage == "ok":
        n = int(diag.get("count") or 0)
        extra = ""
        try:
            scores = [float(x) for x in (diag.get("scores") or [])]
            if scores and min(scores) < 0.80:
                extra = f" · 아이콘 {min(scores):.2f}"
        except (TypeError, ValueError):
            extra = ""
        return f"{eng} · 마지막 감지: {n}장{extra}"
    if not stage:
        return f"{eng} · 대기 중"
    return f"{eng} · 미감지: {_detect_reason_text(diag)}"


def _print_duplicate_notice(headless: bool) -> None:
    """One stderr line when a second launch only activated the existing instance.

    Exiting because another instance is already running is normal, not an
    error, so this never goes to overlay_error.log. pythonw.exe has no console
    (its stderr is the error log), so nothing is printed there; the startup
    log still records the event.
    """
    if headless:
        return
    try:
        if sys.stderr is not None:
            print(DUPLICATE_NOTICE, file=sys.stderr)
            try:
                sys.stderr.flush()
            except Exception:
                pass
    except Exception:
        pass


def _enable_faulthandler() -> bool:
    """Dump Python/C stacks to overlay_error.log on hard crashes (segfault etc.).

    Works for pythonw.exe (no console). The log is opened in append mode so an
    empty/existing overlay_error.log is never truncated or filled with junk;
    the handle is held in _FAULTHANDLER_FILE for the process lifetime.
    """
    global _FAULTHANDLER_FILE
    try:
        fh = open(_error_log_path(), "a", encoding="utf-8")
    except Exception:
        return False
    try:
        faulthandler.enable(file=fh, all_threads=True)
    except Exception:
        try:
            fh.close()
        except Exception:
            pass
        return False
    _FAULTHANDLER_FILE = fh
    return True


def _setup_standard_streams() -> bool:
    """pythonw.exe(콘솔 없음)로 실행하면 sys.stdout/sys.stderr가 None이다.

    이 상태에서는 argparse 오류 출력처럼 stream.write()를 직접 호출하는 코드가
    AttributeError로 죽을 수 있으므로, None인 스트림만 안전한 곳에 연결한다.
    stdout은 os.devnull, stderr는 overlay_error.log(열지 못하면 devnull)로 보낸다.
    반환값: 시작 시점에 콘솔이 없었는지(= pythonw 실행) 여부.
    """
    headless = sys.stdout is None or sys.stderr is None
    if sys.stdout is None:
        try:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        except OSError:
            pass
    if sys.stderr is None:
        try:
            log_path = _error_log_path()
            try:
                if log_path.exists() and log_path.stat().st_size > _ERROR_LOG_MAX_BYTES:
                    log_path.write_text("", encoding="utf-8")
            except OSError:
                pass
            sys.stderr = open(log_path, "a", encoding="utf-8", buffering=1)
        except OSError:
            try:
                sys.stderr = open(os.devnull, "w", encoding="utf-8")
            except OSError:
                pass
    return headless


def _log_fatal_error(exc: Optional[BaseException] = None) -> None:
    """콘솔이 없을 때 치명적 오류를 overlay_error.log에 남긴다."""
    try:
        with open(_error_log_path(), "a", encoding="utf-8") as fh:
            fh.write(time.strftime("[%Y-%m-%d %H:%M:%S] 시작 오류\n"))
            if exc is not None:
                traceback.print_exception(type(exc), exc, exc.__traceback__, file=fh)
            else:
                traceback.print_exc(file=fh)
            fh.write("\n")
            fh.flush()
    except OSError:
        pass


def _report_startup_error(message: str) -> None:
    """치명적 시작 오류 한 줄을 콘솔(stderr)과 overlay_error.log 양쪽에 남긴다."""
    try:
        if sys.stderr is not None:
            print(message, file=sys.stderr)
            # pythonw 실행이면 stderr가 이미 overlay_error.log라 중복 기록을 피한다.
            if os.path.abspath(getattr(sys.stderr, "name", "") or "") == os.path.abspath(str(_error_log_path())):
                return
    except Exception:
        pass
    try:
        with open(_error_log_path(), "a", encoding="utf-8") as fh:
            fh.write(time.strftime("[%Y-%m-%d %H:%M:%S] ") + message + "\n")
    except OSError:
        pass


def _writable_data_dir() -> Path:
    return _app_dir() / "data"


def _settings_path() -> Path:
    return _writable_data_dir() / "settings.json"


def load_settings() -> dict[str, Any]:
    p = _settings_path()
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}


def save_settings(s: dict[str, Any]) -> None:
    try:
        p = _settings_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _take_all(layout) -> None:
    """Remove and immediately unparent all widgets/sublayouts so rebuilds never overlap."""
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
        else:
            sub = item.layout()
            if sub is not None:
                _take_all(sub)


class FlowLayout(QLayout):
    """Row layout that wraps its widgets onto the next line when it runs out of width."""

    def __init__(self, parent=None, hspacing: int = 4, vspacing: int = 4, align: str = "left"):
        super().__init__(parent)
        self._items: list = []
        self._hspacing = int(hspacing)
        self._vspacing = int(vspacing)
        self._align = str(align or "left").lower()
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientations(Qt.Orientation(0))

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test=True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test=False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            w = item.widget()
            if w is not None and w.isHidden():
                continue
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QRect, test: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        max_w = max(1, eff.width())
        # first pass: measure every item and group them into wrapped rows
        rows: list[tuple[list[tuple[Any, int, int]], int]] = []
        cur: list[tuple[Any, int, int]] = []
        x = 0
        line_h = 0
        for item in self._items:
            w = item.widget()
            if w is not None and w.isHidden():
                continue
            hint = item.sizeHint()
            wi = min(hint.width(), max_w)
            hi = max(1, hint.height())
            try:
                if item.hasHeightForWidth():
                    hi = max(hi, int(item.heightForWidth(wi)))
            except Exception:
                pass
            if cur and x + wi > max_w:
                rows.append((cur, line_h))
                cur = []
                x = 0
                line_h = 0
            cur.append((item, wi, hi))
            x += wi + self._hspacing
            line_h = max(line_h, hi)
        if cur:
            rows.append((cur, line_h))
        # second pass: place each row left / center / right aligned
        y = eff.y()
        for row_items, row_h in rows:
            row_w = sum(wi for _item, wi, _hi in row_items) + self._hspacing * (len(row_items) - 1)
            if self._align == "right":
                row_x = eff.x() + max(0, max_w - row_w)
            elif self._align == "center":
                row_x = eff.x() + max(0, (max_w - row_w) // 2)
            else:
                row_x = eff.x()
            for item, wi, hi in row_items:
                if not test:
                    item.setGeometry(QRect(QPoint(row_x, y), QSize(wi, hi)))
                row_x += wi + self._hspacing
            y += row_h + self._vspacing
        if rows:
            y -= self._vspacing
        return y - rect.y() + m.bottom()


_FONT_FAMILIES = [
    "Malgun Gothic", "맑은 고딕", "Noto Sans CJK KR", "Noto Sans KR",
    "Apple SD Gothic Neo", "Segoe UI", "Sans Serif",
]

# Small Korean UI text renders crispest with full hinting on Windows (DirectWrite)
# and normal antialiasing everywhere else.
_FONT_HINTING = QFont.HintingPreference.PreferFullHinting
_FONT_STRATEGY = QFont.StyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality)


def _apply_font_quality(f: QFont) -> QFont:
    """Force full hinting + quality antialiasing on a QFont (in place)."""
    try:
        f.setHintingPreference(_FONT_HINTING)
    except Exception:
        pass
    try:
        f.setStyleStrategy(_FONT_STRATEGY)
    except Exception:
        pass
    return f


def _ui_font(px: Any, bold: bool = False) -> QFont:
    """Integer-pixel UI font with crisp hinting (bold → Bold, else Medium)."""
    f = QFont()
    f.setFamilies(_FONT_FAMILIES)
    f.setPixelSize(max(8, int(round(float(px)))))
    try:
        f.setWeight(QFont.Weight.Bold if bold else QFont.Weight.Medium)
    except Exception:
        f.setBold(bool(bold))
    return _apply_font_quality(f)


def _app_font() -> QFont:
    """Application-wide base font: Korean-first families + full hinting."""
    f = QFont()
    f.setFamilies(_FONT_FAMILIES)
    f.setPixelSize(12)
    try:
        f.setWeight(QFont.Weight.Medium)
    except Exception:
        pass
    return _apply_font_quality(f)


def _apply_app_font(app: Any) -> None:
    """Apply the crisp base font + quality rendering to a QApplication."""
    try:
        app.setFont(_app_font())
    except Exception:
        pass


def _configure_high_dpi() -> None:
    """Fractional (pass-through) DPI scaling keeps glyphs sharp on 125%/150% screens.

    Must run before the QApplication is created; a no-op when one already exists.
    """
    if QApplication.instance() is not None:
        return
    try:
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    except Exception:
        pass


def _aligned(rect: QRectF) -> QRect:
    """Snap a text-holding rect to whole pixels so small labels stay crisp."""
    try:
        return rect.toAlignedRect()
    except Exception:
        return QRect(int(round(rect.x())), int(round(rect.y())),
                     max(1, int(round(rect.width()))), max(1, int(round(rect.height()))))


def _rgba(c: tuple[int, ...]) -> QColor:
    if len(c) >= 4:
        return QColor(int(c[0]), int(c[1]), int(c[2]), int(c[3]))
    return QColor(int(c[0]), int(c[1]), int(c[2]))


def _int_or(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Screen-bounds helpers — frameless windows never leave the monitor
# ---------------------------------------------------------------------------

RESIZE_EDGE_PX = 8
GEOMETRY_SAVE_DELAY_MS = 400


def _screen_rects() -> list[QRect]:
    """Full geometry of every connected screen (multi-monitor aware).

    Uses `geometry()` (NOT `availableGeometry()`) so windows can be dragged,
    resized and restored into the taskbar area too; the monitor outline itself
    is still the hard boundary (nothing can leave the screen).
    """
    app = QApplication.instance()
    if app is None:
        return []
    out: list[QRect] = []
    for s in app.screens():
        try:
            g = s.geometry()
        except Exception:
            g = s.availableGeometry()
        if not g.isValid() or g.width() <= 0 or g.height() <= 0:
            try:
                g = s.availableGeometry()
            except Exception:
                continue
        if g.isValid() and g.width() > 0 and g.height() > 0:
            out.append(QRect(g))
    return out


def _available_screen_rects() -> list[QRect]:
    """Usable area of every screen (excludes the Windows taskbar / dock)."""
    app = QApplication.instance()
    if app is None:
        return []
    out: list[QRect] = []
    for s in app.screens():
        try:
            g = s.availableGeometry()
        except Exception:
            g = s.geometry()
        if not g.isValid() or g.width() <= 0 or g.height() <= 0:
            try:
                g = s.geometry()
            except Exception:
                continue
        if g.isValid() and g.width() > 0 and g.height() > 0:
            out.append(QRect(g))
    return out


def _cursor_global_pos() -> QPoint:
    try:
        return QCursor.pos()
    except Exception:
        return QPoint(0, 0)


def _enforce_topmost(widget: Any) -> bool:
    """Windows: re-assert HWND_TOPMOST without moving, sizing or activating."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        hwnd = int(widget.winId())
        if not hwnd:
            return False
        HWND_TOPMOST = -1
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOACTIVATE = 0x0010
        ctypes.windll.user32.SetWindowPos(
            hwnd, HWND_TOPMOST, 0, 0, 0, 0,
            SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE,
        )
        return True
    except Exception:
        return False


def _rect_overlap_area(a: QRect, b: QRect) -> int:
    x = max(a.left(), b.left())
    y = max(a.top(), b.top())
    r = min(a.left() + a.width(), b.left() + b.width())
    bt = min(a.top() + a.height(), b.top() + b.height())
    if r <= x or bt <= y:
        return 0
    return int((r - x) * (bt - y))


def _screen_for_rect(rect: QRect, screens: list[QRect]) -> Optional[QRect]:
    """The screen a rect belongs to: largest overlap, else the nearest one."""
    if not screens:
        return None
    best = max(screens, key=lambda s: _rect_overlap_area(rect, s))
    if _rect_overlap_area(rect, best) > 0:
        return best
    cx = rect.x() + rect.width() // 2
    cy = rect.y() + rect.height() // 2

    def dist(s: QRect) -> int:
        nx = min(max(cx, s.left()), s.left() + s.width() - 1)
        ny = min(max(cy, s.top()), s.top() + s.height() - 1)
        return (cx - nx) ** 2 + (cy - ny) ** 2

    return min(screens, key=dist)


def _clamp_rect_to_screens(x: int, y: int, w: int, h: int,
                           screens: list[QRect], min_w: int = 0, min_h: int = 0) -> tuple[int, int, int, int]:
    """Keep a window rectangle inside one screen (the one it overlaps most).

    Size is capped to that screen (never below `min_w`/`min_h` unless the screen
    itself is smaller) and the position is pushed back inside the screen bounds,
    so a frameless window can never be dragged, resized or restored off-screen.
    """
    x, y, w, h = int(x), int(y), int(w), int(h)
    min_w, min_h = max(0, int(min_w)), max(0, int(min_h))
    if not screens:
        return x, y, max(w, min_w), max(h, min_h)
    screen = _screen_for_rect(QRect(x, y, max(w, min_w), max(h, min_h)), screens)
    if screen is None:
        return x, y, max(w, min_w), max(h, min_h)
    sw, sh = screen.width(), screen.height()
    cw = min(max(w, min_w), sw) if sw >= min_w else sw
    ch = min(max(h, min_h), sh) if sh >= min_h else sh
    cx = min(max(x, screen.left()), screen.left() + sw - cw)
    cy = min(max(y, screen.top()), screen.top() + sh - ch)
    return int(cx), int(cy), int(cw), int(ch)


def _rect_from_setting(raw: Any) -> Optional[tuple[int, int, int, int]]:
    """Parse a saved `{x, y, w, h}` rect (or [x, y, w, h]) → tuple, or None."""
    try:
        if isinstance(raw, dict):
            return (int(raw["x"]), int(raw["y"]), int(raw["w"]), int(raw["h"]))
        if isinstance(raw, (list, tuple)) and len(raw) == 4:
            return (int(raw[0]), int(raw[1]), int(raw[2]), int(raw[3]))
    except (KeyError, TypeError, ValueError):
        return None
    return None


def _edge_cursor(edges: Any) -> Any:
    """Mouse cursor shape for a set of resize edges (None when not on an edge)."""
    if not edges:
        return None
    left = bool(edges & Qt.LeftEdge)
    right = bool(edges & Qt.RightEdge)
    top = bool(edges & Qt.TopEdge)
    bottom = bool(edges & Qt.BottomEdge)
    if (left and top) or (right and bottom):
        return Qt.SizeFDiagCursor
    if (right and top) or (left and bottom):
        return Qt.SizeBDiagCursor
    if left or right:
        return Qt.SizeHorCursor
    if top or bottom:
        return Qt.SizeVerCursor
    return None


class FramelessResizeMixin:
    """Edge/corner drag resizing for frameless windows, clamped to the screen.

    Every edge and corner within `RESIZE_EDGE_PX` starts a resize with the
    matching cursor shape (↔ ↕ ⤡ ⤢).  While resizing — and while dragging — the
    window stays inside its monitor so it can never leave the screen, and every
    change is debounced into one geometry-save callback.
    """

    def _init_frameless_geometry(self) -> None:
        self._resize_edges = Qt.Edge(0)
        self._resize_start_geo: Optional[QRect] = None
        self._resize_start_gpos: Optional[QPoint] = None
        self._user_resized = False
        self._geom_save_timer = QTimer(self)
        self._geom_save_timer.setSingleShot(True)
        self._geom_save_timer.setInterval(int(GEOMETRY_SAVE_DELAY_MS))
        self._geom_save_timer.timeout.connect(self._commit_geometry)

    # -- to override ---------------------------------------------------------
    def _min_size(self) -> tuple[int, int]:
        return (120, 80)

    def _resizable(self) -> bool:
        """False → edge drags never resize (fixed-size windows, e.g. ItemBar)."""
        return True

    def _window_screens(self) -> list[QRect]:
        return _screen_rects()

    def _on_geometry_committed(self) -> None:  # pragma: no cover - overridden
        pass

    # -- edge hit test / cursor -----------------------------------------------
    def _edges_at(self, pos: QPoint) -> Any:
        """Resize edges under `pos` (window coordinates) — border strip only."""
        if not self._resizable():
            return Qt.Edge(0)
        w, h = self.width(), self.height()
        px, py = int(pos.x()), int(pos.y())
        if px < 0 or py < 0 or px > w or py > h:
            return Qt.Edge(0)
        m = max(2, min(int(RESIZE_EDGE_PX), int(min(w, h) // 8)))
        edges = Qt.Edge(0)
        if px <= m:
            edges |= Qt.LeftEdge
        if px >= w - m:
            edges |= Qt.RightEdge
        if py <= m:
            edges |= Qt.TopEdge
        if py >= h - m:
            edges |= Qt.BottomEdge
        return edges

    def _update_hover_cursor(self, pos: QPoint) -> None:
        cur = _edge_cursor(self._edges_at(pos))
        if cur is None:
            self.unsetCursor()
        else:
            self.setCursor(cur)

    # -- resize ----------------------------------------------------------------
    def _begin_edge_resize(self, edges: Any, gpos: QPoint) -> None:
        if not self._resizable() or not edges:
            return
        self._resize_edges = edges
        self._resize_start_geo = QRect(self.geometry())
        self._resize_start_gpos = QPoint(gpos)
        cur = _edge_cursor(edges)
        if cur is not None:
            self.setCursor(cur)

    def _apply_edge_resize(self, gpos: QPoint) -> None:
        if not self._resizable():
            return
        edges = self._resize_edges
        start = self._resize_start_geo
        start_g = self._resize_start_gpos
        if not edges or start is None or start_g is None:
            return
        dx = int(gpos.x() - start_g.x())
        dy = int(gpos.y() - start_g.y())
        min_w, min_h = self._min_size()
        left, top = start.x(), start.y()
        right, bottom = start.x() + start.width(), start.y() + start.height()
        left_e = bool(edges & Qt.LeftEdge)
        right_e = bool(edges & Qt.RightEdge)
        top_e = bool(edges & Qt.TopEdge)
        bottom_e = bool(edges & Qt.BottomEdge)
        if left_e:
            left = min(left + dx, right - min_w)
        if right_e:
            right = max(right + dx, left + min_w)
        if top_e:
            top = min(top + dy, bottom - min_h)
        if bottom_e:
            bottom = max(bottom + dy, top + min_h)
        # The dragged edge may never cross the monitor border; the fixed side
        # stays put and a size bigger than the screen is capped.
        screens = self._window_screens()
        scr = _screen_for_rect(start, screens) if screens else None
        if scr is not None:
            sl, st = scr.left(), scr.top()
            sr, sb = scr.left() + scr.width(), scr.top() + scr.height()
            if left_e:
                left = max(left, sl)
            else:
                left = max(left, sl)
                right = min(right, sr)
            if right_e:
                right = min(right, sr)
            if top_e:
                top = max(top, st)
            else:
                top = max(top, st)
                bottom = min(bottom, sb)
            if bottom_e:
                bottom = min(bottom, sb)
            if right - left < 1:
                right = left + 1
            if bottom - top < 1:
                bottom = top + 1
        self._user_resized = True
        self.setGeometry(QRect(int(left), int(top), int(right - left), int(bottom - top)))
        self._schedule_geometry_save()

    # -- debounced save ---------------------------------------------------------
    def _schedule_geometry_save(self) -> None:
        t = getattr(self, "_geom_save_timer", None)
        if t is not None:
            t.start()

    def _commit_geometry(self) -> None:
        try:
            self._on_geometry_committed()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# QSS
# ---------------------------------------------------------------------------

QSS = """
QWidget {
    color: #f0f3fb;
    font-family: "Malgun Gothic", "맑은 고딕", "Noto Sans CJK KR", "Noto Sans KR", "Apple SD Gothic Neo", "Segoe UI", sans-serif;
    font-size: 12px;
    font-weight: 500;
}
QLabel { background: transparent; }
QLabel#headline { color: #f2d13a; font-size: 21px; font-weight: 800; }
QLabel#dim { color: #b4bfd4; }
QLabel#small { color: #c6cfe0; font-size: 11px; }
QLabel#reasonText { color: #cdd6e8; font-size: 11px; }
QLabel#goodText { color: #34d399; font-size: 11px; font-weight: 700; }
QLabel#badText { color: #fb7185; font-size: 11px; font-weight: 700; }
QLabel#riskyText { color: #fcd34d; font-size: 11px; font-weight: 700; }
QLabel#weaponText { color: #f2d13a; font-size: 11px; font-weight: 700; }
QLabel#cardName { font-size: 14px; font-weight: 800; }
QLabel#cardText { color: #c7d0e3; font-size: 11px; }
QLabel#buildTitle { color: #b4bfd4; font-size: 10px; font-weight: 800; letter-spacing: .5px; }
QLabel#tierBase { color: #b4bfd4; font-size: 11px; font-weight: 700; }
QLabel#tierPill { background: #f2d13a; color: #0b0f1e; border-radius: 8px; padding: 1px 7px; font-weight: 800; font-size: 11px; }
QLabel#mustPill { background: #f43f5e; color: #ffffff; border-radius: 6px; padding: 1px 5px; font-weight: 800; font-size: 10px; }
QLabel#rarityPill { color: #c6cfe0; border: 1px solid rgba(255,255,255,0.22); border-radius: 6px; padding: 0px 5px; font-size: 10px; font-weight: 700; }
QLabel#badgeTake { background: #f2d13a; color: #0b0f1e; border-radius: 10px; padding: 2px 10px; font-weight: 800; font-size: 11px; }
QLabel#badgeReroll { background: #38d3e8; color: #04212a; border-radius: 10px; padding: 2px 10px; font-weight: 800; font-size: 11px; }
QLabel#badgeKeep { background: #34d399; color: #04241a; border-radius: 10px; padding: 2px 10px; font-weight: 800; font-size: 11px; }
QLabel#numBadge { background: #f2d13a; color: #0b0f1e; border-radius: 7px; font-size: 10px; font-weight: 800; }
QLabel#numBadgeOff { background: transparent; color: transparent; font-size: 10px; }
QLabel#stepChip { border-radius: 10px; padding: 2px 4px; background: rgba(255,255,255,0.08); color: #d5dcec; font-weight: 700; font-size: 11px; }
QLabel#stepChipActive { border-radius: 10px; padding: 2px 4px; background: #f2d13a; color: #0b0f1e; font-weight: 800; font-size: 11px; }
QLabel#slotChip { background: rgba(255,255,255,0.10); border: 1px solid rgba(255,255,255,0.22); border-radius: 9px; padding: 3px 8px; font-weight: 700; font-size: 11px; }
QLabel#placeholder { color: #b4bfd4; font-size: 15px; font-weight: 700; }
QFrame#card { background: rgba(255,255,255,0.045); border: 1.5px solid rgba(255,255,255,0.13); border-radius: 14px; }
QFrame#panel { background: transparent; }
QFrame#mainBuild { background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.10); border-radius: 12px; }
QFrame#itemChip { background: transparent; }
QPushButton {
    background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.18);
    border-radius: 8px; padding: 5px 10px; color: #e8ecf8; font-weight: 700;
}
QPushButton:hover { background: rgba(255,255,255,0.16); }
QPushButton:pressed { background: rgba(255,255,255,0.24); }
QPushButton:disabled { color: rgba(255,255,255,0.28); border-color: rgba(255,255,255,0.08); background: rgba(255,255,255,0.03); }
QPushButton#primary { background: #f2d13a; color: #0b0f1e; border: none; font-weight: 800; }
QPushButton#primary:hover { background: #ffe066; }
QPushButton#cyan { background: #38d3e8; color: #04212a; border: none; font-weight: 800; }
QPushButton#cyan:hover { background: #6be2f2; }
QPushButton#headerBtn { background: transparent; border: 1px solid rgba(255,255,255,0.24); padding: 4px 8px; font-weight: 700; font-size: 11px; color: #e8ecf8; }
QPushButton#headerBtn:hover { background: rgba(255,255,255,0.14); }
QPushButton#headerBtn:checked { background: rgba(242,209,58,0.22); border-color: #f2d13a; color: #f2d13a; }
QPushButton#ghost { background: transparent; border: 1px solid rgba(255,255,255,0.22); color: #d5dcec; font-weight: 600; font-size: 11px; }
QLineEdit, QComboBox {
    background: rgba(255,255,255,0.07); border: 1px solid rgba(255,255,255,0.22);
    border-radius: 8px; padding: 5px 7px; color: #f0f3fb; font-size: 12px;
}
QLineEdit:focus { border: 1px solid #f2d13a; }
QComboBox QAbstractItemView { background: #141a30; color: #f0f3fb; selection-background-color: #2b3758; }
QListWidget {
    background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.16);
    border-radius: 8px; outline: 0; font-size: 12px;
}
QListWidget::item { padding: 5px 4px; border-radius: 6px; }
QListWidget::item:hover { background: rgba(255,255,255,0.08); }
QListWidget::item:selected { background: rgba(242,209,58,0.25); }
QToolButton#champCell {
    background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.14);
    border-radius: 8px; padding: 2px;
}
QToolButton#champCell:hover { background: rgba(242,209,58,0.22); border: 1.5px solid #f2d13a; }
QToolButton#champCell:pressed { background: rgba(242,209,58,0.34); }
QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
QScrollBar::handle:vertical { background: rgba(255,255,255,0.22); border-radius: 4px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QPushButton#tabBtn { background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.20); border-radius: 9px; padding: 5px 6px; font-size: 11px; font-weight: 800; color: #c6cfe0; }
QPushButton#tabBtn:checked { background: #f2d13a; border: none; color: #0b0f1e; }
QPushButton#augResult { text-align: left; padding: 4px 8px; font-size: 11px; font-weight: 700; }
QPushButton#augResult[rarity="1"] { border-left: 3px solid #94a3b8; color: #e4e9f4; }
QPushButton#augResult[rarity="2"] { border-left: 3px solid #d6aa48; color: #f7d795; }
QPushButton#augResult[rarity="3"] { border-left: 3px solid #a778dc; color: #e3ceff; }
QPushButton#pickChip { background: rgba(242,209,58,0.16); border: 1px solid #f2d13a; color: #f2d13a; border-radius: 9px; padding: 2px 6px; font-size: 11px; font-weight: 700; }
QPushButton#pickChip:hover { background: rgba(244,63,94,0.25); border-color: #fb7185; color: #ffd7dd; }
QPushButton#barDir { background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.20); border-radius: 8px; padding: 0px; font-size: 10px; font-weight: 800; color: #c6cfe0; }
QPushButton#barDir:hover { background: rgba(255,255,255,0.15); color: #f0f3fb; }
QPushButton#barDir[active="true"] { background: #f2d13a; border: 1px solid #f2d13a; color: #0b0f1e; }
QPushButton#barAug { background: rgba(242,209,58,0.14); border: 1px solid rgba(242,209,58,0.70); border-radius: 8px; padding: 0px; font-size: 10px; font-weight: 800; color: #f2d13a; }
QPushButton#barAug:hover { background: rgba(242,209,58,0.28); }
QPushButton#barAug[open="true"] { background: #f2d13a; border: 1px solid #f2d13a; color: #0b0f1e; }
QPushButton#barIconBtn { background: transparent; border: 1px solid rgba(255,255,255,0.20); border-radius: 8px; padding: 0px; color: #c6cfe0; font-size: 12px; font-weight: 700; }
QPushButton#barIconBtn:hover { background: rgba(255,255,255,0.14); color: #f0f3fb; }
QPushButton#barIconBtn[open="true"] { background: rgba(242,209,58,0.22); border-color: #f2d13a; color: #f2d13a; }
QPushButton#barCloseBtn { background: transparent; border: 1px solid rgba(255,255,255,0.20); border-radius: 8px; padding: 0px; color: #c6cfe0; font-size: 12px; font-weight: 700; }
QPushButton#barCloseBtn:hover { background: rgba(244,63,94,0.30); border-color: #fb7185; color: #ffd7dd; }
QMenu#barContextMenu { background-color: #0b1020; border: 1px solid rgba(255,255,255,0.18); border-radius: 10px; padding: 6px 4px; color: #f0f3fb; font-size: 12px; }
QMenu#barContextMenu::item { background: transparent; padding: 6px 22px 6px 12px; border-radius: 6px; color: #f0f3fb; }
QMenu#barContextMenu::item:selected { background: rgba(242,209,58,0.20); color: #f2d13a; }
QMenu#barContextMenu::item:disabled { color: #8b95ab; }
QMenu#barContextMenu::separator { height: 1px; background: rgba(255,255,255,0.12); margin: 4px 8px; }
QMenu#barContextMenu::indicator { width: 12px; height: 12px; }
QMenu#barContextMenu::indicator:checked { background: #f2d13a; border: 1px solid #f2d13a; border-radius: 3px; }
QLabel#sectionTitle { color: #b4bfd4; font-size: 11px; font-weight: 800; letter-spacing: .5px; }
QLabel#ingameText { color: #e8edf8; font-size: 11px; }
QLabel#ingameDim { color: #b4bfd4; font-size: 10px; }
QLabel#ingameTip { color: #fcd34d; font-size: 11px; font-weight: 700; }
QFrame#ingameCard { background: rgba(255,255,255,0.045); border: 1px solid rgba(255,255,255,0.10); border-radius: 10px; }
QLabel#champName { color: #f4f7ff; font-size: 14px; font-weight: 800; }
QLabel#tagChip { background: rgba(255,255,255,0.07); border: 1px solid rgba(255,255,255,0.20); border-radius: 8px; padding: 0px 6px; font-size: 10px; font-weight: 700; color: #d7dfee; }
QLabel#buildChip { background: rgba(242,209,58,0.16); border: 1px solid #f2d13a; border-radius: 8px; padding: 0px 7px; font-size: 10px; font-weight: 800; color: #f2d13a; }
QLabel#synergyChip { background: rgba(52,211,153,0.12); border: 1px solid rgba(52,211,153,0.55); border-radius: 8px; padding: 0px 6px; font-size: 10px; font-weight: 700; color: #6ee7b7; }
QLabel#antiChip { background: rgba(251,113,133,0.12); border: 1px solid rgba(251,113,133,0.55); border-radius: 8px; padding: 0px 6px; font-size: 10px; font-weight: 700; color: #fda4af; }
QPushButton#archChip { background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.20); border-radius: 7px; padding: 1px 5px; font-size: 10px; font-weight: 800; color: #c6cfe0; min-height: 0px; }
QPushButton#archChip:hover { background: rgba(255,255,255,0.14); }
QPushButton#archChip[active="true"] { background: #f2d13a; border: 1px solid #f2d13a; color: #0b0f1e; }
QScrollArea#augResultsScroll { background: transparent; border: none; }
QFrame#quickPick { background: rgba(255,255,255,0.035); border: 1px solid rgba(255,255,255,0.10); border-radius: 10px; }
QFrame#settingsCard { background: rgba(255,255,255,0.045); border: 1px solid rgba(255,255,255,0.12); border-radius: 10px; }
QFrame#waitingCard { background: rgba(255,255,255,0.045); border: 1px solid rgba(255,255,255,0.10); border-radius: 12px; }
QLabel#waitingTitle { color: #f4f7ff; font-size: 18px; font-weight: 800; }
QLabel#waitingStatus { color: #c6cfe0; font-size: 11px; font-weight: 700; }
QFrame#champPicker { background: rgba(255,255,255,0.055); border: 1px solid rgba(242,209,58,0.35); border-radius: 10px; }
"""


# ---------------------------------------------------------------------------
# Icons
# ---------------------------------------------------------------------------


def _champ_placeholder(size: int) -> QPixmap:
    """Plain rounded tile shown until a champion portrait arrives (no text)."""
    size = max(8, int(size))
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(45, 54, 78))
    p.drawRoundedRect(0, 0, size, size, size * 0.18, size * 0.18)
    p.end()
    return pm


class Icons:
    """Augment icons cropped from data/augments.webp (14 columns x 96 px)."""

    def __init__(self, store: engine.DataStore):
        self.store = store
        self.sprite: Optional[QImage] = None
        if store.sprite_path and Path(store.sprite_path).exists():
            img = QImage(str(store.sprite_path))
            self.sprite = img if not img.isNull() else None
        self._cache: dict[tuple[int, int, bool], QPixmap] = {}

    def _placeholder(self, size: int) -> QPixmap:
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor(60, 68, 92))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(0, 0, size, size, size * 0.2, size * 0.2)
        p.setPen(QColor(200, 208, 225))
        f = _ui_font(max(8, int(size * 0.42)), True)
        p.setFont(f)
        p.drawText(pm.rect(), Qt.AlignCenter, "?")
        p.end()
        return pm

    def augment_pixmap(self, cell: int, size: int = 44, rounded: bool = True) -> QPixmap:
        key = (int(cell), int(size), bool(rounded))
        if key in self._cache:
            return self._cache[key]
        if self.sprite is None or cell is None or cell < 0:
            pm = self._placeholder(size)
            self._cache[key] = pm
            return pm

        col = int(cell) % vision.SPRITE_COLS
        row = int(cell) // vision.SPRITE_COLS
        crop = self.sprite.copy(col * vision.SPRITE_CELL, row * vision.SPRITE_CELL, vision.SPRITE_CELL, vision.SPRITE_CELL)
        scaled = crop.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        if not rounded:
            pm = QPixmap.fromImage(scaled)
            self._cache[key] = pm
            return pm
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, size, size), size * 0.22, size * 0.22)
        p.setClipPath(path)
        p.drawImage(0, 0, scaled)
        p.end()
        self._cache[key] = pm
        return pm

    def augment_icon(self, cell: int) -> QIcon:
        return QIcon(self.augment_pixmap(cell, 28))


_ICON_TIMEOUT = 4.0
_ICON_MIN_BYTES = 64
_ICON_TLS = threading.local()


def _image_magic_ok(head: bytes) -> bool:
    """PNG / JPEG / WEBP magic bytes check (rejects HTML error pages etc.)."""
    if not head:
        return False
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if head.startswith(b"\xff\xd8\xff"):
        return True
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return True
    return False


def _looks_like_image(blob: Optional[bytes]) -> bool:
    """True only for a non-tiny blob that really starts like an image file."""
    return bool(blob) and len(blob) >= _ICON_MIN_BYTES and _image_magic_ok(blob[:16])


def _http_get_bytes(url: str, timeout: float = _ICON_TIMEOUT) -> Optional[bytes]:
    """GET an icon over a per-thread keep-alive connection (None on any failure).

    A reused (possibly stale) keep-alive socket is reconnected once; a fresh
    request that fails is not retried, so a dead URL cannot loop or stall.
    """
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
        port = parts.port or (443 if parts.scheme == "https" else 80)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        key = (parts.scheme, parts.hostname, port)
        conns = getattr(_ICON_TLS, "conns", None)
        if conns is None:
            conns = {}
            _ICON_TLS.conns = conns
        headers = {
            "User-Agent": sync_data.USER_AGENT,
            "Accept": "image/png,image/*;q=0.8,*/*;q=0.5",
            "Connection": "keep-alive",
        }
        for _attempt in (0, 1):
            conn = conns.get(key)
            reused = conn is not None
            try:
                if conn is None:
                    cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
                    conn = cls(parts.hostname, port, timeout=timeout)
                    conns[key] = conn
                conn.request("GET", path, headers=headers)
                resp = conn.getresponse()
                status = int(getattr(resp, "status", 0) or 0)
                data = resp.read() if status == 200 else b""
                if getattr(resp, "will_close", False):
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conns.pop(key, None)
                return data if status == 200 else None
            except Exception:
                try:
                    if conn is not None:
                        conn.close()
                except Exception:
                    pass
                conns.pop(key, None)
                if not reused:
                    return None
                # stale keep-alive socket → one fresh reconnect
        return None
    except Exception:
        return None


class _ParallelIconStore(QObject):
    """Parallel Data Dragon icon downloader with a permanent disk cache.

    * ``pixmap(key)`` — memory cache → valid PNG on disk (no network) → None.
    * ``request(key)`` — queue a missing icon; downloads run in a small
      ThreadPoolExecutor (10 workers) with short timeouts, keep-alive HTTP
      connections and no blind retries.
    * ``prefetch_all(keys)`` — one background pass at app start that queues
      every icon not already cached on disk, so the UI never waits on a download.
    """

    MAX_WORKERS = 10
    MIN_BYTES = _ICON_MIN_BYTES
    kind = "icon"

    def __init__(self, data_dir: Path, version: str, subdir: str, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.dir = Path(data_dir) / subdir
        self.version = str(version)
        self._pix: dict[Any, QPixmap] = {}
        self._failed: set[Any] = set()
        self._queued: set[Any] = set()
        self._lock = threading.Lock()
        self._stopped = False
        self._executor: Optional[ThreadPoolExecutor] = None
        self._pending = 0
        self._prefetch_thread: Optional[threading.Thread] = None

    # -- subclass hooks -----------------------------------------------------
    def _norm(self, key: Any) -> Any:
        return key

    def _urls(self, key: Any) -> tuple[str, ...]:
        raise NotImplementedError

    # -- disk cache ---------------------------------------------------------
    def _path(self, key: Any) -> Path:
        return self.dir / f"{self._norm(key)}.png"

    def _disk_valid(self, key: Any) -> bool:
        """True when a complete, image-magic file is already sitting on disk."""
        path = self._path(key)
        try:
            if not path.is_file():
                return False
            if path.stat().st_size < self.MIN_BYTES:
                return False
            with open(path, "rb") as f:
                return _image_magic_ok(f.read(16))
        except OSError:
            return False

    # -- public API ---------------------------------------------------------
    def pixmap(self, key: Any) -> Optional[QPixmap]:
        k = self._norm(key)
        pm = self._pix.get(k)
        if pm is not None:
            return pm
        path = self._path(k)
        if not path.is_file():
            return None
        try:
            data = path.read_bytes()
        except OSError:
            return None
        if not _looks_like_image(data):
            return None
        pm = QPixmap()
        if not pm.loadFromData(data) or pm.isNull():
            return None
        self._pix[k] = pm
        return pm

    def request(self, key: Any) -> None:
        try:
            k = self._norm(key)
        except Exception:
            return
        if k is None or k == "" or self._stopped:
            return
        if k in self._pix or k in self._failed or k in self._queued:
            return
        if self._disk_valid(k):
            return   # disk hit → no network; pixmap() decodes it on the GUI thread
        with self._lock:
            if self._stopped or k in self._queued or k in self._failed or k in self._pix:
                return
            self._queued.add(k)
            self._pending += 1
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=self.MAX_WORKERS,
                    thread_name_prefix=f"{self.kind}-icon",
                )
            ex = self._executor
        try:
            ex.submit(self._download_task, k)
        except Exception:
            with self._lock:
                self._queued.discard(k)
                self._pending = max(0, self._pending - 1)

    def prefetch_all(self, keys: Any) -> None:
        """Queue every not-yet-cached icon from one background thread."""
        if self._stopped:
            return
        ids = list(keys)

        def _run() -> None:
            for k in ids:
                if self._stopped:
                    return
                try:
                    self.request(k)
                except Exception:
                    pass

        t = threading.Thread(target=_run, name=f"{self.kind}-icon-prefetch", daemon=True)
        self._prefetch_thread = t
        t.start()

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """Block until every queued download has finished (used by tests)."""
        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline:
            t = self._prefetch_thread
            if t is not None and t.is_alive():
                time.sleep(0.01)
                continue
            with self._lock:
                if self._pending <= 0:
                    return True
            time.sleep(0.01)
        return False

    def stop(self) -> None:
        self._stopped = True
        ex = self._executor
        self._executor = None
        if ex is not None:
            try:
                ex.shutdown(wait=False, cancel_futures=True)
            except TypeError:  # pragma: no cover - Python < 3.9
                ex.shutdown(wait=False)

    # -- worker -------------------------------------------------------------
    def _download_task(self, k: Any) -> None:
        try:
            if self._stopped:
                return
            if self._disk_valid(k):
                return
            blob: Optional[bytes] = None
            for url in self._urls(k):
                if self._stopped:
                    return
                data = _http_get_bytes(url)
                if _looks_like_image(data):
                    blob = data
                    break
            if blob is None:
                with self._lock:
                    self._failed.add(k)
                return
            try:
                self.dir.mkdir(parents=True, exist_ok=True)
                path = self._path(k)
                tmp = path.with_suffix(".png.tmp")
                tmp.write_bytes(blob)
                os.replace(tmp, path)
            except OSError:
                with self._lock:
                    self._failed.add(k)
                return
            self.updated.emit(k)
        except Exception:
            with self._lock:
                self._failed.add(k)
        finally:
            with self._lock:
                self._queued.discard(k)
                self._pending = max(0, self._pending - 1)


class ItemIconStore(_ParallelIconStore):
    """Data Dragon item icon cache: parallel download + permanent disk cache."""

    updated = Signal(int)
    kind = "item"

    def __init__(self, data_dir: Path, version: str, parent: Optional[QObject] = None):
        super().__init__(data_dir, version, "item_icons", parent)

    def _norm(self, key: Any) -> int:
        return int(key)

    def _urls(self, item_id: int) -> tuple[str, ...]:
        v = self.version
        return (
            f"https://ddragon.leagueoflegends.com/cdn/{v}/img/item/{item_id}.png",
            f"https://onnj.gg/gimg/dd/cdn/{v}/img/item/{item_id}.png",
        )


class ChampionIconStore(_ParallelIconStore):
    """Data Dragon champion portrait cache: parallel download + disk cache."""

    updated = Signal(str)
    kind = "champion"

    def __init__(self, data_dir: Path, version: str, parent: Optional[QObject] = None):
        super().__init__(data_dir, version, "champion_icons", parent)

    def _norm(self, key: Any) -> str:
        return str(key)

    def _urls(self, champion_id: str) -> tuple[str, ...]:
        v = self.version
        return (
            f"https://ddragon.leagueoflegends.com/cdn/{v}/img/champion/{champion_id}.png",
            f"https://onnj.gg/gimg/dd/cdn/{v}/img/champion/{champion_id}.png",
        )


# ---------------------------------------------------------------------------
# Global hotkeys (Windows RegisterHotKey); Qt shortcuts as fallback
# ---------------------------------------------------------------------------

HOTKEY_DEFS = {
    2: ("F7", 0x0000, 0x76),
    5: ("F10", 0x0000, 0x79),
    6: ("Ctrl+Q", 0x0002, 0x51),
}
WM_HOTKEY = 0x0312
MOD_NOREPEAT = 0x4000


class WinHotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, callback):
        super().__init__()
        self.callback = callback
        self.registered = False

    def register(self) -> bool:
        if sys.platform != "win32":
            return False
        try:
            import ctypes
            user32 = ctypes.windll.user32
            ok_any = False
            for hid, (name, mods, vk) in HOTKEY_DEFS.items():
                if user32.RegisterHotKey(None, hid, mods | MOD_NOREPEAT, vk):
                    ok_any = True
            self.registered = ok_any
            return ok_any
        except Exception:
            return False

    def unregister(self) -> None:
        if sys.platform != "win32" or not self.registered:
            return
        try:
            import ctypes
            user32 = ctypes.windll.user32
            for hid in HOTKEY_DEFS:
                user32.UnregisterHotKey(None, hid)
        except Exception:
            pass
        self.registered = False

    def nativeEventFilter(self, eventType, message):  # noqa: N802 (Qt API)
        try:
            if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                import ctypes
                from ctypes import wintypes
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY:
                    name = HOTKEY_DEFS.get(int(msg.wParam), (None,))[0]
                    if name:
                        QTimer.singleShot(0, lambda n=name: self.callback(n))
                        return True, 0
        except Exception:
            pass
        return False, 0


# ---------------------------------------------------------------------------
# Background workers
# ---------------------------------------------------------------------------


def _win_cursor_and_lbutton() -> Optional[tuple[int, int, bool]]:
    """Return (x, y, left_down) in virtual-screen physical pixels on Windows."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        pt = wintypes.POINT()
        if not ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return None
        down = bool(ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000)
        return int(pt.x), int(pt.y), down
    except Exception:
        return None


def _win_tab_and_cursor() -> Optional[tuple[int, int]]:
    """Return the cursor (x, y) in virtual-screen physical pixels ONLY while
    the Tab key is held (VK_TAB = 0x09). None on non-Windows or when not held."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        if not (user32.GetAsyncKeyState(0x09) & 0x8000):
            return None
        pt = wintypes.POINT()
        if not user32.GetCursorPos(ctypes.byref(pt)):
            return None
        return int(pt.x), int(pt.y)
    except Exception:
        return None


def _hit_card_index(x: int, y: int, rects: list[dict[str, float]]) -> Optional[int]:
    """Return the index of the augment card clicked at (x, y), ignoring the
    small reroll button strip near the very bottom of each card."""
    for i, r in enumerate(rects):
        left, top = float(r.get("left", 0)), float(r.get("top", 0))
        w, h = float(r.get("width", 0)), float(r.get("height", 0))
        if w <= 1 or h <= 1:
            continue
        reroll_guard = max(24.0, h * 0.14)
        if left <= x <= left + w and top <= y <= (top + h - reroll_guard):
            return i
    return None


class CaptureWorker(QThread):
    """Screenshots the monitor ONLY while League of Legends is actually in game,
    recognises augment cards with exact on-screen geometry, and tracks left
    clicks on the cards to auto-record which augment the player just picked.

    Also polls the scoreboard augment tooltip while Tab is held (#5): the crop
    around the mouse cursor is OCR'd and matched against the augment names so a
    game that started mid-augment can still learn the picked augments."""

    detected = Signal(object)       # vision.Detection (with global screen geometry)
    cleared = Signal()              # card row disappeared for several frames
    picked = Signal(int)            # augment id inferred from clicking a card before close
    tooltip_detected = Signal(int)  # augment id recognised from the Tab-hold tooltip (#5)
    status = Signal(str)
    detect_status = Signal(str)     # one-line recent recognition status (⚙ 설정 page only)
    monitor_info = Signal(dict)     # mss monitor rect (physical px)

    # Flicker protection: brief misses never hide the visible overlay; a fully
    # resolved card row appears/rerolls on the FIRST frame (weak/ambiguous rows
    # still need CONFIRM_FRAMES consistent frames).
    MISS_GRACE_FRAMES = 5           # consecutive empty frames before clearing
    MISS_GRACE_SEC = 1.2            # ~1.2 s grace even when frames are slow
    CONFIRM_FRAMES = 2              # consistent frames needed for weak/ambiguous rows
    CONFIDENT_CONFIRM_FRAMES = 1    # immediate appear/reroll for a resolved row
    # Cheap frame reuse: identical/near-identical screens skip detect_cards
    # (OCR + NCC) completely so the loop stays responsive for rerolls.
    FRAME_REUSE_DIFF = 2.0          # mean |diff| of the 96x54 gray thumbnail (0..255)
    IDLE_POLL_SEC = 0.10            # in-game poll while waiting for a card row
    ACTIVE_POLL_SEC = 0.08          # while a card row is showing
    PENDING_POLL_SEC = 0.05         # next frame right after a change was seen
    # A click on a card only commits as the picked augment when the row ends
    # (grace exhausted → cleared) within this many seconds of the click. Grace
    # itself is ~1.2 s, so anything older is a stale click from an earlier
    # screen/round and must never be recorded as the player's pick.
    PICK_COMMIT_MAX_AGE_SEC = 1.8

    def __init__(self, store: engine.DataStore, monitor: int = 1, roi=None, interval: float = 0.10,
                 require_game: bool = True, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.store = store
        self.monitor = monitor
        self.roi = roi
        self.interval = float(interval)
        self.require_game = bool(require_game)
        self._game_active = False
        self._stop = threading.Event()
        self._last_rects: list[dict[str, float]] = []
        self._last_card_ids: list[Optional[int]] = []
        self._pending_pick: Optional[tuple[int, int, float]] = None  # (slot_idx, aug_id, monotonic_t)
        self._prev_lbutton = False
        self._ocr_label = "Windows OCR + 아이콘 보조"
        self._ocr_reason = ""
        self._summoner_name = ""
        self._picked_ids: set[int] = set()
        self._tab_watcher = win_ocr.TooltipAugmentWatcher(min_confirm=2)
        self._last_tooltip_poll = 0.0
        # frame-hold / hysteresis state
        self._had_cards = False
        self._last_key: Any = None
        self._last_emit_key: Any = None
        self._streak = 0
        self._miss_streak = 0
        self._miss_since: Optional[float] = None
        # recognition diagnostics (overlay_detect.log + ⚙ 설정 status)
        self._engine_short = "OCR"
        self._status_text = ""
        self._diag_log_key: Any = None
        self._last_diag: dict[str, Any] = {}
        # frame-reuse cache (last processed frame thumbnail + result)
        self._last_frame_thumb: Any = None
        self._last_frame_det: Any = None
        self._last_frame_diag: Optional[dict[str, Any]] = None
        self._last_cycle_ms: float = 0.0

    def stop(self) -> None:
        self._stop.set()

    def set_game_active(self, active: bool) -> None:
        was = self._game_active
        self._game_active = bool(active)
        if self._game_active and not was:
            # new game: never reuse a frame cached from the previous game
            self._last_frame_thumb = None
            self._last_frame_det = None
            self._last_frame_diag = None

    def set_summoner_name(self, name: str) -> None:
        self._summoner_name = str(name or "")

    def set_picked(self, picks: Any) -> None:
        self._picked_ids = {_int_or(p, -1) for p in (picks or ()) if _int_or(p, -1) >= 0}

    def _poll_tab_tooltip(self, img, reg: dict[str, Any], ocr: Any, names: list[tuple[int, str]]) -> None:
        """#5: while Tab is held, OCR the cursor crop and match the augment tooltip."""
        if ocr is None or not names:
            self._tab_watcher.reset()
            return
        try:
            if not ocr.is_available():
                self._tab_watcher.reset()
                return
        except Exception:
            self._tab_watcher.reset()
            return
        cur = _win_tab_and_cursor()
        if cur is None:
            self._tab_watcher.reset()
            return
        now = time.monotonic()
        if now - self._last_tooltip_poll < 0.35:
            return
        self._last_tooltip_poll = now
        cx = int(cur[0]) - int(reg.get("left", 0))
        cy = int(cur[1]) - int(reg.get("top", 0))
        h, w = img.shape[:2]
        if not (0 <= cx < w and 0 <= cy < h):
            self._tab_watcher.reset()
            return
        crop = vision.crop_around_point(img, cx, cy)
        try:
            text = ocr.recognize_tooltip(crop)
        except Exception:
            return
        aid = self._tab_watcher.update(text, names, already_picked=self._picked_ids)
        if aid is not None:
            self.tooltip_detected.emit(int(aid))

    # -- frame hysteresis (flicker protection) --------------------------------
    def _detection_key(self, det: vision.Detection) -> Any:
        """Identity of one detected card row (augment_id + cell + scale/origin)."""
        cards = list(getattr(det, "cards", None) or [])
        if not cards:
            return ()
        return tuple((c.augment_id, c.cell) for c in cards) + (
            round(cards[0].scale, 1), int(det.origin[0]), int(det.origin[1]),
        )

    def _reset_showing_state(self) -> None:
        self._had_cards = False
        self._last_key = None
        self._last_emit_key = None
        self._streak = 0
        self._miss_streak = 0
        self._miss_since = None

    def on_frame(self, det: Optional[vision.Detection], now: Optional[float] = None) -> str:
        """Advance the detection hysteresis by one captured frame.

        Returns one of: ``idle`` (nothing showing), ``grace`` (brief miss —
        overlay kept), ``cleared`` (grace exhausted → cleared emitted),
        ``pending`` (change seen, waiting for the 2nd consistent frame),
        ``detected`` (new card row emitted) or ``same`` (repeat of what is shown).
        """
        now = time.monotonic() if now is None else float(now)
        if det is None or not getattr(det, "cards", None):
            if not self._had_cards:
                return "idle"
            if self._miss_since is None:
                self._miss_since = now
            self._miss_streak += 1
            self._last_key = None
            self._streak = 0
            if (self._miss_streak >= self.MISS_GRACE_FRAMES
                    or (now - self._miss_since) >= self.MISS_GRACE_SEC):
                pending = self._pending_pick
                self._pending_pick = None
                self._reset_showing_state()
                self._last_rects = []
                self._last_card_ids = []
                if pending is not None:
                    age = float(now) - float(pending[2])
                    if 0.0 <= age <= self.PICK_COMMIT_MAX_AGE_SEC:
                        _detect_log(
                            f"자동선택 확정: id={int(pending[1])} · 슬롯={int(pending[0])} · "
                            f"클릭 후 {age:.2f}s 만에 카드 줄 종료"
                        )
                        self.picked.emit(int(pending[1]))
                    else:
                        _detect_log(
                            f"자동선택 폐기: 이유=확정 시간 초과({age:.2f}s > "
                            f"{self.PICK_COMMIT_MAX_AGE_SEC:.1f}s) · id={int(pending[1])} · "
                            f"슬롯={int(pending[0])}"
                        )
                self.cleared.emit()
                return "cleared"
            return "grace"

        self._miss_streak = 0
        self._miss_since = None
        key = self._detection_key(det)
        if key == self._last_key:
            self._streak += 1
        else:
            if key != self._last_emit_key:
                # a different card row is appearing (reroll) or a transient frame is
                # still being confirmed: a click recorded on the previous row must never
                # be committed against this one
                self._clear_pending_pick("카드 변경(리롤/새 프레임)")
            self._last_key = key
            self._streak = 1
        names = [
            self.store.augment_name(c.augment_id) if c.augment_id is not None
            else (self.store.augment_name(c.candidates[0]) if c.candidates else "?")
            for c in det.cards
        ]
        self.status.emit("감지: " + " · ".join(names))
        need = self.CONFIDENT_CONFIRM_FRAMES if self._is_confident_detection(det) else self.CONFIRM_FRAMES
        if self._streak >= need and key != self._last_emit_key:
            was_showing = self._had_cards
            if was_showing:
                self._clear_pending_pick("카드 변경(리롤)")   # reroll, not a pick
            self._had_cards = True
            self._last_emit_key = key
            self._last_rects = det.card_rects()
            # ONLY a confirmed augment_id may be recorded as a card of the row.
            # An unresolved card (shared icon, augment_id=None) keeps None so a
            # click on it is never turned into a guessed pick from candidates[0].
            self._last_card_ids = [
                int(c.augment_id) if c.augment_id is not None else None
                for c in det.cards
            ]
            self.detected.emit(det)
            return "detected"
        if key != self._last_emit_key:
            return "pending"
        return "same"

    def on_detected_cards(self, det: Optional[vision.Detection], now: Optional[float] = None) -> str:
        """Alias of `on_frame` (detection hysteresis entry point)."""
        return self.on_frame(det, now)

    def reset_hysteresis(self) -> None:
        """Forget the held card row (game ended / manual reset) without signals."""
        self._clear_pending_pick("초기화")
        self._reset_showing_state()
        self._last_rects = []
        self._last_card_ids = []
        self._pending_pick = None
        self._last_frame_thumb = None
        self._last_frame_det = None
        self._last_frame_diag = None

    def _clear_pending_pick(self, reason: str) -> None:
        """Drop a recorded card click without committing it, logging why."""
        pending = self._pending_pick
        if pending is None:
            return
        self._pending_pick = None
        try:
            _detect_log(
                f"자동선택 폐기: 이유={reason} · id={int(pending[1])} · 슬롯={int(pending[0])}"
            )
        except Exception:
            pass

    @staticmethod
    def _frame_thumb(img: Any) -> Any:
        """Tiny 96x54-ish grayscale thumbnail for cheap frame-change detection."""
        try:
            h, w = img.shape[:2]
            sy = max(1, h // 54)
            sx = max(1, w // 96)
            small = img[::sy, ::sx].astype(np.int16)
            return small.mean(axis=2)
        except Exception:
            return None

    @staticmethod
    def _is_confident_detection(det: Optional[vision.Detection]) -> bool:
        """True when every card of a full 3-4 card row has a resolved id."""
        cards = list(getattr(det, "cards", None) or [])
        # a full 3-4 card row is required; a partial 2-card flicker still needs 2 frames
        if len(cards) < 3:
            return False
        for c in cards:
            if c.augment_id is None:
                return False
            if float(getattr(c, "icon_score", 1.0)) < 0.55 and c.method not in ("win_ocr", "text", "icon+text"):
                return False
        return True

    def _is_in_game(self) -> bool:
        if not self.require_game:
            return True
        if self._game_active:
            return True
        return riot_api.is_game_process_running()

    # -- recognition diagnostics ----------------------------------------------
    def _emit_detect_status(self, text: str) -> None:
        text = str(text or "")
        if not text or text == self._status_text:
            return
        self._status_text = text
        try:
            self.detect_status.emit(text)
        except Exception:
            pass

    def _diag_log_line(self, diag: dict[str, Any]) -> str:
        stage = str(diag.get("stage") or "?")
        try:
            scores = [float(x) for x in (diag.get("scores") or [])]
        except (TypeError, ValueError):
            scores = []
        sc = "/".join(f"{x:.2f}" for x in scores) if scores else "-"
        ocr = [str(t or "-") for t in (diag.get("ocr_texts") or [])]
        ocr_s = " | ".join(ocr) if ocr else "-"
        if stage == "ok":
            ids = diag.get("ids") or []
            names: list[str] = []
            for i in ids:
                try:
                    names.append(self.store.augment_name(int(i)) if i is not None else "?")
                except Exception:
                    names.append("?")
            extra = ""
            if diag.get("rescued"):
                extra = f" · 아이콘 구조 {len(diag['rescued'])}장"
            return (f"감지 {int(diag.get('count') or len(ids))}장 · {diag.get('method', '?')} · "
                    f"점수 {sc} · {', '.join(names)}{extra} · ocr[{ocr_s}]")
        extra = ""
        if diag.get("weak"):
            extra += f" weak={list(diag['weak'])}"
        if diag.get("anvil_kind"):
            extra += f" anvil={diag['anvil_kind']}"
        if diag.get("error"):
            extra += f" error={diag['error']}"
        return f"미감지 · {stage} ({_detect_reason_text(diag)}) · 점수 {sc}{extra} · ocr[{ocr_s}]"

    @staticmethod
    def _diag_timing_text(diag: dict[str, Any]) -> str:
        """Compact latency breakdown: grab / detect (+ OCR, text NCC) ms."""
        parts: list[str] = []
        if diag.get("reused"):
            parts.append(f"재사용(diff {float(diag.get('diff') or 0.0):.1f})")
        if diag.get("grab_ms") is not None:
            parts.append(f"grab {float(diag.get('grab_ms') or 0.0):.0f}ms")
        if diag.get("detect_ms") is not None:
            parts.append(f"detect {float(diag.get('detect_ms') or 0.0):.0f}ms")
        if diag.get("ocr_ms") is not None:
            parts.append(f"OCR {float(diag.get('ocr_ms') or 0.0):.0f}ms/{int(diag.get('ocr_crops') or 0)}장")
        if diag.get("refine_ms") is not None:
            parts.append(f"NCC {float(diag.get('refine_ms') or 0.0):.0f}ms")
        return (" · " + " · ".join(parts)) if parts else ""

    def _record_diag(self, diag: dict[str, Any], det: Optional[vision.Detection] = None) -> None:
        """Record one frame's recognition outcome (status line + detect log)."""
        diag = dict(diag or {})
        self._last_diag = diag
        self._emit_detect_status(_detect_status_text(self._engine_short, diag))
        stage = str(diag.get("stage") or "")
        try:
            ids_key = tuple(diag.get("ids") or ())
        except TypeError:
            ids_key = ()
        slow = (
            float(diag.get("detect_ms") or 0.0) >= 400.0
            or float(diag.get("ocr_ms") or 0.0) >= 300.0
            or float(diag.get("refine_ms") or 0.0) >= 200.0
        )
        key = (
            stage, diag.get("count"), ids_key,
            tuple(diag.get("weak") or ()), str(diag.get("anvil_kind") or ""),
            str(diag.get("error") or ""), bool(slow), bool(diag.get("reused")),
        )
        if key == self._diag_log_key:
            return
        self._diag_log_key = key
        _detect_log(self._diag_log_line(diag) + self._diag_timing_text(diag))

    def _poll_card_click(self) -> None:
        if not self._last_rects:
            self._prev_lbutton = False
            return
        cur = _win_cursor_and_lbutton()
        if cur is None:
            return
        cx, cy, down = cur
        if down and not self._prev_lbutton:
            idx = _hit_card_index(cx, cy, self._last_rects)
            if idx is not None:
                self._handle_card_click(idx)
        self._prev_lbutton = down

    def _handle_card_click(self, idx: int, now: Optional[float] = None) -> bool:
        """Record a left click on card slot `idx` as a *candidate* pick.

        Only a confirmed id of a stable, currently shown card row qualifies.
        Clicks during the miss-grace window, while a new/rerolled frame is
        still being confirmed, or on an unresolved card (augment_id=None) are
        ignored and logged. Returns True when `_pending_pick` was recorded.
        """
        if not self._had_cards or not self._last_rects:
            _detect_log(f"자동선택 보류: 이유=표시 중인 카드 없음 · 슬롯={int(idx)}")
            return False
        if self._miss_streak > 0:
            _detect_log(f"자동선택 보류: 이유=유예 상태(grace) · 슬롯={int(idx)}")
            return False
        if self._streak < 1 or self._last_key is None or self._last_key != self._last_emit_key:
            _detect_log(f"자동선택 보류: 이유=새 프레임 확인 중(리롤/변경) · 슬롯={int(idx)}")
            return False
        if int(idx) < 0 or int(idx) >= len(self._last_card_ids):
            _detect_log(f"자동선택 보류: 이유=슬롯 범위 밖 · 슬롯={int(idx)}")
            return False
        aid = self._last_card_ids[int(idx)]
        if aid is None or int(aid) < 0:
            _detect_log(f"자동선택 보류: 이유=미확정 카드(증강 id 없음) · 슬롯={int(idx)}")
            return False
        ts = time.monotonic() if now is None else float(now)
        self._pending_pick = (int(idx), int(aid), ts)
        _detect_log(f"자동선택 후보: id={int(aid)} · 슬롯={int(idx)}")
        return True

    def run(self) -> None:  # noqa: D401
        ocr = None
        try:
            bank = vision.IconBank.from_store(self.store)
            matcher = vision.TextMatcher(self.store)
            try:
                ocr = win_ocr.WinOcrEngine()
            except Exception as e:
                ocr = None
                ocr_reason = f"초기화 오류: {e}"
            else:
                ocr_reason = "" if ocr.is_available() else ocr.status_reason()
            if ocr is not None and ocr.is_available():
                self._ocr_label = "Windows OCR + 아이콘 보조"
                self._engine_short = "OCR"
            else:
                self._ocr_label = "아이콘 매칭 (Windows OCR 미지원)"
                self._engine_short = "아이콘"
                if ocr_reason:
                    self._ocr_reason = ocr_reason
            self.status.emit(f"인식 엔진: {self._ocr_label}")
            self._emit_detect_status(_detect_status_text(self._engine_short, {}))
            grabber = vision.ScreenGrabber(self.monitor, self.roi)
            mons = grabber.monitors()
            idx = self.monitor if (0 < self.monitor < len(mons)) else (1 if len(mons) > 1 else 0)
            mon = mons[idx]
            self.monitor_info.emit({
                "left": int(mon["left"]),
                "top": int(mon["top"]),
                "width": int(mon["width"]),
                "height": int(mon["height"]),
            })
        except Exception as e:
            self.status.emit(f"캡처 시작 실패: {e}")
            return
        all_listed = [int(a["id"]) for a in self.store.listed_augments]
        all_names = [(int(a["id"]), str(a.get("name", ""))) for a in self.store.listed_augments]
        self.status.emit(f"LoL 게임 대기 중 (게임 시작 시 자동 동작) · {self._ocr_label}")
        last_none = None
        while not self._stop.is_set():
            if not self._is_in_game():
                self._last_frame_thumb = None
                self._last_frame_det = None
                self._last_frame_diag = None
                if self._had_cards:
                    self._clear_pending_pick("게임 종료/대기")
                    self._reset_showing_state()
                    self._last_rects = []
                    self._last_card_ids = []
                    self._pending_pick = None
                    self.cleared.emit()
                if last_none != "no_game":
                    last_none = "no_game"
                    self.status.emit(f"LoL 게임 대기 중 (게임 시작 시 자동 동작) · {self._ocr_label}")
                    self._emit_detect_status(f"{self._engine_short} · 대기 중")
                    self._diag_log_key = None
                self._sleep(1.0, poll_click=False)
                continue
            cycle_t0 = time.perf_counter()
            diag: dict[str, Any] = {}
            try:
                reg = grabber.region()
                t_grab = time.perf_counter()
                img = grabber.grab()
                grab_ms = (time.perf_counter() - t_grab) * 1000.0
                thumb = self._frame_thumb(img)
                diff = None
                reused = False
                if (thumb is not None and self._last_frame_thumb is not None
                        and self._last_frame_diag is not None):
                    try:
                        diff = float(np.abs(thumb - self._last_frame_thumb).mean())
                    except Exception:
                        diff = None
                    if diff is not None and diff <= float(self.FRAME_REUSE_DIFF):
                        reused = True
                if reused:
                    # same screen: skip detect_cards (OCR + NCC) completely
                    det = self._last_frame_det
                    diag = dict(self._last_frame_diag or {})
                    diag["reused"] = True
                    diag["diff"] = round(float(diff), 2)
                    diag["grab_ms"] = round(grab_ms, 1)
                    diag["detect_ms"] = 0.0
                else:
                    t_det = time.perf_counter()
                    det = vision.detect_cards(
                        img, bank, text_matcher=matcher, all_listed_ids=all_listed,
                        origin=(int(reg["left"]), int(reg["top"])),
                        ocr_engine=ocr, augment_names=all_names,
                        in_offer_round=bool(self._had_cards),
                        diag=diag,
                    )
                    detect_ms = (time.perf_counter() - t_det) * 1000.0
                    diag["grab_ms"] = round(grab_ms, 1)
                    diag["detect_ms"] = round(detect_ms, 1)
                    diag["diff"] = None if diff is None else round(float(diff), 2)
                    self._last_frame_thumb = thumb
                    self._last_frame_det = det
                    self._last_frame_diag = dict(diag)
            except Exception as e:
                self._record_diag({"stage": "error", "error": str(e)}, None)
                self.status.emit(f"캡처 오류: {e}")
                self._sleep(1.5, poll_click=False)
                continue
            try:
                self._record_diag(diag, det)
            except Exception:
                pass
            try:
                self._poll_tab_tooltip(img, reg, ocr, all_names)
            except Exception:
                pass
            action = self.on_frame(det)
            self._last_cycle_ms = (time.perf_counter() - cycle_t0) * 1000.0
            if action in ("idle", "cleared", "grace"):
                if action == "idle" or action == "cleared":
                    if last_none != "waiting":
                        last_none = "waiting"
                        self.status.emit(f"게임 중 · 증강이 뜨길 기다리는 중… ({self._ocr_label})")
                self._sleep(float(self.interval), poll_click=self._had_cards)
            else:
                last_none = None
                # pending change → immediate next frame; showing → tight poll
                wait = self.PENDING_POLL_SEC if action == "pending" else self.ACTIVE_POLL_SEC
                self._sleep(wait, poll_click=self._had_cards)
        try:
            grabber.close()
        except Exception:
            pass
        try:
            if ocr is not None:
                ocr.close()
        except Exception:
            pass

    def _sleep(self, seconds: float, poll_click: bool = False) -> None:
        end = time.monotonic() + max(0.0, float(seconds))
        while True:
            if self._stop.is_set():
                return
            if poll_click:
                self._poll_card_click()
            rem = end - time.monotonic()
            if rem <= 0.0:
                return
            time.sleep(min(0.02, rem))


class SyncWorker(QThread):
    finished_result = Signal(bool, str)

    def __init__(self, data_dir: Path, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.data_dir = Path(data_dir)

    def run(self) -> None:
        try:
            rc = sync_data.sync(self.data_dir, force=True, log=lambda *a, **k: None)
            if rc == 0:
                meta = {}
                try:
                    meta = json.loads((self.data_dir / "meta.json").read_text(encoding="utf-8"))
                except Exception:
                    pass
                self.finished_result.emit(True, f"동기화 완료 · 패치 {meta.get('version', '?')}")
            else:
                self.finished_result.emit(False, "동기화 실패")
        except Exception as e:
            self.finished_result.emit(False, f"동기화 실패: {e}")


class LiveGameWorker(QThread):
    """Polls the Live Client Data API (127.0.0.1:2999) every ~2s in game and
    checks the LCU lockfile every ~4s when idle. Pushes our shop item set to
    the LCU whenever the desired set changes (retrying while no client yet)."""

    live = Signal(dict)            # parsed live info or idle payload
    push_result = Signal(bool, str)

    def __init__(self, parent: Optional[QObject] = None, store: Any = None):
        super().__init__(parent)
        self._store = store
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._desired_set: Optional[dict[str, Any]] = None
        self._desired_sig: Any = None
        self._force = False
        self._started_once = False

    def stop(self) -> None:
        self._stop.set()

    def set_item_set(self, sig: Any, item_set: Optional[dict[str, Any]]) -> None:
        with self._lock:
            self._desired_sig = sig
            self._desired_set = item_set
            self._force = item_set is not None

    def push_now(self) -> None:
        with self._lock:
            self._force = True

    def run(self) -> None:  # noqa: D401
        last_pushed_sig: Any = None
        last_attempt = 0.0
        last_fail_emit = 0.0
        last_in_game = False
        self._started_once = True
        while not self._stop.is_set():
            info: Optional[dict[str, Any]] = None
            try:
                info = riot_api.fetch_live_game(store=self._store)
            except Exception:
                info = None
            if info is None and last_in_game:
                # one transient Live Client timeout (lag spike / loading) must
                # not look like game end and reset the round: retry once first
                time.sleep(0.35)
                try:
                    info = riot_api.fetch_live_game(store=self._store)
                except Exception:
                    info = None
            if info:
                last_in_game = True
                try:
                    self.live.emit(info)
                except Exception:
                    pass
                poll = 2.0
            else:
                last_in_game = False
                payload: dict[str, Any] = {"in_game": False, "lcu": False, "champ_select_champion": None}
                linfo = None
                try:
                    linfo = riot_api.lockfile_info()
                except Exception:
                    linfo = None
                if linfo:
                    payload["lcu"] = True
                    try:
                        cid = riot_api.LCUClient(linfo, timeout=1.2).get_champ_select_champion_id()
                    except Exception:
                        cid = None
                    if cid:
                        payload["champ_select_champion"] = int(cid)
                try:
                    self.live.emit(payload)
                except Exception:
                    pass
                poll = 4.0

            with self._lock:
                sig = self._desired_sig
                iset = self._desired_set
                force = self._force
                self._force = False
            now = time.time()
            if iset is not None and (force or sig != last_pushed_sig):
                min_gap = 0.0 if force else 8.0
                if now - last_attempt >= min_gap:
                    last_attempt = now
                    ok, msg = False, "LCU 연결 실패"
                    try:
                        ok, msg = riot_api.push_item_set_via_lcu(iset)
                    except Exception as e:
                        ok, msg = False, f"LCU 연결 실패: {e}"
                    if ok:
                        last_pushed_sig = sig
                        self.push_result.emit(True, msg)
                    elif force or (now - last_fail_emit >= 20.0):
                        last_fail_emit = now
                        self.push_result.emit(False, msg)
            self._sleep(poll)

    def _sleep(self, seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end:
            if self._stop.is_set():
                return
            time.sleep(0.05)


# ---------------------------------------------------------------------------
# Small widgets
# ---------------------------------------------------------------------------


class ClickLabel(QLabel):
    """A QLabel that emits `clicked` on left mouse press."""

    clicked = Signal()

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton:
            self.clicked.emit()
            e.accept()
        else:
            super().mousePressEvent(e)


class ItemChip(QFrame):
    """One item slot: compact icon tile + order / owned ✓ badge only.

    The exact Korean item name lives in the hover tooltip — no redundant text.
    """

    SIZE = 26

    def __init__(self, item: dict[str, Any], icons: Optional[ItemIconStore], compact: bool = True, parent=None):
        super().__init__(parent)
        self.setObjectName("itemChip")
        self.item = item
        self.name = str(item.get("name", ""))
        self.iid = int(item.get("id", 0) or 0)
        self._icons = icons
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setToolTip(self.name)

        self.icon_label = QLabel(self)
        self.icon_label.setFixedSize(self.SIZE, self.SIZE)
        self.icon_label.setAlignment(Qt.AlignCenter)
        self.icon_label.setToolTip(self.name)
        self.icon_label.setStyleSheet("border-radius: 6px;")

        order = item.get("order")
        owned = bool(item.get("owned") or item.get("bought"))
        self.badge = QLabel(self)
        self.badge.setFixedSize(12, 12)
        self.badge.setAlignment(Qt.AlignCenter)
        self.badge.move(self.SIZE - 12, self.SIZE - 12)
        self.badge.setToolTip(self.name)
        if owned:
            self.badge.setText("✓")
            self.badge.setStyleSheet(
                "background: #34d399; color: #04241a; border-radius: 6px; font-size: 9px; font-weight: 800;")
            self.icon_label.setStyleSheet("border: 1.5px solid #34d399; border-radius: 6px;")
        elif order:
            self.badge.setText(str(order))
            self.badge.setStyleSheet(
                "background: #f2d13a; color: #0b0f1e; border-radius: 6px; font-size: 9px; font-weight: 800;")
            self.icon_label.setStyleSheet("border: 1px solid rgba(255,255,255,0.22); border-radius: 6px;")
        else:
            self.icon_label.setStyleSheet("border: 1px solid rgba(255,255,255,0.18); border-radius: 6px;")
        if item.get("dim"):
            try:
                effect = QGraphicsOpacityEffect(self.icon_label)
                effect.setOpacity(0.42)
                self.icon_label.setGraphicsEffect(effect)
            except Exception:
                pass

        self._update_icon()
        if icons is not None and self.iid > 0:
            icons.request(self.iid)
            icons.updated.connect(self._on_icon_updated)

    def _on_icon_updated(self, iid: int) -> None:
        if int(iid) == int(self.iid):
            self._update_icon()

    def _update_icon(self) -> None:
        pm = self._icons.pixmap(self.iid) if self._icons is not None else None
        if pm is not None and not pm.isNull():
            self.icon_label.setPixmap(pm.scaled(self.SIZE - 2, self.SIZE - 2, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            self.icon_label.setStyleSheet(
                self.icon_label.styleSheet()
                + " background: rgba(255,255,255,0.10); color: rgba(255,255,255,0.5);"
            )

    def closeEvent(self, e):  # noqa: N802
        try:
            if self._icons is not None:
                self._icons.updated.disconnect(self._on_icon_updated)
        except Exception:
            pass
        super().closeEvent(e)


class BuildStrip(QWidget):
    """Item build for one camp: optional camp tag + 2-column item chips + weapon hint."""

    def __init__(self, build: dict[str, Any], icons: Optional[ItemIconStore], columns: int = 2, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(1)
        items = build.get("items", [])
        if build.get("camp"):
            tag = QLabel(build["camp"].upper())
            tag.setObjectName("tierBase")
            tag.setFixedWidth(22)
            grid.addWidget(tag, 0, 0)
            col_offset = 1
        else:
            col_offset = 0
        cols = max(1, columns)
        for i, item in enumerate(items):
            chip = ItemChip(item, icons)
            grid.addWidget(chip, i // cols, col_offset + (i % cols))
        for c in range(cols):
            grid.setColumnStretch(col_offset + c, 1)
        lay.addLayout(grid)


class MainBuildStrip(QFrame):
    def __init__(self, icons: Optional[ItemIconStore], columns: int = 3, parent=None):
        super().__init__(parent)
        self.setObjectName("mainBuild")
        self.icons = icons
        self.columns = max(1, int(columns))
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(10, 7, 10, 7)
        self.lay.setSpacing(3)
        self.title = QLabel("")
        self.title.setObjectName("buildTitle")
        self.lay.addWidget(self.title)
        self.body = QVBoxLayout()
        self.body.setSpacing(2)
        self.lay.addLayout(self.body)

    def set_content(self, main_build: Optional[dict[str, Any]]) -> None:
        _take_all(self.body)
        if not main_build:
            self.setVisible(False)
            return
        self.setVisible(True)
        self.title.setText(main_build.get("title", ""))
        for b in main_build.get("builds", []):
            self.body.addWidget(BuildStrip(b, self.icons, columns=self.columns))
        wl = main_build.get("weapon_hint")
        if wl:
            lbl = QLabel(wl)
            lbl.setObjectName("weaponText")
            lbl.setWordWrap(True)
            self.body.addWidget(lbl)


# ---------------------------------------------------------------------------
# Layer A — CardOverlayWindow (fullscreen transparent click-through badges)
# ---------------------------------------------------------------------------

TIER_STYLE: dict[str, tuple[tuple[int, int, int, int], tuple[int, int, int, int], tuple[int, int, int]]] = {
    "S": ((242, 209, 58, 248), (255, 234, 140, 255), (20, 16, 2)),
    "A": ((167, 120, 220, 242), (210, 180, 250, 255), (255, 255, 255)),
    "B": ((56, 189, 248, 240), (150, 222, 255, 255), (6, 25, 40)),
    "C": ((148, 163, 184, 238), (205, 216, 230, 255), (10, 16, 28)),
    "D": ((100, 116, 139, 238), (160, 175, 195, 255), (245, 248, 252)),
}
TIER_NONE_STYLE = ((30, 41, 59, 235), (100, 116, 139, 230), (203, 213, 225))
ACTION_STYLE: dict[str, tuple[str, tuple[int, int, int, int], tuple[int, int, int, int], tuple[int, int, int]]] = {
    "take": ("★ 선택", (242, 209, 58, 250), (255, 238, 150, 255), (20, 16, 2)),
    "pick": ("고르세요", (242, 209, 58, 250), (255, 238, 150, 255), (20, 16, 2)),
    "reroll": ("↻ 리롤", (56, 211, 232, 242), (150, 235, 245, 255), (4, 33, 42)),
    "keep": ("남기기", (52, 211, 153, 242), (140, 240, 200, 255), (4, 36, 26)),
}
MUST_STYLE = ((244, 63, 94, 248), (255, 160, 180, 255), (255, 255, 255))
REASON_STYLE: dict[str, tuple[tuple[int, int, int, int], tuple[int, int, int, int], tuple[int, int, int]]] = {
    "synergy": ((10, 46, 36, 228), (52, 211, 153, 235), (167, 243, 208)),
    "fit": ((10, 46, 36, 228), (52, 211, 153, 235), (167, 243, 208)),
    "anti": ((58, 16, 26, 232), (251, 113, 133, 235), (254, 205, 211)),
    "fit_bad": ((58, 16, 26, 232), (251, 113, 133, 235), (254, 205, 211)),
    "item": ((14, 34, 62, 232), (96, 165, 250, 235), (191, 219, 254)),
    "risky": ((58, 42, 8, 235), (252, 211, 77, 238), (253, 230, 138)),
    "nodata": ((26, 32, 46, 228), (100, 116, 139, 225), (203, 213, 225)),
}


def _pill_rows(specs: list[tuple[str, str, Any]], font: QFont, max_width: float) -> list[list[tuple[tuple[str, str, Any], float]]]:
    """Wrap `(kind, text, style)` pill specs into rows no wider than max_width."""
    fm = QFontMetrics(font)
    rows: list[list[tuple[tuple[str, str, Any], float]]] = []
    cur: list[tuple[tuple[str, str, Any], float]] = []
    cur_w = 0.0
    for spec in specs:
        w = float(fm.horizontalAdvance(spec[1]) + 20)
        extra = w + (4.0 if cur else 0.0)
        if cur and cur_w + extra > max_width:
            rows.append(cur)
            cur = []
            cur_w = 0.0
            extra = w
        cur.append((spec, w))
        cur_w += extra
    if cur:
        rows.append(cur)
    return rows


def _draw_glass_pill(p: QPainter, rect: QRectF, text: str, style: Any, font: QFont) -> None:
    bg, border, fg = style
    radius = rect.height() / 2.0
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    shadow = QPainterPath()
    shadow.addRoundedRect(rect.translated(0.0, 1.5), radius, radius)
    p.fillPath(shadow, QColor(0, 0, 0, 80))
    p.fillPath(path, _rgba(bg))
    pen = QPen(_rgba(border))
    pen.setWidthF(1.1)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    p.setPen(_rgba(fg))
    p.setFont(font)
    p.drawText(_aligned(rect.adjusted(4.0, 0.0, -4.0, 0.0)), Qt.AlignCenter, text)


PANEL_BG = (8, 13, 24, 234)


def _draw_card_panel(p: QPainter, panel: dict[str, Any], shift: QPointF, flash: float,
                     header_font: QFont, reason_font: QFont) -> None:
    """Draw one unified dark-glass panel strictly above an augment card.

    The panel carries the header pills (tier / verdict / must) and the full
    word-wrapped Korean reason lines, plus a small pointer triangle that links
    it to the card below. Everything drawn here stays above the card's top edge.
    """
    rect: QRectF = panel["rect"].translated(shift)
    radius = float(panel.get("radius", 10.0))
    accent = panel["accent"]
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    ptr: QRectF = panel["pointer_rect"].translated(shift)
    tip: QPointF = panel["pointer_tip"] + shift
    tri = QPainterPath()
    tri.moveTo(ptr.left(), ptr.top())
    tri.lineTo(ptr.right(), ptr.top())
    tri.lineTo(tip.x(), tip.y())
    tri.closeSubpath()

    # soft drop shadow under the panel and its pointer
    shadow = QPainterPath()
    shadow.addRoundedRect(rect.translated(0.0, 2.0), radius, radius)
    p.fillPath(shadow, QColor(0, 0, 0, 110))
    p.fillPath(tri.translated(0.0, 1.5), QColor(0, 0, 0, 80))

    # dark glass body + pointer fill
    p.fillPath(path, _rgba(PANEL_BG))
    p.fillPath(tri, _rgba(PANEL_BG))

    # cyan/sky border pulse on a reroll transition
    if flash > 0.01:
        glow = QPen(QColor(56, 189, 248, int(235 * min(1.0, flash))))
        glow.setWidthF(2.2 + 1.4 * flash)
        p.setPen(glow)
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        glow_edges = QPainterPath()
        glow_edges.moveTo(ptr.left(), ptr.top())
        glow_edges.lineTo(tip.x(), tip.y())
        glow_edges.lineTo(ptr.right(), ptr.top())
        p.drawPath(glow_edges)

    # accent border matching the card's tier / verdict, pointer edges included
    pen = QPen(_rgba(accent[1]))
    pen.setWidthF(1.2)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    edges = QPainterPath()
    edges.moveTo(ptr.left(), ptr.top())
    edges.lineTo(tip.x(), tip.y())
    edges.lineTo(ptr.right(), ptr.top())
    p.drawPath(edges)

    # everything inside is clipped to the panel so nothing can spill out or
    # reach the card area below
    p.save()
    p.setClipRect(rect)
    for pill in panel["pills"]:
        _draw_glass_pill(p, pill["rect"].translated(shift), pill["text"], pill["style"], header_font)
    for rs in panel["reasons"]:
        bar = rs["bar_rect"].translated(shift)
        bar_path = QPainterPath()
        bar_path.addRoundedRect(bar, 1.5, 1.5)
        p.fillPath(bar_path, _rgba(rs["style"][1]))
        p.setPen(_rgba(rs["style"][2]))
        p.setFont(reason_font)
        p.drawText(
            _aligned(rs["text_rect"].translated(shift)),
            Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignTop,
            rs["text"],
        )
    p.restore()


class CardOverlayWindow(QWidget):
    """Layer A: fullscreen transparent click-through overlay over the target
    monitor. Every detected augment card gets ONE unified dark-glass panel
    strictly above it: header pills (tier / verdict / must) + full-sentence
    Korean reason lines with clean word-wrap, plus a pointer triangle toward
    the card. Nothing is ever drawn below the card top (the space below the
    cards is left completely free for Blitz.gg and in-game reroll buttons).
    Invisible when no card is detected. Plays a smooth fade/upward-slide/
    cyan border-pulse transition on slots whose augment or reason changes
    (e.g. after a reroll)."""

    TOP_H = 24.0             # header pill height (13px bold header font)
    GAP = 4.0                # gap between header pills
    ROW_GAP = 3.0            # gap between wrapped header pill rows
    CARD_GAP = 14.0          # panel bottom → card top gap (pointer 6px + 4px slide + glow stay clear of the card)
    PANEL_PAD_X = 10.0
    PANEL_PAD_TOP = 8.0
    PANEL_PAD_BOTTOM = 9.0
    PANEL_EXTRA_W = 16.0     # panel may be at most card width + 16 (8px per side)
    PANEL_RADIUS = 10.0
    HEADER_BODY_GAP = 6.0
    HEADER_PX = 13           # S/A/B/C/D pill, 선택/리롤/남기기, 필수 tag font
    REASON_BAR_W = 3.0
    REASON_BAR_GAP = 7.0
    REASON_BLOCK_GAP = 4.0
    REASON_MIN_H = 17.0
    POINTER_W = 12.0
    POINTER_H = 6.0
    SLIDE = 4.0              # max upward slide during the transition (keeps pointer above card)
    EDGE_MARGIN = 4.0
    REASON_PX = 12           # special-note reason line font
    REASON_PX_MIN = 9        # shrink floor when the space above the card is tight
    ANIM_MS = 480.0

    def __init__(self, icons: "Icons", parent=None):
        super().__init__(parent)
        self.icons = icons
        self.entries: list[dict[str, Any]] = []
        self.layout_records: list[dict[str, Any]] = []
        self.monitor_rect: Optional[dict[str, int]] = None
        self.screen_geo = QRect(0, 0, 1920, 1080)
        self.dpr = 1.0
        self._card_sigs: dict[int, tuple] = {}
        self._card_anim: dict[int, float] = {}   # card index -> monotonic start time
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._on_anim_tick)
        self.setWindowTitle("ARAM Mayhem Card Overlay")
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
            Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)

    def _on_anim_tick(self) -> None:
        now = time.monotonic()
        dur = self.ANIM_MS / 1000.0
        expired = [idx for idx, t0 in self._card_anim.items() if (now - t0) >= dur]
        for idx in expired:
            self._card_anim.pop(idx, None)
        if not self._card_anim:
            self._anim_timer.stop()
        self.update()

    # -- geometry -----------------------------------------------------------
    def configure(self, monitor_rect: dict[str, int], screen_geo: QRect, dpr: float = 1.0) -> None:
        """`monitor_rect` is the mss physical monitor rect; `screen_geo` the Qt
        logical QScreen geometry; `dpr` = screen.devicePixelRatio()."""
        self.monitor_rect = dict(monitor_rect)
        self.screen_geo = QRect(screen_geo)
        self.dpr = float(dpr or 1.0)
        self.setGeometry(self.screen_geo)
        if self.entries:
            self.layout_records = self._compute_layout()
            self.update()

    def _fallback_monitor_rect(self) -> dict[str, int]:
        g = self.screen_geo
        return {
            "left": int(round(g.x() * self.dpr)),
            "top": int(round(g.y() * self.dpr)),
            "width": int(round(g.width() * self.dpr)),
            "height": int(round(g.height() * self.dpr)),
        }

    # -- content ------------------------------------------------------------
    def set_cards(self, det: "vision.Detection", payloads: list[dict[str, Any]], store=None) -> None:
        if self.monitor_rect is None:
            self.monitor_rect = self._fallback_monitor_rect()
        rects = det.card_rects()
        entries: list[dict[str, Any]] = []
        for i, r in enumerate(rects):
            if r["width"] <= 1 or r["height"] <= 1:
                continue
            gx = self.screen_geo.x() + (r["left"] - self.monitor_rect["left"]) / self.dpr
            gy = self.screen_geo.y() + (r["top"] - self.monitor_rect["top"]) / self.dpr
            gw = r["width"] / self.dpr
            gh = r["height"] / self.dpr
            local = QRectF(gx - self.screen_geo.x(), gy - self.screen_geo.y(), gw, gh)
            if i < len(payloads) and isinstance(payloads[i], dict):
                card = payloads[i]
            else:
                card = {
                    "name": "?", "tier": None, "base": None, "tier_changed": False,
                    "action": None, "action_label": None, "must": False,
                    "reasons": [{"kind": "nodata", "text": "표본 부족 · 추천 데이터 없음"}],
                }
            entries.append({"index": i, "rect": local, "card": card})
        now = time.monotonic()
        new_sigs: dict[int, tuple] = {}
        had_any = bool(self._card_sigs)
        for ent in entries:
            idx = ent["index"]
            card = ent["card"]
            sig = (
                card.get("id"),
                card.get("name"),
                card.get("tier"),
                card.get("action"),
                tuple(str(r.get("text") or "") for r in (card.get("reasons") or [])),
            )
            new_sigs[idx] = sig
            # Trigger transition animation when a slot appears or changes (e.g. reroll)
            if (not had_any) or (self._card_sigs.get(idx) != sig):
                self._card_anim[idx] = now
        self._card_sigs = new_sigs
        self.entries = entries
        self.layout_records = self._compute_layout()
        if entries:
            self.show_overlay()
            if self._card_anim and not self._anim_timer.isActive():
                self._anim_timer.start()
        else:
            self._card_anim.clear()
            self._anim_timer.stop()
            self.hide()
        self.update()

    def clear(self) -> None:
        if self.entries or self.layout_records:
            self.entries = []
            self.layout_records = []
            self._card_sigs.clear()
            self._card_anim.clear()
            self._anim_timer.stop()
            self.update()
        if self.isVisible():
            self.hide()

    def show_overlay(self) -> None:
        if not self.isVisible():
            self.show()
        try:
            self.raise_()
        except Exception:
            pass

    # -- layout -------------------------------------------------------------
    @staticmethod
    def _panel_specs(card: dict[str, Any]) -> list[tuple[str, str, Any]]:
        """Header pill specs (tier / verdict / must) for one card."""
        specs: list[tuple[str, str, Any]] = []
        tier = card.get("tier")
        if tier:
            base = card.get("base")
            text = f"{base} → {tier}" if (card.get("tier_changed") and base) else str(tier)
            specs.append(("tier", text, TIER_STYLE.get(str(tier), TIER_STYLE["D"])))
        else:
            global_tier = str(card.get("global_tier") or "")
            if global_tier in TIER_STYLE:
                # no champion-specific tier → show the whole-roster average confidently
                # no champion-specific tier → tier letter only (`C`, `B`, `S` …)
                specs.append(("tier_global", global_tier, TIER_STYLE[global_tier]))
            # no aggregate data either → no tier pill (card stays clean)
        action = card.get("action")
        if action and action in ACTION_STYLE:
            # an already-rerolled / reroll-spent card never shows a 유지/keep badge
            hide_keep = (action == "keep" and bool(card.get("rerolled")))
            # an explicit `action_label: None` means "no badge" (e.g. non-top cards once rerolls run out)
            if not hide_keep and not ("action_label" in card and card.get("action_label") is None):
                label = card.get("action_label") or ACTION_STYLE[action][0]
                specs.append((f"action_{action}", str(label), ACTION_STYLE[action][1:]))
        if card.get("must"):
            specs.append(("must", "필수", MUST_STYLE))
        return specs

    @staticmethod
    def _panel_accent(card: dict[str, Any]) -> Any:
        """Panel border/pointer accent: verdict color, else must, else tier."""
        action = card.get("action")
        if action == "keep" and card.get("rerolled"):
            action = None
        if action in ACTION_STYLE:
            return ACTION_STYLE[action][1:]
        if card.get("must"):
            return MUST_STYLE
        tier = card.get("tier")
        if tier and str(tier) in TIER_STYLE:
            return TIER_STYLE[str(tier)]
        global_tier = str(card.get("global_tier") or "")
        if global_tier in TIER_STYLE:
            return TIER_STYLE[global_tier]
        return TIER_NONE_STYLE

    def _measure_panel(self, specs: list[tuple[str, str, Any]], reasons: list[dict[str, Any]],
                       width: float, reason_px: int) -> dict[str, Any]:
        """Measure the unified top panel for a given outer width and reason font size.

        Header pills wrap into rows within the inner width; every reason line keeps
        its full text and is word-wrapped to the remaining width (no truncation).
        """
        header_font = _ui_font(self.HEADER_PX, True)
        reason_font = _ui_font(reason_px, False)
        fm_r = QFontMetrics(reason_font)
        inner_w = max(20.0, width - self.PANEL_PAD_X * 2.0)
        rows = _pill_rows(specs, header_font, inner_w) if specs else []
        header_h = len(rows) * self.TOP_H + max(0, len(rows) - 1) * self.ROW_GAP
        text_w = float(max(12, int(inner_w - self.REASON_BAR_W - self.REASON_BAR_GAP)))
        blocks: list[dict[str, Any]] = []
        for r in reasons:
            kind = str(r.get("kind") or "nodata")
            text = str(r.get("text") or "")
            if not text:
                continue
            brect = fm_r.boundingRect(QRect(0, 0, int(text_w), 100000), Qt.TextWordWrap, text)
            h = max(self.REASON_MIN_H, float(brect.height()) + 1.0)
            blocks.append({
                "kind": kind, "text": text, "h": h,
                "style": REASON_STYLE.get(kind, REASON_STYLE["nodata"]),
            })
        body_h = sum(b["h"] for b in blocks) + max(0, len(blocks) - 1) * self.REASON_BLOCK_GAP
        gap_hb = self.HEADER_BODY_GAP if (rows and blocks) else 0.0
        total_h = self.PANEL_PAD_TOP + header_h + gap_hb + body_h + self.PANEL_PAD_BOTTOM
        return {
            "rows": rows, "blocks": blocks, "inner_w": inner_w, "text_w": text_w,
            "header_h": header_h, "body_h": body_h, "gap_hb": gap_hb, "total_h": total_h,
            "reason_px": reason_px,
        }

    def _compute_layout(self) -> list[dict[str, Any]]:
        W = float(self.screen_geo.width())
        H = float(self.screen_geo.height())
        records: list[dict[str, Any]] = []
        if not self.entries:
            return records

        # Horizontal cell per card: clamped to the midpoint of the gap between
        # neighbouring cards, so panels of adjacent cards can never overlap.
        order = sorted(range(len(self.entries)), key=lambda k: self.entries[k]["rect"].center().x())
        bounds: dict[int, tuple[float, float]] = {}
        for pos, k in enumerate(order):
            r: QRectF = self.entries[k]["rect"]
            left = self.EDGE_MARGIN
            right = W - self.EDGE_MARGIN
            if pos > 0:
                pr: QRectF = self.entries[order[pos - 1]]["rect"]
                left = max(left, (pr.right() + r.left()) / 2.0)
            if pos + 1 < len(order):
                nr: QRectF = self.entries[order[pos + 1]]["rect"]
                right = min(right, (r.right() + nr.left()) / 2.0)
            cx0 = max(self.EDGE_MARGIN, min(W - self.EDGE_MARGIN, r.center().x()))
            if right - left < 60.0:   # overlapping / degenerate geometry → keep a usable cell
                left = max(self.EDGE_MARGIN, min(left, cx0 - 30.0))
                right = min(W - self.EDGE_MARGIN, max(right, cx0 + 30.0))
            bounds[int(self.entries[k]["index"])] = (float(left), float(right))

        for ent in self.entries:
            idx = int(ent["index"])
            card = ent["card"]
            rect: QRectF = ent["rect"]
            specs = self._panel_specs(card)
            reasons = card.get("reasons") or []
            if not specs and not reasons:
                # nothing to say about this card → no panel at all (keeps the card clean)
                records.append({
                    "index": idx, "name": card.get("name", ""), "card_rect": rect,
                    "pills": [], "reasons": [], "panel": None,
                })
                continue
            accent = self._panel_accent(card)
            left_bound, right_bound = bounds[idx]
            cell_w = max(40.0, right_bound - left_bound)
            max_edge_w = max(40.0, W - 2.0 * self.EDGE_MARGIN)
            pref_w = max(80.0, min(rect.width() + self.PANEL_EXTRA_W, cell_w, max_edge_w))
            bottom_limit = min(H, rect.top() - self.CARD_GAP)
            avail_h = bottom_limit - self.EDGE_MARGIN

            # Hard cap: panel width never exceeds card width + PANEL_EXTRA_W (and stays
            # inside the neighbour gap midpoint cell). Long explanations wrap onto more
            # lines; if they still do not fit above the card the reason font shrinks
            # 12 → 9px, and only then (extremely small screens) the panel is clamped to
            # the top margin and clipped — text in the layout record is always full.
            chosen: Optional[tuple[float, dict[str, Any]]] = None
            overflow = False
            if avail_h >= 24.0:
                for px in range(self.REASON_PX, self.REASON_PX_MIN - 1, -1):
                    m = self._measure_panel(specs, reasons, pref_w, px)
                    if m["total_h"] <= avail_h:
                        chosen = (pref_w, m)
                        break
                if chosen is None:
                    m = self._measure_panel(specs, reasons, pref_w, self.REASON_PX_MIN)
                    chosen = (pref_w, m)
                    overflow = True
            if chosen is None:
                records.append({
                    "index": idx, "name": card.get("name", ""), "card_rect": rect,
                    "pills": [], "reasons": [], "panel": None,
                })
                continue

            width, m = chosen
            cx = max(left_bound, min(right_bound, rect.center().x()))
            px0 = cx - width / 2.0
            if right_bound - left_bound >= width:
                px0 = max(left_bound, min(right_bound - width, px0))
            px0 = max(self.EDGE_MARGIN, min(W - self.EDGE_MARGIN - width, px0))
            if overflow:
                panel_top = self.EDGE_MARGIN
                panel_h = max(1.0, bottom_limit - self.EDGE_MARGIN)
            else:
                panel_top = bottom_limit - m["total_h"]
                panel_h = m["total_h"]
            panel_rect = QRectF(px0, panel_top, width, panel_h)
            header_rect = QRectF(px0 + self.PANEL_PAD_X, panel_top + self.PANEL_PAD_TOP,
                                 m["inner_w"], m["header_h"])
            body_top = panel_top + self.PANEL_PAD_TOP + m["header_h"] + m["gap_hb"]
            body_rect = QRectF(px0 + self.PANEL_PAD_X, body_top, m["inner_w"], m["body_h"])

            header_pills: list[dict[str, Any]] = []
            y = panel_top + self.PANEL_PAD_TOP
            inner_x = px0 + self.PANEL_PAD_X
            for row in m["rows"]:
                total_w = sum(w for _, w in row) + self.GAP * (len(row) - 1)
                rx = inner_x + max(0.0, (m["inner_w"] - total_w) / 2.0)
                rx = max(inner_x, min(inner_x + m["inner_w"] - total_w, rx))
                for (kind, text, style), w in row:
                    header_pills.append({
                        "place": "above", "role": "header", "kind": kind, "text": text,
                        "rect": QRectF(rx, y, w, self.TOP_H), "style": style,
                    })
                    rx += w + self.GAP
                y += self.TOP_H + self.ROW_GAP

            reason_records: list[dict[str, Any]] = []
            by = body_top
            for b in m["blocks"]:
                rrect = QRectF(inner_x, by, m["inner_w"], b["h"])
                bar = QRectF(inner_x, by + 1.0, self.REASON_BAR_W, max(4.0, b["h"] - 2.0))
                trect = QRectF(inner_x + self.REASON_BAR_W + self.REASON_BAR_GAP, by, m["text_w"], b["h"])
                reason_records.append({
                    "place": "above", "role": "reason", "kind": b["kind"], "text": b["text"],
                    "rect": rrect, "bar_rect": bar, "text_rect": trect, "style": b["style"],
                })
                by += b["h"] + self.REASON_BLOCK_GAP

            tip_cx = max(px0 + self.POINTER_W / 2.0 + 2.0,
                         min(px0 + width - self.POINTER_W / 2.0 - 2.0, rect.center().x()))
            panel_bottom = panel_top + panel_h
            pointer_rect = QRectF(tip_cx - self.POINTER_W / 2.0, panel_bottom, self.POINTER_W, self.POINTER_H)
            pointer_tip = QPointF(tip_cx, panel_bottom + self.POINTER_H)

            records.append({
                "index": idx,
                "name": card.get("name", ""),
                "card_rect": rect,
                "pills": header_pills,
                "reasons": reason_records,
                "panel": {
                    "rect": panel_rect,
                    "header_rect": header_rect,
                    "body_rect": body_rect,
                    "pointer_rect": pointer_rect,
                    "pointer_tip": pointer_tip,
                    "accent": accent,
                    "radius": self.PANEL_RADIUS,
                    "pills": header_pills,
                    "reasons": reason_records,
                    "reason_px": m["reason_px"],
                    "bounds": (left_bound, right_bound),
                    "max_width": pref_w,
                    "cell_width": cell_w,
                    "overflow": overflow,
                },
            })
        return records

    def paintEvent(self, e):  # noqa: N802
        if not self.entries:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        header_font = _ui_font(self.HEADER_PX, True)
        reason_fonts = {px: _ui_font(px, False) for px in range(self.REASON_PX_MIN, self.REASON_PX + 1)}
        now = time.monotonic()
        dur = self.ANIM_MS / 1000.0
        for rec in self.layout_records:
            panel = rec.get("panel")
            if not panel:
                continue
            idx = rec["index"]
            t0 = self._card_anim.get(idx)
            if t0 is not None:
                prog = max(0.0, min(1.0, (now - t0) / dur))
                ease = 1.0 - (1.0 - prog) ** 3
                opacity = 0.25 + 0.75 * ease
                dy = self.SLIDE * (1.0 - ease)
                flash = 1.0 - ease
            else:
                opacity = 1.0
                dy = 0.0
                flash = 0.0
            p.save()
            p.setOpacity(opacity)
            reason_font = reason_fonts.get(int(panel.get("reason_px", self.REASON_PX)),
                                           reason_fonts[self.REASON_PX])
            _draw_card_panel(p, panel, QPointF(0.0, dy), flash, header_font, reason_font)
            p.restore()
        p.end()


# ---------------------------------------------------------------------------
# Layer B — ItemBarWindow (mini 6-slot build strip above the in-game item bar)
# ---------------------------------------------------------------------------


class ItemBarWindow(FramelessResizeMixin, QWidget):
    """Layer B: the single always-on-top floating 6-slot item strip.

    Resting state shows **ONLY the 6 fixed item slots** (33px tiles, 4px gaps,
    same 5px padding on all four sides → exactly **228×43px**, locked size).
    All controls live in the separate `ItemHoverMenu` tool window that floats
    directly ABOVE this bar whenever the mouse hovers over either window:

      * left  : `기본` + build-direction pills (only when 2+ builds exist)
      * right : `증강` (or `증강 N` when picks exist)

    Right-clicking the bar or the hover menu opens the dark-glass context menu
    (모니터 선택 · 최신 데이터 가져오기 · 최근 인식 상태 · overlay_detect.log ·
    종료). `Ctrl+Q` quits too.

    In the lobby / before a champion is known the bar shrinks to a compact
    `대기 중` pill (43px high); hovering it reveals the same hover menu with
    just `증강` on the right. Dragging moves the bar only (hover menu and
    open popovers follow); the position is clamped inside the screen's
    *available* area so the Windows taskbar can never cover it.
    """

    SLOT = 33     # fixed item tile (아이콘) size in px
    GAP = 4       # gap between the 6 tiles
    PAD = 5       # same padding on top, bottom, left and right
    MIN_W = 2 * PAD + 6 * SLOT + 5 * GAP              # 228 (6-slot band incl. padding)
    MIN_H = 2 * PAD + SLOT                            # 43 (locked height)
    STATUS_FONT_PX = 11
    HOVER_HIDE_MS = 280          # leave debounce (bar ↔ hover menu gap crossing)
    HOVER_POLL_MS = 100          # lightweight cursor poll while the menu is open
    BOTTOM_MARGIN = 16           # keep the bar above the Windows taskbar
    TOPMOST_INTERVAL_MS = 1500   # periodic HWND_TOPMOST re-assert on Windows
    # button sizing constants shared with ItemHoverMenu (legacy names)
    BTN_H = 25
    BTN_GAP = 4
    BTN_PAD_X = 6
    BTN_FONT_PX = 10
    ICON_BTN_W = 25

    def __init__(self, icons: Optional[ItemIconStore] = None, parent=None):
        super().__init__(parent)
        self._init_frameless_geometry()
        self.icons = icons
        self.items: list[dict[str, Any]] = []
        self.steps = 0
        self.owned: set[int] = set()
        self.click_through = False
        self._drag: Optional[QPoint] = None
        self._screen_geo: Optional[QRect] = None
        self._hover_item: Optional[int] = None
        self._last_tooltip = ""
        # single-bar modes: "build" (6 slots only, 228×43) / "waiting" (slim pill)
        self.mode = "build"
        self.status_text = "대기 중"
        self.pick_count = 0
        self._direction_options: list[dict[str, Any]] = []
        self._direction_selected: Optional[str] = None
        self._direction_auto: Optional[str] = None
        self._aug_open = False
        self._hover_outside_since: Optional[float] = None
        # callbacks wired by ControlWindow
        self.on_moved = None              # callback(x, y) when dragged
        self.on_geometry_changed = None   # callback(x, y, w, h) after a move settles
        self.on_direction = None          # callback(direction_id)
        self.on_augments_clicked = None   # callback()
        self.on_quit = None               # callback()
        self.on_floating_moved = None     # callback() when the bar moved (reposition popovers)
        self.on_topmost_tick = None       # callback() periodic topmost re-assert
        self.context_menu_provider = None # callback() -> QMenu (built by ControlWindow)
        self.popover_windows_provider = None  # callback() -> list[QWidget]
        self.setWindowTitle("ARAM Mayhem Item Bar")
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
            Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setMouseTracking(True)

        # hover-reveal control row floating directly above the bar
        self.hover_menu = ItemHoverMenu(self)
        self.hover_menu.on_direction = self._direction_clicked
        self.hover_menu.on_augments_clicked = self._augments_clicked
        self.hover_menu.on_context_menu = lambda pos: self.show_context_menu(pos)
        self.hover_menu.on_enter = self._on_hover_enter
        self.hover_menu.on_leave = self._on_hover_leave

        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(int(self.HOVER_HIDE_MS))
        self._hover_timer.timeout.connect(self._on_hover_timeout)
        self._hover_poll = QTimer(self)
        self._hover_poll.setInterval(int(self.HOVER_POLL_MS))
        self._hover_poll.timeout.connect(self._hover_poll_tick)
        self._topmost_timer = QTimer(self)
        self._topmost_timer.setInterval(int(self.TOPMOST_INTERVAL_MS))
        self._topmost_timer.timeout.connect(self._topmost_tick)

        self._cur_min_w = self._calc_size().width()
        self._cur_min_h = self._calc_size().height()
        self._apply_min_size()
        self.resize(self._calc_size())
        if icons is not None:
            icons.updated.connect(self._on_icon_updated)
        self.hover_menu.sync_from_bar()

    # -- button callbacks ----------------------------------------------------
    def _augments_clicked(self) -> None:
        cb = self.on_augments_clicked
        if cb is not None:
            cb()

    def _quit_clicked(self) -> None:
        cb = self.on_quit
        if cb is not None:
            cb()

    def _direction_clicked(self, did: str) -> None:
        did = str(did)
        if not any(str(o.get("id")) == did for o in self._direction_options):
            return
        self._direction_selected = did
        self.hover_menu.sync_from_bar()
        cb = self.on_direction
        if cb is not None:
            cb(did)

    # -- frameless geometry hooks --------------------------------------------
    def _min_size(self) -> tuple[int, int]:
        return (int(self._cur_min_w), int(self._cur_min_h))

    def _resizable(self) -> bool:
        """Edge drags never resize (only dragging moves the bar)."""
        return False

    def _window_screens(self) -> list[QRect]:
        """Available screen area only — the Windows taskbar is excluded."""
        return _available_screen_rects() or _screen_rects()

    @staticmethod
    def _available_for_screen(screen_geo: QRect) -> QRect:
        """The usable area of the given screen (taskbar excluded when present).

        Matches an available rect to `screen_geo` by origin/width so the
        overlay monitor's full geometry stays the reference while the bottom
        taskbar strip is cut off. Falls back to `screen_geo` itself.
        """
        geo = QRect(screen_geo)
        for a in _available_screen_rects():
            if (a.left() == geo.left() and a.top() == geo.top() and
                    a.width() == geo.width() and a.height() <= geo.height()):
                return QRect(a)
        return geo

    def _placement_screens(self) -> list[QRect]:
        if self._screen_geo is not None:
            return [self._available_for_screen(self._screen_geo)]
        return self._window_screens()

    def _pad(self) -> int:
        """Identical padding on all four sides inside the rounded pill."""
        return int(self.PAD)

    @classmethod
    def _clamp_bar_rect(cls, x: int, y: int, w: int, h: int,
                        screens: list[QRect]) -> tuple[int, int, int, int]:
        """Clamp inside a single screen AND above its bottom taskbar margin."""
        x, y, w, h = _clamp_rect_to_screens(x, y, w, h, screens, w, h)
        scr = _screen_for_rect(QRect(int(x), int(y), int(w), int(h)), screens) if screens else None
        if scr is not None:
            max_y = scr.top() + scr.height() - int(h) - int(cls.BOTTOM_MARGIN)
            if max_y >= scr.top():
                y = min(int(y), max_y)
            else:
                y = scr.top()
            y = max(int(y), scr.top())
        return int(x), int(y), int(w), int(h)

    def _on_geometry_committed(self) -> None:
        cb = self.on_geometry_changed
        if cb is not None:
            cb(int(self.x()), int(self.y()), int(self.width()), int(self.height()))

    def moveEvent(self, e):  # noqa: N802
        super().moveEvent(e)
        self._schedule_geometry_save()
        if getattr(self, "hover_menu", None) is not None and self.hover_menu.isVisible():
            self.hover_menu.reposition()
        cb = self.on_floating_moved
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self._schedule_geometry_save()
        if getattr(self, "hover_menu", None) is not None and self.hover_menu.isVisible():
            self.hover_menu.reposition()
        self.update()

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        self._topmost_timer.start()
        _enforce_topmost(self)

    def hideEvent(self, e):  # noqa: N802
        super().hideEvent(e)
        try:
            self._topmost_timer.stop()
        except Exception:
            pass
        self.hide_hover_menu()
        self._commit_geometry()

    def _on_icon_updated(self, _iid: int) -> None:
        self.update()

    def _topmost_tick(self) -> None:
        if self.isVisible():
            _enforce_topmost(self)
            if getattr(self, "hover_menu", None) is not None and self.hover_menu.isVisible():
                _enforce_topmost(self.hover_menu)
        cb = self.on_topmost_tick
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    # -- exact content layout (pure, recomputed from state) ------------------
    def _main_content_w(self) -> int:
        return 6 * self.SLOT + 5 * self.GAP

    def _layout_spec(self) -> dict[str, Any]:
        """Exact pixel layout: 6 slots (228×43) or the slim waiting pill."""
        H = float(self.PAD + self.SLOT + self.PAD)                 # 43
        spec: dict[str, Any] = {
            "W": 0.0, "H": H, "btn_y": 0.0,
            "slots": [], "dividers": [], "directions": [], "buttons": {},
            "status": None,
        }
        if self.mode == "build":
            x = float(self.PAD)
            for i in range(6):
                spec["slots"].append(QRectF(
                    x + float(i) * (self.SLOT + self.GAP), float(self.PAD),
                    float(self.SLOT), float(self.SLOT)))
            spec["W"] = float(self.PAD + self._main_content_w() + self.PAD)   # 228
        else:
            fm = QFontMetrics(_ui_font(self.STATUS_FONT_PX, True))
            txt = str(self.status_text or "대기 중")
            tw = float(max(18, fm.horizontalAdvance(txt)))
            spec["status"] = {"text": txt, "rect": QRectF(float(self.PAD), float(self.PAD), tw, float(self.SLOT))}
            spec["W"] = float(self.PAD + tw + self.PAD)
        return spec

    def _calc_size(self) -> QSize:
        """Exact content-fitted size: 228×43 build strip / slim waiting pill."""
        spec = self._layout_spec()
        return QSize(int(round(spec["W"])), int(round(spec["H"])))

    def _apply_min_size(self) -> None:
        """Lock height to 43px and keep min == max == exact current content size."""
        design = self._calc_size()
        w, h = max(1, design.width()), max(1, design.height())
        old_w, old_h = self.width(), self.height()
        self._cur_min_w, self._cur_min_h = w, h
        # unlock both bounds first: a growing width must not be clamped by the
        # old maximum, and setMinimumSize must not pre-grow the window before
        # the clamped geometry is applied
        self.setMaximumSize(16777215, 16777215)
        self.setMinimumSize(1, 1)
        if old_w != w or old_h != h:
            if self.isVisible() and self._screen_geo is not None:
                screens = self._window_screens() or [self._screen_geo]
                nx, ny, nw, nh = self._clamp_bar_rect(self.x(), self.y(), w, h, screens)
                self.setGeometry(int(nx), int(ny), int(nw), int(nh))
            else:
                self.resize(w, h)
        self.setMinimumSize(w, h)
        self.setMaximumSize(w, h)
        if getattr(self, "hover_menu", None) is not None:
            self.hover_menu.sync_from_bar()
            if self.hover_menu.isVisible():
                self.hover_menu.reposition()
        self.update()

    def _metrics(self) -> dict[str, Any]:
        """Fixed (unscaled) slot band metrics — icons keep the exact SLOT px size."""
        slot = float(self.SLOT)
        gap = float(self.GAP)
        pad = float(self.PAD)
        return {
            "W": float(max(1, self.width())), "H": float(max(1, self.height())),
            "ux": 1.0, "uy": 1.0, "us": 1.0,
            "pad_x": pad, "main_w": float(self._main_content_w()),
            "band_top": pad, "band_h": slot,
            "slot": slot, "gap": gap, "slot_x0": pad, "slots_y": pad,
            "slot_font_px": 12, "badge_font_px": 12,
            "design_w": float(self._calc_size().width()),
        }

    def _slot_rect(self, index: int) -> QRectF:
        slot = float(self.SLOT)
        pad = float(self.PAD)
        return QRectF(pad + float(index) * (slot + float(self.GAP)),
                      pad, slot, slot)

    def slot_at(self, pos: QPointF) -> Optional[int]:
        """Index (0..5) of the main item slot under `pos`, or None."""
        if self.mode != "build":
            return None
        for i in range(6):
            if self._slot_rect(i).contains(pos):
                return i
        return None

    # -- hover reveal management ---------------------------------------------
    def _hover_windows(self) -> list[QWidget]:
        out: list[QWidget] = [self, self.hover_menu]
        prov = self.popover_windows_provider
        if prov is not None:
            try:
                out.extend(w for w in (prov() or []) if w is not None)
            except Exception:
                pass
        return out

    def _any_popover_visible(self) -> bool:
        prov = self.popover_windows_provider
        if prov is None:
            return False
        try:
            return any(w is not None and w.isVisible() for w in (prov() or []))
        except Exception:
            return False

    def _cursor_in_hover_region(self, pos: Optional[QPoint] = None) -> bool:
        p = _cursor_global_pos() if pos is None else pos
        for w in self._hover_windows():
            try:
                if w.isVisible() and w.frameGeometry().contains(p):
                    return True
            except Exception:
                pass
        return False

    def show_hover_menu(self) -> None:
        """Reveal the hover control row directly above the bar."""
        if not self.isVisible() or self.click_through:
            return
        self._hover_timer.stop()
        self._hover_outside_since = None
        self.hover_menu.sync_from_bar()
        if not self.hover_menu.isVisible():
            self.hover_menu.reposition()
            self.hover_menu.show()
        else:
            self.hover_menu.reposition()
        try:
            self.hover_menu.raise_()
        except Exception:
            pass
        _enforce_topmost(self.hover_menu)
        if not self._hover_poll.isActive():
            self._hover_poll.start()

    def hide_hover_menu(self) -> None:
        self._hover_timer.stop()
        try:
            self._hover_poll.stop()
        except Exception:
            pass
        self._hover_outside_since = None
        hm = getattr(self, "hover_menu", None)
        if hm is not None and hm.isVisible():
            hm.hide()

    def _on_hover_enter(self) -> None:
        if self.click_through or not self.isVisible():
            return
        self.show_hover_menu()

    def _on_hover_leave(self) -> None:
        if getattr(self, "hover_menu", None) is None or not self.hover_menu.isVisible():
            return
        self._hover_outside_since = None
        self._hover_timer.start(int(self.HOVER_HIDE_MS))

    def schedule_hover_recheck(self) -> None:
        """Start the hide debounce again (e.g. after a popover closes)."""
        if getattr(self, "hover_menu", None) is not None and self.hover_menu.isVisible():
            self._hover_outside_since = None
            self._hover_timer.start(int(self.HOVER_HIDE_MS))

    def _on_hover_timeout(self) -> None:
        if not self.hover_menu.isVisible():
            return
        if self._any_popover_visible() or QApplication.activePopupWidget() is not None:
            # keep the menu while a popover / context menu is open; re-check later
            self._hover_timer.start(int(self.HOVER_HIDE_MS))
            return
        if self._cursor_in_hover_region():
            return
        self.hide_hover_menu()

    def _hover_poll_tick(self) -> None:
        if not self.hover_menu.isVisible():
            self._hover_poll.stop()
            return
        if not self.isVisible() or self.click_through:
            self.hide_hover_menu()
            return
        if self._any_popover_visible() or QApplication.activePopupWidget() is not None:
            self._hover_outside_since = None
            return
        if self._cursor_in_hover_region():
            self._hover_outside_since = None
            return
        now = time.monotonic()
        if self._hover_outside_since is None:
            self._hover_outside_since = now
            return
        if (now - self._hover_outside_since) * 1000.0 >= float(self.HOVER_HIDE_MS):
            self.hide_hover_menu()

    def enterEvent(self, e):  # noqa: N802
        super().enterEvent(e)
        self._on_hover_enter()

    def leaveEvent(self, e):  # noqa: N802
        self._hover_item = None
        if not self._resize_edges:
            self.unsetCursor()
        try:
            QToolTip.hideText()
        except Exception:
            pass
        self.update()
        self._on_hover_leave()
        super().leaveEvent(e)

    # -- state ---------------------------------------------------------------
    def set_mode(self, mode: str) -> None:
        m = "build" if str(mode) == "build" else "waiting"
        if m != self.mode:
            self.mode = m
            if m != "build":
                self._hover_item = None
        self._apply_min_size()

    def set_status(self, text: str) -> None:
        self.status_text = str(text or "대기 중")
        self._apply_min_size()

    def set_directions(self, options: Optional[list[dict[str, Any]]] = None,
                       selected: Optional[str] = None,
                       auto: Optional[str] = None) -> None:
        self._direction_options = [dict(o) for o in (options or []) if isinstance(o, dict)]
        self._direction_selected = str(selected) if selected is not None else None
        self._direction_auto = str(auto) if auto is not None else None
        self._apply_min_size()

    def set_pick_count(self, count: int) -> None:
        self.pick_count = max(0, int(count or 0))
        self.hover_menu.sync_from_bar()
        if self.hover_menu.isVisible():
            self.hover_menu.reposition()

    def set_augments_open(self, on: bool) -> None:
        self._aug_open = bool(on)
        self.hover_menu.sync_from_bar()
        self.update()

    def direction_buttons_state(self) -> list[dict[str, Any]]:
        return self.hover_menu.direction_buttons_state()

    def set_build(
        self,
        items: list[dict[str, Any]],
        steps: int = 0,
        owned_ids: Optional[set[int] | list[int]] = None,
    ) -> None:
        self.items = list(items or [])[:6]
        self.steps = int(steps or 0)
        if owned_ids is not None:
            self.owned = {int(x) for x in owned_ids}
        # keep bought flags in sync with owned_ids
        for it in self.items:
            if it.get("id") is not None:
                it["bought"] = int(it["id"]) in self.owned
                if it.get("owned") is None:
                    it["owned"] = bool(it["bought"])
        if self.icons is not None:
            for it in self.items:
                if it.get("id") is not None:
                    self.icons.request(int(it["id"]))
        self._apply_min_size()

    def set_owned(self, owned_ids: set[int] | list[int]) -> None:
        new = {int(x) for x in owned_ids}
        if new != self.owned:
            self.owned = new
            for it in self.items:
                if it.get("id") is not None:
                    it["bought"] = int(it["id"]) in self.owned
            self.update()

    def items_state(self) -> list[dict[str, Any]]:
        """Per-slot state used by painting and asserted in tests."""
        out: list[dict[str, Any]] = []
        for i in range(6):
            if i < len(self.items):
                it = self.items[i]
                iid = int(it["id"])
                owned = bool(it.get("owned")) or iid in self.owned
                out.append({
                    "id": iid,
                    "name": it.get("name", ""),
                    "dim": False if owned else bool(it.get("dim", False)),
                    "bought": bool(owned or iid in self.owned),
                })
            else:
                out.append({"id": None, "name": "", "dim": False, "bought": False})
        return out

    def tooltip_for_slot(self, index: int) -> str:
        """Exact Korean item name ONLY — no 추천 순번 / 보유 완료 text."""
        st = self.items_state()
        if not (0 <= int(index) < len(st)):
            return ""
        row = st[int(index)]
        if row["id"] is None:
            return ""
        return str(row["name"] or row["id"])

    def augments_button_rect_global(self) -> QRect:
        b = self.hover_menu.btn_augments
        return QRect(b.mapToGlobal(QPoint(0, 0)), b.size())

    # -- right-click context menu --------------------------------------------
    def _default_context_menu(self) -> "QMenu":
        menu = QMenu(self)
        menu.setObjectName("barContextMenu")
        act = menu.addAction("종료")
        act.setToolTip("종료 (Ctrl+Q)")
        act.triggered.connect(lambda checked=False: self._quit_clicked())
        return menu

    def build_context_menu(self) -> "QMenu":
        prov = self.context_menu_provider
        if prov is not None:
            try:
                m = prov()
                if m is not None:
                    return m
            except Exception:
                pass
        return self._default_context_menu()

    def show_context_menu(self, global_pos: QPoint) -> None:
        if self.click_through:
            return
        menu = self.build_context_menu()
        self._ctx_menu = menu
        try:
            menu.exec(global_pos)
        except Exception:
            pass
        finally:
            self._ctx_menu = None
            # the context menu is gone: let the hover debounce decide
            self.schedule_hover_recheck()

    def contextMenuEvent(self, e):  # noqa: N802
        if self.click_through:
            return
        self.show_context_menu(e.globalPos())
        e.accept()

    # -- placement / dragging ----------------------------------------------
    def place(self, screen_geo: QRect, dpr: float = 1.0, saved_pos: Optional[list[int]] = None,
              saved_rect: Optional[Any] = None) -> None:
        """Place the bar: saved x·y only, size is always the exact dynamic size.

        Older settings may hold a stretched/oversized rect: its width is
        ignored and the bar comes back at the exact content size with the
        bottom edge kept where it was (the bar sits above the item HUD),
        clamped inside the monitor's *available* area (the Windows taskbar is
        excluded) with a comfortable bottom margin.
        """
        self._screen_geo = QRect(screen_geo)
        design = self._calc_size()
        screens = [self._available_for_screen(screen_geo)]
        mw, mh = int(design.width()), int(design.height())
        rect = _rect_from_setting(saved_rect) if saved_rect else None
        if rect is not None:
            rx, ry, _rw, rh = rect
            x = rx
            y = ry + (rh - mh)
            x, y, w, h = self._clamp_bar_rect(x, y, mw, mh, screens)
            self.setGeometry(int(x), int(y), int(w), int(h))
            return
        if saved_pos and len(saved_pos) == 2:
            x = screen_geo.x() + int(saved_pos[0])
            y = screen_geo.y() + int(saved_pos[1])
        else:
            x = screen_geo.x() + (screen_geo.width() - mw) // 2
            y = screen_geo.y() + int(screen_geo.height() * 0.80)
        # default / legacy position: clamped inside the available monitor area
        # (above the taskbar, never below it)
        x, y, w2, h2 = self._clamp_bar_rect(x, y, mw, mh, screens)
        self.setGeometry(int(x), int(y), int(w2), int(h2))
        if self.hover_menu.isVisible():
            self.hover_menu.reposition()

    def relative_pos(self) -> Optional[list[int]]:
        if self._screen_geo is None:
            return None
        return [int(self.x() - self._screen_geo.x()), int(self.y() - self._screen_geo.y())]

    def show_overlay(self) -> None:
        if not self.isVisible():
            self.show()
        try:
            self.raise_()
        except Exception:
            pass
        _enforce_topmost(self)

    def set_click_through(self, on: bool) -> None:
        self.click_through = bool(on)
        was_visible = self.isVisible()
        if on:
            self.hide_hover_menu()
        self.setWindowFlag(Qt.WindowTransparentForInput, bool(on))
        if was_visible:
            self.show()

    # -- mouse / tooltip ----------------------------------------------------
    def _update_hover(self, pos: QPointF) -> None:
        idx = self.slot_at(pos)
        tip = self.tooltip_for_slot(idx) if idx is not None else ""
        if idx == self._hover_item:
            # same element: keep the shown tooltip (avoid re-showing every move)
            return
        self._hover_item = idx
        if tip:
            self._last_tooltip = tip
            try:
                gpos = self.mapToGlobal(pos.toPoint())
                QToolTip.showText(gpos, tip, self)
            except Exception:
                pass
        else:
            try:
                QToolTip.hideText()
            except Exception:
                pass
        self.update()

    def mousePressEvent(self, e):  # noqa: N802
        # right-click opens the context menu (never starts a drag)
        if e.button() != Qt.LeftButton or self.click_through:
            return
        self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
        e.accept()

    def _drag_to(self, gpos: QPoint) -> None:
        """Move the bar so the grabbed point reaches `gpos`, clamped on-screen."""
        if self._drag is None:
            return
        target = gpos - self._drag
        screens = self._window_screens()
        if screens:
            mw, mh = self._min_size()
            x, y, _w, _h = self._clamp_bar_rect(
                target.x(), target.y(), self.width(), self.height(), screens
            )
            self.move(int(x), int(y))
        else:
            self.move(target)

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._drag is not None and (e.buttons() & Qt.LeftButton):
            self._drag_to(e.globalPosition().toPoint())
            e.accept()
            return
        self._update_hover(e.position())

    def mouseReleaseEvent(self, e):  # noqa: N802
        if self._drag is not None:
            self._drag = None
            if self.on_moved is not None:
                try:
                    self.on_moved(self.x(), self.y())
                except Exception:
                    pass
            self._schedule_geometry_save()

    # -- painting -----------------------------------------------------------
    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        W = float(self.width())
        H = float(self.height())
        rect = QRectF(0.5, 0.5, W - 1.0, H - 1.0)
        path = QPainterPath()
        path.addRoundedRect(rect, 12.0, 12.0)
        shadow = QPainterPath()
        shadow.addRoundedRect(rect.translated(0.0, 2.0), 12.0, 12.0)
        p.fillPath(shadow, QColor(0, 0, 0, 90))
        p.fillPath(path, QColor(8, 12, 24, 228))
        pen = QPen(QColor(255, 255, 255, 40))
        pen.setWidthF(1.0)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)

        spec = self._layout_spec()
        m = self._metrics()

        # --- slim waiting pill: compact status text ---
        if self.mode != "build":
            st = spec.get("status")
            if st:
                p.setFont(_ui_font(self.STATUS_FONT_PX, True))
                p.setPen(QColor(232, 237, 248))
                p.drawText(_aligned(st["rect"]), Qt.AlignVCenter | Qt.AlignLeft, st["text"])
            p.end()
            return

        # --- 6 fixed item slots (left aligned) ---
        states = self.items_state()
        slot = float(m["slot"])
        rad = max(2.0, min(7.0, slot * 0.2))
        slot_font = _ui_font(int(m["slot_font_px"]), True)
        badge_font = _ui_font(int(m["badge_font_px"]), True)
        br = max(3.0, slot * 0.19)
        inset = max(1.0, slot * 0.06)
        for i, st in enumerate(states):
            box = self._slot_rect(i)
            if st["id"] is None:
                ep = QPen(QColor(255, 255, 255, 34))
                ep.setWidthF(1.0)
                ep.setStyle(Qt.DashLine)
                p.setPen(ep)
                p.setBrush(QColor(255, 255, 255, 8))
                p.drawRoundedRect(box, rad, rad)
                continue
            bought = bool(st["bought"])
            dim = bool(st["dim"])
            p.save()
            if dim:
                p.setOpacity(0.42)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 22))
            p.drawRoundedRect(box, rad, rad)
            pm = self.icons.pixmap(int(st["id"])) if self.icons is not None else None
            if pm is not None and not pm.isNull():
                clip = QPainterPath()
                clip.addRoundedRect(box.adjusted(2.0, 2.0, -2.0, -2.0), max(1.5, rad - 2.0), max(1.5, rad - 2.0))
                p.save()
                p.setClipPath(clip)
                p.drawPixmap(QRectF(box.adjusted(inset, inset, -inset, -inset)).toRect(), pm)
                p.restore()
            else:
                p.setFont(slot_font)
                p.setPen(QColor(225, 232, 246))
                short = (st["name"] or str(st["id"]))[:2]
                p.drawText(_aligned(box), Qt.AlignCenter, short)
            p.restore()
            if self._hover_item == i:
                hp = QPen(QColor(255, 255, 255, 150))
                hp.setWidthF(1.2)
                p.setPen(hp)
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(box, rad, rad)
            if bought:
                bp = QPen(QColor(52, 211, 153, 255))
                bp.setWidthF(1.8)
                p.setPen(bp)
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(box, rad, rad)
                c = QPointF(box.right() - br * 0.45, box.bottom() - br * 0.45)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(52, 211, 153, 255))
                p.drawEllipse(c, br, br)
                p.setFont(badge_font)
                p.setPen(QColor(4, 36, 26))
                p.drawText(_aligned(QRectF(c.x() - br, c.y() - br, br * 2.0, br * 2.0)), Qt.AlignCenter, "✓")
            # order-number badges are gone — the player chooses the order.
        p.end()


class ItemHoverMenu(QWidget):
    """Hover-revealed control row floating directly above `ItemBarWindow`.

    * Left  : `기본` + build-direction pills (`builds[].type`); omitted when the
      champion has only a single build.
    * Right : `증강` (or `증강 N` when picks exist) — always right-aligned.
    * Right-click opens the same dark-glass context menu as the bar.
    * Show/hide is driven by `ItemBarWindow` (enter shows, leave debounces
      ~280ms, open popovers / context menus keep it visible).
    """

    H = 36
    PAD_X = 8
    BTN_H = 26
    BTN_GAP = 4
    BTN_PAD_X = 6
    BTN_FONT_PX = 10
    MIN_W = ItemBarWindow.MIN_W   # 228 — never narrower than the 6-item bar
    ANCHOR_GAP = 5
    SPACER_MIN = 18

    def __init__(self, bar: "ItemBarWindow"):
        super().__init__(None)
        self.bar = bar
        self.on_direction = None
        self.on_augments_clicked = None
        self.on_context_menu = None
        self.on_enter = None
        self.on_leave = None
        self.mode = "waiting"
        self.pick_count = 0
        self._aug_open = False
        self._direction_options: list[dict[str, Any]] = []
        self._direction_selected: Optional[str] = None
        self._direction_auto: Optional[str] = None
        self._dir_sig: list[tuple[str, str]] = []
        self._dir_buttons: list[QPushButton] = []
        self.setWindowTitle("ARAM Mayhem Hover Menu")
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
            Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setMouseTracking(True)

        self.btn_augments = QPushButton("증강", self)
        self.btn_augments.setObjectName("barAug")
        self.btn_augments.setFont(_ui_font(self.BTN_FONT_PX, True))
        self.btn_augments.setFocusPolicy(Qt.NoFocus)
        self.btn_augments.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_augments.setToolTip("증강 수정 (누르면 위로 편집창이 열립니다 · F7)")
        self.btn_augments.clicked.connect(lambda checked=False: self._augments_clicked())
        self.btn_augments.installEventFilter(self)
        self.btn_augments.show()
        self._apply_layout()

    # -- callbacks -----------------------------------------------------------
    def _augments_clicked(self) -> None:
        cb = self.on_augments_clicked
        if cb is not None:
            cb()

    def _direction_clicked(self, did: str) -> None:
        did = str(did)
        if not any(str(o.get("id")) == did for o in self._direction_options):
            return
        cb = self.on_direction
        if cb is not None:
            cb(did)

    # -- state sync ----------------------------------------------------------
    def _pill_w(self, text: str) -> int:
        fm = QFontMetrics(_ui_font(self.BTN_FONT_PX, True))
        return max(22, int(fm.horizontalAdvance(str(text or ""))) + 2 * self.BTN_PAD_X)

    def _aug_label(self) -> str:
        return f"증강 {int(self.pick_count)}" if int(self.pick_count or 0) > 0 else "증강"

    def sync_from_bar(self) -> None:
        bar = self.bar
        if bar is None:
            return
        self.mode = bar.mode
        self.pick_count = max(0, int(bar.pick_count or 0))
        self._aug_open = bool(bar._aug_open)
        if bar.mode == "build":
            self._direction_options = [dict(o) for o in (bar._direction_options or []) if isinstance(o, dict)]
        else:
            self._direction_options = []
        self._direction_selected = bar._direction_selected
        self._direction_auto = bar._direction_auto
        self._rebuild_direction_buttons()
        self._repolish_aug()
        self._apply_layout()

    def _rebuild_direction_buttons(self) -> None:
        sig = [(str(o.get("id")), str(o.get("label") or o.get("id") or ""))
               for o in self._direction_options]
        if sig == self._dir_sig and len(self._dir_buttons) == len(sig):
            for btn, o in zip(self._dir_buttons, self._direction_options):
                did = str(o.get("id"))
                active = "true" if (self.mode == "build" and did == str(self._direction_selected)) else "false"
                auto = "true" if o.get("auto") else "false"
                changed = False
                if btn.property("active") != active:
                    btn.setProperty("active", active); changed = True
                if btn.property("auto") != auto:
                    btn.setProperty("auto", auto); changed = True
                if changed:
                    _repolish(btn)
            return
        for b in self._dir_buttons:
            b.setParent(None)
            b.deleteLater()
        self._dir_buttons = []
        self._dir_sig = sig
        for o in self._direction_options:
            did = str(o.get("id"))
            label = str(o.get("label") or did)
            btn = QPushButton(label, self)
            btn.setObjectName("barDir")
            btn.setFont(_ui_font(self.BTN_FONT_PX, True))
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setCursor(QCursor(Qt.PointingHandCursor))
            btn.setToolTip(str(o.get("title") or label))
            btn.setProperty("active", "true" if (self.mode == "build" and did == str(self._direction_selected)) else "false")
            btn.setProperty("auto", "true" if o.get("auto") else "false")
            btn.clicked.connect(lambda checked=False, x=did: self._direction_clicked(x))
            btn.installEventFilter(self)
            btn.show()
            self._dir_buttons.append(btn)

    def _repolish_aug(self) -> None:
        self.btn_augments.setText(self._aug_label())
        self.btn_augments.setProperty("open", "true" if self._aug_open else "false")
        _repolish(self.btn_augments)

    def direction_buttons_state(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for o, b in zip(self._direction_options, self._dir_buttons):
            out.append({
                "id": str(o.get("id")),
                "label": str(o.get("label") or o.get("id") or ""),
                "active": b.property("active") == "true",
                "auto": bool(o.get("auto")),
                "rect": QRectF(b.geometry()),
            })
        return out

    # -- layout / positioning ------------------------------------------------
    def _layout_spec(self) -> dict[str, Any]:
        H = float(self.H)
        btn_y = (H - float(self.BTN_H)) / 2.0
        dirs = self._direction_options if self.mode == "build" else []
        x = float(self.PAD_X)
        dir_specs: list[dict[str, Any]] = []
        for i, o in enumerate(dirs):
            if i > 0:
                x += float(self.BTN_GAP)
            label = str(o.get("label") or o.get("id") or "")
            w = float(self._pill_w(label))
            dir_specs.append({
                "id": str(o.get("id")), "label": label,
                "rect": QRectF(x, btn_y, w, float(self.BTN_H)),
            })
            x += w
        left_end = x
        left_w = max(0.0, left_end - float(self.PAD_X))
        aug_w = float(self._pill_w(self._aug_label()))
        natural = float(self.PAD_X) + left_w + (float(self.SPACER_MIN) if dirs else 0.0) + aug_w + float(self.PAD_X)
        W = max(float(self.MIN_W), natural)
        aug_rect = QRectF(W - float(self.PAD_X) - aug_w, btn_y, aug_w, float(self.BTN_H))
        return {
            "W": W, "H": H, "btn_y": btn_y,
            "directions": dir_specs, "left_end": left_end,
            "buttons": {"aug": aug_rect},
        }

    def _apply_layout(self) -> dict[str, Any]:
        spec = self._layout_spec()
        w, h = int(round(spec["W"])), int(round(spec["H"]))
        self.setFixedSize(w, h)
        dirs = spec["directions"]
        for btn, d in zip(self._dir_buttons, dirs):
            r = d["rect"].toRect()
            if btn.geometry() != r:
                btn.setGeometry(r)
            btn.show()
        for btn in self._dir_buttons[len(dirs):]:
            btn.hide()
        r = spec["buttons"]["aug"].toRect()
        if self.btn_augments.geometry() != r:
            self.btn_augments.setGeometry(r)
        self.update()
        return spec

    def reposition(self) -> None:
        """Sit directly ABOVE the bar (or below when there is no room above)."""
        bar = self.bar
        if bar is None:
            return
        spec = self._apply_layout()
        w, h = int(round(spec["W"])), int(round(spec["H"]))
        screens = bar._placement_screens()
        scr = _screen_for_rect(bar.frameGeometry(), screens) if screens else None
        x = int(bar.x())
        y = int(bar.y()) - h - int(self.ANCHOR_GAP)
        if scr is not None:
            if y < scr.top() + 2:
                y = int(bar.y()) + int(bar.height()) + int(self.ANCHOR_GAP)
            max_x = scr.left() + scr.width() - w - 2
            max_y = scr.top() + scr.height() - h - 2
            x = min(max(x, scr.left() + 2), max(scr.left() + 2, max_x))
            y = min(max(y, scr.top() + 2), max(scr.top() + 2, max_y))
        self.setGeometry(int(x), int(y), w, h)

    # -- events --------------------------------------------------------------
    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        _enforce_topmost(self)

    def enterEvent(self, e):  # noqa: N802
        super().enterEvent(e)
        if self.on_enter is not None:
            self.on_enter()

    def leaveEvent(self, e):  # noqa: N802
        super().leaveEvent(e)
        if self.on_leave is not None:
            self.on_leave()

    def eventFilter(self, obj, ev):  # noqa: N802
        # moving over child buttons keeps the menu open (cancel hide debounce)
        if ev.type() == QEvent.Enter and self.on_enter is not None:
            self.on_enter()
        return super().eventFilter(obj, ev)

    def contextMenuEvent(self, e):  # noqa: N802
        if self.on_context_menu is not None:
            self.on_context_menu(e.globalPos())
            e.accept()

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        W = float(self.width())
        H = float(self.height())
        rect = QRectF(0.5, 0.5, W - 1.0, H - 1.0)
        path = QPainterPath()
        path.addRoundedRect(rect, 11.0, 11.0)
        shadow = QPainterPath()
        shadow.addRoundedRect(rect.translated(0.0, 2.0), 11.0, 11.0)
        p.fillPath(shadow, QColor(0, 0, 0, 90))
        p.fillPath(path, QColor(8, 12, 24, 234))
        pen = QPen(QColor(255, 255, 255, 44))
        pen.setWidthF(1.0)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        p.end()


def _repolish(widget: Any) -> None:
    """Re-apply the QSS property selectors after a dynamic property change."""
    try:
        st = widget.style()
        st.unpolish(widget)
        st.polish(widget)
        widget.update()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Upward popover anchored to the single bar / its hover menu (`증강` editor)
# ---------------------------------------------------------------------------


class _BarPopover(QWidget):
    """Shared frameless glass popover that opens ABOVE the single item bar.

    Closes on Escape, on a click outside (except the bar button that toggles
    it) and via `close_popover()` when the same bar button is pressed again.
    """

    POPOVER_W = 280
    ANCHOR_GAP = 6
    MIN_H = 40

    def __init__(self, bar: "ItemBarWindow", parent=None):
        super().__init__(parent)
        self.bar = bar
        self.on_closed = None
        self._anchor = QRect()
        self._filt_on = False
        self._watch_ticks = 0
        self._was_active = False
        # Windows-only watchdog: clicking the game (another process) makes
        # activeWindow() leave us — close the popover then.
        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(200)
        self._watch_timer.timeout.connect(self._watch_activation)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

    # -- overridable ---------------------------------------------------------
    def anchor_rect(self) -> QRect:
        return QRect(self._anchor)

    def refresh_content(self) -> None:  # pragma: no cover - overridden
        pass

    # -- geometry / show -----------------------------------------------------
    def _content_height(self, w: int) -> int:
        lay = self.layout()
        if lay is None:
            return self.MIN_H
        lay.activate()
        try:
            if lay.hasHeightForWidth():
                h = int(lay.totalHeightForWidth(int(w)))
            else:
                h = int(lay.sizeHint().height())
        except Exception:
            h = int(lay.sizeHint().height())
        return max(self.MIN_H, h)

    def _fit_and_place(self) -> None:
        w = int(self.POPOVER_W)
        h = self._content_height(w)
        anchor = self.anchor_rect()
        if anchor.isNull():
            anchor = QRect(self.x(), self.y(), 1, 1)
        # sit strictly ABOVE the bar's top edge (the anchor button is centred in
        # the 43px bar, so its own top is inside the bar)
        anchor_top = anchor.top()
        try:
            hm = getattr(self.bar, "hover_menu", None) if self.bar is not None else None
            if hm is not None and hm.isVisible():
                anchor_top = min(anchor_top, hm.mapToGlobal(QPoint(0, 0)).y())
            if self.bar is not None and self.bar.isVisible():
                anchor_top = min(anchor_top, self.bar.mapToGlobal(QPoint(0, 0)).y())
        except Exception:
            pass
        screens = _screen_rects()
        scr = _screen_for_rect(anchor, screens) if screens else None
        x = anchor.center().x() - w // 2
        y = anchor_top - h - int(self.ANCHOR_GAP)
        if scr is not None:
            x = max(scr.left() + 2, min(x, scr.left() + scr.width() - w - 2))
            y = max(scr.top() + 2, y)
        self.setGeometry(int(x), int(y), w, h)

    def show_above(self, anchor_global: Optional[QRect] = None) -> None:
        if anchor_global is not None and not anchor_global.isNull():
            self._anchor = QRect(anchor_global)
        self.refresh_content()
        self._fit_and_place()
        if not self.isVisible():
            self.show()
        try:
            self.raise_()
        except Exception:
            pass
        _enforce_topmost(self)
        try:
            self.activateWindow()
        except Exception:
            pass
        self._focus_default()

    def _focus_default(self) -> None:
        pass

    def close_popover(self) -> None:
        if self.isVisible():
            self.hide()
        cb = self.on_closed
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def _watch_activation(self) -> None:
        if not self.isVisible():
            self._watch_timer.stop()
            return
        self._watch_ticks += 1
        if self._watch_ticks < 2:        # allow the open/activateWindow to settle
            return
        try:
            if QApplication.activePopupWidget() is not None:
                return
            if QApplication.activeWindow() is self:
                self._was_active = True
            elif self._was_active:
                self._was_active = False
                self.close_popover()
        except Exception:
            pass

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        app = QApplication.instance()
        if app is not None and not self._filt_on:
            app.installEventFilter(self)
            self._filt_on = True
        if sys.platform == "win32":
            self._watch_ticks = 0
            self._was_active = False
            self._watch_timer.start()

    def hideEvent(self, e):  # noqa: N802
        self._watch_timer.stop()
        app = QApplication.instance()
        if app is not None and self._filt_on:
            app.removeEventFilter(self)
            self._filt_on = False
        super().hideEvent(e)

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() == Qt.Key_Escape:
            self.close_popover()
            e.accept()
            return
        super().keyPressEvent(e)

    def eventFilter(self, obj, ev):  # noqa: N802
        try:
            if not self.isVisible():
                return False
            t = ev.type()
            if t == QEvent.MouseButtonPress:
                gp = ev.globalPosition().toPoint()
                if self.geometry().contains(gp):
                    return False
                anchor = self.anchor_rect()
                if not anchor.isNull() and anchor.contains(gp):
                    return False       # the bar's own button toggles this popover
                if QApplication.activePopupWidget() is not None:
                    return False       # combo-box dropdown etc.
                wgt = QApplication.widgetAt(gp)
                if wgt is not None and (wgt is self or self.isAncestorOf(wgt)):
                    return False
                self.close_popover()
                return False
            if t == QEvent.KeyPress:
                if ev.key() == Qt.Key_Escape:
                    self.close_popover()
                    return True
        except Exception:
            pass
        return False

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        W = float(self.width())
        H = float(self.height())
        rect = QRectF(0.5, 0.5, W - 1.0, H - 1.0)
        path = QPainterPath()
        path.addRoundedRect(rect, 12.0, 12.0)
        shadow = QPainterPath()
        shadow.addRoundedRect(rect.translated(0.0, 2.0), 12.0, 12.0)
        p.fillPath(shadow, QColor(0, 0, 0, 90))
        p.fillPath(path, QColor(8, 12, 24, 238))
        pen = QPen(QColor(255, 255, 255, 44))
        pen.setWidthF(1.0)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        p.end()


class AugmentPopover(_BarPopover):
    """`증강` upward popover: picked chips (click to remove) + unified search."""

    POPOVER_W = 280
    MAX_RESULTS = 8
    RESULTS_MAX_H = 152
    ROW_H = 28

    def __init__(self, owner: Any, bar: "ItemBarWindow", parent=None):
        super().__init__(bar, parent)
        self.owner = owner
        self.setWindowTitle("증강 수정")
        self.results: list[dict[str, Any]] = []
        self.result_buttons: list[QPushButton] = []
        self.chip_buttons: list[QPushButton] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)
        self.chips_host, self.chips_layout = _flow_row(hspacing=4, vspacing=4)
        lay.addWidget(self.chips_host)
        self.search = QLineEdit()
        self.search.setPlaceholderText("증강 검색 (등급 무관 · 초성 가능)")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(0)
        self.search.textChanged.connect(self._fill_results)
        self.search.returnPressed.connect(self._add_first)
        lay.addWidget(self.search)
        self.results_host = QWidget()
        self.results_layout = QVBoxLayout(self.results_host)
        self.results_layout.setContentsMargins(0, 0, 0, 0)
        self.results_layout.setSpacing(3)
        self.results_scroll = QScrollArea()
        self.results_scroll.setFrameShape(QFrame.NoFrame)
        self.results_scroll.setWidgetResizable(True)
        self.results_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.results_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollArea > QWidget > QWidget { background: transparent; }"
        )
        self.results_scroll.setWidget(self.results_host)
        self.results_scroll.setVisible(False)
        lay.addWidget(self.results_scroll)
        self.setFixedWidth(self.POPOVER_W)

    def anchor_rect(self) -> QRect:
        # open directly ABOVE the hover menu (where the `증강` button lives)
        hm = getattr(self.bar, "hover_menu", None) if self.bar is not None else None
        if hm is not None and hm.isVisible():
            r = QRect(hm.mapToGlobal(QPoint(0, 0)), hm.size())
            if not r.isNull():
                return r
        if self.bar is not None and self.bar.isVisible():
            r = QRect(self.bar.mapToGlobal(QPoint(0, 0)), self.bar.size())
            if not r.isNull():
                return r
        return QRect(self._anchor)

    def _focus_default(self) -> None:
        try:
            self.search.setFocus(Qt.PopupFocusReason)
        except Exception:
            pass

    # -- content -------------------------------------------------------------
    def _excluded(self) -> set[int]:
        """Only already-picked augments are hidden from search (offered cards stay)."""
        st = getattr(self.owner, "state", {}) or {}
        return {int(x) for x in (st.get("picks") or [])}

    def refresh_content(self) -> None:
        owner = self.owner
        if owner is None:
            return
        picks = [p for p in (getattr(owner, "view", {}) or {}).get("picks") or [] if isinstance(p, dict)]
        _take_all(self.chips_layout)
        self.chip_buttons = []
        for p in picks:
            aid = int(p.get("id") or 0)
            name = str(p.get("name") or aid)
            btn = _pick_chip_button(owner, aid, name, p.get("cell"), self._remove_pick,
                                    max_name_px=120)
            self.chips_layout.addWidget(btn)
            self.chip_buttons.append(btn)
        self.chips_host.setVisible(bool(picks))
        self._fill_results()

    def _fill_results(self, *_args) -> None:
        if self.owner is None:
            return
        _take_all(self.results_layout)
        self.result_buttons = []
        self.results = []
        q = self.search.text().strip()
        if not q:
            self.results_scroll.setVisible(False)
            self._relayout_self()
            return
        try:
            rows = list(self.owner.store.search_augments_unified(
                q, exclude=self._excluded(), limit=self.MAX_RESULTS))
        except Exception:
            rows = []
        self.results = rows
        for row in rows:
            btn = _augment_result_button(self.owner, row, self._add_augment, icon_size=20)
            self.results_layout.addWidget(btn)
            self.result_buttons.append(btn)
        if rows:
            n = len(rows)
            spacing = max(0, int(self.results_layout.spacing()))
            h = min(self.RESULTS_MAX_H, n * self.ROW_H + max(0, n - 1) * spacing)
            self.results_scroll.setFixedHeight(int(h) + 2)
            self.results_scroll.setVisible(True)
        else:
            self.results_scroll.setVisible(False)
        self._relayout_self()

    def _relayout_self(self) -> None:
        if self.isVisible():
            self._fit_and_place()

    def _add_augment(self, aug_id: int) -> None:
        owner = self.owner
        if owner is None:
            return
        if self.search.text():
            self.search.blockSignals(True)
            self.search.clear()
            self.search.blockSignals(False)
        try:
            owner.add_pick(int(aug_id), notify=False, source="manual")
        except Exception:
            pass
        self.refresh_content()
        self._relayout_self()

    def _add_first(self) -> None:
        if self.results:
            self._add_augment(int(self.results[0]["id"]))

    def _remove_pick(self, aug_id: int) -> None:
        owner = self.owner
        if owner is None:
            return
        try:
            owner.remove_pick(int(aug_id))
        except Exception:
            pass
        self.refresh_content()
        self._relayout_self()


# ---------------------------------------------------------------------------
# Toast (#1) — short click-through recognition feedback at the top of the screen
# ---------------------------------------------------------------------------


class ToastWindow(QWidget):
    """Short-lived click-through toast ("✓ 증강 인식됨: … (현재 N개)")."""

    KIND_COLORS = {"pick": "#34d399", "info": "#f2d13a", "warn": "#fb7185"}
    DEFAULT_MS = 2600

    def __init__(self, parent=None):
        super().__init__(parent)
        self.message = ""
        self.kind = "pick"
        self._opacity = 1.0
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._start_fade)
        self._fade_timer = QTimer(self)
        self._fade_timer.setInterval(40)
        self._fade_timer.timeout.connect(self._fade_tick)
        self.setWindowTitle("ARAM Mayhem Toast")
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
            Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.NoFocus)

    def toast_text(self) -> str:
        return self.message

    def is_click_through(self) -> bool:
        return bool(self.windowFlags() & Qt.WindowTransparentForInput)

    def show_message(
        self,
        text: str,
        kind: str = "pick",
        duration_ms: int = DEFAULT_MS,
        anchor_rect: Optional[QRect] = None,
    ) -> None:
        self.message = str(text or "")
        self.kind = str(kind or "pick")
        self._opacity = 1.0
        self._fade_timer.stop()
        fm = QFontMetrics(_ui_font(13, True))
        w = max(200, min(660, fm.horizontalAdvance(self.message) + 44))
        h = 38
        self.resize(int(w), int(h))
        if anchor_rect is not None:
            x = anchor_rect.x() + (anchor_rect.width() - int(w)) // 2
            y = anchor_rect.y() + 64
            self.move(max(anchor_rect.x(), x), max(anchor_rect.y(), y))
        self.show()
        try:
            self.raise_()
        except Exception:
            pass
        self._hide_timer.start(max(300, int(duration_ms)))
        self.update()

    def _start_fade(self) -> None:
        self._fade_timer.start()

    def _fade_tick(self) -> None:
        self._opacity = max(0.0, self._opacity - 0.14)
        if self._opacity <= 0.0:
            self._fade_timer.stop()
            self.hide()
        self.update()

    def finish_now(self) -> None:
        """Immediately hide (used by tests and on game exit)."""
        self._hide_timer.stop()
        self._fade_timer.stop()
        self._opacity = 0.0
        self.hide()

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        p.setOpacity(max(0.0, float(self._opacity)))
        W = float(self.width())
        H = float(self.height())
        rect = QRectF(1.0, 1.0, W - 2.0, H - 2.0)
        path = QPainterPath()
        path.addRoundedRect(rect, 14.0, 14.0)
        p.fillPath(path, QColor(8, 12, 24, 236))
        color = QColor(self.KIND_COLORS.get(self.kind, "#f2d13a"))
        pen = QPen(color)
        pen.setWidthF(1.5)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        p.setPen(QColor("#f6f8ff"))
        p.setFont(_ui_font(13, True))
        p.drawText(_aligned(rect), Qt.AlignCenter, self.message)
        p.end()


# ---------------------------------------------------------------------------
# In-game view page (#7 page 2) — always-on read-only information
# ---------------------------------------------------------------------------


def _augment_result_button(owner: Any, row: dict[str, Any], on_add, *, icon_size: int = 22) -> QPushButton:
    """Shared rarity-agnostic augment search result row (manual panel + in-game view)."""
    aid = int(row["id"])
    rarity = int(row.get("rarity", 0) or 0)
    label = engine.rarity_label(rarity)
    btn = QPushButton(f"{row['name']}   ·  {label}")
    btn.setObjectName("augResult")
    btn.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    btn.setMinimumWidth(0)
    btn.setProperty("rarity", str(rarity))
    btn.setProperty("augment_id", aid)
    if owner is not None:
        try:
            btn.setIcon(owner.icons.augment_icon(owner.store.sprite_cell.get(aid, -1)))
            btn.setIconSize(QSize(int(icon_size), int(icon_size)))
        except Exception:
            pass
    btn.setCursor(QCursor(Qt.PointingHandCursor))
    btn.setToolTip(f"{row['name']} ({label}) — 클릭하면 바로 추가")
    btn.clicked.connect(lambda checked=False, i=aid: on_add(i))
    return btn


def _pick_chip_button(owner: Any, aug_id: int, name: str, cell: Optional[int], on_remove,
                      *, max_name_px: int = 104) -> QPushButton:
    """Shared selected-augment chip: click / ✕ removes only this augment."""
    fm = QFontMetrics(_ui_font(11, True))
    shown = fm.elidedText(str(name), Qt.ElideRight, int(max_name_px))
    btn = QPushButton(f"{shown}  ✕")
    btn.setObjectName("pickChip")
    # FlowLayout measures item.sizeHint() — a Preferred width keeps the chip
    # visible (Ignored zeroes the width hint); the name is already elided.
    btn.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
    btn.setMinimumWidth(0)
    btn.setCursor(QCursor(Qt.PointingHandCursor))
    btn.setToolTip(f"{name} — 누르면 이 증강만 지웁니다")
    if owner is not None and cell is not None and int(cell) >= 0:
        try:
            btn.setIcon(owner.icons.augment_icon(int(cell)))
            btn.setIconSize(QSize(18, 18))
        except Exception:
            pass
    btn.clicked.connect(lambda checked=False, a=int(aug_id): on_remove(a))
    return btn


def _flow_row(hspacing: int = 4, vspacing: int = 4, parent=None, align: str = "left") -> tuple[QWidget, FlowLayout]:
    """QWidget + FlowLayout whose height follows wrapped rows inside a QVBoxLayout."""
    host = QWidget(parent)
    flow = FlowLayout(host, hspacing=hspacing, vspacing=vspacing, align=align)
    sp = host.sizePolicy()
    sp.setHeightForWidth(True)
    host.setSizePolicy(sp)
    return host, flow


def _wrap_tag_label(text: str, object_name: str = "tagChip", tooltip: str = "") -> QLabel:
    """Small wrapping tag chip label.

    Uses a Preferred horizontal policy so FlowLayout can measure its natural
    width (an Ignored policy zeroes QWidgetItem.sizeHint()); wordWrap + minimum
    width 0 still prevents any horizontal overflow.
    """
    lbl = QLabel(str(text))
    lbl.setObjectName(object_name)
    lbl.setWordWrap(True)
    lbl.setMinimumWidth(0)
    lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
    if tooltip:
        lbl.setToolTip(str(tooltip))
    return lbl


class InGameView(QFrame):
    """`인게임 뷰`: 3-section stats-only in-game dashboard.

    ① champion portrait + build-type tags
    ② augments — selected chips (click ✕ to remove / 전체 초기화) + unified search
    ③ recommended core build — onnj.gg archetype chips + 6 item icons (owned ✓)
    """

    AUG_MAX_RESULTS = 8
    CHAMP_ICON = 44
    BUILD_CELL = 30
    ITEM_ICON = 26

    def __init__(self, icons: Icons, item_icons: Optional[ItemIconStore], owner=None, parent=None):
        super().__init__(parent)
        self.icons = icons
        self.item_icons = item_icons
        self.owner = owner
        self.data: dict[str, Any] = {}
        self.aug_results: list[dict[str, Any]] = []
        self.aug_result_buttons: list[QPushButton] = []
        self.pick_chip_buttons: list[QPushButton] = []
        self.build_cells: list[dict[str, Any]] = []
        self.arch_buttons: list[QPushButton] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        # ===== ① 내 챔피언 + 현재 빌드 타입 태그 =====
        c_champ = QFrame()
        c_champ.setObjectName("ingameCard")
        self.champ_card = c_champ
        lc = QVBoxLayout(c_champ)
        lc.setContentsMargins(8, 6, 8, 6)
        lc.setSpacing(4)
        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        self.champ_portrait = ClickLabel()
        self.champ_portrait.setFixedSize(self.CHAMP_ICON, self.CHAMP_ICON)
        self.champ_portrait.setAlignment(Qt.AlignCenter)
        self.champ_portrait.setCursor(QCursor(Qt.PointingHandCursor))
        self.champ_portrait.setToolTip("클릭해서 챔피언 변경")
        self.champ_portrait.clicked.connect(self._request_champion_picker)
        top_row.addWidget(self.champ_portrait, 0, Qt.AlignTop)
        name_col = QVBoxLayout()
        name_col.setContentsMargins(0, 0, 0, 0)
        name_col.setSpacing(3)
        self.champ_name = ClickLabel("")
        self.champ_name.setObjectName("champName")
        self.champ_name.setWordWrap(True)
        self.champ_name.setMinimumWidth(0)
        self.champ_name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.champ_name.setCursor(QCursor(Qt.PointingHandCursor))
        self.champ_name.setToolTip("클릭해서 챔피언 변경")
        self.champ_name.clicked.connect(self._request_champion_picker)
        name_col.addWidget(self.champ_name)
        self.champ_tags_row, self.champ_tags_layout = _flow_row(hspacing=4, vspacing=3)
        name_col.addWidget(self.champ_tags_row)
        top_row.addLayout(name_col, 1)
        self.btn_champ_change = QPushButton("변경")
        self.btn_champ_change.setObjectName("ghost")
        self.btn_champ_change.setToolTip("챔피언 수동 변경 (초상화·검색)")
        self.btn_champ_change.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_champ_change.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.btn_champ_change.clicked.connect(self._request_champion_picker)
        top_row.addWidget(self.btn_champ_change, 0, Qt.AlignTop)
        lc.addLayout(top_row)
        lay.addWidget(c_champ)

        # ===== ② 증강 (인식/선택 칩 + 개별 제거/전체 초기화 + 통합 검색) =====
        c_aug = QFrame()
        c_aug.setObjectName("ingameCard")
        la = QVBoxLayout(c_aug)
        la.setContentsMargins(8, 6, 8, 6)
        la.setSpacing(4)
        aug_head = QHBoxLayout()
        aug_head.setSpacing(4)
        t_aug = QLabel("증강")
        t_aug.setObjectName("sectionTitle")
        aug_head.addWidget(t_aug)
        aug_head.addStretch(1)
        self.btn_clear_picks = QPushButton("전체 초기화")
        self.btn_clear_picks.setObjectName("ghost")
        self.btn_clear_picks.setToolTip("선택한 증강을 한 번에 모두 지웁니다")
        self.btn_clear_picks.clicked.connect(self._clear_picks)
        aug_head.addWidget(self.btn_clear_picks)
        la.addLayout(aug_head)
        self.picks_row, self.picks_layout = _flow_row(hspacing=4, vspacing=4)
        la.addWidget(self.picks_row)
        self.picks_label = QLabel("")
        self.picks_label.setObjectName("ingameDim")
        self.picks_label.setWordWrap(True)
        self.picks_label.setMinimumWidth(0)
        self.picks_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.picks_label.setVisible(False)      # no empty-state text: hide when empty
        la.addWidget(self.picks_label)
        self.synergy_row, self.synergy_layout = _flow_row(hspacing=4, vspacing=3)
        la.addWidget(self.synergy_row)
        self.aug_search = QLineEdit()
        self.aug_search.setPlaceholderText("증강 검색 (등급 무관 · 초성 가능 · Enter로 추가)")
        self.aug_search.setClearButtonEnabled(True)
        self.aug_search.setMinimumWidth(0)
        self.aug_search.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.aug_search.textChanged.connect(self._fill_augments)
        self.aug_search.returnPressed.connect(self._add_first_augment)
        self.aug_results_host: Optional[QWidget] = None
        self.aug_results_scroll: Optional[QScrollArea] = None
        self.aug_results_layout: Optional[QVBoxLayout] = None
        if self.owner is not None:
            la.addWidget(self.aug_search)
            self.aug_results_host = QWidget()
            self.aug_results_layout = QVBoxLayout(self.aug_results_host)
            self.aug_results_layout.setContentsMargins(0, 0, 0, 0)
            self.aug_results_layout.setSpacing(3)
            self.aug_results_scroll = QScrollArea()
            self.aug_results_scroll.setObjectName("augResultsScroll")
            self.aug_results_scroll.setWidgetResizable(True)
            self.aug_results_scroll.setFrameShape(QFrame.NoFrame)
            self.aug_results_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.aug_results_scroll.setMaximumHeight(132)
            self.aug_results_scroll.setMinimumHeight(0)
            self.aug_results_scroll.setMinimumWidth(0)
            self.aug_results_scroll.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            self.aug_results_scroll.setStyleSheet(
                "QScrollArea { background: transparent; border: none; }"
                "QScrollArea > QWidget > QWidget { background: transparent; }"
            )
            self.aug_results_scroll.setWidget(self.aug_results_host)
            self.aug_results_scroll.setVisible(False)
            la.addWidget(self.aug_results_scroll)
            self.aug_hint = QLabel("")
            self.aug_hint.setObjectName("ingameDim")
            self.aug_hint.setWordWrap(True)
            self.aug_hint.setMinimumWidth(0)
            self.aug_hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            la.addWidget(self.aug_hint)
        else:
            self.aug_search.setVisible(False)
            self.aug_hint = QLabel("")
            self.aug_hint.setObjectName("ingameDim")
            self.aug_hint.setVisible(False)
        lay.addWidget(c_aug)

        # ===== ③ 추천 코어 빌드 (아키타입 칩 + 6칸 아이콘, 보유 ✓) =====
        c_build = QFrame()
        c_build.setObjectName("ingameCard")
        lb = QVBoxLayout(c_build)
        lb.setContentsMargins(8, 6, 8, 6)
        lb.setSpacing(4)
        t_build = QLabel("추천 코어 빌드")
        t_build.setObjectName("sectionTitle")
        lb.addWidget(t_build)
        self.arch_row, self.arch_layout = _flow_row(hspacing=4, vspacing=3)
        lb.addWidget(self.arch_row)
        self.build_icons_row, self.build_icons_layout = _flow_row(hspacing=4, vspacing=4)
        lb.addWidget(self.build_icons_row)
        lay.addWidget(c_build)
        lay.addStretch(1)

    # -- helpers -----------------------------------------------------------
    def _champ_pixmap(self, cid: str, size: int) -> QPixmap:
        store = getattr(self.owner, "champ_icons", None)
        pm = store.pixmap(str(cid)) if store is not None else None
        if pm is not None and not pm.isNull():
            return pm.scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        return _champ_placeholder(size)

    # -- augment editing (shared state: owner.state["picks"]) ----------------
    def _aug_excluded(self) -> set[int]:
        """Already-picked augments only.

        Currently offered cards (`state['slots']`) MUST stay searchable: while
        the augment offer is on screen (e.g. `최상급 조준경 부착`) the player can
        look it up and add it, instead of the search list silently hiding it.
        """
        st = getattr(self.owner, "state", {}) or {}
        return {int(x) for x in (st.get("picks") or [])}

    def _remove_pick(self, aug_id: int) -> None:
        owner = self.owner
        if owner is not None and hasattr(owner, "remove_pick"):
            owner.remove_pick(int(aug_id))

    def _clear_picks(self) -> None:
        owner = self.owner
        if owner is not None and hasattr(owner, "clear_picks"):
            owner.clear_picks()

    def _fill_augments(self, *_args) -> None:
        if self.owner is None or self.aug_results_host is None or self.aug_results_layout is None:
            return
        _take_all(self.aug_results_layout)
        self.aug_result_buttons = []
        self.aug_results = []
        q = self.aug_search.text().strip()
        scroll = self.aug_results_scroll
        if not q:
            if scroll is not None:
                scroll.setVisible(False)
            self.aug_hint.setText("")
            self.aug_hint.setVisible(False)
            return
        try:
            rows = list(self.owner.store.search_augments_unified(
                q, exclude=self._aug_excluded(), limit=self.AUG_MAX_RESULTS))
        except Exception:
            rows = []
        self.aug_results = rows
        for row in rows:
            btn = _augment_result_button(self.owner, row, self._add_augment)
            self.aug_results_layout.addWidget(btn)
            self.aug_result_buttons.append(btn)
        if scroll is not None:
            scroll.setVisible(bool(rows))
        if not rows:
            # no empty-state text: search box just stays quiet
            self.aug_hint.setText("")
            self.aug_hint.setVisible(False)
        else:
            self.aug_hint.setVisible(False)

    def _add_augment(self, aug_id: int) -> None:
        owner = self.owner
        if owner is None:
            return
        if self.aug_search.text():
            self.aug_search.blockSignals(True)
            self.aug_search.clear()
            self.aug_search.blockSignals(False)
        try:
            ok = bool(owner.add_pick(int(aug_id), notify=True, source="manual"))
        except Exception:
            ok = False
        if not ok:
            self.aug_hint.setText("최대 개수 또는 이미 선택됨")
            self.aug_hint.setVisible(True)
        self._fill_augments()

    def _add_first_augment(self) -> None:
        if self.aug_results:
            self._add_augment(int(self.aug_results[0]["id"]))

    def _choose_direction(self, did: str) -> None:
        owner = self.owner
        if owner is not None and hasattr(owner, "choose_direction"):
            owner.choose_direction(str(did))

    # -- rendering ---------------------------------------------------------
    def set_content(self, data: dict[str, Any]) -> None:
        self.data = dict(data or {})
        d = self.data
        self._render_champion(d)
        self._render_augments(d)
        self._render_build(d)
        if self.owner is not None and self.aug_results_host is not None and self.aug_search.text().strip():
            self._fill_augments()

    def _render_champion(self, d: dict[str, Any]) -> None:
        ch = d.get("champion")
        cid = str(d.get("champion_key") or (ch.get("id") if isinstance(ch, dict) else "") or "")
        if isinstance(ch, dict) and (ch.get("name") or ch.get("id")):
            self.champ_name.setText(str(ch.get("name") or ch.get("id") or "?"))
            self.champ_portrait.setPixmap(self._champ_pixmap(cid, self.CHAMP_ICON))
        else:
            self.champ_name.setText("")
            self.champ_portrait.setPixmap(_champ_placeholder(self.CHAMP_ICON))
        _take_all(self.champ_tags_layout)
        # Archetype badge only when the champion actually has multiple onnj.gg
        # builds — a single-build champion has no `기본` label at all.
        build_label = str(d.get("build_label") or "")
        arch_options = [o for o in (d.get("arch_options") or []) if isinstance(o, dict)]
        if build_label and len(arch_options) > 1:
            self.champ_tags_layout.addWidget(_wrap_tag_label(
                build_label, "buildChip", d.get("build_title") or build_label))

    def _render_augments(self, d: dict[str, Any]) -> None:
        picks = [p for p in (d.get("picks") or []) if isinstance(p, dict)]
        _take_all(self.picks_layout)
        self.pick_chip_buttons = []
        for p in picks:
            aid = int(p.get("id") or 0)
            name = str(p.get("name") or aid)
            btn = _pick_chip_button(self.owner, aid, name, p.get("cell"), self._remove_pick)
            self.picks_layout.addWidget(btn)
            self.pick_chip_buttons.append(btn)
        self.picks_label.setVisible(False)
        self.btn_clear_picks.setEnabled(bool(picks))
        syn: list[tuple[str, str]] = []
        for s in d.get("synergy") or []:
            if isinstance(s, dict):
                syn.append((str(s.get("text") or ""), str(s.get("kind") or "synergy")))
            elif s:
                syn.append((str(s), "synergy"))
        _take_all(self.synergy_layout)
        if picks and syn:
            for text, kind in syn:
                lbl = _wrap_tag_label(text, "antiChip" if kind == "anti" else "synergyChip")
                self.synergy_layout.addWidget(lbl)
        # no `시너지 없음` empty-state chip: the row simply stays hidden
        self.synergy_row.setVisible(bool(picks and syn))

    def _render_build(self, d: dict[str, Any]) -> None:
        opts = [o for o in (d.get("arch_options") or []) if isinstance(o, dict)]
        _take_all(self.arch_layout)
        self.arch_buttons = []
        for o in opts:
            did = str(o.get("id") or "")
            btn = QPushButton(str(o.get("label") or did))
            btn.setObjectName("archChip")
            btn.setProperty("active", "true" if o.get("selected") else "false")
            btn.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
            btn.setCursor(QCursor(Qt.PointingHandCursor))
            btn.setToolTip(str(o.get("title") or o.get("label") or did))
            btn.clicked.connect(lambda checked=False, x=did: self._choose_direction(x))
            self.arch_layout.addWidget(btn)
            self.arch_buttons.append(btn)
        # 2+ onnj.gg builds -> archetype chips; single-build champion -> no
        # button/label row at all, just the 6-slot tree.
        self.arch_row.setVisible(len(opts) > 1)
        slots = [s for s in (d.get("slots") or []) if isinstance(s, dict)]
        _take_all(self.build_icons_layout)
        self.build_cells = []
        for i in range(6):
            it = slots[i] if i < len(slots) else None
            holder = QWidget()
            holder.setFixedSize(self.BUILD_CELL, self.BUILD_CELL)
            ic = QLabel(holder)
            ic.setFixedSize(self.BUILD_CELL, self.BUILD_CELL)
            ic.setAlignment(Qt.AlignCenter)
            badge = QLabel(holder)
            badge.setFixedSize(13, 13)
            badge.setAlignment(Qt.AlignCenter)
            badge.move(self.BUILD_CELL - 11, self.BUILD_CELL - 11)
            if it is not None:
                iid = int(it.get("id") or 0)
                name = str(it.get("name") or iid)
                owned = bool(it.get("owned"))
                pm = self.item_icons.pixmap(iid) if self.item_icons is not None else None
                if pm is not None and not pm.isNull():
                    ic.setPixmap(pm.scaled(self.BUILD_CELL - 2, self.BUILD_CELL - 2,
                                           Qt.KeepAspectRatio, Qt.SmoothTransformation))
                else:
                    ic.setText(name[:2])
                    ic.setStyleSheet(
                        "background: rgba(255,255,255,0.08); border-radius: 5px; font-size: 9px; color: #e1e8f6;")
                if owned:
                    ic.setStyleSheet("border: 1.5px solid #34d399; border-radius: 6px;")
                    badge.setText("✓")
                    badge.setStyleSheet(
                        "background: #34d399; color: #04241a; border-radius: 6px; font-size: 9px; font-weight: 800;")
                else:
                    order = it.get("order")
                    ic.setStyleSheet("border: 1px solid rgba(255,255,255,0.18); border-radius: 6px;")
                    if order:
                        badge.setText(str(order))
                        badge.setStyleSheet(
                            "background: #f2d13a; color: #0b0f1e; border-radius: 6px; font-size: 8px; font-weight: 800;")
                    else:
                        badge.setText("")
                # exact Korean item name only in the hover tooltip
                ic.setToolTip(name)
                badge.setToolTip(name)
                self.build_cells.append({
                    "id": iid, "name": name, "owned": owned,
                    "order": it.get("order"), "widget": holder,
                })
            else:
                ic.setStyleSheet("border: 1px dashed rgba(255,255,255,0.18); border-radius: 6px;")
                badge.setText("")
                self.build_cells.append({
                    "id": None, "name": "", "owned": False, "order": None, "widget": holder,
                })
            self.build_icons_layout.addWidget(holder)

    def _request_champion_picker(self, *_args) -> None:
        owner = self.owner
        if owner is not None and hasattr(owner, "open_champion_picker"):
            owner.open_champion_picker()


# ---------------------------------------------------------------------------
# Waiting screen (lobby / pick / after game end) — shown while not in a game
# ---------------------------------------------------------------------------


class WaitingView(QFrame):
    """Clean `대기 중` screen: never shows empty enemy/build skeleton cards."""

    PORTRAIT = 64

    def __init__(self, owner=None, parent=None):
        super().__init__(parent)
        self.owner = owner
        self.setObjectName("waitingCard")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 16, 12, 16)
        lay.setSpacing(8)
        self.title_label = QLabel("대기 중")
        self.title_label.setObjectName("waitingTitle")
        self.title_label.setAlignment(Qt.AlignCenter)
        self.title_label.setWordWrap(True)
        lay.addWidget(self.title_label)
        prow = QHBoxLayout()
        prow.setSpacing(0)
        prow.addStretch(1)
        self.champ_portrait = ClickLabel()
        self.champ_portrait.setFixedSize(self.PORTRAIT, self.PORTRAIT)
        self.champ_portrait.setAlignment(Qt.AlignCenter)
        self.champ_portrait.setCursor(QCursor(Qt.PointingHandCursor))
        self.champ_portrait.setToolTip("클릭해서 챔피언 변경")
        self.champ_portrait.clicked.connect(self._open_picker)
        prow.addWidget(self.champ_portrait, 0, Qt.AlignVCenter)
        prow.addStretch(1)
        lay.addLayout(prow)
        self.champ_name = ClickLabel("")
        self.champ_name.setObjectName("champName")
        self.champ_name.setAlignment(Qt.AlignCenter)
        self.champ_name.setWordWrap(True)
        self.champ_name.setMinimumWidth(0)
        self.champ_name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.champ_name.setCursor(QCursor(Qt.PointingHandCursor))
        self.champ_name.clicked.connect(self._open_picker)
        lay.addWidget(self.champ_name)
        self.status_label = QLabel("LoL 게임·픽창 대기 중")
        self.status_label.setObjectName("waitingStatus")
        self.status_label.setAlignment(Qt.AlignCenter)
        self.status_label.setWordWrap(True)
        self.status_label.setMinimumWidth(0)
        self.status_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay.addWidget(self.status_label)
        self.btn_champ_change = QPushButton("챔피언 변경")
        self.btn_champ_change.setObjectName("ghost")
        self.btn_champ_change.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_champ_change.setToolTip("수동으로 내 챔피언을 바꿉니다 (초상화·검색)")
        self.btn_champ_change.clicked.connect(self._open_picker)
        lay.addWidget(self.btn_champ_change, 0, Qt.AlignHCenter)
        self.data: dict[str, Any] = {}
        self.set_content({})

    def _open_picker(self, *_args) -> None:
        owner = self.owner
        if owner is not None and hasattr(owner, "open_champion_picker"):
            owner.open_champion_picker()

    def _champ_pixmap(self, cid: str, size: int) -> QPixmap:
        store = getattr(self.owner, "champ_icons", None)
        pm = store.pixmap(str(cid)) if store is not None else None
        if pm is not None and not pm.isNull():
            return pm.scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        return _champ_placeholder(size)

    def set_content(self, data: dict[str, Any]) -> None:
        self.data = dict(data or {})
        d = self.data
        ch = d.get("champion")
        cid = str(d.get("champion_key") or (ch.get("id") if isinstance(ch, dict) else "") or "")
        if isinstance(ch, dict) and (ch.get("name") or ch.get("id")):
            name = str(ch.get("name") or ch.get("id") or "?")
            self.champ_portrait.setPixmap(self._champ_pixmap(cid, self.PORTRAIT))
            self.champ_name.setText(name)
            self.champ_name.setVisible(True)
            self.status_label.setText("게임 시작 대기 중")
            self.champ_portrait.setToolTip(f"{name} — 클릭해서 챔피언 변경")
        else:
            self.champ_portrait.setPixmap(_champ_placeholder(self.PORTRAIT))
            self.champ_name.setText("")
            self.champ_name.setVisible(False)
            self.status_label.setText("LoL 게임·픽창 대기 중")
            self.champ_portrait.setToolTip("클릭해서 챔피언 변경")


# ---------------------------------------------------------------------------
# Champion picker popup (portrait grid + Korean/초성 search, hidden by default)
# ---------------------------------------------------------------------------


class ChampionPicker(QFrame):
    """Inline champion picker opened only when the user asks to change champion.

    Kept out of the normal single main view so the overlay stays ultra-slim:
    click the champion area (in-game or waiting card) or `jump_step("champion")`.
    """

    CHAMP_CELL = 46

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self.setObjectName("champPicker")
        self.owner = owner
        self.cells: dict[str, QToolButton] = {}
        self.order: list[str] = []
        self._cols = 0
        self._data_sig: Any = None
        self._relayout_timer: Optional[QTimer] = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 7, 8, 7)
        lay.setSpacing(5)
        head = QHBoxLayout()
        head.setSpacing(4)
        t = QLabel("챔피언 변경")
        t.setObjectName("sectionTitle")
        t.setWordWrap(True)
        head.addWidget(t, 1)
        self.btn_close = QPushButton("✕")
        self.btn_close.setObjectName("ghost")
        self.btn_close.setFixedWidth(28)
        self.btn_close.setToolTip("챔피언 변경 닫기")
        self.btn_close.clicked.connect(self.close_picker)
        head.addWidget(self.btn_close)
        lay.addLayout(head)
        self.search = QLineEdit()
        self.search.setPlaceholderText("챔피언 검색 (초성 가능, 예: ㄱㄹ)")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(0)
        self.search.textChanged.connect(self._on_search)
        lay.addWidget(self.search)
        self.results = QListWidget()
        self.results.setObjectName("champResults")
        self.results.setIconSize(QSize(22, 22))
        self.results.setMaximumHeight(180)
        self.results.itemClicked.connect(self._item_clicked)
        self.results.setVisible(False)
        lay.addWidget(self.results)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollArea > QWidget > QWidget { background: transparent; }"
        )
        self.grid_host = QWidget()
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(4)
        self.grid.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.scroll.setWidget(self.grid_host)
        self.scroll.setMaximumHeight(230)
        lay.addWidget(self.scroll)
        self.setVisible(False)

    # -- open / close -------------------------------------------------------
    def open_picker(self) -> None:
        self._fill_champions()
        self.setVisible(True)
        self._relayout_grid(force=True)
        QTimer.singleShot(0, lambda: self._relayout_grid(force=True))
        try:
            self.search.setFocus()
        except Exception:
            pass

    def close_picker(self) -> None:
        if self.search.text():
            self.search.blockSignals(True)
            self.search.clear()
            self.search.blockSignals(False)
        self._on_search()
        self.setVisible(False)

    def toggle(self) -> None:
        if self.isVisible():
            self.close_picker()
        else:
            self.open_picker()

    def refresh_icon(self, cid: str) -> None:
        cell = self.cells.get(str(cid))
        if cell is not None:
            cell.setIcon(QIcon(self._champ_pixmap(str(cid), self.CHAMP_CELL - 8)))

    def _champ_pixmap(self, cid: str, size: int) -> QPixmap:
        store = getattr(self.owner, "champ_icons", None)
        pm = store.pixmap(cid) if store is not None else None
        if pm is not None and not pm.isNull():
            return pm.scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        return _champ_placeholder(size)

    # -- data ---------------------------------------------------------------
    def _fill_champions(self, *_args) -> None:
        store = self.owner.store
        sig = (getattr(store, "version", ""), len(store.champions))
        if self.cells and sig == self._data_sig:
            self._on_search()
            return
        _take_all(self.grid)
        self.cells = {}
        self.order = []
        self._cols = 0
        icons = getattr(self.owner, "champ_icons", None)
        cell = self.CHAMP_CELL
        img = cell - 8
        for c in store.search_champions(""):
            cid = str(c["id"])
            name = str(c["name"])
            btn = QToolButton()
            btn.setObjectName("champCell")
            btn.setFixedSize(cell, cell)
            btn.setIconSize(QSize(img, img))
            btn.setAutoRaise(True)
            btn.setCursor(QCursor(Qt.PointingHandCursor))
            btn.setToolTip(name)
            btn.setAccessibleName(name)
            btn.setProperty("champion_id", cid)
            btn.setIcon(QIcon(self._champ_pixmap(cid, img)))
            btn.clicked.connect(lambda checked=False, x=cid: self._chosen(x))
            self.cells[cid] = btn
            self.order.append(cid)
            if icons is not None:
                icons.request(cid)
        self._data_sig = sig
        self._relayout_grid(force=True)
        self._on_search()

    def _relayout_grid(self, force: bool = False) -> None:
        if not self.cells:
            return
        if self.scroll.isVisible():
            avail = self.scroll.viewport().width()
        else:
            avail = max(0, self.width() - 4)
        if avail <= 0:
            avail = 220
        sp = 4
        cols = max(2, int((avail + sp) // (self.CHAMP_CELL + sp)))
        cols = min(cols, max(1, len(self.order)))
        if cols == self._cols and not force:
            return
        self._cols = cols
        while self.grid.count():
            self.grid.takeAt(0)
        for i, cid in enumerate(self.order):
            btn = self.cells.get(cid)
            if btn is not None:
                self.grid.addWidget(btn, i // cols, i % cols)
        self.grid.setColumnStretch(cols, 0)

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        if not self.cells:
            return
        if self._relayout_timer is None:
            t = QTimer(self)
            t.setSingleShot(True)
            t.setInterval(60)
            t.timeout.connect(self._relayout_grid)
            self._relayout_timer = t
        self._relayout_timer.start()

    def _on_search(self, *_args) -> None:
        q = self.search.text().strip()
        searching = bool(q)
        self.scroll.setVisible(not searching)
        self.results.clear()
        if not searching:
            self.results.setVisible(False)
            self._relayout_grid(force=True)
            return
        for c in self.owner.store.search_champions(q)[:30]:
            cid = str(c["id"])
            it = QListWidgetItem(QIcon(self._champ_pixmap(cid, 22)), str(c["name"]))
            it.setData(Qt.UserRole, cid)
            it.setToolTip(str(c["name"]))
            self.results.addItem(it)
        # no match → leave the list empty (no `검색 결과 없음` placeholder row)
        self.results.setVisible(True)

    def _item_clicked(self, item: QListWidgetItem) -> None:
        cid = item.data(Qt.UserRole)
        if not cid:
            return
        self._chosen(str(cid))

    def _chosen(self, cid: str) -> None:
        if self.search.text():
            self.search.blockSignals(True)
            self.search.clear()
            self.search.blockSignals(False)
            self._on_search()
        self.owner.choose_champion(str(cid))
        self.setVisible(False)


# ---------------------------------------------------------------------------
# Layer C — ControlWindow (compact control / manual panel + controller)
# ---------------------------------------------------------------------------


class DragGrip(QWidget):
    """Small dotted grip at the left of the panel's top bar (painted by hand)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(12, 20)
        self.setToolTip("드래그해서 창 이동")
        self.setCursor(QCursor(Qt.SizeAllCursor))

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 110))
        for row in range(3):
            for col in range(2):
                p.drawEllipse(QPointF(3.5 + col * 5.0, 5.0 + row * 5.0), 1.4, 1.4)
        p.end()


class DragBar(QWidget):
    """Top bar of the frameless control panel: its empty area drags the window."""

    def __init__(self, owner: "ControlWindow", parent=None):
        super().__init__(parent)
        self._owner = owner

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton:
            self._owner._begin_window_drag(e.globalPosition().toPoint())
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):  # noqa: N802
        if (e.buttons() & Qt.LeftButton) and self._owner._drag_offset is not None:
            self._owner._drag_to(e.globalPosition().toPoint())
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._owner._end_window_drag()
        super().mouseReleaseEvent(e)


class ControlWindow(FramelessResizeMixin, QWidget):
    """Owns app state, workers and the three layers. This window is the compact
    control panel (F7 toggles it) with the manual fallback inside."""

    def __init__(self, store: engine.DataStore, monitor: int = 1, roi=None, start_manual: bool = False,
                 start_capture: bool = True, settings: Optional[dict[str, Any]] = None,
                 start_live: bool = True):
        super().__init__()
        self._init_frameless_geometry()
        # minimum size is measured from the real layouts after _build_ui();
        # these floors only cover the pre-build phase
        self._base_min_w, self._base_min_h = 232, 300
        self._min_w, self._min_h = self._base_min_w, self._base_min_h
        self.store = store
        self.monitor = int(monitor)
        self.roi = tuple(roi) if roi else None
        self.settings = dict(settings or {})
        self.state = engine.empty_state()
        self.view: dict[str, Any] = engine.compute_view(self.store, self.state)
        self.icons = Icons(self.store)
        self.item_icons = ItemIconStore(_writable_data_dir(), self.store.version)
        self.champ_icons = ChampionIconStore(_writable_data_dir(), self.store.version, parent=self)
        self.click_through = False
        self.manual_open = bool(start_manual)
        self.panel_step: Optional[str] = None
        self.capture_on = False
        self.capture_worker: Optional[CaptureWorker] = None
        self.sync_worker: Optional[SyncWorker] = None
        self.live_worker: Optional[LiveGameWorker] = None
        self.last_detection: Optional[vision.Detection] = None
        self._drag_offset: Optional[QPoint] = None
        self._capture_status = "화면 캡처 준비 중"
        self._page_before_settings = 0
        self._note: Optional[str] = None
        self._note_is_warn = False
        self.ocr_status = "Windows OCR 확인 전"

        # live / LCU state
        self.in_game = False
        self.owned_item_ids: set[int] = set()
        self.directions: Optional[dict[str, Any]] = None
        self.selected_direction: Optional[str] = None
        self.live_info: dict[str, Any] = {}
        self.lcu_status = "unknown"
        self._live_chip = "LoL 대기 중"
        self._last_live_key: Any = None
        self._last_queued_sig: Any = None
        self._panel_user_opened = False
        self.current_page = 0
        self._screen = None
        self._screen_geo: Optional[QRect] = None
        self._dpr: float = 1.0
        self._monitor_rect: Optional[dict[str, int]] = None
        self._quitting = False
        # header-only collapse (window shade) state — never minimizes to taskbar
        self._collapsed = False
        self._expanded_height: Optional[int] = None
        self._collapsed_header_h = 0
        # Never let Qt end the event loop because some window was closed or
        # hidden (child overlays hide all the time). Only ControlWindow's own
        # closeEvent / quit_app() / Ctrl+Q ends the app, via explicit quit().
        _qt_app = QApplication.instance()
        if _qt_app is not None:
            _qt_app.setQuitOnLastWindowClosed(False)
        try:
            QCoreApplication.setQuitLockEnabled(False)
        except Exception:
            pass

        # layers (top-level transient windows, no parent so hiding the panel
        # does not hide them)
        self.card_overlay = CardOverlayWindow(self.icons, parent=None)
        self.item_bar = ItemBarWindow(self.item_icons, parent=None)
        self.item_bar_visible = True   # always-on item bar (no toggle)
        self.item_bar.on_moved = self._on_item_bar_moved
        self.item_bar.on_geometry_changed = self._on_item_bar_geometry_changed
        self.item_bar.on_direction = self.choose_direction
        self.item_bar.on_augments_clicked = self.toggle_augments_popover
        self.item_bar.on_quit = self.quit_app
        self.item_bar.on_floating_moved = self._reposition_floating
        self.item_bar.on_topmost_tick = self._enforce_floating_topmost
        self.toast = ToastWindow(parent=None)

        self.setWindowTitle(APP_NAME)
        # Always on top like the overlays; a plain top-level window (no Qt.Tool,
        # no tray) so minimizing keeps a taskbar button to restore it from.
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        # user-resizable: no upper width bound any more (was 260), only a sane
        # minimum so the 1-page/2-page content never breaks
        self.setMinimumSize(self._min_w, self._min_h)
        self.setMaximumSize(16777215, 16777215)

        self._build_ui()
        self._restore_geometry()
        # upward popover anchored to the single item bar / hover menu (`증강`) + right-click settings menu
        self.aug_popover = AugmentPopover(self, self.item_bar, parent=None)
        self.aug_popover.on_closed = self._on_aug_popover_closed
        self.item_bar.popover_windows_provider = lambda: [self.aug_popover]
        self.item_bar.context_menu_provider = self.build_context_menu
        self._install_shortcuts()
        self.item_icons.updated.connect(self._on_item_icon)
        self.champ_icons.updated.connect(self.champ_picker.refresh_icon)
        self.champ_icons.updated.connect(self._on_champ_icon_updated)
        self._prefetch_icons()
        self.refresh()

        if start_capture:
            QTimer.singleShot(400, self.start_capture)
        if start_live:
            QTimer.singleShot(250, self.start_live_worker)

        # Windows global hotkeys
        self.hotkey_filter: Optional[WinHotkeyFilter] = None
        if sys.platform == "win32":
            self.hotkey_filter = WinHotkeyFilter(self.on_hotkey)
            if self.hotkey_filter.register():
                app = QApplication.instance()
                if app is not None:
                    app.installNativeEventFilter(self.hotkey_filter)

    # -- frameless geometry: restore / drag / resize ---------------------------
    def _min_size(self) -> tuple[int, int]:
        if getattr(self, "_collapsed", False):
            return (self._min_w, max(1, int(getattr(self, "_collapsed_header_h", 0) or self._min_h)))
        return (self._min_w, self._min_h)

    def _on_geometry_committed(self) -> None:
        self._save_settings()

    def _restore_geometry(self) -> None:
        """Restore the saved control_rect (clamped on-screen) or use the default size."""
        saved = _rect_from_setting(self.settings.get("control_rect"))
        screens = self._window_screens()
        if saved is not None:
            x, y, w, h = _clamp_rect_to_screens(*saved, screens, self._min_w, self._min_h)
        else:
            scr = None
            if screens:
                idx = max(0, min(len(screens) - 1, self.monitor - 1))
                scr = screens[idx]
            w, h = self._min_w + 24, 760
            if scr is not None:
                w, h = min(w, scr.width()), min(h, scr.height())
                x = scr.left() + max(0, min(24, (scr.width() - w) // 2))
                y = scr.top() + max(0, min(24, (scr.height() - h) // 2))
            else:
                x, y = 0, 0
        self.setGeometry(int(x), int(y), int(w), int(h))

    def _begin_window_drag(self, gpos: QPoint) -> None:
        if self.click_through:
            return
        self._drag_offset = QPoint(gpos) - self.frameGeometry().topLeft()

    def _end_window_drag(self) -> None:
        if self._drag_offset is not None:
            self._drag_offset = None
            self._schedule_geometry_save()

    def _drag_to(self, gpos: QPoint) -> None:
        """Move the panel so its drag anchor reaches `gpos`, clamped on-screen."""
        if self._drag_offset is None:
            return
        target = gpos - self._drag_offset
        screens = self._window_screens()
        if screens:
            x, y, w, h = _clamp_rect_to_screens(target.x(), target.y(), self.width(), self.height(), screens)
            if w != self.width() or h != self.height():
                self.resize(w, h)
            self.move(int(x), int(y))
        else:
            self.move(target)

    def moveEvent(self, e):  # noqa: N802
        super().moveEvent(e)
        self._schedule_geometry_save()

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self._schedule_geometry_save()

    def hideEvent(self, e):  # noqa: N802
        super().hideEvent(e)
        self._commit_geometry()

    # -- construction --------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(5)

        # top bar: drag grip + ⚙ — ✕ ONLY (초기 세팅 / 인게임 뷰 tabs removed:
        # the window always shows the single main view)
        head = DragBar(self)
        self.top_bar = head
        head_l = QHBoxLayout(head)
        head_l.setContentsMargins(0, 0, 0, 0)
        head_l.setSpacing(4)
        self.drag_grip = DragGrip()
        head_l.addWidget(self.drag_grip)
        head_l.addStretch(1)
        self.btn_settings = QPushButton("⚙")
        self.btn_settings.setObjectName("headerBtn")
        self.btn_settings.setCheckable(True)
        self.btn_settings.setMinimumWidth(26)
        self.btn_settings.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.btn_settings.setToolTip("설정")
        self.btn_settings.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_settings.clicked.connect(lambda: self.toggle_settings())
        head_l.addWidget(self.btn_settings)
        self.btn_min = QPushButton("—")
        self.btn_min.setObjectName("headerBtn")
        self.btn_min.setFixedWidth(26)
        self.btn_min.setToolTip("접기 (헤더만 남기기)")
        self.btn_min.clicked.connect(lambda checked=False: self.toggle_collapse())
        head_l.addWidget(self.btn_min)
        self.btn_quit = QPushButton("✕")
        self.btn_quit.setObjectName("headerBtn")
        self.btn_quit.setFixedWidth(26)
        self.btn_quit.setToolTip("종료 (Ctrl+Q)")
        self.btn_quit.clicked.connect(self.quit_app)
        head_l.addWidget(self.btn_quit)
        root.addWidget(head)

        self.page_stack = QStackedWidget()
        root.addWidget(self.page_stack, 1)

        scroll_qss = (
            "QScrollArea { background: transparent; border: none; }"
            "QScrollArea > QWidget > QWidget { background: transparent; }"
        )

        # ================= page 0: 단일 메인 뷰 =================
        # 대기 중 화면 ↔ 인게임 HUD 가 게임 상태에 따라 자동 전환된다.
        main_scroll = QScrollArea()
        main_scroll.setWidgetResizable(True)
        main_scroll.setFrameShape(QFrame.NoFrame)
        main_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        main_scroll.setStyleSheet(scroll_qss)
        main_inner = QWidget()
        ml = QVBoxLayout(main_inner)
        ml.setContentsMargins(0, 0, 2, 0)
        ml.setSpacing(6)
        # hidden by default — opens only from the champion area (초슬림 유지)
        self.champ_picker = ChampionPicker(self)
        ml.addWidget(self.champ_picker)
        self.waiting_view = WaitingView(self)
        ml.addWidget(self.waiting_view)
        self.ingame_view = InGameView(self.icons, self.item_icons, owner=self)
        ml.addWidget(self.ingame_view)
        ml.addStretch(1)
        main_scroll.setWidget(main_inner)
        self.page_stack.addWidget(main_scroll)

        # ================= page 1: ⚙ 설정 (모니터 · 데이터) =====
        set_scroll = QScrollArea()
        set_scroll.setWidgetResizable(True)
        set_scroll.setFrameShape(QFrame.NoFrame)
        set_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        set_scroll.setStyleSheet(scroll_qss)
        set_inner = QWidget()
        stl = QVBoxLayout(set_inner)
        stl.setContentsMargins(0, 0, 2, 0)
        stl.setSpacing(6)
        st_title = QLabel("설정")
        st_title.setObjectName("sectionTitle")
        stl.addWidget(st_title)
        # tiny 1-line recent recognition status — lives ONLY on this hidden
        # ⚙ 설정 page (never added to the in-game view)
        self.detect_status_label = QLabel("최근 인식: 대기 중")
        self.detect_status_label.setObjectName("ingameDim")
        self.detect_status_label.setToolTip("최근 화면 인식 결과 (자세한 기록: overlay_detect.log)")
        stl.addWidget(self.detect_status_label)

        # --- 모니터 설정 ---
        st_card = QFrame()
        st_card.setObjectName("settingsCard")
        stl_card = QVBoxLayout(st_card)
        stl_card.setContentsMargins(10, 9, 10, 9)
        stl_card.setSpacing(6)
        mon_title = QLabel("모니터 설정")
        mon_title.setObjectName("sectionTitle")
        stl_card.addWidget(mon_title)
        mon_row = QHBoxLayout()
        mon_row.setSpacing(4)
        mon_lbl = QLabel("모니터")
        mon_lbl.setObjectName("small")
        mon_row.addWidget(mon_lbl)
        self.monitor_combo = QComboBox()
        screens = QApplication.screens() if QApplication.instance() is not None else []
        for i in range(max(1, len(screens))):
            self.monitor_combo.addItem(f"{i + 1}번", i + 1)
        idx = max(0, min(self.monitor_combo.count() - 1, int(self.monitor) - 1))
        self.monitor_combo.setCurrentIndex(idx)
        self.monitor_combo.currentIndexChanged.connect(self._on_monitor_changed)
        mon_row.addWidget(self.monitor_combo, 1)
        stl_card.addLayout(mon_row)
        stl.addWidget(st_card)

        # --- 데이터 ---
        sync_card = QFrame()
        sync_card.setObjectName("settingsCard")
        syl = QVBoxLayout(sync_card)
        syl.setContentsMargins(10, 9, 10, 9)
        syl.setSpacing(6)
        sync_title = QLabel("데이터")
        sync_title.setObjectName("sectionTitle")
        syl.addWidget(sync_title)
        self.btn_sync = QPushButton("onnj.gg 최신 데이터 가져오기")
        self.btn_sync.setObjectName("headerBtn")
        self.btn_sync.setToolTip("새 패치 때 onnj.gg에서 최신 데이터를 지금 다시 받습니다")
        self.btn_sync.clicked.connect(self.start_sync)
        syl.addWidget(self.btn_sync)
        sync_hint = QLabel("새 패치·데이터가 오래됐을 때만 눌러 주세요")
        sync_hint.setObjectName("ingameDim")
        sync_hint.setWordWrap(True)
        syl.addWidget(sync_hint)
        stl.addWidget(sync_card)

        self.btn_settings_back = QPushButton("← 뒤로")
        self.btn_settings_back.setObjectName("ghost")
        self.btn_settings_back.clicked.connect(lambda: self.toggle_settings(False))
        stl.addWidget(self.btn_settings_back)
        stl.addStretch(1)
        set_scroll.setWidget(set_inner)
        self.page_stack.addWidget(set_scroll)

        # every text label in the control panel wraps instead of clipping
        self._apply_word_wrap()

        # measure the real top bar + page hints (platform font widths included) and
        # lock the window to a minimum that can never clip the right-side buttons
        self._min_w, self._min_h = self._measure_min_size()
        self.setMinimumSize(self._min_w, self._min_h)

    def _apply_word_wrap(self) -> None:
        """Enable word wrap on every text QLabel so nothing clips horizontally."""
        for lbl in self.findChildren(QLabel):
            try:
                pm = lbl.pixmap()
            except Exception:
                pm = None
            if pm is not None and not pm.isNull():
                continue
            if lbl.objectName() in ("numBadge", "numBadgeOff"):
                continue
            lbl.setWordWrap(True)
            if lbl.minimumWidth() == lbl.maximumWidth() and lbl.minimumWidth() > 0:
                continue          # fixed-size badge / icon cell
            lbl.setMinimumWidth(0)
            if lbl.objectName() == "sectionTitle":
                # a title can sit in a QHBoxLayout beside a stretch/button — an
                # Ignored width policy would collapse it to zero width there
                lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
            else:
                lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def _measure_min_size(self) -> tuple[int, int]:
        """min width/height from real layout hints: top bar + every page (+ slack)."""
        m = self.layout().contentsMargins() if self.layout() is not None else None
        mx = (m.left() + m.right()) if m is not None else 0
        my = (m.top() + m.bottom()) if m is not None else 0
        bar_hint = max(self.top_bar.minimumSizeHint().width(), self.top_bar.sizeHint().width())
        body_w = 0
        for i in range(self.page_stack.count()):
            page = self.page_stack.widget(i)
            if page is None:
                continue
            hint = max(page.minimumSizeHint().width(), page.sizeHint().width())
            inner = page.widget() if isinstance(page, QScrollArea) else page
            if inner is not None:
                hint = max(hint, inner.minimumSizeHint().width(), inner.sizeHint().width())
            body_w = max(body_w, hint)
        min_w = max(
            self._base_min_w,
            bar_hint + mx + 4,          # top bar + window margins
            body_w + mx + 14,           # page content + scrollbar room
        )
        min_h = max(self._base_min_h, self.top_bar.sizeHint().height() + my + 120)
        return int(min_w), int(min_h)

    def _prefetch_icons(self) -> None:
        """Queue every champion / item portrait not yet on disk (background, parallel)."""
        try:
            self.champ_icons.prefetch_all([str(c.get("id", "")) for c in self.store.champions])
        except Exception:
            pass
        try:
            self.item_icons.prefetch_all(sorted(int(i) for i in self.store.item_names.keys()))
        except Exception:
            pass

    def _on_monitor_changed(self, idx: int) -> None:
        try:
            mon = max(1, int(self.monitor_combo.itemData(int(idx)) or (int(idx) + 1)))
        except Exception:
            mon = max(1, int(idx) + 1)
        self.set_monitor(mon)

    def set_monitor(self, monitor: int) -> bool:
        """Switch the overlay monitor (right-click menu or hidden 설정 page)."""
        mon = max(1, int(monitor))
        if mon == int(self.monitor or 0):
            return False
        self.monitor = mon
        try:
            idx = max(0, min(self.monitor_combo.count() - 1, mon - 1))
            if self.monitor_combo.currentIndex() != idx:
                self.monitor_combo.blockSignals(True)
                self.monitor_combo.setCurrentIndex(idx)
                self.monitor_combo.blockSignals(False)
        except Exception:
            pass
        self._monitor_rect = None
        self._last_live_key = None
        self._save_settings()
        try:
            self._ensure_overlay_screen()
            self._update_item_bar()
        except Exception:
            pass
        return True

    def show_page(self, index: int) -> None:
        """Switch the control window between the single main view (0) and ⚙ 설정 (1)."""
        try:
            idx = int(index)
        except Exception:
            idx = 0
        idx = 1 if idx in (1, 2) else 0
        self.current_page = idx
        self.page_stack.setCurrentIndex(idx)
        self.btn_settings.setChecked(idx == 1)
        if idx == 0:
            self._render_main_view()

    def toggle_settings(self, force: Optional[bool] = None) -> None:
        """Small ⚙ button: the 설정 page is shown only while toggled on."""
        on = (self.current_page != 1) if force is None else bool(force)
        self.show_page(1 if on else 0)

    def _install_shortcuts(self) -> None:
        def bind(seq, fn):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)

        bind("F7", lambda: self.toggle_manual())
        bind("F10", lambda: self.new_game())
        bind("Ctrl+Q", lambda: self.quit_app())

    # -- header-only collapse (window shade) ---------------------------------
    def is_collapsed(self) -> bool:
        return bool(self._collapsed)

    def _header_only_height(self) -> int:
        """Window height that shows just the top header bar (+ window margins)."""
        m = self.layout().contentsMargins() if self.layout() is not None else None
        my = (m.top() + m.bottom()) if m is not None else 0
        bar = getattr(self, "top_bar", None)
        bh = 0
        if bar is not None:
            bh = max(int(bar.sizeHint().height()), int(bar.minimumSizeHint().height()))
        return max(1, int(my + bh))

    def toggle_collapse(self, force: Optional[bool] = None) -> None:
        """— button: collapse to / expand from the header-only (window-shade) view.

        Never minimizes to the taskbar: the window stays always-on-top (same
        window flags) and only the top header bar remains on screen.  The body
        (`page_stack`) is hidden and the window is locked to the header height.
        Pressing again restores the previous expanded height exactly.
        """
        target = (not self._collapsed) if force is None else bool(force)
        if target == self._collapsed:
            return
        if target:
            _startup_log("toggle_collapse collapsed=True")
            self._expanded_height = int(self.height())
            h = self._header_only_height()
            self._collapsed_header_h = h
            self._collapsed = True
            self.page_stack.setVisible(False)
            # lock the height to the header while collapsed so the layout
            # cannot stretch the window open again
            self.setMaximumHeight(h)
            self.setMinimumHeight(h)
            self.resize(int(self.width()), h)
            self.btn_min.setText("+")
            self.btn_min.setToolTip("펼치기")
        else:
            _startup_log("toggle_collapse collapsed=False")
            h = int(self._expanded_height or 0)
            self._collapsed = False
            self._expanded_height = None
            self.page_stack.setVisible(True)
            # restore the size limits before resizing back to the saved height
            self.setMaximumSize(16777215, 16777215)
            self.setMinimumSize(self._min_w, self._min_h)
            if h > 0:
                self.resize(int(self.width()), max(h, self._min_h))
            self.btn_min.setText("—")
            self.btn_min.setToolTip("접기 (헤더만 남기기)")
        self._schedule_geometry_save()

    def minimize_window(self) -> None:
        """Backwards-compatible name for the — button: header-only collapse toggle."""
        self.toggle_collapse()

    def quit_app(self) -> None:
        """Really exit the app (✕ button / Ctrl+Q / Alt+F4) — no tray, no hide."""
        _startup_log("quit_app called")
        self._quitting = True
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _bring_to_front(self) -> None:
        """Bring the single floating item bar (the only visible UI) to the front."""
        try:
            if self.item_bar_visible:
                self._update_item_bar()
                self.item_bar.show_overlay()
                self.item_bar.raise_()
        except Exception:
            pass
        if sys.platform == "win32":
            try:
                import ctypes
                hwnd = int(self.item_bar.winId())
                ctypes.windll.user32.ShowWindow(hwnd, 5)  # SW_SHOW
                ctypes.windll.user32.SetForegroundWindow(hwnd)
            except Exception:
                pass

    def activate_from_second_instance(self) -> None:
        """Another launch asked this running instance to come to the front.

        The large control window no longer exists on screen — the single item
        bar is focused instead.
        """
        self._panel_user_opened = True
        self._bring_to_front()

    # -- painting / dragging -------------------------------------------------
    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 18, 18)
        p.fillPath(path, QColor(8, 12, 24, 240))
        pen = QPen(QColor(255, 255, 255, 40))
        pen.setWidthF(1.2)
        p.setPen(pen)
        p.drawPath(path)
        p.end()

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() != Qt.LeftButton or self.click_through:
            return
        edges = self._edges_at(e.position().toPoint())
        if edges:
            self._begin_edge_resize(edges, e.globalPosition().toPoint())
            e.accept()
            return
        self._drag_offset = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
        e.accept()

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._resize_edges and (e.buttons() & Qt.LeftButton):
            self._apply_edge_resize(e.globalPosition().toPoint())
            e.accept()
            return
        if self._drag_offset is not None and (e.buttons() & Qt.LeftButton):
            self._drag_to(e.globalPosition().toPoint())
            e.accept()
            return
        self._update_hover_cursor(e.position().toPoint())

    def mouseReleaseEvent(self, e):  # noqa: N802
        had = bool(self._resize_edges) or self._drag_offset is not None
        self._resize_edges = Qt.Edge(0)
        self._resize_start_geo = None
        self._resize_start_gpos = None
        self._drag_offset = None
        if had:
            self._schedule_geometry_save()

    def leaveEvent(self, e):  # noqa: N802
        if not self._resize_edges:
            self.unsetCursor()
        super().leaveEvent(e)

    # -- hotkeys ------------------------------------------------------------
    def on_hotkey(self, name: str) -> None:
        _startup_log("hotkey %s" % name)
        if name == "F7":
            self.toggle_manual()
        elif name == "F10":
            self.new_game()
        elif name == "Ctrl+Q":
            self.quit_app()

    # -- state helpers ------------------------------------------------------
    def set_state(self, st: dict[str, Any], panel_step: Optional[str] = None) -> None:
        self.state = st
        self.panel_step = panel_step
        self.refresh()

    def refresh(self) -> None:
        self.view = engine.compute_view(self.store, self.state)
        self._apply_recommendation()
        if self.capture_worker is not None:
            self.capture_worker.set_picked(self.state.get("picks") or [])
        self._render_header()
        self._update_item_bar()
        self._render_card_overlay()
        self._render_main_view()
        self._render_popovers()
        self._sync_item_set()

    def _render_popovers(self) -> None:
        """Keep the open upward `증강` popover in sync with state."""
        pop = getattr(self, "aug_popover", None)
        if pop is not None and pop.isVisible():
            try:
                pop.refresh_content()
                pop._fit_and_place()
            except Exception:
                pass

    def _on_aug_popover_closed(self) -> None:
        try:
            self.item_bar.set_augments_open(False)
            self.item_bar.schedule_hover_recheck()
        except Exception:
            pass

    def _reposition_floating(self) -> None:
        """Hover menu / open popover follow the bar while it is dragged."""
        try:
            hm = getattr(self.item_bar, "hover_menu", None)
            if hm is not None and hm.isVisible():
                hm.reposition()
            pop = getattr(self, "aug_popover", None)
            if pop is not None and pop.isVisible():
                pop._fit_and_place()
        except Exception:
            pass

    def _enforce_floating_topmost(self) -> None:
        for w in (getattr(self.item_bar, "hover_menu", None), getattr(self, "aug_popover", None)):
            if w is not None and w.isVisible():
                _enforce_topmost(w)

    # -- dynamic directions / owned items (#2 #4 #8) ------------------------
    def _apply_recommendation(self) -> None:
        """Compute the selectable build directions + dynamic build from owned items."""
        ch = self.store.champion(self.state.get("champion"))
        if not ch:
            self.directions = None
            return
        try:
            rec = engine.build_direction_options(
                self.store,
                champion=ch,
                picks=self.state.get("picks") or [],
                owned_items=self.owned_item_ids,
                build_type=self.state.get("build"),
                selected=self.selected_direction,
            )
        except Exception:
            self.directions = None
            return
        self.directions = rec
        if self.selected_direction and rec["selected"] != self.selected_direction:
            # the explicit choice is no longer offered for this champion → auto
            self.selected_direction = None
        chips = [c for c in rec["slots"] if not c["owned"]]
        opt = next((o for o in rec["options"] if o["id"] == rec["selected"]), None)
        title = (f"{opt['label']} 빌드" if opt and len(rec.get("options") or []) > 1 else "추천 아이템")
        builds = [{"camp": None, "steps": rec["steps"], "items": chips, "weapon": rec["weapon"]}]
        self.view["recommended"] = {
            "title": title,
            "builds": builds,
            "weapon_hint": rec["weapon_hint"],
        }

    def choose_direction(self, direction_id: str) -> None:
        """User pressed a build-direction button (#2/#4): keep that choice."""
        did = str(direction_id)
        if not self.directions:
            return
        ids = [o["id"] for o in self.directions.get("options", [])]
        if did not in ids:
            return
        self.selected_direction = did
        label = engine.direction_label(did)
        self._note = label
        self._note_is_warn = False
        self.refresh()

    def _render_header(self) -> None:
        # (title / status banners were removed)
        return

    def _notify_note(self) -> None:
        """With the footer gone, user-facing notes surface as a short toast."""
        if self._note:
            self.show_toast(str(self._note), kind="warn" if self._note_is_warn else "info", duration_ms=2400)


    # -- toast (#1) ----------------------------------------------------------
    def _toast_anchor(self) -> Optional[QRect]:
        if self._screen_geo is not None:
            return QRect(self._screen_geo)
        try:
            self._ensure_overlay_screen()
        except Exception:
            pass
        if self._screen_geo is not None:
            return QRect(self._screen_geo)
        screens = QApplication.screens() if QApplication.instance() is not None else []
        if screens:
            return QRect(screens[0].geometry())
        return None

    def show_toast(self, text: str, kind: str = "pick", duration_ms: int = ToastWindow.DEFAULT_MS) -> None:
        try:
            self.toast.show_message(text, kind=kind, duration_ms=duration_ms, anchor_rect=self._toast_anchor())
        except Exception:
            pass

    def notify_pick(self, aug_id: int, source: str = "auto") -> None:
        """#1: clear visual feedback that an augment was recognised."""
        name = self.store.augment_name(int(aug_id))
        n = len(self.state.get("picks") or [])
        verb = {"auto": "증강 인식됨", "tab": "증강 인식됨", "manual": "증강 추가됨"}.get(source, "증강 인식됨")
        self.show_toast(f"✓ {verb}: {name} (현재 {n}개)", kind="pick")

    # -- selected augment editing (#6) ---------------------------------------
    def add_pick(self, aug_id: int, *, notify: bool = True, source: str = "manual") -> bool:
        aug_id = int(aug_id)
        picks = [int(p) for p in (self.state.get("picks") or [])]
        if aug_id in picks:
            return False
        picks.append(aug_id)
        self.state = {**self.state, "picks": picks, "having": len(picks) < engine.ROUND_COUNT - 1}
        self.panel_step = None
        self._note = f"{self.store.augment_name(aug_id)} 선택됨 ({len(picks)}개)"
        self._note_is_warn = False
        self.refresh()
        if notify:
            self.notify_pick(aug_id, source=source)
        return True

    def remove_pick(self, aug_id: int) -> bool:
        aug_id = int(aug_id)
        picks = [int(p) for p in (self.state.get("picks") or [])]
        if aug_id not in picks:
            return False
        picks = [p for p in picks if p != aug_id]
        self.state = {**self.state, "picks": picks}
        self._note = f"{self.store.augment_name(aug_id)} 제거됨 ({len(picks)}개)"
        self._note_is_warn = False
        self.refresh()
        return True

    def clear_picks(self) -> None:
        if not (self.state.get("picks") or []):
            return
        self.state = {**self.state, "picks": [], "having": False}
        self._note = "선택한 증강 전체 초기화됨"
        self._note_is_warn = False
        self.refresh()

    # -- page 2 in-game view (#7) -------------------------------------------
    def _build_ingame_data(self) -> dict[str, Any]:
        """Stats-only in-game dashboard data: ① champion ② augments ③ build."""
        ch = self.store.champion(self.state.get("champion"))
        picks = list(self.view.get("picks") or [])
        syn = engine.augment_synergy_summary(self.store, [int(p["id"]) for p in picks])
        rec = self.directions or {}
        options = rec.get("options") or []
        sel = rec.get("selected")
        auto = rec.get("auto")
        cur = next((o for o in options if o["id"] == sel), None) if (options and sel) else None
        aut = next((o for o in options if o["id"] == auto), None) if options else None
        arch_options = [
            {
                "id": o["id"], "label": o["label"], "title": o.get("title") or o["label"],
                "auto": bool(o.get("auto")), "selected": o["id"] == sel,
            }
            for o in options
        ]
        slots = rec.get("slots") or []
        return {
            "champion": {"id": ch["id"], "name": ch["name"]} if ch else None,
            "champion_key": str(ch.get("id") or "") if ch else "",
            "build_label": str(cur["label"]) if cur else "",
            "build_title": str(cur.get("title") or "") if cur else "",
            "auto_label": str(aut["label"]) if aut else "",
            "arch_options": arch_options,
            "picks": picks,
            "synergy": [{"text": s["text"], "kind": s["kind"]} for s in syn],
            "slots": slots,
        }

    def _on_champ_icon_updated(self, cid: str) -> None:
        """Swap a freshly downloaded champion portrait into the main view."""
        if str(cid) == str(self.state.get("champion") or ""):
            self._render_main_view()

    def _build_waiting_data(self) -> dict[str, Any]:
        ch = self.store.champion(self.state.get("champion"))
        return {
            "champion": {"id": ch["id"], "name": ch["name"]} if ch else None,
            "champion_key": str(ch.get("id") or "") if ch else "",
        }

    def _render_main_view(self) -> None:
        """Single main view: `대기 중` screen when not in a game, else the HUD."""
        in_game = bool(getattr(self, "in_game", False))
        wait = getattr(self, "waiting_view", None)
        if wait is not None:
            wait.setVisible(not in_game)
            try:
                wait.set_content(self._build_waiting_data())
            except Exception:
                pass
        ing = getattr(self, "ingame_view", None)
        if ing is not None:
            ing.setVisible(in_game)
        self._render_ingame_view()

    def _render_ingame_view(self) -> None:
        try:
            self.ingame_view.set_content(self._build_ingame_data())
        except Exception:
            pass

    # -- live game / LCU ----------------------------------------------------
    def start_live_worker(self) -> None:
        if self.live_worker is not None:
            return
        self.live_worker = LiveGameWorker(store=self.store)
        self.live_worker.live.connect(self.apply_live_update)
        self.live_worker.push_result.connect(self._on_push_result)
        self.live_worker.start()
        # push the current set right away if a champion is already selected
        self._last_queued_sig = None
        self._sync_item_set()

    def _reset_round_state(
        self,
        *,
        champion: Any = _KEEP,
        owned: Optional[list[int]] = None,
        refresh: bool = True,
    ) -> None:
        """Clear one round's leftovers (picks / offers / overlays) cleanly.

        `champion` defaults to keeping the current value; pass `None` to clear.
        Used by game start, game end and F10 (new_game).
        """
        ch = self.state.get("champion") if champion is _KEEP else champion
        self.state = engine.empty_state(champion=ch)
        self.selected_direction = None
        self.panel_step = None
        self._note = None
        self.last_detection = None
        self.card_overlay.clear()
        if owned is not None:
            self.owned_item_ids = set(int(x) for x in owned)
        if refresh:
            self.refresh()

    def apply_live_update(self, info: dict[str, Any]) -> None:
        if not isinstance(info, dict):
            return
        prev = self.live_info if isinstance(self.live_info, dict) else {}
        prev_in_game = bool(prev.get("in_game"))
        self.live_info = info
        in_game = bool(info.get("in_game"))
        if in_game:
            if self.capture_worker is not None:
                self.capture_worker.set_game_active(True)
                self.capture_worker.set_summoner_name(str(info.get("summoner_name") or ""))
            if self.item_bar_visible and not self.item_bar.isVisible():
                self.item_bar.show()
            champ_raw = str(info.get("champion_name") or "")
            key = riot_api.resolve_champion_key(
                self.store, champion_name=champ_raw,
                raw_champion_name=str(info.get("raw_champion_name") or ""),
            )
            owned = tuple(sorted(int(x) for x in (info.get("owned_item_ids") or [])))
            lvl = int(info.get("level") or 0)
            new_game_started = False
            if not prev_in_game:
                new_game_started = True
            try:
                gt = float(info.get("game_time") or 0.0)
                prev_gt = float(prev.get("game_time") or 0.0)
                if prev_in_game and gt + 5.0 < prev_gt:
                    new_game_started = True
            except (TypeError, ValueError):
                pass
            key_tuple = ("live", champ_raw, lvl, owned, new_game_started)
            if key_tuple == self._last_live_key:
                return
            self._last_live_key = key_tuple
            name = self.store.champion_name(key) if key else (champ_raw or "?")
            self._live_chip = f"게임 중: {name} · {lvl}레벨"
            self.in_game = True
            if not prev_in_game or new_game_started:
                # game start: reset last game's leftovers (picks / slots /
                # rerolled_slots / detection) but keep the freshly detected
                # champion, then switch the main view to the HUD
                keep = key or self.state.get("champion")
                self._reset_round_state(champion=keep, owned=owned)
                if self.current_page != 0:
                    self.show_page(0)
            elif key and self.state.get("champion") != key:
                self.owned_item_ids = set(owned)
                self.choose_champion(key)
            else:
                # owned items changed → recompute directions + dynamic build
                self.owned_item_ids = set(owned)
                self.refresh()
        else:
            if self.capture_worker is not None:
                self.capture_worker.set_game_active(False)
                self.capture_worker.reset_hysteresis()
            self.in_game = False
            if prev_in_game:
                # game ended: auto reset (picks / slots / rerolled_slots /
                # card_overlay / last_detection …) → the single bar shrinks to
                # its compact `대기 중` pill instead of disappearing
                self._reset_round_state(champion=None, owned=[], refresh=False)
                try:
                    self.toast.finish_now()
                except Exception:
                    pass
                if self.current_page != 0:
                    self.show_page(0)
            cs = info.get("champ_select_champion")
            key = riot_api.resolve_champion_key(self.store, champion_id=cs) if cs else None
            lcu = bool(info.get("lcu"))
            key_tuple = ("idle", key, lcu)
            if key_tuple == self._last_live_key:
                return
            self._last_live_key = key_tuple
            if self.owned_item_ids:
                self.owned_item_ids = set()
            if key:
                self._live_chip = f"챔피언 선택: {self.store.champion_name(key)}"
                if self.state.get("champion") != key:
                    self.choose_champion(key)
                    return
            else:
                self._live_chip = "LoL 클라이언트 연결됨" if lcu else "LoL 대기 중"
            self.refresh()

    def _current_item_set(self) -> tuple[Any, Optional[dict[str, Any]]]:
        ch = self.store.champion(self.state.get("champion"))
        if not ch:
            return None, None
        item_set = engine.build_shop_item_set(self.view, ch.get("key"), ch.get("name", ch.get("id", "")))
        if not item_set:
            return None, None
        builds = (self.view.get("recommended") or {}).get("builds") or []
        b = builds[0] if builds else {}
        items = tuple(int(c["id"]) for c in (b.get("items") or []))
        direction = self.directions.get("selected") if self.directions else None
        sig = (
            str(ch["id"]), tuple(int(p) for p in self.state.get("picks", [])),
            self.state.get("build"), direction, items, int(b.get("steps") or 0),
        )
        return sig, item_set

    def _sync_item_set(self) -> None:
        sig, item_set = self._current_item_set()
        if item_set is None:
            if self._last_queued_sig is not None and self.live_worker is not None:
                self.live_worker.set_item_set(None, None)
            self._last_queued_sig = None
            if self.lcu_status in ("ok",):
                self.lcu_status = "unknown"
            return
        if sig == self._last_queued_sig:
            return
        self._last_queued_sig = sig
        self.lcu_status = "pending"
        if self.live_worker is not None:
            self.live_worker.set_item_set(sig, item_set)
        self._render_header()

    def _on_push_result(self, ok: bool, message: str) -> None:
        # Shop item-set reflection stays silent: update the internal status only
        # (no ToastWindow notification for success/failure/auto reflection).
        if ok:
            self.lcu_status = "ok"
            self._note = message
            self._note_is_warn = False
        else:
            soft = ("찾지 못" in message) or ("소환사" in message)
            self.lcu_status = "idle" if soft else "fail"
            self._note = message
            self._note_is_warn = not soft
        self._render_header()

    def push_item_set_now(self) -> None:
        # Silent: pushes the shop set without any ToastWindow notification.
        sig, item_set = self._current_item_set()
        if item_set is None:
            self._note = "챔피언을 먼저 선택하세요"
            self._note_is_warn = True
            return
        self._last_queued_sig = sig
        self.lcu_status = "pending"
        self._note = "상점 세트 반영 요청…"
        self._note_is_warn = False
        if self.live_worker is not None:
            self.live_worker.set_item_set(sig, item_set)
            self.live_worker.push_now()
        else:
            self._note = "LCU 작업이 꺼져 있어요"
            self._note_is_warn = True
        self._render_header()

    # -- overlay rendering --------------------------------------------------
    def _render_card_overlay(self) -> None:
        det = self.last_detection
        if det is None or det.count == 0:
            self.card_overlay.clear()
            return
        ch = self.store.champion(self.state.get("champion"))
        payloads: Optional[list[dict[str, Any]]] = None
        if ch:
            resolved_ids, _unresolved = self._resolve_detection(det)
            view_cards = self.view.get("cards") or []
            slot_ids = [int(s["id"]) for s in self.state.get("slots", [])]
            view_ids = [int(c["id"]) for c in view_cards]
            if self.view.get("step") == "verdict" and view_ids == slot_ids and slot_ids == resolved_ids:
                payloads = view_cards
            elif all(int(i) > 0 for i in resolved_ids):
                tmp = engine.apply_detected_cards(self.store, self.state, resolved_ids)
                if tmp is not None:
                    tview = engine.compute_view(self.store, tmp)
                    tids = [int(s["id"]) for s in tmp.get("slots", [])]
                    if tview.get("step") == "verdict" and [int(c["id"]) for c in tview.get("cards", [])] == tids:
                        payloads = tview.get("cards")
        if payloads is None:
            payloads = []
            for c in det.cards:
                aid = c.augment_id if c.augment_id is not None else (c.candidates[0] if c.candidates else None)
                name = self.store.augment_name(aid) if aid else "?"
                if ch:
                    hint = "챔피언 티어 데이터 없음" if aid is None else "미리보기를 만들 수 없어요"
                else:
                    hint = "챔피언 감지 대기 — F7에서 선택"
                payloads.append({
                    "name": name, "tier": None, "base": None, "tier_changed": False,
                    "action": None, "action_label": None, "must": False,
                    "reasons": [{"kind": "nodata", "text": hint}],
                })
        self._ensure_overlay_screen()
        self.card_overlay.set_cards(det, payloads, self.store)

    def _ensure_overlay_screen(self) -> None:
        if self._monitor_rect is not None:
            return
        screens = QApplication.screens() if QApplication.instance() is not None else []
        if not screens:
            return
        idx = max(0, min(len(screens) - 1, self.monitor - 1))
        s = screens[idx]
        g = s.geometry()
        dpr = float(s.devicePixelRatio() or 1.0)
        mon = {
            "left": int(round(g.x() * dpr)), "top": int(round(g.y() * dpr)),
            "width": int(round(g.width() * dpr)), "height": int(round(g.height() * dpr)),
        }
        self.apply_monitor(mon, screen=s)

    def apply_monitor(self, monitor_rect: dict[str, Any], screen=None) -> None:
        raw = dict(monitor_rect)
        self._monitor_rect = {
            "left": int(raw.get("left", 0)),
            "top": int(raw.get("top", 0)),
            "width": int(raw.get("width", 1920)),
            "height": int(raw.get("height", 1080)),
        }
        screens = QApplication.screens() if QApplication.instance() is not None else []
        best = None
        if screen is not None:
            best = (screen, screen.geometry(), float(screen.devicePixelRatio() or 1.0))
        else:
            for s in screens:
                g = s.geometry()
                dpr = float(s.devicePixelRatio() or 1.0)
                if (abs(g.width() * dpr - self._monitor_rect["width"]) <= 8 and
                        abs(g.height() * dpr - self._monitor_rect["height"]) <= 8):
                    best = (s, g, dpr)
                    break
            if best is None and screens:
                idx = max(0, min(len(screens) - 1, self.monitor - 1))
                s = screens[idx]
                best = (s, s.geometry(), float(s.devicePixelRatio() or 1.0))
        if best is None:
            return
        self._screen, self._screen_geo, self._dpr = best
        self.card_overlay.configure(self._monitor_rect, self._screen_geo, self._dpr)
        # item bar: single-bar UI — restore its saved position when present,
        # else place inside the overlay monitor (both clamped on-screen)
        self.item_bar.place(
            self._screen_geo, self._dpr, self.settings.get("item_bar_pos"),
            saved_rect=self.settings.get("item_bar_rect"),
        )
        self._render_popovers()

    def _update_item_bar(self) -> None:
        if self._screen_geo is None:
            self._ensure_overlay_screen()
        ch = self.store.champion(self.state.get("champion"))
        rec = self.directions
        picks = self.state.get("picks") or []
        self.item_bar.set_pick_count(len(picks))
        if rec and ch:
            opts = [o for o in (rec.get("options") or []) if isinstance(o, dict)]
            self.item_bar.set_directions(opts, rec.get("selected"), rec.get("auto"))
            self.item_bar.set_mode("build")
            self.item_bar.set_build(rec.get("slots") or [], int(rec.get("steps") or 0), self.owned_item_ids)
        else:
            self.item_bar.set_directions([], None, None)
            self.item_bar.set_mode("waiting")
            self.item_bar.set_status("대기 중")
            self.item_bar.set_build([], 0, self.owned_item_ids)
        if self.item_bar_visible:
            self.item_bar.show_overlay()
        elif self.item_bar.isVisible():
            self.item_bar.hide()

    def _on_item_bar_moved(self, x: int, y: int) -> None:
        # legacy hook: geometry (item_bar_rect) is saved by the debounced commit
        self._schedule_geometry_save()

    def _on_item_bar_geometry_changed(self, x: int, y: int, w: int, h: int) -> None:
        self._schedule_geometry_save()

    # -- actions called by widgets/panel ------------------------------------
    def choose_champion(self, cid: str) -> None:
        if not self.store.champion(cid):
            return
        if self.state.get("champion") != cid:
            self.selected_direction = None
        st = {**engine.empty_state(), "champion": cid}
        self._note = None
        self.set_state(st, panel_step=None)
        self._try_apply_last_detection()
        try:
            if self.champ_picker.isVisible():
                self.champ_picker.setVisible(False)
        except Exception:
            pass

    def open_champion_picker(self) -> None:
        """Show the inline champion picker inside the hidden controller view.

        The large control window is never shown on screen any more; the picker
        therefore stays hidden with it (champions are auto-detected by LCU).
        """
        self.show_page(0)
        try:
            self.champ_picker.open_picker()
        except Exception:
            pass

    def close_champion_picker(self) -> None:
        try:
            self.champ_picker.close_picker()
        except Exception:
            pass

    def choose_build(self, btype: Optional[str]) -> None:
        self.state = {**self.state, "build": btype}
        self.refresh()

    def choose_rarity(self, r: int) -> None:
        self.state = {**self.state, "rarity": int(r), "slots": [], "rerolled_slots": [], "replacing": None, "golden": False}
        self.panel_step = None
        self.refresh()
        self._try_apply_last_detection()

    def pick_offer(self, aug_id: int) -> None:
        st = self.state
        # no 등급 step: the first augment picked decides the round's rarity
        if not int(st.get("rarity", 0) or 0):
            r = self.store.rarity_of(int(aug_id))
            if r:
                st = {**st, "rarity": int(r)}
        self.state = engine.pick_offer_augment(self.store, st, aug_id)
        self.panel_step = None
        self._note = None
        self.refresh()

    def remove_slot(self, index: int) -> None:
        slots = list(self.state.get("slots", []))
        if 0 <= index < len(slots):
            flags = engine.slot_reroll_flags(self.state)
            slots.pop(index)
            if 0 <= index < len(flags):
                flags.pop(index)
            self.state = {**self.state, "slots": slots, "rerolled_slots": flags, "replacing": None}
            self.panel_step = "offers"
            self.refresh()

    def set_golden(self, on: bool) -> None:
        self.state = {**self.state, "golden": bool(on)}
        self.refresh()

    def cancel_replace(self) -> None:
        self.state = {**self.state, "replacing": None, "golden": False}
        self.panel_step = None
        self.refresh()

    def random_draw(self) -> None:
        st = self.state
        if not int(st.get("rarity", 0) or 0):
            # 등급 선택 단계가 없어졌으니, 모르면 가장 흔한 골드로 뽑는다
            st = {**st, "rarity": 2}
        self.state = engine.random_draw(self.store, st)
        self.panel_step = None
        self.refresh()

    def take(self, aug_id: int) -> None:
        new_state = engine.take_card(self.store, self.state, aug_id)
        if new_state is self.state:
            return
        self.state = new_state
        self.panel_step = None
        self._note = f"{self.store.augment_name(aug_id)} 선택됨"
        self._note_is_warn = False
        # the augment screen is gone once the player picks a card
        self.last_detection = None
        self.card_overlay.clear()
        self.refresh()

    def reroll(self, index: int) -> None:
        slots = self.state.get("slots", [])
        if not (0 <= index < len(slots)) or int(slots[index].get("left", 0)) <= 0:
            return
        self.state = engine.start_reroll(self.state, index)
        self.panel_step = "offers"
        # the old cards are being replaced on screen → hide stale badges until
        # the capture worker detects the new row
        self.last_detection = None
        self.card_overlay.clear()
        self.refresh()

    def set_having(self, on: bool) -> None:
        self.state = {**self.state, "having": bool(on)}
        self.panel_step = None
        self.refresh()

    def add_have(self, aug_id: int) -> None:
        self.add_pick(int(aug_id), notify=False, source="manual")

    def jump_step(self, key: str) -> None:
        """Legacy navigation helper: champion → picker, offers → main."""
        if not self.isVisible():
            self.toggle_manual()
        st = self.state
        if key == "champion":
            self.open_champion_picker()
        elif key == "offers":
            self.panel_step = "offers"
            self.show_page(0)
            self.refresh()

    def edit_offers(self) -> None:
        self.panel_step = "offers"
        self.refresh()

    def new_game(self) -> None:
        """F10: 이번 판(증강 선택)만 초기화. 챔피언은 유지 (same reset as game end)."""
        st = engine.empty_state(
            champion=self.state.get("champion"),
            build=self.state.get("build"),
        )
        self.selected_direction = None
        self.panel_step = None
        self._note = None
        self.last_detection = None
        self.card_overlay.clear()
        self.set_state(st)

    def reset_all(self) -> None:
        self.selected_direction = None
        self.panel_step = None
        self._note = None
        self.last_detection = None
        self.card_overlay.clear()
        self.set_state(engine.empty_state())

    def _on_item_icon(self, _iid: int) -> None:
        QTimer.singleShot(0, self._render_build_icons)

    def _render_build_icons(self) -> None:
        # rebuild the item chips so freshly downloaded icons appear
        self._render_ingame_view()
        self.item_bar.update()

    # -- single floating bar UI (the large control window is never shown) ----
    def show_panel(self) -> None:
        """Show/focus the single floating item bar (the only visible UI)."""
        self.manual_open = False
        if self.item_bar_visible:
            self._update_item_bar()
            self.item_bar.show_overlay()

    def toggle_augments_popover(self, force: Optional[bool] = None) -> None:
        """`증강` hover-menu button / F7: toggle the upward augment-editor popover."""
        pop = self.aug_popover
        if pop is None:
            return
        on = (not pop.isVisible()) if force is None else bool(force)
        if on:
            if not self.item_bar.isVisible():
                self._update_item_bar()
            self._panel_user_opened = True
            # reveal the hover menu along with the popover (popover sits above it)
            self.item_bar.show_hover_menu()
            self.item_bar.set_augments_open(True)
            pop.show_above(self.item_bar.augments_button_rect_global())
        else:
            pop.close_popover()
            self.item_bar.set_augments_open(False)
            self.item_bar.schedule_hover_recheck()
        self.manual_open = bool(pop.isVisible())

    # -- right-click context menu (설정 내용 + 종료) -------------------------
    def _monitor_choices(self) -> list[int]:
        """Monitor numbers for the 모니터 선택 submenu (shown when 2+ exist)."""
        try:
            n = len(_available_screen_rects())
        except Exception:
            n = 0
        try:
            n = max(n, int(self.monitor_combo.count()))
        except Exception:
            pass
        return list(range(1, max(1, n) + 1))

    def build_context_menu(self) -> QMenu:
        """Dark-glass right-click menu: 모니터 선택 · 최신 데이터 가져오기 · 인식 상태 · 종료."""
        menu = QMenu(self.item_bar)
        menu.setObjectName("barContextMenu")
        mon_choices = self._monitor_choices()
        if len(mon_choices) >= 2:
            sub = menu.addMenu("모니터 선택")
            sub.setObjectName("barContextMenu")
            cur = max(1, int(self.monitor or 1))
            for i in mon_choices:
                act = sub.addAction(f"{i}번 모니터")
                act.setCheckable(True)
                act.setChecked(i == cur)
                act.triggered.connect(lambda checked=False, m=i: self.set_monitor(int(m)))
        syncing = getattr(self, "sync_worker", None) is not None
        sync_act = menu.addAction("동기화 중…" if syncing else "최신 데이터 가져오기")
        sync_act.setEnabled(not syncing)
        sync_act.setToolTip("새 패치 때 onnj.gg에서 최신 데이터를 지금 다시 받습니다")
        sync_act.triggered.connect(lambda checked=False: self.start_sync())
        lbl = getattr(self, "detect_status_label", None)
        status_text = (lbl.text() if lbl is not None else "") or "최근 인식: 대기 중"
        st_act = menu.addAction(status_text)
        st_act.setEnabled(False)
        log_act = menu.addAction("자세한 기록: overlay_detect.log")
        log_act.setEnabled(False)
        menu.addSeparator()
        quit_act = menu.addAction("종료")
        quit_act.setToolTip("종료 (Ctrl+Q)")
        quit_act.triggered.connect(lambda checked=False: self.quit_app())
        return menu

    def toggle_manual(self, force: Optional[bool] = None) -> None:
        """F7: toggle the `증강` editor popover above the single bar.

        The large control panel no longer exists on screen — F7 (and the bar's
        `증강` button) open the upward augment editor instead.
        """
        on = (not self.aug_popover.isVisible()) if force is None else bool(force)
        _startup_log("toggle_manual on=%s" % on)
        self.toggle_augments_popover(on)

    def start_capture(self) -> None:
        if self.capture_worker is not None:
            return
        self.capture_worker = CaptureWorker(self.store, self.monitor, self.roi, interval=0.10)
        self.capture_worker.detected.connect(self.on_detected)
        self.capture_worker.cleared.connect(self._on_capture_cleared)
        self.capture_worker.picked.connect(self._on_auto_picked)
        self.capture_worker.tooltip_detected.connect(self._on_tooltip_picked)
        self.capture_worker.status.connect(self.on_capture_status)
        self.capture_worker.detect_status.connect(self.on_detect_status)
        self.capture_worker.monitor_info.connect(self.apply_monitor)
        self.capture_worker.set_picked(self.state.get("picks") or [])
        self.capture_worker.set_summoner_name(str((self.live_info or {}).get("summoner_name") or ""))
        if bool((self.live_info or {}).get("in_game")):
            self.capture_worker.set_game_active(True)
        self.capture_worker.start()
        self.capture_on = True
        self._capture_status = "화면 캡처 켜짐 · 증강 대기 중"

    def stop_capture(self) -> None:
        w = self.capture_worker
        self.capture_worker = None
        if w is not None:
            w.stop()
            w.wait(3000)
        self.capture_on = False
        self._capture_status = "화면 캡처 꺼짐"
        self.card_overlay.clear()

    def on_capture_status(self, text: str) -> None:
        self._capture_status = text
        if str(text).startswith("인식 엔진:"):
            self.ocr_status = str(text).split(":", 1)[1].strip() or self.ocr_status
            self._render_header()

    def on_detect_status(self, text: str) -> None:
        """CaptureWorker's recent recognition status → the ⚙ 설정 1-line label."""
        text = str(text or "").strip()
        if not text:
            return
        lbl = getattr(self, "detect_status_label", None)
        if lbl is not None:
            lbl.setText(text)

    # -- detection handling ---------------------------------------------------
    def _resolve_detection(self, det: vision.Detection) -> tuple[list[int], list[vision.CardMatch]]:
        st = self.state
        picks = {int(p) for p in st.get("picks", [])}
        resolved = [c.augment_id for c in det.cards if c.augment_id is not None]
        rarity_guess = min((self.store.rarity_of(a) for a in resolved), default=None)
        ids: list[int] = []
        unresolved: list[vision.CardMatch] = []
        for c in det.cards:
            if c.augment_id is not None:
                ids.append(int(c.augment_id))
                continue
            cands = [x for x in c.candidates if x not in picks]
            if rarity_guess:
                same = [x for x in cands if self.store.rarity_of(x) == rarity_guess]
                if same:
                    cands = same
            if cands:
                ids.append(int(cands[0]))
            else:
                ids.append(-1)
            if len(cands) != 1:
                unresolved.append(c)
        return ids, unresolved

    def on_detected(self, det: vision.Detection) -> None:
        self.last_detection = det
        self._try_apply_last_detection()
        self._render_card_overlay()

    def on_detected_cards(self, det: Optional[vision.Detection]) -> None:
        """Alias for `on_detected` (None is ignored — miss grace is handled by CaptureWorker)."""
        if det is not None:
            self.on_detected(det)

    def _on_capture_cleared(self) -> None:
        self.last_detection = None
        self.card_overlay.clear()

    def _on_auto_picked(self, aug_id: int) -> None:
        """Record the augment the user just clicked on the in-game screen."""
        if aug_id < 0:
            return
        st = self.state
        picks = [int(p) for p in st.get("picks", [])]
        if int(aug_id) in picks:
            return
        # Prefer engine.take_card when the offer matches; otherwise record directly into picks
        if any(int(s.get("id", -1)) == int(aug_id) for s in st.get("slots", [])):
            new_state = engine.take_card(self.store, st, int(aug_id))
        else:
            new_state = {
                **st,
                "picks": [*picks, int(aug_id)],
                "slots": [],
                "rerolled_slots": [],
                "rarity": 0,
                "replacing": None,
                "rerolls": 0,
                "golden": False,
            }
        if new_state is st:
            return
        self.state = new_state
        self.panel_step = None
        name = self.store.augment_name(int(aug_id))
        self._note = f"선택 인식됨: {name} · 다음 증강부터 시너지 반영 (오인식 시 F7에서 수정)"
        self._note_is_warn = False
        self.last_detection = None
        self.card_overlay.clear()
        self.refresh()
        self.notify_pick(int(aug_id), source="auto")

    def _on_tooltip_picked(self, aug_id: int) -> None:
        """#5: augment recognised from the Tab-hold tooltip OCR."""
        aug_id = int(aug_id)
        picks = [int(p) for p in (self.state.get("picks") or [])]
        if aug_id in picks:
            return
        name = self.store.augment_name(aug_id)
        self._note = f"Tab 툴팁 인식: {name}"
        self._note_is_warn = False
        if self.add_pick(aug_id, notify=True, source="tab"):
            pass

    def _try_apply_last_detection(self) -> None:
        det = self.last_detection
        if det is None:
            return
        st = self.state
        if not st.get("champion"):
            self._note = "증강 감지됨 — 챔피언을 먼저 골라 주세요"
            self._note_is_warn = True
            self._notify_note()
            return
        ids, unresolved = self._resolve_detection(det)
        if any(i < 0 for i in ids):
            return
        new_state = engine.apply_detected_cards(self.store, st, ids)
        if new_state is None:
            return
        self.state = new_state
        self.panel_step = None
        names = " · ".join(self.store.augment_name(i) for i in ids)
        note = f"화면 감지 → {names}"
        if unresolved:
            note += "  ⚠ 아이콘이 겹치는 증강이 있어요 (F7에서 확인)"
        self._note = note
        self._note_is_warn = bool(unresolved)
        self.refresh()

    # -- sync -----------------------------------------------------------------
    def start_sync(self) -> None:
        if self.sync_worker is not None:
            return
        self.btn_sync.setEnabled(False)
        self.btn_sync.setText("동기화 중…")
        self.sync_worker = SyncWorker(_writable_data_dir())
        self.sync_worker.finished_result.connect(self.on_sync_done)
        self.sync_worker.start()

    def on_sync_done(self, ok: bool, message: str) -> None:
        self.sync_worker = None
        self.btn_sync.setEnabled(True)
        self.btn_sync.setText("동기화")
        self._note = message
        self._note_is_warn = not ok
        if ok:
            try:
                data_file = _writable_data_dir() / "mayhem_data.json"
                self.store = engine.DataStore.load(data_file)
                self.icons = Icons(self.store)
                self.card_overlay.icons = self.icons
                self.item_icons.version = self.store.version
                self.champ_icons.version = self.store.version
                self.champ_picker._data_sig = None
                self.champ_picker._fill_champions()
                self._prefetch_icons()
            except Exception as e:
                self._note = f"새 데이터 로드 실패: {e}"
                self._note_is_warn = True
        if self.capture_on:
            self.stop_capture()
            QTimer.singleShot(200, self.start_capture)
        self.refresh()

    # -- close ---------------------------------------------------------------
    def _save_settings(self) -> None:
        out = dict(self.settings)
        g = self.geometry()
        ib = self.item_bar.geometry()
        # While collapsed, always persist the expanded height so a restart
        # never comes back as a thin header-only sliver.
        saved_h = int(g.height())
        if self._collapsed and self._expanded_height:
            saved_h = int(self._expanded_height)
        out.update({
            "monitor": self.monitor,
            "roi": list(self.roi) if self.roi else None,
            "item_bar": bool(self.item_bar_visible),
            # positions + sizes of both overlays survive a restart
            "control_rect": {"x": int(g.x()), "y": int(g.y()), "w": int(g.width()), "h": saved_h},
            "item_bar_rect": {"x": int(ib.x()), "y": int(ib.y()), "w": int(ib.width()), "h": int(ib.height())},
            # layout generation of the item bar: 4 = single floating bar
            # (resting: 6 slots only 228×43, hover menu above for concepts + 증강)
            "item_bar_layout": 4,
        })
        pos = self.item_bar.relative_pos()
        if pos:
            out["item_bar_pos"] = pos
        self.settings = out
        save_settings(out)

    def closeEvent(self, e):  # noqa: N802
        # Closing the control window (✕ / Alt+F4 / quit_app) ends the app.
        self._quitting = True
        _startup_log("closeEvent quitting=%s" % self._quitting)
        try:
            if self.capture_worker is not None:
                self.capture_worker.stop()
                self.capture_worker.wait(2000)
                self.capture_worker = None
        except Exception:
            pass
        try:
            if self.live_worker is not None:
                self.live_worker.stop()
                self.live_worker.wait(2500)
                self.live_worker = None
        except Exception:
            pass
        try:
            if self.hotkey_filter is not None:
                self.hotkey_filter.unregister()
        except Exception:
            pass
        try:
            self.card_overlay.clear()
            self.card_overlay.close()
        except Exception:
            pass
        try:
            for pop in (getattr(self, "aug_popover", None),):
                if pop is not None:
                    pop.hide()
                    pop.close()
            hm = getattr(self.item_bar, "hover_menu", None)
            if hm is not None:
                hm.hide()
                hm.close()
        except Exception:
            pass
        try:
            self.item_bar.hide()
            self.item_bar.close()
        except Exception:
            pass
        try:
            self.toast.finish_now()
            self.toast.close()
        except Exception:
            pass
        try:
            self.item_icons.stop()
        except Exception:
            pass
        try:
            self.champ_icons.stop()
        except Exception:
            pass
        self._save_settings()
        super().closeEvent(e)
        app = QApplication.instance()
        if app is not None:
            app.quit()


# Backwards-compatible alias (older scripts/tests import OverlayWindow)
OverlayWindow = ControlWindow


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def _install_quit_tracing(app: QApplication) -> None:
    """Log the Qt signals that can end app.exec() without an explicit quit.

    Connected once per QApplication instance. Both lambdas resolve
    `_startup_log` at call time, so tests can patch it.
    """
    if getattr(app, "_quit_tracing_installed", False):
        return
    try:
        app.aboutToQuit.connect(lambda: _startup_log("aboutToQuit"))
        app.lastWindowClosed.connect(lambda: _startup_log("lastWindowClosed"))
        app._quit_tracing_installed = True
    except Exception:
        pass


def _ensure_qt_app() -> QApplication:
    monkey = os.environ.get("ARAM_MAYHEM_QT_PLATFORM")
    if monkey:
        os.environ.setdefault("QT_QPA_PLATFORM", monkey)
    _configure_high_dpi()
    app = QApplication.instance() or QApplication(sys.argv[:1])
    # Child overlays hide/close all the time and must never end the event loop
    # on their own. Only ControlWindow's closeEvent / quit_app() (✕ / Ctrl+Q /
    # Alt+F4) sets _quitting and calls quit().
    app.setQuitOnLastWindowClosed(False)
    # Qt 6 keeps QEventLoopLocker's auto-quit (QCoreApplication::quitLockEnabled)
    # separate from quitOnLastWindowClosed. The child overlays are Qt.Tool
    # windows, which do not participate in lastWindowClosed -> a locker released
    # anywhere in Qt could quit the app silently with code 0 while the panel is
    # visible. Disable that auto-quit path too.
    try:
        QCoreApplication.setQuitLockEnabled(False)
    except Exception:
        pass
    app.setApplicationName(APP_NAME)
    _apply_app_font(app)
    app.setStyleSheet(QSS)
    _install_quit_tracing(app)
    return app


def create_app(argv: Optional[list[str]] = None) -> tuple[QApplication, ControlWindow]:
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--monitor", type=int, default=None, help="mss 모니터 번호 (1=주 모니터)")
    parser.add_argument("--roi", nargs=4, type=int, metavar=("X", "Y", "W", "H"), default=None, help="캡처 영역 제한")
    parser.add_argument("--manual", action="store_true", help="호환용 인자 (이제 항상 미니 바만 표시)")
    parser.add_argument("--no-capture", action="store_true", help="화면 캡처를 켜지 않고 시작")
    parser.add_argument("--no-live", action="store_true", help="Live Client / LCU 연결을 끄고 시작")
    parser.add_argument("--data", default=None, help="mayhem_data.json 경로 직접 지정")
    parser.add_argument("--console", action="store_true", help="run.bat에서 콘솔창을 유지한 채 실행할 때 쓰는 표시용 인자 (동작에는 영향 없음)")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    settings = load_settings()
    try:
        store = engine.DataStore.load(args.data) if args.data else engine.DataStore.load()
    except FileNotFoundError as e:
        _report_startup_error(f"[오류] {e}")
        _report_startup_error("인터넷이 되는 상태에서 `python sync_data.py` 를 한 번 실행해 데이터를 받아 주세요.")
        raise SystemExit(2)

    app = _ensure_qt_app()
    # Explicit again here: hiding/closing an overlay window must never end the
    # app on its own; only ControlWindow's close/quit does.
    app.setQuitOnLastWindowClosed(False)
    QCoreApplication.setQuitLockEnabled(False)

    monitor = args.monitor if args.monitor is not None else int(settings.get("monitor", 1) or 1)
    roi = tuple(args.roi) if args.roi else (tuple(settings["roi"]) if settings.get("roi") else None)
    win = ControlWindow(
        store,
        monitor=monitor,
        roi=roi,
        start_manual=args.manual,
        start_capture=not args.no_capture,
        settings=settings,
        start_live=not args.no_live,
    )
    return app, win


def main(argv: Optional[list[str]] = None) -> int:
    headless = _setup_standard_streams()
    _enable_faulthandler()
    guard: Optional[SingleInstanceGuard] = None
    try:
        _startup_log(
            "start pid=%d headless=%s argv=%r"
            % (os.getpid(), headless, list(argv) if argv is not None else sys.argv[1:])
        )
        _app = _ensure_qt_app()
        guard = SingleInstanceGuard()
        holder: dict[str, Any] = {"win": None}

        def _activate() -> None:
            w = holder.get("win")
            if w is not None:
                w.activate_from_second_instance()

        if not guard.acquire(on_activate=_activate):
            # another instance was actually asked to come forward
            _startup_log("single-instance: activated existing instance; exiting 0")
            _print_duplicate_notice(headless)
            return 0
        if guard.listening:
            _startup_log("single-instance: listening on %r" % guard.name)
        else:
            _startup_log("single-instance: fail-open (%s)" % guard.last_error)
        app, win = create_app(argv)
        holder["win"] = win
        win._instance_guard = guard
        win.show_panel()   # shown briefly at startup so the user sees it's alive
        _startup_log("window shown; entering event loop")
        code = app.exec()
        guard.close()
        _startup_log("event loop exited code=%s" % code)
        return code
    except SystemExit as exc:
        if guard is not None:
            guard.close()
        _startup_log("SystemExit code=%r" % (getattr(exc, "code", None),))
        raise
    except Exception as exc:
        if guard is not None:
            guard.close()
        _startup_log("fatal error: %r" % (exc,))
        if headless:
            _log_fatal_error(exc)
        else:
            traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
