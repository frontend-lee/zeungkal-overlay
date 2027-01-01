#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ARAM: Mayhem Blitz.gg-style 로컬 오버레이 (PySide6, Windows 친화).

3개 레이어로 동작합니다.

  A. CardOverlayWindow  — 증강 3~4장이 화면에 뜬 순간에만 나타나는 투명 클릭통과
                          오버레이. 실제 게임 카드 바로 위의 통합 패널 하나에 티어·
                          판정(★ 선택/↻ 리롤/남기기/고르세요)·필수 배지와 짧은 이유
                          한 줄(시너지·역시너지·빌드 궁합·고정템·고점)을 전부 그립니다. 카드 아래
                          (카드 하단·리롤 버튼·Blitz.gg 영역)에는 아무것도 그리지 않으며
                          증강 화면이 없으면 완전히 사라집니다.
  B. ItemBarWindow      — 인게임 아이템 창 위에 붙는 6칸 미니 추천 빌드 바.
                          항상 표시되며 구매한 아이템은 127.0.0.1:2999(Live Client Data)로
                          자동 체크됩니다. 드래그로 이동, 테두리로 크기 조절.
  C. ControlWindow      — F7로 여는 콤팩트 수동 패널(항상 위, 헤더만 남기기 접기·닫기 버튼).
                          챔피언 자동 감지, LCU 상점 아이템 세트 자동 반영,
                          수동 조우자/챔피언/증강 선택 폴백(등급 단계 없음).
                          1페이지에는 수동 선택 3개(조우자·챔피언·증강)만, 모니터·
                          onnj.gg 최신 데이터 가져오기는 ⚙ 설정 페이지에 숨겨 둔다.
                          두 오버레이(ControlWindow·ItemBarWindow) 모두 테두리를 드래그해
                          자유롭게 크기를 바꿀 수 있고, 이동·크기는 data/settings.json의
                          control_rect / item_bar_rect 로 복구되며 모니터 밖으로 나가지 않는다.

로컬 Riot 엔드포인트만 사용합니다 (127.0.0.1:2999 Live Client Data, 로컬 LCU).
게임 메모리에는 절대 개입하지 않습니다.

조작:
  F7  제어 패널 열기/닫기
  F10 이번 판 초기화 (조우자·챔피언은 유지)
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
    QAbstractNativeEventFilter, QCoreApplication, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QThread,
    QTimer, Signal,
)
from PySide6.QtGui import (
    QColor, QCursor, QFont, QFontMetrics, QIcon, QImage, QKeySequence, QPainter,
    QPainterPath, QPen, QPixmap, QShortcut,
)
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFrame, QGraphicsOpacityEffect, QGridLayout, QHBoxLayout, QLabel, QLayout, QLineEdit,
    QListWidget, QListWidgetItem, QPushButton, QScrollArea, QSizePolicy, QStackedWidget,
    QToolButton, QToolTip, QVBoxLayout, QWidget,
)

import engine
import riot_api
import situational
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


def _wrap_elide_lines(text: str, fm: QFontMetrics, max_width: float, max_lines: int = 2) -> list[str]:
    """Split `text` into at most `max_lines` lines that fit `max_width`.

    The last line is elided with `…` when the text is still too long, so a
    painted label never runs past its rect (used by the item bar 대안 reasons).
    """
    rest = str(text or "").strip()
    width = float(max_width)
    if not rest or width <= 1.0:
        return []
    lines: list[str] = []
    while rest and len(lines) < max(1, int(max_lines)):
        if fm.horizontalAdvance(rest) <= width:
            lines.append(rest)
            break
        if len(lines) == max_lines - 1:
            lines.append(fm.elidedText(rest, Qt.ElideRight, int(width)))
            break
        lo, hi = 1, len(rest)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if fm.horizontalAdvance(rest[:mid]) <= width:
                lo = mid
            else:
                hi = mid - 1
        cut = max(1, lo)
        br = cut
        for sep in (" ", ", ", " - "):
            idx = rest.rfind(sep, 0, cut + 1)
            if idx >= max(1, cut // 2):
                br = idx + len(sep)
                break
        piece = rest[:br].rstrip()
        lines.append(piece)
        rest = rest[br:].lstrip()
    return [ln for ln in lines if ln]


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

    def _window_screens(self) -> list[QRect]:
        return _screen_rects()

    def _on_geometry_committed(self) -> None:  # pragma: no cover - overridden
        pass

    # -- edge hit test / cursor -----------------------------------------------
    def _edges_at(self, pos: QPoint) -> Any:
        """Resize edges under `pos` (window coordinates) — border strip only."""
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
        self._resize_edges = edges
        self._resize_start_geo = QRect(self.geometry())
        self._resize_start_gpos = QPoint(gpos)
        cur = _edge_cursor(edges)
        if cur is not None:
            self.setCursor(cur)

    def _apply_edge_resize(self, gpos: QPoint) -> None:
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
QPushButton#encBtn { text-align: left; padding: 7px 9px; font-size: 11px; }
QPushButton#encBtn[active="true"] { border: 1.5px solid #f2d13a; background: rgba(242,209,58,0.14); }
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
QLabel#tipChip { background: rgba(252,211,77,0.10); border: 1px solid rgba(252,211,77,0.50); border-radius: 8px; padding: 0px 6px; font-size: 10px; font-weight: 700; color: #fcd34d; }
QLabel#champTag { border-radius: 8px; padding: 0px 6px; font-size: 10px; font-weight: 700; }
QLabel#barLabel { color: #c9d3e6; font-size: 10px; font-weight: 800; }
QLabel#barValue { color: #8fa0bb; font-size: 10px; font-weight: 700; }
QLabel#altName { color: #eef2fb; font-size: 11px; font-weight: 800; }
QLabel#altTag { color: #ffd28a; font-size: 10px; font-weight: 700; }
QFrame#altCard { background: rgba(245,166,35,0.07); border: 1px solid rgba(245,166,35,0.28); border-radius: 8px; }
QPushButton#archChip { background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.20); border-radius: 7px; padding: 1px 5px; font-size: 10px; font-weight: 800; color: #c6cfe0; min-height: 0px; }
QPushButton#archChip:hover { background: rgba(255,255,255,0.14); }
QPushButton#archChip[active="true"] { background: #f2d13a; border: 1px solid #f2d13a; color: #0b0f1e; }
QScrollArea#augResultsScroll { background: transparent; border: none; }
QFrame#quickPick { background: rgba(255,255,255,0.035); border: 1px solid rgba(255,255,255,0.10); border-radius: 10px; }
QFrame#settingsCard { background: rgba(255,255,255,0.045); border: 1px solid rgba(255,255,255,0.12); border-radius: 10px; }
QLabel#topicTitle { color: #dfe7f5; font-size: 11px; font-weight: 800; }
QLabel#topicHint { color: #93a4c0; font-size: 10px; }
QFrame#enemyTopic { background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06); border-radius: 8px; }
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

    # Flicker protection: brief misses / single-frame partial matches never hide
    # or shuffle the visible overlay.
    MISS_GRACE_FRAMES = 5           # consecutive empty frames before clearing
    MISS_GRACE_SEC = 1.2            # ~1.2 s grace even when frames are slow
    CONFIRM_FRAMES = 2              # consistent frames needed for appear / reroll

    def __init__(self, store: engine.DataStore, monitor: int = 1, roi=None, interval: float = 0.20,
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

    def stop(self) -> None:
        self._stop.set()

    def set_game_active(self, active: bool) -> None:
        self._game_active = bool(active)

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
                self._reset_showing_state()
                self._pending_pick = None
                self._last_rects = []
                self._last_card_ids = []
                if pending is not None and (now - pending[2]) <= 5.0:
                    self.picked.emit(int(pending[1]))
                self.cleared.emit()
                return "cleared"
            return "grace"

        self._miss_streak = 0
        self._miss_since = None
        key = self._detection_key(det)
        if key == self._last_key:
            self._streak += 1
        else:
            self._last_key = key
            self._streak = 1
        names = [
            self.store.augment_name(c.augment_id) if c.augment_id is not None
            else (self.store.augment_name(c.candidates[0]) if c.candidates else "?")
            for c in det.cards
        ]
        self.status.emit("감지: " + " · ".join(names))
        if self._streak >= self.CONFIRM_FRAMES and key != self._last_emit_key:
            was_showing = self._had_cards
            if was_showing:
                self._pending_pick = None   # card changed -> reroll, not a pick
            self._had_cards = True
            self._last_emit_key = key
            self._last_rects = det.card_rects()
            self._last_card_ids = [
                int(c.augment_id) if c.augment_id is not None
                else (int(c.candidates[0]) if c.candidates else None)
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
        self._reset_showing_state()
        self._last_rects = []
        self._last_card_ids = []
        self._pending_pick = None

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
        key = (
            stage, diag.get("count"), ids_key,
            tuple(diag.get("weak") or ()), str(diag.get("anvil_kind") or ""),
            str(diag.get("error") or ""),
        )
        if key == self._diag_log_key:
            return
        self._diag_log_key = key
        _detect_log(self._diag_log_line(diag))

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
            if idx is not None and idx < len(self._last_card_ids):
                aid = self._last_card_ids[idx]
                if aid is not None and aid >= 0:
                    self._pending_pick = (idx, int(aid), time.monotonic())
        self._prev_lbutton = down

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
                if self._had_cards:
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
            diag: dict[str, Any] = {}
            try:
                reg = grabber.region()
                img = grabber.grab()
                det = vision.detect_cards(
                    img, bank, text_matcher=matcher, all_listed_ids=all_listed,
                    origin=(int(reg["left"]), int(reg["top"])),
                    ocr_engine=ocr, augment_names=all_names,
                    in_offer_round=bool(self._had_cards),
                    diag=diag,
                )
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
            if action in ("idle", "cleared", "grace"):
                if action == "idle" or action == "cleared":
                    if last_none != "waiting":
                        last_none = "waiting"
                        self.status.emit(f"게임 중 · 증강이 뜨길 기다리는 중… ({self._ocr_label})")
                self._sleep(self.interval, poll_click=self._had_cards)
            else:
                last_none = None
                # pending change → tight loop (~100ms); otherwise normal pace
                self._sleep(0.08 if action == "pending" else 0.12, poll_click=self._had_cards)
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
        end = time.time() + seconds
        while time.time() < end:
            if self._stop.is_set():
                return
            if poll_click:
                self._poll_card_click()
            time.sleep(0.04)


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
    "tier": ((14, 28, 52, 232), (125, 170, 250, 235), (219, 234, 254)),
    "nodata": ((26, 32, 46, 228), (100, 116, 139, 225), (203, 213, 225)),
}


def _pill_rows(specs: list[tuple[str, str, Any]], font: QFont, max_width: float) -> list[list[tuple[tuple[str, str, Any], float]]]:
    """Wrap `(kind, text, style)` pill specs into rows no wider than max_width."""
    fm = QFontMetrics(font)
    rows: list[list[tuple[tuple[str, str, Any], float]]] = []
    cur: list[tuple[tuple[str, str, Any], float]] = []
    cur_w = 0.0
    for spec in specs:
        w = float(fm.horizontalAdvance(spec[1]) + 16)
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
    p.drawText(_aligned(rect.adjusted(3.0, 0.0, -3.0, 0.0)), Qt.AlignCenter, text)


PANEL_BG = (8, 13, 24, 234)


def _alt_champ_names(it: dict[str, Any]) -> str:
    """Champion-name-only label for 대안 items (`징크스`, `피오라, 아리`).

    No reason prefix (`AD 높음 - …` style is dropped from the 대안 label; the
    full reason stays in the hover tooltip only).
    """
    names = [str(n).strip() for n in (it.get("contributors") or []) if str(n).strip()]
    if names:
        return ", ".join(names[:2])
    short = str(it.get("short") or "")
    if " - " in short:
        return short.rsplit(" - ", 1)[-1].strip()
    return ""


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

    TOP_H = 20.0             # header pill height
    GAP = 4.0                # gap between header pills
    ROW_GAP = 3.0            # gap between wrapped header pill rows
    CARD_GAP = 14.0          # panel bottom → card top gap (pointer 6px + 4px slide + glow stay clear of the card)
    PANEL_PAD_X = 9.0
    PANEL_PAD_TOP = 7.0
    PANEL_PAD_BOTTOM = 8.0
    PANEL_EXTRA_W = 16.0     # panel may be at most card width + 16 (8px per side)
    PANEL_RADIUS = 10.0
    HEADER_BODY_GAP = 5.0
    REASON_BAR_W = 3.0
    REASON_BAR_GAP = 6.0
    REASON_BLOCK_GAP = 3.0
    REASON_MIN_H = 14.0
    POINTER_W = 12.0
    POINTER_H = 6.0
    SLIDE = 4.0              # max upward slide during the transition (keeps pointer above card)
    EDGE_MARGIN = 4.0
    REASON_PX = 10
    REASON_PX_MIN = 8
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
                specs.append(("tier_global", f"전체 평균 {global_tier}", TIER_STYLE[global_tier]))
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
        header_font = _ui_font(11, True)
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
            # 10 → 8px, and only then (extremely small screens) the panel is clamped to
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
        header_font = _ui_font(11, True)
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
    """Layer B: ultra-compact in-game item bar — 6 item icons (+ optional 대안).

    * NO archetype/direction button row here: `기본 / 탱커 / AP …` chips live
      only in the large `InGameView`.  This mini bar is just the tight 6-slot
      icon band (zero outer padding/margins — it hugs the icons on all sides).
    * Hovering a main slot shows ONLY its exact Korean item name.
    * When enemy data yields situational counter items, a thin vertical
      divider separates a right-hand `대안` area: 1–2 alternative item icons
      with the target champion name(s) only beside each icon (no reason text;
      the full reason stays in the hover tooltip).
    * Dragging the bar moves it (always clickable — no click-through toggle).
    * The bar is freely resizable (drag any edge/corner; cursor changes): the
      icons and alternatives scale proportionally up to MAX_SCALE, and the
      geometry is kept inside the FULL monitor bounds (taskbar area included,
      never off-screen) and remembered in settings.json.
    """

    SLOT = 24
    GAP = 3
    PAD = 6
    BTN_H = 16
    BTN_GAP = 3
    BTN_MIN_W = 24
    BTN_PAD_X = 4
    ALT_TEXT_W = 122
    ALT_ICON_GAP = 4
    ALT_MAX_LINES = 2
    ALT_ROW_GAP = 3
    DIV_GAP = 8
    MIN_W = 110
    MIN_H = 40
    MIN_SCALE = 0.75   # smallest scale where buttons + 6 slots still fit
    MAX_SCALE = 1.6    # resizing never balloons the icons past 1.6× design

    direction_clicked = Signal(str)

    def __init__(self, icons: Optional[ItemIconStore] = None, parent=None):
        super().__init__(parent)
        self._init_frameless_geometry()
        self.icons = icons
        self.items: list[dict[str, Any]] = []
        self.steps = 0
        self.owned: set[int] = set()
        self.directions: list[dict[str, Any]] = []
        self.selected_direction: str = ""
        self.auto_direction: str = ""
        self.alternatives: list[dict[str, Any]] = []
        self.click_through = False
        self._drag: Optional[QPoint] = None
        self._screen_geo: Optional[QRect] = None
        self._btn_rects: list[tuple[str, QRectF]] = []
        self._hover_item: Optional[int] = None
        self._hover_btn: Optional[str] = None
        self._hover_alt: Optional[int] = None
        self._last_tooltip = ""
        self.on_moved = None  # callback(x, y) when dragged
        self.on_geometry_changed = None  # callback(x, y, w, h) after a move/resize settles
        self.setWindowTitle("ARAM Mayhem Item Bar")
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
            Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setMouseTracking(True)
        self._cur_min_w = self.MIN_W
        self._cur_min_h = self.MIN_H
        self._apply_min_size()
        sz = self._calc_size()
        self.resize(sz)
        if icons is not None:
            icons.updated.connect(self._on_icon_updated)

    # -- frameless geometry hooks --------------------------------------------
    def _min_size(self) -> tuple[int, int]:
        return (int(self._cur_min_w), int(self._cur_min_h))

    def _pad(self) -> int:
        """Outer padding is always 0: the mini bar hugs the 6 item icons.

        Direction/archetype buttons live ONLY in the large InGameView now —
        the small overlay never draws a button row, so no top/side margins.
        """
        return 0

    def _apply_min_size(self) -> None:
        """Minimum size that keeps the tight 6-slot band legible at 75%."""
        design = self._calc_size()
        w = max(1, int(round(design.width() * self.MIN_SCALE)))
        h = max(1, int(round(design.height() * self.MIN_SCALE)))
        self._cur_min_w, self._cur_min_h = w, h
        self.setMinimumSize(w, h)

    def _on_geometry_committed(self) -> None:
        cb = self.on_geometry_changed
        if cb is not None:
            cb(int(self.x()), int(self.y()), int(self.width()), int(self.height()))

    def moveEvent(self, e):  # noqa: N802
        super().moveEvent(e)
        self._schedule_geometry_save()

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self._schedule_geometry_save()
        self.update()

    def hideEvent(self, e):  # noqa: N802
        super().hideEvent(e)
        self._commit_geometry()

    def _on_icon_updated(self, _iid: int) -> None:
        self.update()

    # -- geometry -----------------------------------------------------------
    def _design_font(self) -> QFont:
        return _ui_font(9, True)

    def _button_widths(self) -> list[int]:
        """Natural archetype-button widths at the default (design) size."""
        fm = QFontMetrics(self._design_font())
        out = []
        for d in self.directions:
            tw = fm.horizontalAdvance(str(d.get("label", "")))
            out.append(max(self.BTN_MIN_W, tw + self.BTN_PAD_X * 2))
        return out

    def _main_content_w(self) -> int:
        return 6 * self.SLOT + 5 * self.GAP

    def _alt_col_w(self) -> int:
        return (self.SLOT + self.ALT_ICON_GAP + self.ALT_TEXT_W) if self.alternatives else 0

    def _divider_w(self) -> int:
        return (self.DIV_GAP * 2 + 1) if self.alternatives else 0

    def _band_h(self) -> int:
        """Height of the slot band (main 6 slots / stacked alternatives)."""
        n = len(self.alternatives)
        main = self.SLOT
        if n:
            return max(main, n * self.SLOT + (n - 1) * self.ALT_ROW_GAP)
        return main

    def _calc_size(self) -> QSize:
        """Default size for the current content (tight: no outer padding)."""
        w = self._main_content_w() + self._divider_w() + self._alt_col_w()
        h = self._band_h()
        return QSize(int(w), int(h))

    def _metrics(self) -> dict[str, Any]:
        """Layout metrics for the CURRENT window size — left-anchored and scaled."""
        design = self._calc_size()
        W = float(max(1, self.width()))
        H = float(max(1, self.height()))
        ux = W / float(max(1, design.width()))
        uy = H / float(max(1, design.height()))
        us = max(0.1, min(self.MAX_SCALE, min(ux, uy)))
        pad = self._pad()
        pad_x = pad * us
        has_btn = bool(self.directions)
        btn_h = self.BTN_H * us if has_btn else 0.0
        btn_gap = self.BTN_GAP * us if has_btn else 0.0
        main_w = self._main_content_w() * us
        band_h = self._band_h() * us
        content_h = btn_h + btn_gap + band_h
        top = max(pad * us, (H - content_h) / 2.0)
        btn_top = top
        band_top = btn_top + btn_h + btn_gap
        slot = self.SLOT * us
        gap = self.GAP * us
        slots_y = band_top
        div_w = self._divider_w() * us
        div_x = pad_x + main_w + self.DIV_GAP * us + 0.5
        alt_x0 = pad_x + main_w + div_w
        alt_col_w = self._alt_col_w() * us
        alt_text_w = self.ALT_TEXT_W * us
        return {
            "W": W, "H": H, "ux": ux, "uy": uy, "us": us,
            "pad_x": pad_x, "main_w": main_w,
            "btn_top": btn_top, "btn_h": btn_h, "btn_gap": btn_gap, "has_btn": has_btn,
            "band_top": band_top, "band_h": band_h,
            "slot": slot, "gap": gap, "slot_x0": pad_x, "slots_y": slots_y,
            "div_x": div_x, "alt_x0": alt_x0, "alt_col_w": alt_col_w,
            "alt_text_w": alt_text_w,
            "alt_icon_gap": self.ALT_ICON_GAP * us,
            "alt_row_gap": self.ALT_ROW_GAP * us,
            "btn_font_px": int(max(6, min(20, round(9 * us)))),
            "slot_font_px": int(max(6, min(22, round(10 * slot / float(self.SLOT))))),
            "badge_font_px": int(max(6, min(20, round(9 * slot / float(self.SLOT))))),
            "alt_font_px": int(max(6, min(18, round(9 * us)))),
            "alt_header_px": int(max(6, min(18, round(9 * us)))),
        }

    def _button_font(self) -> QFont:
        return _ui_font(int(self._metrics()["btn_font_px"]), True)

    def _layout_buttons(self) -> list[tuple[str, str, QRectF]]:
        """The mini bar never draws direction buttons (they live in InGameView)."""
        return []

    def _slot_rect(self, index: int) -> QRectF:
        m = self._metrics()
        slot = float(m["slot"])
        return QRectF(float(m["slot_x0"]) + float(index) * (slot + float(m["gap"])),
                      float(m["slots_y"]), slot, slot)

    def _alt_icon_rect(self, index: int) -> QRectF:
        m = self._metrics()
        slot = float(m["slot"])
        y = float(m["band_top"]) + float(index) * (slot + float(m["alt_row_gap"]))
        return QRectF(float(m["alt_x0"]), y, slot, slot)

    def _alt_text_rect(self, index: int) -> QRectF:
        m = self._metrics()
        ic = self._alt_icon_rect(index)
        return QRectF(ic.right() + float(m["alt_icon_gap"]), ic.top(),
                      float(m["alt_text_w"]), ic.height())

    def _alt_row_rect(self, index: int) -> QRectF:
        ic = self._alt_icon_rect(index)
        tr = self._alt_text_rect(index)
        return QRectF(ic.left(), ic.top(), (tr.right() - ic.left()), ic.height())

    def _alt_header_rect(self) -> QRectF:
        m = self._metrics()
        return QRectF(float(m["alt_x0"]), float(m["btn_top"]),
                      float(m["alt_col_w"]), float(m["btn_h"]))

    def slot_at(self, pos: QPointF) -> Optional[int]:
        """Index (0..5) of the main item slot under `pos`, or None."""
        for i in range(6):
            if self._slot_rect(i).contains(pos):
                return i
        return None

    def alt_at(self, pos: QPointF) -> Optional[int]:
        """Index of the right-side alternative under `pos`, or None."""
        for i in range(len(self.alternatives)):
            if self._alt_row_rect(i).contains(pos):
                return i
        return None

    def button_at(self, pos: QPointF) -> Optional[str]:
        """Direction id of the button under `pos`, or None."""
        for did, _label, rect in self._layout_buttons():
            if rect.contains(pos):
                return did
        return None

    # -- content ------------------------------------------------------------
    def set_build(
        self,
        items: list[dict[str, Any]],
        steps: int = 0,
        owned_ids: Optional[set[int] | list[int]] = None,
        *,
        directions: Optional[list[dict[str, Any]]] = None,
        selected: Optional[str] = None,
        auto: Optional[str] = None,
        alternatives: Optional[list[dict[str, Any]]] = None,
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
        if directions is not None:
            # Direction (archetype) buttons live ONLY in the large InGameView;
            # the mini item bar never renders a button row.
            self.directions = []
        if selected is not None:
            self.selected_direction = str(selected)
        if auto is not None:
            self.auto_direction = str(auto)
        if alternatives is not None:
            old_n = len(self.alternatives)
            old_scale = float(self._metrics()["us"])
            old_geo = QRect(self.geometry())
            self.alternatives = []
            for a in list(alternatives)[:2]:
                if not isinstance(a, dict) or a.get("id") is None:
                    continue
                self.alternatives.append({
                    "id": int(a["id"]),
                    "name": str(a.get("name") or a["id"]),
                    "reason": str(a.get("reason") or ""),
                    # champion names only — no reason prefix in the mini bar
                    "short": str(a.get("short") or ""),
                    "axis": str(a.get("axis") or ""),
                })
        else:
            old_n = len(self.alternatives)
            old_scale = float(self._metrics()["us"])
            old_geo = QRect(self.geometry())
        if self.icons is not None:
            for it in self.items:
                if it.get("id") is not None:
                    self.icons.request(int(it["id"]))
            for a in self.alternatives:
                self.icons.request(int(a["id"]))
        self._apply_min_size()
        if len(self.alternatives) != old_n:
            self._resize_for_alt_change(old_n, old_scale, old_geo)
        else:
            self._resize_keep_anchor()

    def _resize_for_alt_change(self, old_n: int, scale: float, old_geo: QRect) -> None:
        """Alternatives appeared/disappeared: keep the main 6-slot size fixed and
        grow/shrink the window itself around them.

        * alt added   → width grows to the right (shifts left only if the screen
          edge would be crossed) and height grows upward for a 2nd alt row;
        * alt removed → window shrinks back to the tight 6-slot size.
        """
        new = self._calc_size()
        grow = len(self.alternatives) > old_n
        s = float(max(0.1, min(self.MAX_SCALE, scale or 1.0)))
        desired_w = max(1, int(math.ceil(new.width() * s - 1e-9)))
        desired_h = max(1, int(math.ceil(new.height() * s - 1e-9)))
        if grow:
            nw = max(int(old_geo.width()), desired_w)
            nh = max(int(old_geo.height()), desired_h)
        else:
            nw, nh = desired_w, desired_h
        mw, mh = self._min_size()
        nw, nh = max(nw, int(mw)), max(nh, int(mh))
        x = int(old_geo.x())
        # keep the bottom edge anchored (bar sits above the item HUD)
        y = int(old_geo.y()) + int(old_geo.height()) - nh
        screens = [self._screen_geo] if self._screen_geo is not None else self._window_screens()
        if screens:
            x, y, nw, nh = _clamp_rect_to_screens(x, y, nw, nh, screens, mw, mh)
        self.setGeometry(int(x), int(y), int(nw), int(nh))
        self.update()

    def _resize_keep_anchor(self) -> None:
        if self._user_resized:
            # the user chose this size (dragged or restored): keep it and just
            # re-layout the buttons, slots and alternatives inside it
            self.update()
            return
        old = self.size()
        new = self._calc_size()
        if new == old:
            self.update()
            return
        if self.isVisible() and self._screen_geo is not None:
            # keep the bottom edge anchored (bar sits above the item HUD)
            nx = max(self._screen_geo.x(), min(self._screen_geo.x() + max(0, self._screen_geo.width() - new.width()), self.x()))
            ny = self.y() - (new.height() - old.height())
            screens = self._window_screens() or [self._screen_geo]
            mw, mh = self._min_size()
            nx, ny, nw, nh = _clamp_rect_to_screens(nx, ny, new.width(), new.height(), screens, mw, mh)
            self.setGeometry(int(nx), int(ny), int(nw), int(nh))
        else:
            self.resize(new)
        self.update()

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
                    "order": None if owned else it.get("order"),
                    "dim": False if owned else bool(it.get("dim", False)),
                    "bought": bool(owned or iid in self.owned),
                })
            else:
                out.append({"id": None, "name": "", "order": None, "dim": False, "bought": False})
        return out

    def _alt_lines(self, index: int) -> list[str]:
        """Wrapped label lines for alternative `index` (max 2, elided to fit).

        Only the champion name(s) are shown (`short`) — no reason text.
        """
        if not (0 <= int(index) < len(self.alternatives)):
            return []
        a = self.alternatives[int(index)]
        raw = str(a.get("short") or "").strip()
        if not raw:
            return []
        m = self._metrics()
        fm = QFontMetrics(_ui_font(int(m["alt_font_px"]), False))
        rect = self._alt_text_rect(int(index))
        return _wrap_elide_lines(raw, fm, float(rect.width()), self.ALT_MAX_LINES)

    def alt_state(self) -> list[dict[str, Any]]:
        """Right-side alternative recommendation entries with rects and reasons."""
        out: list[dict[str, Any]] = []
        for i, a in enumerate(self.alternatives):
            out.append({
                "id": int(a["id"]),
                "name": str(a.get("name", "")),
                "short": str(a.get("short", "")),
                "reason": str(a.get("reason", "")),
                "axis": str(a.get("axis", "")),
                "icon_rect": self._alt_icon_rect(i),
                "text_rect": self._alt_text_rect(i),
                "lines": self._alt_lines(i),
            })
        return out

    def direction_buttons_state(self) -> list[dict[str, Any]]:
        """Direction buttons as painted (id, label, selected, auto, rect)."""
        out = []
        for did, label, rect in self._layout_buttons():
            out.append({
                "id": did,
                "label": label,
                "selected": did == self.selected_direction,
                "auto": did == self.auto_direction,
                "rect": rect,
            })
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

    def tooltip_for_alt(self, index: int) -> str:
        """Alternative item hover tooltip: name + full situational reason."""
        if not (0 <= int(index) < len(self.alternatives)):
            return ""
        a = self.alternatives[int(index)]
        name = str(a.get("name") or a.get("id") or "")
        reason = str(a.get("reason") or "")
        return f"{name} — {reason}" if reason else name

    def tooltip_for_button(self, direction_id: str) -> str:
        d = next((x for x in self.directions if str(x.get("id")) == str(direction_id)), None)
        if d is None:
            return ""
        label = str(d.get("label", ""))
        title = situational.DIRECTION_TITLES.get(str(d.get("id")), label)
        return f"{label} — {title}"

    # -- placement / dragging ----------------------------------------------
    def place(self, screen_geo: QRect, dpr: float = 1.0, saved_pos: Optional[list[int]] = None,
              saved_rect: Optional[Any] = None, legacy_rect: bool = False) -> None:
        self._screen_geo = QRect(screen_geo)
        rect = _rect_from_setting(saved_rect) if saved_rect else None
        if rect is not None and legacy_rect:
            # pre-compact-layout saved rect (34px slots): keep the position
            # (bottom edge anchored) but switch to the new compact design size
            design = self._calc_size()
            rx, ry, _rw, rh = rect
            x = rx
            y = ry + (rh - design.height())
            screens = self._window_screens() or [self._screen_geo]
            mw, mh = self._min_size()
            x, y, w, h = _clamp_rect_to_screens(
                x, y, design.width(), design.height(), screens, mw, mh)
            self._user_resized = False
            self.setGeometry(int(x), int(y), int(w), int(h))
            return
        if rect is not None:
            # restart: restore the exact saved x/y/w/h, clamped to a monitor
            screens = self._window_screens() or [self._screen_geo]
            mw, mh = self._min_size()
            x, y, w, h = rect
            design = self._calc_size()
            # Auto-fitted geometry is saved too.  When the saved size is one of
            # the auto design sizes (old padded 40/60px bar, tight band, …),
            # restore only the position (bottom-anchored) and let the bar
            # re-fit tightly instead of pinning the old margins forever.
            content_w = self._main_content_w() + self._divider_w() + self._alt_col_w()
            band = self._band_h()
            main_w = self._main_content_w()
            alt_full_w = (self._divider_w() if self.alternatives else
                          (self.DIV_GAP * 2 + 1 + self.SLOT + self.ALT_ICON_GAP + self.ALT_TEXT_W))
            alt1_h = self.SLOT
            alt2_h = 2 * self.SLOT + self.ALT_ROW_GAP
            auto_sizes = {
                (design.width(), design.height()),
                (main_w, self.SLOT),
                (main_w + alt_full_w, alt1_h),
                (main_w + alt_full_w, alt2_h),
                (self.PAD * 2 + content_w, max(self.MIN_H, self.PAD * 2 + band)),       # old padded band
                (self.PAD * 2 + content_w,
                 max(self.MIN_H, self.PAD * 2 + self.BTN_H + self.BTN_GAP + band)),
                # legacy button-row bars (BTN_H 20 / BTN_GAP 4 / PAD 6)
                (self.PAD * 2 + content_w, self.PAD * 2 + 20 + 4 + band),
            }
            if (w, h) in auto_sizes:
                ny = y + h - design.height()
                x, y, nw, nh = _clamp_rect_to_screens(
                    x, ny, design.width(), design.height(), screens, mw, mh)
                self._user_resized = False
                self.setGeometry(int(x), int(y), int(nw), int(nh))
                return
            x, y, w, h = _clamp_rect_to_screens(x, y, w, h, screens, mw, mh)
            self._user_resized = (w != design.width() or h != design.height())
            self.setGeometry(int(x), int(y), int(w), int(h))
            return
        w = self.width()
        h = self.height()
        if saved_pos and len(saved_pos) == 2:
            x = screen_geo.x() + int(saved_pos[0])
            y = screen_geo.y() + int(saved_pos[1])
        else:
            x = screen_geo.x() + (screen_geo.width() - w) // 2
            y = screen_geo.y() + int(screen_geo.height() * 0.80)
        # default / legacy position: clamped to the overlay monitor itself
        mw, mh = self._min_size()
        x, y, w2, h2 = _clamp_rect_to_screens(x, y, w, h, [QRect(screen_geo)], mw, mh)
        if (w2, h2) != (w, h):
            self.resize(w2, h2)
        self.move(int(x), int(y))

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

    def set_click_through(self, on: bool) -> None:
        self.click_through = bool(on)
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowTransparentForInput, bool(on))
        if was_visible:
            self.show()

    # -- mouse / tooltip ----------------------------------------------------
    def _update_hover(self, pos: QPointF) -> None:
        btn = self.button_at(pos)
        idx = None
        alt_idx = None
        if btn is not None:
            tip = self.tooltip_for_button(btn)
        else:
            alt_idx = self.alt_at(pos)
            if alt_idx is not None:
                tip = self.tooltip_for_alt(alt_idx)
            else:
                idx = self.slot_at(pos)
                tip = self.tooltip_for_slot(idx) if idx is not None else ""
        if btn == self._hover_btn and idx == self._hover_item and alt_idx == self._hover_alt:
            # same element: keep the shown tooltip (avoid re-showing every move)
            return
        self._hover_btn = btn
        self._hover_item = idx
        self._hover_alt = alt_idx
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

    def leaveEvent(self, e):  # noqa: N802
        self._hover_item = None
        self._hover_btn = None
        self._hover_alt = None
        if not self._resize_edges:
            self.unsetCursor()
        try:
            QToolTip.hideText()
        except Exception:
            pass
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() != Qt.LeftButton or self.click_through:
            return
        pos = e.position().toPoint()
        edges = self._edges_at(pos)
        if edges:
            self._begin_edge_resize(edges, e.globalPosition().toPoint())
            e.accept()
            return
        did = self.button_at(e.position())
        if did is not None:
            self.direction_clicked.emit(str(did))
            e.accept()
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
            x, y, _w, _h = _clamp_rect_to_screens(
                target.x(), target.y(), self.width(), self.height(), screens, mw, mh
            )
            self.move(int(x), int(y))
        else:
            self.move(target)

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._resize_edges and (e.buttons() & Qt.LeftButton):
            self._apply_edge_resize(e.globalPosition().toPoint())
            e.accept()
            return
        if self._drag is not None and (e.buttons() & Qt.LeftButton):
            self._drag_to(e.globalPosition().toPoint())
            e.accept()
            return
        self._update_hover_cursor(e.position().toPoint())
        self._update_hover(e.position())

    def mouseReleaseEvent(self, e):  # noqa: N802
        if self._resize_edges:
            self._resize_edges = Qt.Edge(0)
            self._resize_start_geo = None
            self._resize_start_gpos = None
            self._schedule_geometry_save()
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

        # --- archetype buttons row (left aligned) ---
        m = self._metrics()
        us = float(m["us"])
        # Direction/archetype buttons are NOT drawn here — they live only in
        # the large InGameView.  The mini bar is just the 6 item icons (+ alts).

        # --- main 6 item slots (left aligned, compact) ---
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
            order = st["order"]
            if order and not bought:
                c = QPointF(box.left() + br * 0.6, box.top() + br * 0.6)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(242, 209, 58, 255))
                p.drawEllipse(c, br, br)
                p.setFont(badge_font)
                p.setPen(QColor(11, 15, 30))
                p.drawText(_aligned(QRectF(c.x() - br, c.y() - br, br * 2.0, br * 2.0)), Qt.AlignCenter, str(order))

        # --- right-side alternatives: divider + 대안 header + reason labels ---
        alts = self.alternatives
        if alts:
            dp = QPen(QColor(255, 255, 255, 52))
            dp.setWidthF(max(1.0, us))
            p.setPen(dp)
            p.drawLine(QPointF(float(m["div_x"]), float(m["band_top"])),
                       QPointF(float(m["div_x"]), float(m["band_top"]) + float(m["band_h"])))
            alt_font = _ui_font(int(m["alt_font_px"]), False)
            fm = QFontMetrics(alt_font)
            for ai, a in enumerate(alts):
                box = self._alt_icon_rect(ai)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(245, 166, 35, 28))
                p.drawRoundedRect(box, rad, rad)
                pm = self.icons.pixmap(int(a["id"])) if self.icons is not None else None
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
                    p.drawText(_aligned(box), Qt.AlignCenter, (a["name"] or str(a["id"]))[:2])
                hovered = self._hover_alt == ai
                ap = QPen(QColor(245, 166, 35, 240 if hovered else 170))
                ap.setWidthF(1.5 if hovered else 1.1)
                p.setPen(ap)
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(box, rad, rad)
                trect = self._alt_text_rect(ai)
                raw = str(a.get("short") or "").strip()   # champion names only
                lines = _wrap_elide_lines(raw, fm, float(trect.width()), self.ALT_MAX_LINES) if raw else []
                p.setFont(alt_font)
                p.setPen(QColor("#ffe2a8") if hovered else QColor("#d5dde9"))
                if lines:
                    line_h = min(float(fm.height()), float(trect.height()) / float(len(lines)))
                    total_h = line_h * len(lines)
                    y0 = trect.top() + (trect.height() - total_h) / 2.0
                    for li, line in enumerate(lines):
                        lrect = QRectF(trect.left(), y0 + li * line_h, trect.width(), line_h)
                        p.drawText(_aligned(lrect), Qt.AlignLeft | Qt.AlignVCenter, line)
        p.end()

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


class ThreatBar(QWidget):
    """Tiny horizontal colored bar (0..100) for the in-game threat summary."""

    def __init__(self, axis_key: str = "", color: str = "#7c9cff", value: int = 0, parent=None):
        super().__init__(parent)
        self.axis_key = str(axis_key)
        self.color = QColor(str(color))
        self._value = max(0, min(100, int(value)))
        self.setFixedHeight(10)
        self.setMinimumWidth(40)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def value(self) -> int:
        return int(self._value)

    def set_value(self, value: int) -> None:
        v = max(0, min(100, int(value)))
        if v != self._value:
            self._value = v
            self.update()

    def fill_ratio(self) -> float:
        return float(self._value) / 100.0

    def bar_rect(self) -> QRectF:
        r = QRectF(self.rect())
        w = r.width() * self.fill_ratio()
        if self._value > 0:
            w = max(w, min(r.width(), 3.0))
        return QRectF(r.left(), r.top(), max(0.0, w), r.height())

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if r.width() <= 0 or r.height() <= 0:
            p.end()
            return
        rad = r.height() / 2.0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 20))
        p.drawRoundedRect(r, rad, rad)
        fr = self.bar_rect()
        if fr.width() > 0.5:
            fr = fr.adjusted(0.0, 0.5, 0.0, -0.5)
            p.setBrush(self.color)
            p.drawRoundedRect(fr, fr.height() / 2.0, fr.height() / 2.0)
        p.end()


class SplitBar(QWidget):
    """Stacked 100% ratio bar (AP vs AD) for the in-game damage topic."""

    def __init__(self, ap_color: str = "#a78bfa", ad_color: str = "#fb923c", parent=None):
        super().__init__(parent)
        self.ap_color = QColor(str(ap_color))
        self.ad_color = QColor(str(ad_color))
        self._ap = 0
        self._ad = 0
        self.setFixedHeight(12)
        self.setMinimumWidth(40)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def ap_pct(self) -> int:
        return int(self._ap)

    def ad_pct(self) -> int:
        return int(self._ad)

    def set_values(self, ap_pct: int, ad_pct: int) -> None:
        ap = max(0, min(100, int(ap_pct)))
        ad = max(0, min(100, int(ad_pct)))
        if ap != self._ap or ad != self._ad:
            self._ap, self._ad = ap, ad
            self.update()

    def _inner(self) -> QRectF:
        return QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

    def ap_rect(self) -> QRectF:
        r = self._inner()
        total = self._ap + self._ad
        if r.width() <= 0 or r.height() <= 0 or total <= 0:
            return QRectF()
        return QRectF(r.left(), r.top(), max(0.0, r.width() * (float(self._ap) / float(total))), r.height())

    def ad_rect(self) -> QRectF:
        r = self._inner()
        ap = self.ap_rect()
        if r.width() <= 0 or r.height() <= 0 or (self._ap + self._ad) <= 0:
            return QRectF()
        return QRectF(ap.right(), r.top(), max(0.0, r.right() - ap.right()), r.height())

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = self._inner()
        if r.width() <= 0 or r.height() <= 0:
            p.end()
            return
        rad = r.height() / 2.0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 22))
        p.drawRoundedRect(r, rad, rad)
        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)
        p.setClipPath(path)
        ap = self.ap_rect()
        ad = self.ad_rect()
        if ap.width() > 0.0:
            p.setBrush(self.ap_color)
            p.drawRect(ap)
        if ad.width() > 0.0:
            p.setBrush(self.ad_color)
            p.drawRect(ad)
        p.end()


class SegmentBar(QWidget):
    """Stacked multi-segment ratio bar (e.g. 체력 + 방어 + 마저 = 100%)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._segments: list[dict[str, Any]] = []
        self.setFixedHeight(12)
        self.setMinimumWidth(40)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def segments(self) -> list[dict[str, Any]]:
        return [dict(s) for s in self._segments]

    def pct_for(self, key: str) -> int:
        for s in self._segments:
            if s["key"] == str(key):
                return int(s["pct"])
        return 0

    def keys(self) -> list[str]:
        return [str(s["key"]) for s in self._segments]

    def total(self) -> int:
        return sum(int(s["pct"]) for s in self._segments)

    def set_segments(self, segments) -> None:
        out: list[dict[str, Any]] = []
        for seg in segments or []:
            if not isinstance(seg, dict):
                continue
            out.append({
                "key": str(seg.get("key") or ""),
                "color": str(seg.get("color") or "#94a3b8"),
                "pct": max(0, min(100, int(seg.get("pct") or 0))),
            })
        if out != self._segments:
            self._segments = out
            self.update()

    def _inner(self) -> QRectF:
        return QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

    def segment_rects(self) -> list[QRectF]:
        r = self._inner()
        total = self.total()
        if r.width() <= 0 or r.height() <= 0 or total <= 0:
            return [QRectF() for _ in self._segments]
        out: list[QRectF] = []
        x = r.left()
        for s in self._segments:
            w = r.width() * (float(s["pct"]) / float(total))
            out.append(QRectF(x, r.top(), max(0.0, w), r.height()))
            x += w
        return out

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = self._inner()
        if r.width() <= 0 or r.height() <= 0:
            p.end()
            return
        rad = r.height() / 2.0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 22))
        p.drawRoundedRect(r, rad, rad)
        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)
        p.setClipPath(path)
        for seg, sr in zip(self._segments, self.segment_rects()):
            if sr.width() > 0.0:
                p.setBrush(QColor(str(seg["color"])))
                p.drawRect(sr)
        p.end()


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
    """Page 2 `인게임 뷰`: 5-section visual in-game dashboard.

    ① champion portrait + build-type tags
    ② augments — selected chips (click ✕ to remove / 전체 초기화) + unified search
    ③ recommended core build — archetype chips + 6 item icons (owned ✓)
    ④ enemy composition — mini threat bar graph + contributor champion tags
    ⑤ alternatives — icon + `이유 - 챔피언` tag cards, plus compact tip chips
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
        self.threat_bars: list[ThreatBar] = []
        self.threat_tag_labels: list[QLabel] = []
        self.alt_cards: list[dict[str, Any]] = []
        self.tip_chips: list[QLabel] = []
        self.arch_buttons: list[QPushButton] = []
        # grouped enemy-composition topics (see _render_enemies)
        self.damage_split_bar: Optional[SplitBar] = None
        self.damage_share_label: Optional[QLabel] = None
        self.damage_ap_label: Optional[QLabel] = None
        self.damage_ad_label: Optional[QLabel] = None
        self.damage_label_chip: Optional[QLabel] = None
        self.crit_pct_label: Optional[QLabel] = None
        self.crit_tag_labels: list[QLabel] = []
        self.bulk_section: Optional[QWidget] = None
        self.bulk_ratio_bar: Optional[SegmentBar] = None
        self.bulk_rows: list[dict[str, Any]] = []
        self.utility_rows: list[dict[str, Any]] = []
        self.utility_section: Optional[QWidget] = None
        self.utility_split_bar: Optional[SplitBar] = None
        self.topic_titles: dict[str, QLabel] = {}
        self.topic_hints: list[QLabel] = []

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

        # ===== ④ 상대 조합 (주제별 3개: 피해 구성·맷집·변수 — 우선 제압 없음) =====
        c_enemy = QFrame()
        c_enemy.setObjectName("ingameCard")
        self.enemy_card = c_enemy
        le = QVBoxLayout(c_enemy)
        le.setContentsMargins(8, 6, 8, 6)
        le.setSpacing(4)
        t_enemy = QLabel("상대 조합")
        t_enemy.setObjectName("sectionTitle")
        le.addWidget(t_enemy)
        self.enemy_empty_label = QLabel("")
        self.enemy_empty_label.setObjectName("ingameDim")
        self.enemy_empty_label.setWordWrap(True)
        self.enemy_empty_label.setMinimumWidth(0)
        self.enemy_empty_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.enemy_empty_label.setVisible(False)   # empty state → hide the section, no text
        le.addWidget(self.enemy_empty_label)
        self.threat_host = QWidget()
        self.threat_layout = QVBoxLayout(self.threat_host)
        self.threat_layout.setContentsMargins(0, 0, 0, 0)
        self.threat_layout.setSpacing(5)
        le.addWidget(self.threat_host)
        lay.addWidget(c_enemy)

        # ===== ⑤ 대안 추천 (아이콘 + 이유-챔피언 태그) + 팁 태그 =====
        c_alt = QFrame()
        c_alt.setObjectName("ingameCard")
        self.alt_card = c_alt
        lalt = QVBoxLayout(c_alt)
        lalt.setContentsMargins(8, 6, 8, 6)
        lalt.setSpacing(4)
        t_alt = QLabel("대안 추천")
        t_alt.setObjectName("sectionTitle")
        self.alt_title = t_alt
        lalt.addWidget(t_alt)
        self.alt_empty_label = QLabel("")
        self.alt_empty_label.setObjectName("ingameDim")
        self.alt_empty_label.setWordWrap(True)
        self.alt_empty_label.setMinimumWidth(0)
        self.alt_empty_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.alt_empty_label.setVisible(False)
        lalt.addWidget(self.alt_empty_label)
        self.alt_host = QWidget()
        self.alt_layout = QVBoxLayout(self.alt_host)
        self.alt_layout.setContentsMargins(0, 0, 0, 0)
        self.alt_layout.setSpacing(4)
        lalt.addWidget(self.alt_host)
        self.tip_head = QLabel("팁")
        self.tip_head.setObjectName("sectionTitle")
        lalt.addWidget(self.tip_head)
        self.tip_row, self.tip_layout = _flow_row(hspacing=4, vspacing=3)
        lalt.addWidget(self.tip_row)
        lay.addWidget(c_alt)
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
        st = getattr(self.owner, "state", {}) or {}
        ex = {int(x) for x in (st.get("picks") or [])}
        for s in st.get("slots") or []:
            try:
                ex.add(int(s["id"]))
            except Exception:
                pass
        return ex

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
        self._render_enemies(d)
        self._render_alternatives(d)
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

    # -- enemy topic helpers ------------------------------------------------
    def _topic_header(self, layout: QVBoxLayout, title: str, hint: str, tooltip: str = "") -> QLabel:
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(5)
        t = QLabel(title)
        t.setObjectName("topicTitle")
        t.setWordWrap(True)
        t.setMinimumWidth(0)
        t.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        rl.addWidget(t)
        h = QLabel(f"기준: {hint}" if hint else "")
        h.setObjectName("topicHint")
        h.setWordWrap(True)
        h.setMinimumWidth(0)
        h.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        rl.addWidget(h, 1)
        self.topic_hints.append(h)
        if tooltip:
            for wd in (row, t, h):
                wd.setToolTip(tooltip)
        layout.addWidget(row)
        return t

    def _topic_box(self, key: str, title: str, hint: str,
                   tooltip: str = "") -> tuple[QFrame, QVBoxLayout, QLabel]:
        box = QFrame()
        box.setObjectName("enemyTopic")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(0, 2, 0, 2)
        bl.setSpacing(3)
        t = self._topic_header(bl, title, hint, tooltip)
        self.topic_titles[key] = t
        return box, bl, t

    def _topic_tags(self, names: list[str], color: str, tip: str, align: str = "left") -> QWidget:
        host, fl = _flow_row(hspacing=4, vspacing=2, align=align)
        for cname in names:
            cname = str(cname)
            t = _wrap_tag_label(cname, "champTag", f"{tip} 기여 챔피언: {cname}")
            t.setStyleSheet(
                "QLabel { background: rgba(255,255,255,0.06); border: 1px solid %s;"
                " color: #e6ecf8; border-radius: 8px; padding: 0px 6px;"
                " font-size: 10px; font-weight: 700; }" % color)
            fl.addWidget(t)
            self.threat_tag_labels.append(t)
        return host

    def _topic_bar_row(self, row: dict[str, Any]) -> tuple[QWidget, ThreatBar, QLabel]:
        key = str(row.get("key") or "")
        color = str(row.get("color") or "#7c9cff")
        val = max(0, min(100, int(row.get("pct") or 0)))
        block = QWidget()
        bl = QVBoxLayout(block)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(2)
        line = QWidget()
        rl = QHBoxLayout(line)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(5)
        lbl = QLabel(str(row.get("label") or key))
        lbl.setObjectName("barLabel")
        lbl.setFixedWidth(54)
        lbl.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        rl.addWidget(lbl)
        bar = ThreatBar(key, color, val)
        bar.setToolTip(f"{lbl.text()} — 그룹 합계 대비 {val}%")
        rl.addWidget(bar, 1)
        pct = QLabel(f"{val}%")
        pct.setObjectName("barValue")
        pct.setFixedWidth(34)
        pct.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        pct.setToolTip(f"{lbl.text()} — 그룹 합계 대비 {val}%")
        rl.addWidget(pct)
        bl.addWidget(line)
        self.threat_bars.append(bar)
        champs = [str(c) for c in (row.get("champs") or []) if str(c).strip()]
        if champs:
            bl.addWidget(self._topic_tags(champs, color, str(row.get("label") or key)))
        return block, bar, pct

    def _topic_stat_row(self, row: dict[str, Any], base: str = "그룹 합계 대비",
                        halign: Any = None, align: str = "left") -> tuple[QWidget, QLabel]:
        """Compact stat column: colored label + `N%` + contributor champion tags.

        `halign` / `align` (`left`/`center`/`right`) place the column contents so
        they line up with the matching segment of the ratio bar above.
        """
        if halign is None:
            halign = Qt.AlignLeft
        key = str(row.get("key") or "")
        color = str(row.get("color") or "#7c9cff")
        val = max(0, min(100, int(row.get("pct") or 0)))
        label_txt = str(row.get("label") or key)
        block = QWidget()
        bl = QVBoxLayout(block)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(1)
        lbl = QLabel(label_txt)
        lbl.setObjectName("barLabel")
        lbl.setWordWrap(True)
        lbl.setMinimumWidth(0)
        lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lbl.setAlignment(halign | Qt.AlignVCenter)
        lbl.setStyleSheet("QLabel { color: %s; }" % color)
        lbl.setToolTip(f"{label_txt} — {base} {val}%")
        bl.addWidget(lbl)
        pct = QLabel(f"{val}%")
        pct.setObjectName("barValue")
        pct.setWordWrap(True)
        pct.setMinimumWidth(0)
        pct.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        pct.setAlignment(halign | Qt.AlignVCenter)
        pct.setToolTip(f"{label_txt} — {base} {val}%")
        bl.addWidget(pct)
        champs = [str(c) for c in (row.get("champs") or []) if str(c).strip()]
        if champs:
            bl.addWidget(self._topic_tags(champs, color, label_txt, align=align))
        return block, pct

    def _render_enemies(self, d: dict[str, Any]) -> None:
        topics = d.get("enemy_topics") if isinstance(d.get("enemy_topics"), dict) else {}
        has_data = bool(topics.get("has_data"))
        _take_all(self.threat_layout)
        self.threat_bars = []
        self.threat_tag_labels = []
        self.damage_split_bar = None
        self.damage_share_label = None
        self.damage_ap_label = None
        self.damage_ad_label = None
        self.damage_label_chip = None
        self.crit_pct_label = None
        self.crit_tag_labels = []
        self.bulk_section = None
        self.bulk_ratio_bar = None
        self.bulk_rows = []
        self.utility_rows = []
        self.utility_section = None
        self.utility_split_bar = None
        self.topic_titles = {}
        self.topic_hints = []
        self.enemy_empty_label.setVisible(False)   # never show an empty-state label
        self.threat_host.setVisible(has_data)
        self.enemy_card.setVisible(has_data)
        if not has_data:
            return
        hints = topics.get("hints") or {}

        # ---------- ① 피해 구성: AP(왼쪽) | AD(오른쪽) 100% + 치명타 비중 ----------
        dmg = topics.get("damage") or {}
        box, bl, _t = self._topic_box(
            "damage", "① 피해 구성", str(hints.get("damage") or "AP+AD 합계 100%"),
            "AP·AD 위협을 합쳐 100%로 나눈 비율과 치명타 비중(AP+AD+치명타 위협 대비) — 마저템과 방어템 중 무엇이 급한지 판단",
        )
        ap_pct, ad_pct = int(dmg.get("ap_pct") or 0), int(dmg.get("ad_pct") or 0)
        ap_names = [str(c) for c in (dmg.get("ap_champs") or []) if str(c).strip()]
        ad_names = [str(c) for c in (dmg.get("ad_champs") or []) if str(c).strip()]
        crit_names = [str(c) for c in (dmg.get("crit_champs") or []) if str(c).strip()]
        label_txt = str(dmg.get("label") or "")
        crit_pct = int(dmg.get("crit_pct") or 0)

        # left column = AP share + AP champion tags, right column = AD share + AD tags
        share = QLabel(f"AP {ap_pct}%")
        share.setObjectName("barLabel")
        share.setWordWrap(True)
        share.setMinimumWidth(0)
        share.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        share.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        share.setToolTip(f"AP {ap_pct}% + AD {ad_pct}% = 100%")
        ad_lbl = QLabel(f"AD {ad_pct}%")
        ad_lbl.setObjectName("barLabel")
        ad_lbl.setWordWrap(True)
        ad_lbl.setMinimumWidth(0)
        ad_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        ad_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        ad_lbl.setToolTip(f"AP {ap_pct}% + AD {ad_pct}% = 100%")
        left_col = QWidget()
        lv = QVBoxLayout(left_col)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(2)
        lv.addWidget(share)
        if ap_names:
            lv.addWidget(self._topic_tags(ap_names, "#a78bfa", "AP", align="left"))
        right_col = QWidget()
        rv = QVBoxLayout(right_col)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(2)
        rv.addWidget(ad_lbl)
        if ad_names:
            rv.addWidget(self._topic_tags(ad_names, "#fb923c", "AD", align="right"))
        cols = QWidget()
        cl = QHBoxLayout(cols)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(6)
        cl.addWidget(left_col, 1)
        cl.addWidget(right_col, 1)
        bl.addWidget(cols)
        self.damage_share_label = share
        self.damage_ap_label = share
        self.damage_ad_label = ad_lbl
        split = SplitBar("#a78bfa", "#fb923c")
        split.set_values(ap_pct, ad_pct)
        split.setToolTip(f"AP {ap_pct}% · AD {ad_pct}% (합계 100%)")
        bl.addWidget(split)
        self.damage_split_bar = split
        chip = None
        crit_pct_lbl = None
        if crit_pct > 0 or crit_names or label_txt:
            crit_row = QWidget()
            crl = QHBoxLayout(crit_row)
            crl.setContentsMargins(0, 0, 0, 0)
            crl.setSpacing(5)
            if crit_pct > 0:
                crit_pct_lbl = QLabel(f"치명타 {crit_pct}%")
                crit_pct_lbl.setObjectName("barLabel")
                crit_pct_lbl.setWordWrap(True)
                crit_pct_lbl.setMinimumWidth(0)
                crit_pct_lbl.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                crit_pct_lbl.setStyleSheet("QLabel { color: #f2d13a; }")
                crit_pct_lbl.setToolTip(f"치명타 {crit_pct}% — AP+AD+치명타 위협 대비 비중")
                crl.addWidget(crit_pct_lbl, 0, Qt.AlignVCenter)
            if crit_names:
                ct = self._topic_tags(crit_names, "#f2d13a", "치명타", align="left")
                for t in ct.findChildren(QLabel):
                    self.crit_tag_labels.append(t)
                crl.addWidget(ct, 1)
            elif label_txt:
                crl.addStretch(1)
            if label_txt:
                chip = _wrap_tag_label(label_txt, "buildChip", "적 피해 성향")
                crl.addWidget(chip, 0, Qt.AlignVCenter)
            elif not crit_names:
                crl.addStretch(1)
            bl.addWidget(crit_row)
        self.damage_label_chip = chip
        self.crit_pct_label = crit_pct_lbl
        self.threat_layout.addWidget(box)

        # ---------- ② 맷집: 체력/방어/마저 3분할 비율 바 (합계 100%) ----------
        bulk = [r for r in (topics.get("bulk") or []) if isinstance(r, dict)]
        if topics.get("has_bulk") and bulk:
            box, bl, _t = self._topic_box(
                "bulk", "② 맷집", str(hints.get("bulk") or "체력+방어+마저 합계 100%"),
                "적 성장 가중치 기준 체력·방어·마저 3분할 비율(합계 100%) — 퍼뎀/방관/마관 중 무엇이 필요한지 판단",
            )
            seg = SegmentBar()
            seg.set_segments([
                {"key": str(r.get("key") or ""), "color": str(r.get("color") or "#94a3b8"),
                 "pct": int(r.get("pct") or 0)}
                for r in bulk
            ])
            seg.setToolTip("체력+방어+마저 = 100% · " + " · ".join(
                f"{r.get('label', r.get('key', ''))} {int(r.get('pct') or 0)}%" for r in bulk))
            bl.addWidget(seg)
            self.bulk_ratio_bar = seg
            self.bulk_section = box
            # columns aligned with the segment order: left / center / right
            cols_host = QWidget()
            cols_l = QHBoxLayout(cols_host)
            cols_l.setContentsMargins(0, 0, 0, 0)
            cols_l.setSpacing(6)
            n_bulk = len(bulk)
            for i, row in enumerate(bulk):
                if n_bulk <= 1:
                    h_align, a_str = Qt.AlignHCenter, "center"
                elif i == 0:
                    h_align, a_str = Qt.AlignLeft, "left"
                elif i == n_bulk - 1:
                    h_align, a_str = Qt.AlignRight, "right"
                else:
                    h_align, a_str = Qt.AlignHCenter, "center"
                wd, pct_lbl = self._topic_stat_row(row, "체력+방어+마저 합계 대비",
                                                   halign=h_align, align=a_str)
                cols_l.addWidget(wd, 1)
                self.bulk_rows.append({
                    "key": str(row.get("key") or ""), "label": str(row.get("label") or ""),
                    "pct": int(row.get("pct") or 0), "champs": list(row.get("champs") or []),
                    "pct_label": pct_lbl, "widget": wd, "align": a_str,
                })
            bl.addWidget(cols_host)
            self.threat_layout.addWidget(box)

        # ---------- ③ 변수: 치유(왼쪽) | 보호막(오른쪽) (있을 때만) ----------
        util = [r for r in (topics.get("utility") or []) if isinstance(r, dict)]
        if util:
            box, bl, _t = self._topic_box(
                "utility", "③ 변수", str(hints.get("utility") or "치유+보호막 합계 100%"),
                "적 성장 가중치 기준 치유·보호막 비중(합계 100%) — 치감·보호막 파괴 아이템 판단",
            )
            self.utility_section = box
            by_key = {str(r.get("key") or ""): r for r in util}
            heal_row = by_key.get("heal_threat")
            shield_row = by_key.get("shield_threat")
            color_heal, color_shield = "#10b981", "#38bdf8"
            heal_pct = int(heal_row.get("pct") or 0) if heal_row else 0
            shield_pct = int(shield_row.get("pct") or 0) if shield_row else 0

            def _util_col(row: Optional[dict[str, Any]], color: str, qalign: Any, a_str: str):
                col = QWidget()
                cv = QVBoxLayout(col)
                cv.setContentsMargins(0, 0, 0, 0)
                cv.setSpacing(2)
                head = QWidget()
                hl = QHBoxLayout(head)
                hl.setContentsMargins(0, 0, 0, 0)
                hl.setSpacing(4)
                name_l = QLabel(str(row.get("label") or row.get("key") or ""))
                name_l.setObjectName("barLabel")
                name_l.setWordWrap(True)
                name_l.setMinimumWidth(0)
                name_l.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                name_l.setAlignment(qalign | Qt.AlignVCenter)
                name_l.setStyleSheet("QLabel { color: %s; }" % color)
                val = int(row.get("pct") or 0)
                pct_l = QLabel(f"{val}%")
                pct_l.setObjectName("barValue")
                pct_l.setWordWrap(True)
                pct_l.setMinimumWidth(0)
                pct_l.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                pct_l.setAlignment(qalign | Qt.AlignVCenter)
                label_txt_u = str(row.get("label") or row.get("key") or "")
                base_tip = "치유+보호막 합계 대비"
                name_l.setToolTip(f"{label_txt_u} — {base_tip} {val}%")
                pct_l.setToolTip(f"{label_txt_u} — {base_tip} {val}%")
                if qalign == Qt.AlignRight:
                    hl.addStretch(1)
                    hl.addWidget(name_l)
                    hl.addWidget(pct_l)
                else:
                    hl.addWidget(name_l)
                    hl.addWidget(pct_l)
                    hl.addStretch(1)
                cv.addWidget(head)
                champs = [str(c) for c in (row.get("champs") or []) if str(c).strip()]
                if champs:
                    cv.addWidget(self._topic_tags(champs, color, label_txt_u, align=a_str))
                return col, pct_l

            util_cols = QWidget()
            ucl = QHBoxLayout(util_cols)
            ucl.setContentsMargins(0, 0, 0, 0)
            ucl.setSpacing(6)
            util_widgets: dict[str, tuple[QWidget, QLabel]] = {}
            if heal_row is not None:
                col, pct_l = _util_col(heal_row, color_heal, Qt.AlignLeft, "left")
                util_widgets["heal_threat"] = (col, pct_l)
                ucl.addWidget(col, 1)
            else:
                ucl.addStretch(1)
            if shield_row is not None:
                col, pct_l = _util_col(shield_row, color_shield, Qt.AlignRight, "right")
                util_widgets["shield_threat"] = (col, pct_l)
                ucl.addWidget(col, 1)
            else:
                ucl.addStretch(1)
            # fall back to generic columns if an unexpected utility key appears
            for row in util:
                rk = str(row.get("key") or "")
                if rk in util_widgets:
                    continue
                col, pct_l = _util_col(row, str(row.get("color") or "#94a3b8"), Qt.AlignLeft, "left")
                util_widgets[rk] = (col, pct_l)
                ucl.addWidget(col, 1)
            bl.addWidget(util_cols)
            split_u = SplitBar(color_heal, color_shield)
            split_u.set_values(heal_pct, shield_pct)
            split_u.setToolTip(f"치유 {heal_pct}% · 보호막 {shield_pct}% (합계 100%)")
            bl.addWidget(split_u)
            self.utility_split_bar = split_u
            for row in util:
                rk = str(row.get("key") or "")
                col, pct_l = util_widgets.get(rk, (None, None))
                self.utility_rows.append({
                    "key": rk, "label": str(row.get("label") or ""),
                    "pct": int(row.get("pct") or 0), "champs": list(row.get("champs") or []),
                    "bar": split_u, "pct_label": pct_l, "widget": col,
                })
            self.threat_layout.addWidget(box)

    def _render_alternatives(self, d: dict[str, Any]) -> None:
        alts = [a for a in (d.get("alternatives") or []) if isinstance(a, dict)]
        _take_all(self.alt_layout)
        self.alt_cards = []
        self.alt_empty_label.setVisible(False)
        self.alt_host.setVisible(bool(alts))
        for a in alts:
            iid = int(a.get("id") or 0)
            name = str(a.get("name") or iid)
            tag = str(a.get("short") or "")
            reason = str(a.get("reason") or tag)
            card = QFrame()
            card.setObjectName("altCard")
            cl = QHBoxLayout(card)
            cl.setContentsMargins(6, 4, 6, 4)
            cl.setSpacing(6)
            ic = QLabel()
            ic.setFixedSize(self.ITEM_ICON, self.ITEM_ICON)
            ic.setAlignment(Qt.AlignCenter)
            pm = self.item_icons.pixmap(iid) if self.item_icons is not None else None
            if pm is not None and not pm.isNull():
                ic.setPixmap(pm.scaled(self.ITEM_ICON - 2, self.ITEM_ICON - 2,
                                       Qt.KeepAspectRatio, Qt.SmoothTransformation))
            else:
                ic.setText(name[:2])
                ic.setStyleSheet("background: rgba(255,255,255,0.08); border-radius: 5px; font-size: 9px;")
            cl.addWidget(ic, 0, Qt.AlignTop)
            col = QVBoxLayout()
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(1)
            name_l = QLabel(name)
            name_l.setObjectName("altName")
            name_l.setWordWrap(True)
            name_l.setMinimumWidth(0)
            name_l.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            col.addWidget(name_l)
            tag_l = QLabel(tag)
            tag_l.setObjectName("altTag")
            tag_l.setWordWrap(True)
            tag_l.setMinimumWidth(0)
            tag_l.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            tag_l.setVisible(bool(tag))
            col.addWidget(tag_l)
            cl.addLayout(col, 1)
            tip = f"{name} — {reason}" if reason else name
            card.setToolTip(tip)
            ic.setToolTip(tip)
            name_l.setToolTip(tip)
            tag_l.setToolTip(tip)
            self.alt_layout.addWidget(card)
            self.alt_cards.append({
                "id": iid, "name": name, "tag": tag, "reason": reason, "widget": card,
            })
        tips = [t for t in (d.get("tip_chips") or []) if isinstance(t, dict)]
        _take_all(self.tip_layout)
        self.tip_chips = []
        for t in tips:
            lbl = _wrap_tag_label(str(t.get("label") or ""), "tipChip", str(t.get("text") or ""))
            self.tip_layout.addWidget(lbl)
            self.tip_chips.append(lbl)
        self.tip_head.setVisible(bool(tips))
        self.tip_row.setVisible(bool(tips))
        # no empty-state text: hide the whole alternatives section when empty,
        # and hide the `대안 추천` heading itself when there are no alternatives
        self.alt_title.setVisible(bool(alts))
        self.alt_empty_label.setVisible(False)
        self.alt_host.setVisible(bool(alts))
        self.alt_card.setVisible(bool(alts or tips))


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
        self.enemies: list[dict[str, Any]] = []
        self.situational: Optional[dict[str, Any]] = None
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
        self.item_bar.direction_clicked.connect(self.choose_direction)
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

        # ================= page 1: ⚙ 설정 (조우자 · 모니터 · 데이터) =====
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

        # --- 조우자 (2컬럼 선택, 기본은 자동) ---
        enc_card = QFrame()
        enc_card.setObjectName("settingsCard")
        enc_l = QVBoxLayout(enc_card)
        enc_l.setContentsMargins(10, 9, 10, 9)
        enc_l.setSpacing(6)
        enc_title = QLabel("조우자")
        enc_title.setObjectName("sectionTitle")
        enc_l.addWidget(enc_title)
        enc_hint = QLabel("기본은 자동 — 화면에 뜬 카드 수(3·4장)와 라운드를 알아서 읽습니다")
        enc_hint.setObjectName("ingameDim")
        enc_hint.setWordWrap(True)
        enc_hint.setMinimumWidth(0)
        enc_l.addWidget(enc_hint)
        self.enc_grid = QGridLayout()
        self.enc_grid.setSpacing(4)
        self.enc_buttons: dict[str, QPushButton] = {}
        self.enc_grid_widget = QWidget()
        self.enc_grid_widget.setLayout(self.enc_grid)
        for i, enc in enumerate(engine.encounter_list()):
            b = QPushButton(str(enc["name"]))
            b.setObjectName("encBtn")
            b.setToolTip(str(enc.get("effect", "")))
            b.setCursor(QCursor(Qt.PointingHandCursor))
            b.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            b.clicked.connect(lambda checked=False, eid=enc["id"]: self.choose_encounter(eid))
            self.enc_grid.addWidget(b, i // 2, i % 2)
            self.enc_buttons[enc["id"]] = b
        for c in range(2):
            self.enc_grid.setColumnStretch(c, 1)
        enc_l.addWidget(self.enc_grid_widget)
        self.enc_note = QLabel("")
        self.enc_note.setObjectName("small")
        self.enc_note.setWordWrap(True)
        self.enc_note.setMinimumWidth(0)
        enc_l.addWidget(self.enc_note)
        stl.addWidget(enc_card)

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
            self.monitor = max(1, int(self.monitor_combo.itemData(int(idx)) or (int(idx) + 1)))
        except Exception:
            self.monitor = max(1, int(idx) + 1)
        self._monitor_rect = None
        self._last_live_key = None
        self._save_settings()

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
        """Show the control window and bring it to the foreground."""
        try:
            if self.isMinimized():
                self.showNormal()
            self.show()
            self.raise_()
            self.activateWindow()
        except Exception:
            pass
        if sys.platform == "win32":
            try:
                import ctypes
                hwnd = int(self.winId())
                ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                ctypes.windll.user32.SetForegroundWindow(hwnd)
            except Exception:
                pass

    def activate_from_second_instance(self) -> None:
        """Another launch asked this running instance to come to the front."""
        self.manual_open = True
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
        self._render_settings_state()
        self._update_item_bar()
        self._render_card_overlay()
        self._render_main_view()
        self._sync_item_set()

    def _render_settings_state(self) -> None:
        """Paint the ⚙ 설정 page's 조우자 selection (2-column buttons + note)."""
        enc_id = self.state.get("encounter") or "none"
        for eid, b in getattr(self, "enc_buttons", {}).items():
            b.setProperty("active", "true" if eid == enc_id else "false")
            try:
                b.style().unpolish(b)
                b.style().polish(b)
            except Exception:
                pass
        note = getattr(self, "enc_note", None)
        if note is None:
            return
        if enc_id == "none":
            note.setText("자동 모드 — 화면에 뜬 카드 수(3·4장)와 라운드를 알아서 읽습니다")
        else:
            cur = next((e for e in engine.encounter_list() if e["id"] == enc_id), None)
            note.setText(f"{cur['name']}: {cur.get('effect', '')}" if cur else "조우자를 고르세요")

    # -- dynamic directions / owned items (#2 #4 #8) ------------------------
    def _apply_recommendation(self) -> None:
        """Compute the selectable build directions + dynamic build from owned items."""
        ch = self.store.champion(self.state.get("champion"))
        if not ch:
            self.directions = None
            return
        try:
            rec = situational.build_direction_options(
                self.store,
                champion=ch,
                picks=self.state.get("picks") or [],
                owned_items=self.owned_item_ids,
                enemies=self.enemies,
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
        label = situational.direction_label(did)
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
        enc = engine.encounter_by_id(self.state.get("encounter"))
        _, Z, _ = engine.encounter_rules(enc)
        aug_id = int(aug_id)
        picks = [int(p) for p in (self.state.get("picks") or [])]
        auto = engine.is_auto_encounter(self.state)
        if aug_id in picks or ((not auto) and len(picks) >= Z):
            return False
        picks.append(aug_id)
        self.state = {**self.state, "picks": picks, "having": len(picks) < Z - 1}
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
        """Visual in-game dashboard data: ① champion ② augments ③ build ④ threats ⑤ alts."""
        ch = self.store.champion(self.state.get("champion"))
        picks = list(self.view.get("picks") or [])
        syn = engine.augment_synergy_summary(self.store, [int(p["id"]) for p in picks])
        rec = self.directions or {}
        an = rec.get("threats")
        es = situational.enemy_summary(an if an is not None else None)
        if not ch and not self.enemies:
            es = situational.enemy_summary(None)
        tip_chips = situational.ingame_tip_chips(
            self.store, direction=rec, enemies_summary=es,
            picks=[int(p["id"]) for p in picks], owned_items=self.owned_item_ids,
        )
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
        alternatives = []
        for it in ((self.situational or {}).get("items") or []):
            if not isinstance(it, dict) or it.get("id") is None:
                continue
            alternatives.append({
                "id": int(it["id"]),
                "name": str(it.get("name", "")),
                "short": _alt_champ_names(it),
                "reason": str(it.get("reason", "")),
                "axis": str(it.get("axis", "")),
            })
        bars = situational.enemy_threat_bars(an if an is not None else None) if (ch or self.enemies) else []
        topics = situational.enemy_topic_groups(an if (ch or self.enemies) else None)
        return {
            "champion": {"id": ch["id"], "name": ch["name"]} if ch else None,
            "champion_key": str(ch.get("id") or "") if ch else "",
            "role_label": str(rec.get("role_label") or ""),
            "build_label": str(cur["label"]) if cur else "",
            "build_title": str(cur.get("title") or "") if cur else "",
            "auto_label": str(aut["label"]) if aut else "",
            "arch_options": arch_options,
            "picks": picks,
            "synergy": [{"text": s["text"], "kind": s["kind"]} for s in syn],
            "slots": slots,
            "bars": bars,
            "enemy_topics": topics,
            "alternatives": alternatives,
            "tip_chips": tip_chips,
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
        encounter: Any = _KEEP,
        enemies: Optional[list[dict[str, Any]]] = None,
        owned: Optional[list[int]] = None,
        refresh: bool = True,
    ) -> None:
        """Clear one round's leftovers (picks / offers / overlays) cleanly.

        `champion`/`encounter` default to keeping the current value; pass
        `None` to clear.  Used by game start, game end and F10 (new_game).
        """
        enc = self.state.get("encounter") if encounter is _KEEP else encounter
        ch = self.state.get("champion") if champion is _KEEP else champion
        self.state = engine.empty_state(encounter=enc, champion=ch)
        self.selected_direction = None
        self.panel_step = None
        self._note = None
        self.last_detection = None
        self.card_overlay.clear()
        if enemies is not None:
            self.enemies = list(enemies)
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
            enemies = [e for e in (info.get("enemies") or []) if isinstance(e, dict)]
            enemy_sig = tuple(
                (
                    str(e.get("champion_name") or ""),
                    str(e.get("champion_key") or ""),
                    _int_or(e.get("level")),
                    tuple(_int_or(x) for x in (e.get("items") or []) if _int_or(x) > 0),
                    _int_or(e.get("kills")), _int_or(e.get("deaths")), _int_or(e.get("assists")),
                )
                for e in enemies
            )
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
            key_tuple = ("live", champ_raw, lvl, owned, new_game_started, enemy_sig)
            if key_tuple == self._last_live_key:
                return
            self._last_live_key = key_tuple
            name = self.store.champion_name(key) if key else (champ_raw or "?")
            self._live_chip = f"게임 중: {name} · {lvl}레벨"
            self.in_game = True
            if not prev_in_game or new_game_started:
                # game start: reset last game's leftovers (picks / slots /
                # rerolled_slots / enemies / detection) but keep the freshly
                # detected champion, then switch the main view to the HUD
                keep = key or self.state.get("champion")
                enc = self.state.get("encounter") or "none"
                self._reset_round_state(champion=keep, encounter=enc, enemies=enemies, owned=owned)
                if self.current_page != 0:
                    self.show_page(0)
            elif key and self.state.get("champion") != key:
                self.enemies = enemies
                self.owned_item_ids = set(owned)
                self.choose_champion(key)
            else:
                # owned items / enemies changed → recompute directions + dynamic build
                self.enemies = enemies
                self.owned_item_ids = set(owned)
                self.refresh()
        else:
            if self.capture_worker is not None:
                self.capture_worker.set_game_active(False)
                self.capture_worker.reset_hysteresis()
            self.in_game = False
            if prev_in_game:
                # game ended: auto reset (picks / slots / rerolled_slots /
                # card_overlay / item_bar / last_detection …) → 대기 중 화면
                self._reset_round_state(champion=None, enemies=[], owned=[], refresh=False)
                if self.item_bar.isVisible():
                    self.item_bar.hide()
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
            self.enemies = []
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
        # item bar: restore its saved rect (x/y/w/h) when present, else place
        # inside the overlay monitor — both clamped on-screen inside place()
        saved_rect = self.settings.get("item_bar_rect")
        legacy_rect = bool(saved_rect) and int(self.settings.get("item_bar_layout", 1) or 1) < 2
        self.item_bar.place(
            self._screen_geo, self._dpr, self.settings.get("item_bar_pos"),
            saved_rect=saved_rect, legacy_rect=legacy_rect,
        )

    def _update_item_bar(self) -> None:
        if self._screen_geo is None:
            self._ensure_overlay_screen()
        ch = self.store.champion(self.state.get("champion"))
        rec = self.directions
        # Right-side alternative recommendation: situational counter items from
        # enemy composition, shown ONLY in the bar's right `대안` area with a
        # short reason (they are no longer build-direction buttons).
        sit: Optional[dict[str, Any]] = None
        alts: list[dict[str, Any]] = []
        if ch and self.enemies:
            try:
                main_ids = {int(s["id"]) for s in (rec.get("slots") or [])} if rec else set()
                sit = situational.recommend_situational(
                    self.store, champion=ch,
                    owned_items=set(self.owned_item_ids) | main_ids,
                    enemies=self.enemies, max_items=2,
                )
            except Exception:
                sit = None
            if sit:
                alts = [
                    {
                        "id": int(it["id"]), "name": str(it.get("name", "")),
                        "reason": str(it.get("reason", "")),
                        "short": _alt_champ_names(it),
                        "axis": str(it.get("axis", "")),
                    }
                    for it in (sit.get("items") or [])[:2]
                ]
        self.situational = sit
        if rec and ch:
            options = [
                {"id": o["id"], "label": o["label"], "auto": bool(o.get("auto"))}
                for o in rec.get("options") or []
            ]
            self.item_bar.set_build(
                rec.get("slots") or [], int(rec.get("steps") or 0), self.owned_item_ids,
                directions=options, selected=rec.get("selected"), auto=rec.get("auto"),
                alternatives=alts,
            )
            show = bool(self.item_bar_visible and (rec.get("slots") or []))
        else:
            self.item_bar.set_build([], 0, self.owned_item_ids, directions=[], selected="", auto="",
                                    alternatives=[])
            show = False
        if show:
            self.item_bar.show_overlay()
        elif self.item_bar.isVisible():
            self.item_bar.hide()

    def _on_item_bar_moved(self, x: int, y: int) -> None:
        # legacy hook: geometry (item_bar_rect) is saved by the debounced commit
        self._schedule_geometry_save()

    def _on_item_bar_geometry_changed(self, x: int, y: int, w: int, h: int) -> None:
        self._schedule_geometry_save()

    # -- actions called by widgets/panel ------------------------------------
    def choose_encounter(self, eid: str) -> None:
        """Pick an encounter for this game (`none` = auto: 3/4 cards & any round)."""
        st = engine.empty_state(encounter=eid, champion=self.state.get("champion"), build=self.state.get("build"))
        self._note = None
        self.set_state(st, panel_step="champion" if st["champion"] is None else None)
        self._try_apply_last_detection()
        if st["champion"] is None:
            # no champion yet → back to the main view with the picker open
            self.open_champion_picker()

    def choose_champion(self, cid: str) -> None:
        if not self.store.champion(cid):
            return
        if self.state.get("champion") != cid:
            self.selected_direction = None
        # default encounter `none` = auto mode (screen drives 3/4 cards & rounds)
        st = {**engine.empty_state(), "encounter": self.state.get("encounter") or "none", "champion": cid}
        self._note = None
        self.set_state(st, panel_step=None)
        self._try_apply_last_detection()
        try:
            if self.champ_picker.isVisible():
                self.champ_picker.setVisible(False)
        except Exception:
            pass

    def open_champion_picker(self) -> None:
        """Show the inline champion picker (portrait grid + search)."""
        if not self.isVisible():
            self.manual_open = True
            self.show()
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

    def cycle_bonus(self, index: int) -> None:
        enc = engine.encounter_by_id(self.state.get("encounter"))
        labels = enc.get("bonus") or []
        if not labels:
            return
        slots = [dict(s) for s in self.state.get("slots", [])]
        if 0 <= index < len(slots):
            slots[index]["bonus"] = (int(slots[index].get("bonus", 0)) + 1) % (len(labels) + 1)
            self.state = {**self.state, "slots": slots}
            self.refresh()

    def set_having(self, on: bool) -> None:
        self.state = {**self.state, "having": bool(on)}
        self.panel_step = None
        self.refresh()

    def add_have(self, aug_id: int) -> None:
        self.add_pick(int(aug_id), notify=False, source="manual")

    def jump_step(self, key: str) -> None:
        """Legacy navigation helper: champion → picker, encounter → ⚙ 설정, offers → main."""
        if not self.isVisible():
            self.toggle_manual()
        st = self.state
        if key == "encounter":
            self.set_state(engine.empty_state(champion=st.get("champion"), build=st.get("build")), panel_step="encounter")
            self.show_page(1)
        elif key == "champion":
            self.open_champion_picker()
        elif key == "offers":
            self.panel_step = "offers"
            self.show_page(0)
            self.refresh()

    def edit_offers(self) -> None:
        self.panel_step = "offers"
        self.refresh()

    def new_game(self) -> None:
        """F10: 이번 판(증강 선택)만 초기화. 조우자·챔피언은 유지 (same reset as game end)."""
        st = engine.empty_state(
            encounter=self.state.get("encounter"),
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
        self.set_state(engine.empty_state(), panel_step="encounter")

    def _on_item_icon(self, _iid: int) -> None:
        QTimer.singleShot(0, self._render_build_icons)

    def _render_build_icons(self) -> None:
        # rebuild the item chips so freshly downloaded icons appear
        self._render_ingame_view()
        self.item_bar.update()

    # -- manual / item bar / click-through / capture toggles ----------------
    def show_panel(self) -> None:
        self.manual_open = True
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        try:
            self.activateWindow()
        except Exception:
            pass

    def toggle_manual(self, force: Optional[bool] = None) -> None:
        on = (not self.manual_open) if force is None else bool(force)
        was_open = bool(self.manual_open) or self.isVisible()
        _startup_log("toggle_manual on=%s was_open=%s" % (on, was_open))
        self.manual_open = on
        if on:
            self._panel_user_opened = True
            if self.isMinimized():
                self.showNormal()
            self.show()
            self.raise_()
        else:
            self.hide()

    def start_capture(self) -> None:
        if self.capture_worker is not None:
            return
        self.capture_worker = CaptureWorker(self.store, self.monitor, self.roi, interval=0.20)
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
            # layout generation of the item bar: 2 = compact left-aligned slots
            # (24px) + right-side alternatives; older saved rects migrate once
            "item_bar_layout": 2,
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
    parser.add_argument("--manual", action="store_true", help="제어 패널을 열고 시작")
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
