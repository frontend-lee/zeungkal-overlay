# -*- coding: utf-8 -*-
"""Local screen capture + augment card recognition for ARAM: Mayhem.

How it works (ported geometry from the ONNJ live reader that runs on real game
screens):

1. `ScreenGrabber` captures the configured monitor (or a fixed ROI) with `mss`.
   League must run in **테두리 없음 (Borderless)** or **창 모드 (Windowed)** so
   the game is visible on the desktop.
2. The frame is downscaled to 360 px height. A card-row detector looks for the
   bright vertical card borders (3 or 4 evenly spaced cards, scale 0.6-1.4) and
   the horizontal card top/bottom borders (`find_card_row`, a faithful port of
   the site's `g()` function).
3. For each card the augment icon (107 x scale at 720p units) is sampled 9 ways
   and compared (cosine similarity) against the 197 icons of the cached
   `data/augments.webp` sprite sheet.
4. Some augments share one icon (62 of 235 listed). When a Korean font is
   available (맑은 고딕 on Windows) an optional name-text template matcher
   renders candidate names locally and picks the best match using pure-numpy
   FFT normalised cross-correlation. Without the font (or with weak scores) the
   icon result is used as-is and the card is flagged `ambiguous`.
5. A small colour check below each card reads the reroll-token badge
   (mean(R - B) > 18), exactly like the site reader.

Only numpy + Pillow are needed for recognition (no OpenCV).
"""
from __future__ import annotations

import math
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import win_ocr

# ---------------------------------------------------------------------------
# Geometry constants (720p "units": screen pixels when the screen is 720 tall)
# ---------------------------------------------------------------------------

SPRITE_COLS = 14
SPRITE_CELL = 96
ANALYSIS_HEIGHT = 360.0          # row detector works on a 360-px tall frame
REF_HEIGHT = 720.0

ICON_ART_REF = 107.0             # icon art size at card scale 1.0
CARD_HALF_W = 100.0              # card border distance from centre
CARD_HALF_H = 169.0              # card top/bottom border distance from centre
ICON_CENTER_ABOVE_NAME = 97.0    # icon centre is this far above the name centre

NAME_CENTER_DY = 91.5            # text box centre below icon centre (97 - 5.5)
NAME_BOX_W = 180.8               # 226 / 1.25
NAME_BOX_H = 24.8                # 31 / 1.25
NAME_FONT_PX = 13.8              # 17.25 / 1.25
NAME_LINE2_DY = 17.2
NAME_WRAP_OVER = 140.0
NAME_WRAP_MAX = 165.0

# Extra padding (720p units) around the name box for the Windows OCR crop so a
# 2-line wrapped Korean augment name is captured in full while staying inside
# the card borders and above the description text.
OCR_NAME_PAD_X = 2.0
OCR_NAME_PAD_TOP = 12.0
OCR_NAME_PAD_BOTTOM = 24.0
OCR_OVERRIDE_MIN_SCORE = 0.70     # non-icon candidate (OCR overrules icon match)
OCR_OVERRIDE_MIN_MARGIN = 0.06
# When the icon match itself is below the accept bar (occluded / mid-animation
# card), the name text is the only signal left, so a slightly lower text score
# is enough to rescue the card instead of dropping the whole row.
OCR_WEAK_ICON_OVERRIDE_MIN_SCORE = 0.60
# Time budget (seconds) for the expensive "search every augment name" image
# NCC fallback in TextMatcher.refine. Without this a single weak card could
# stall the capture loop for seconds (235 names x 3 font scales per card).
TEXT_FALLBACK_BUDGET_SEC = 0.35

REROLL_BOX_DY = 293.0            # 97 + 196 below the icon centre
REROLL_BOX_W = 36.0
REROLL_BOX_H = 18.0
REROLL_RB_DELTA = 18.0

# --- stat anvil (능력치 모루) screen rejection ------------------------------
# An anvil choice screen uses the same card row but shows stat options instead
# of augments and has no reroll buttons under the cards.
ANVIL_WORDS = ("모루", "파편")
STAT_WORDS = (
    "공격력", "주문력", "방어력", "마법 저항력", "공격 속도", "스킬 가속", "이동 속도",
    "치명타 확률", "치명타 피해", "체력 재생", "마나 재생", "강인함", "관통력",
    "적응형 능력치", "능력치", "체력", "마나", "흡혈", "생명력", "공격 사거리",
    "주문 가속", "피해량",
)
_STAT_NUMBER_RE = re.compile(r"(?:\+\s*\d|\d+(?:\.\d+)?\s*%)")
CONFIDENT_ICON_SCORE = 0.85       # legacy confident-icon bar (kept for reference)
# No reroll button + no OCR text is NOT by itself an anvil screen: after all 3
# rerolls are spent the real augment row has no reroll buttons left. Only a row
# whose icons are barely above the match floor (i.e. noise, not an augment row)
# is rejected then. A row already showing on screen (in_offer_round) is kept
# whenever at least one card matched an augment icon.
ANVIL_NO_REROLL_ICON_MIN = 0.65
# Bare stat wording without a number ('방어력', '강인함') only counts as an
# anvil card when it barely resembles any real augment name. A real augment
# whose name contains a stat word (e.g. '능력치 더하기') read with a small OCR
# typo has similarity well above this and must not be rejected as an anvil
# screen (previously 0.85 dropped the whole augment row).
ANVIL_BARE_TEXT_SIM = 0.72

MATCH_VEC = 24
CARD_STEPS = (245.3, 236.4)      # card centre spacing at scale 1.0


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class CardMatch:
    x: float                     # icon centre x (720p units, relative to ROI)
    y: float                     # icon centre y (720p units)
    size: float                  # icon art size (720p units)
    scale: float                 # card scale (1.0 = reference card)
    cell: int                    # sprite cell index
    icon_score: float
    icon_margin: float
    candidates: list[int]        # listed augment ids sharing this sprite cell
    augment_id: Optional[int] = None
    name_score: float = 0.0
    name_margin: float = 0.0
    ambiguous: bool = False
    method: str = "icon"
    ocr_text: str = ""
    has_reroll: Optional[bool] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "x": round(self.x, 1),
            "y": round(self.y, 1),
            "size": round(self.size, 1),
            "scale": round(self.scale, 3),
            "cell": self.cell,
            "icon_score": round(self.icon_score, 3),
            "candidates": list(self.candidates),
            "augment_id": self.augment_id,
            "name_score": round(self.name_score, 3),
            "ambiguous": self.ambiguous,
            "method": self.method,
            "ocr_text": self.ocr_text,
            "has_reroll": self.has_reroll,
        }


@dataclass
class Detection:
    cards: list[CardMatch]
    method: str
    screen_size: tuple[int, int]     # (width, height) of the (ROI-cropped) frame
    roi: Optional[tuple[int, int, int, int]] = None
    row: Optional[dict[str, float]] = None
    took_ms: float = 0.0
    origin: tuple[int, int] = (0, 0)  # virtual-screen top-left px of the frame
    unit: float = 1.0                # full-res px per 720p unit in the frame

    @property
    def count(self) -> int:
        return len(self.cards)

    def ids(self) -> list[Optional[int]]:
        return [c.augment_id for c in self.cards]

    def cells(self) -> list[int]:
        return [c.cell for c in self.cards]

    @property
    def confidence(self) -> float:
        if not self.cards:
            return 0.0
        vals = [min(1.0, max(c.icon_score, c.name_score)) for c in self.cards]
        return float(min(vals))

    def card_rects(self) -> list[dict[str, float]]:
        """Global virtual-screen px rectangles of each detected card.

        `CardMatch.x / y` are 720p units (icon centre) relative to the cropped
        frame; the card body is 200 x 338 units centred 97 units below the icon
        centre. `origin` is the virtual-screen position of the grabbed frame
        and `roi` adds the offset when detection ran on a sub-region.
        """
        off_x = float(self.origin[0]) + float(self.roi[0] if self.roi else 0)
        off_y = float(self.origin[1]) + float(self.roi[1] if self.roi else 0)
        u = float(self.unit or 1.0)
        out: list[dict[str, float]] = []
        for c in self.cards:
            sc = float(c.scale)
            cx = off_x + c.x * u
            cy = off_y + (c.y + ICON_CENTER_ABOVE_NAME * sc) * u
            hw = CARD_HALF_W * sc * u
            hh = CARD_HALF_H * sc * u
            out.append({
                "left": cx - hw,
                "top": cy - hh,
                "width": hw * 2.0,
                "height": hh * 2.0,
                "center_x": cx,
                "center_y": cy,
            })
        return out

    def to_dict(self) -> dict[str, Any]:
        rects = self.card_rects()
        cards = []
        for c, r in zip(self.cards, rects):
            d = c.to_dict()
            d["screen_rect"] = {k: round(v, 1) for k, v in r.items()}
            cards.append(d)
        return {
            "count": self.count,
            "method": self.method,
            "confidence": round(self.confidence, 3),
            "screen_size": list(self.screen_size),
            "roi": list(self.roi) if self.roi else None,
            "origin": list(self.origin),
            "unit": round(float(self.unit), 4),
            "row": {k: round(v, 3) for k, v in self.row.items()} if self.row else None,
            "took_ms": round(self.took_ms, 1),
            "cards": cards,
        }


# ---------------------------------------------------------------------------
# Icon bank (augment sprite sheet -> unit vectors)
# ---------------------------------------------------------------------------


def crop_sprite_cell(sprite: Image.Image, cell: int) -> Image.Image:
    col = cell % SPRITE_COLS
    row = cell // SPRITE_COLS
    x0 = col * SPRITE_CELL
    y0 = row * SPRITE_CELL
    x1 = min(sprite.width, x0 + SPRITE_CELL)
    y1 = min(sprite.height, y0 + SPRITE_CELL)
    return sprite.crop((x0, y0, x1, y1))


def _normalize_vec(a: np.ndarray) -> np.ndarray:
    a = a.astype(np.float32).ravel()
    a = a - float(a.mean())
    n = float(np.linalg.norm(a))
    return a / n if n > 1e-6 else np.zeros_like(a)


def image_to_vector(img: Image.Image, size: int = MATCH_VEC) -> np.ndarray:
    g = img.convert("L").resize((size, size), Image.BILINEAR)
    return _normalize_vec(np.asarray(g, dtype=np.float32))


class IconBank:
    """Sprite cells (unique icons) as unit vectors + cell -> augment ids."""

    def __init__(
        self,
        cells: list[int],
        matrix: np.ndarray,
        cell_to_ids: dict[int, list[int]],
        thumbs: dict[int, Image.Image],
    ):
        self.cells = cells
        self.matrix = matrix                  # (C, MATCH_VEC*MATCH_VEC)
        self.cell_to_ids = cell_to_ids
        self.thumbs = thumbs                  # cell -> 96x96 RGB PIL image

    @classmethod
    def from_store(cls, store) -> "IconBank":
        sprite_path = store.sprite_path
        if sprite_path is None or not Path(sprite_path).exists():
            raise FileNotFoundError("data/augments.webp 가 없습니다. `python sync_data.py` 를 먼저 실행하세요.")
        sprite = Image.open(sprite_path).convert("RGB")
        cells = sorted(store.cell_augments.keys())
        if not cells:
            raise ValueError("데이터에 스프라이트 아이콘 정보가 없습니다 (sprite_icons 비어 있음).")
        vecs = []
        thumbs: dict[int, Image.Image] = {}
        cell_to_ids: dict[int, list[int]] = {}
        for cell in cells:
            crop = crop_sprite_cell(sprite, cell)
            thumbs[cell] = crop
            vecs.append(image_to_vector(crop))
            cell_to_ids[cell] = sorted(int(x) for x in store.cell_augments[cell])
        return cls(cells, np.stack(vecs).astype(np.float32), cell_to_ids, thumbs)

    def match_sample_sets(self, samples: list[list[np.ndarray]]) -> list[tuple[int, float, float]]:
        """Match each card's list of sample vectors against every sprite cell.

        Returns [(cell, best_score, margin_to_second_cell)] per card.
        """
        out: list[tuple[int, float, float]] = []
        for vectors in samples:
            if not vectors:
                continue
            mat = np.stack(vectors).astype(np.float32)     # (S, D)
            sims = mat @ self.matrix.T                     # (S, C)
            per_cell = sims.max(axis=0)                    # (C,)
            order = np.argsort(-per_cell)
            best = int(order[0])
            second = int(order[1]) if len(order) > 1 else best
            out.append((self.cells[best], float(per_cell[best]), float(per_cell[best] - per_cell[second])))
        return out


# ---------------------------------------------------------------------------
# Screen capture
# ---------------------------------------------------------------------------


class ScreenGrabber:
    """Grab a monitor (or a ROI inside it) as an RGB numpy array via mss."""

    def __init__(self, monitor: int = 1, roi: Optional[tuple[int, int, int, int]] = None):
        try:
            import mss
        except Exception as e:  # pragma: no cover - depends on env
            raise RuntimeError("화면 캡처에는 mss 패키지가 필요합니다. `pip install mss` 후 다시 실행하세요.") from e
        self._mss_mod = mss
        self._sct = None
        self.monitor_index = int(monitor)
        self.roi = roi

    def _ensure(self):
        if self._sct is None:
            self._sct = self._mss_mod.mss()

    def monitors(self) -> list[dict[str, int]]:
        self._ensure()
        return list(self._sct.monitors)

    def region(self) -> dict[str, int]:
        self._ensure()
        mons = self._sct.monitors
        idx = self.monitor_index
        if idx <= 0 or idx >= len(mons):
            idx = 1 if len(mons) > 1 else 0
        mon = mons[idx]
        if self.roi:
            rx, ry, rw, rh = self.roi
            return {
                "left": int(mon["left"] + rx),
                "top": int(mon["top"] + ry),
                "width": int(rw),
                "height": int(rh),
            }
        return dict(mon)

    def grab(self) -> np.ndarray:
        self._ensure()
        shot = np.asarray(self._sct.grab(self.region()))
        return shot[:, :, [2, 1, 0]].copy()   # BGRA -> RGB

    def close(self) -> None:
        if self._sct is not None:
            try:
                self._sct.close()
            except Exception:
                pass
            self._sct = None


# Region (RGB pixels) cropped around the mouse cursor while Tab is held for
# the scoreboard augment-tooltip OCR (§5).  A League item/augment tooltip is
# roughly 320-420 px wide at 1080p, so a generous box around the cursor covers
# it without reading the whole screen.
TOOLTIP_CROP_HALF_W = 400
TOOLTIP_CROP_HALF_H = 240


def crop_around_point(
    img_rgb: np.ndarray,
    cx: float,
    cy: float,
    half_w: int = TOOLTIP_CROP_HALF_W,
    half_h: int = TOOLTIP_CROP_HALF_H,
) -> np.ndarray:
    """Crop a rectangle around `(cx, cy)` (image-local pixels) from an RGB frame.

    The rectangle is clamped to the image bounds.  Returns an RGB uint8 array;
    an empty (tiny zero) crop is returned when the frame is unusable so OCR
    callers never crash.
    """
    empty = np.zeros((8, 8, 3), dtype=np.uint8)
    if img_rgb is None or getattr(img_rgb, "ndim", 0) != 3:
        return empty
    h, w = img_rgb.shape[:2]
    if h < 8 or w < 8:
        return empty
    hw = max(8, int(half_w))
    hh = max(8, int(half_h))
    x0 = int(round(float(cx))) - hw
    x1 = int(round(float(cx))) + hw
    y0 = int(round(float(cy))) - hh
    y1 = int(round(float(cy))) + hh
    x0 = max(0, min(w - 8, x0))
    y0 = max(0, min(h - 8, y0))
    x1 = max(x0 + 8, min(w, x1))
    y1 = max(y0 + 8, min(h, y1))
    return np.ascontiguousarray(img_rgb[y0:y1, x0:x1])


# ---------------------------------------------------------------------------
# Card row detector (port of the site's g() function)
# ---------------------------------------------------------------------------


def _row_band_prefix(lum360: np.ndarray) -> list[np.ndarray]:
    h, w = lum360.shape
    out = []
    for y0f, y1f in ((0.36, 0.54), (0.25, 0.34), (0.54, 0.62)):
        s = int(round(h * y0f))
        e = max(int(round(h * y1f)), s + 1)
        e = min(e, h)
        prof = lum360[s:e, :].mean(axis=0)
        out.append(np.concatenate([[0.0], np.cumsum(prof, dtype=np.float64)]))
    return out


def _range_mean(pref: np.ndarray, x0, x1):
    w = len(pref) - 1
    xs = np.arange(len(pref), dtype=np.float64)
    a = np.clip(np.asarray(x0, dtype=np.float64), 0.0, float(w))
    b = np.clip(np.asarray(x1, dtype=np.float64), 0.0, float(w))
    v0 = np.interp(a, xs, pref)
    v1 = np.interp(b, xs, pref)
    length = np.maximum(b - a, 1e-6)
    return (v1 - v0) / length


def _edge_curve(pref: np.ndarray, cx, s: float):
    """Bright card-border strength at `cx` (higher = stronger card edge).

    Three complementary border contrasts are combined with max() so a busy or
    bright card interior (prismatic glow, artwork) or a bright backdrop never
    hides the card border:
      * border vs the wide card interior (original heuristic)
      * border vs the narrow strips just inside the border
      * border vs the backdrop just outside the card
    """
    left = _range_mean(pref, cx - 106.0 * s, cx - 94.0 * s)
    right = _range_mean(pref, cx + 94.0 * s, cx + 106.0 * s)
    border = np.minimum(left, right)
    inner = _range_mean(pref, cx - 72.0 * s, cx + 72.0 * s)
    near_l = _range_mean(pref, cx - 90.0 * s, cx - 78.0 * s)
    near_r = _range_mean(pref, cx + 78.0 * s, cx + 90.0 * s)
    out_l = _range_mean(pref, cx - 124.0 * s, cx - 110.0 * s)
    out_r = _range_mean(pref, cx + 110.0 * s, cx + 124.0 * s)
    wide = border - 1.5 * inner
    near = border - 1.0 * np.minimum(near_l, near_r)
    outer = border - 0.8 * np.maximum(out_l, out_r)
    return np.maximum.reduce([wide, near, outer])


def find_card_row(lum360: np.ndarray) -> Optional[dict[str, float]]:
    """Locate the horizontal row of 3-4 augment cards.

    Returns {count, scale, step, x, y}:
      * x, y : centre x of the row / vertical centre of the cards (analysis px)
      * scale: card scale (1.0 = reference size on a 720p screen)
      * step : card centre spacing (720p units at scale 1.0)
    or None when no convincing row of cards is found.
    """
    h, w = lum360.shape
    l = h / 720.0
    bands = _row_band_prefix(lum360)

    shift_step = max(1.0, 2.0 * l)
    shifts = np.arange(-0.04 * w, 0.04 * w + 1e-9, shift_step)
    if len(shifts) == 0:
        shifts = np.zeros(1)
    base_x = w / 2.0 + shifts                             # (S,)

    def _search(relaxed: bool = False):
        best = None
        for count in (3, 4):
            idx = np.arange(count, dtype=np.float64) - (count - 1) / 2.0
            for step in CARD_STEPS:
                for sc in np.arange(0.6, 1.4 + 1e-9, 0.02):
                    s = sc * l
                    if (step * (count - 1) + 200.0) * s > w:
                        continue
                    centers = base_x[:, None] + (idx * step * s)[None, :]      # (S, count)
                    per_band = [_edge_curve(pref, centers, s) for pref in bands]
                    o = np.maximum.reduce(per_band)                            # (S, count)
                    if relaxed and count > 2:
                        # tolerate ONE deviating card (hover/scale/glow animation)
                        # by scoring with the strongest count-1 borders
                        vals = np.sort(o, axis=1)[:, 1:]
                    else:
                        vals = o
                    d = vals.min(axis=1)                                       # (S,)
                    m = vals.mean(axis=1)
                    score = d + m
                    ok = d > 18.0
                    if not np.any(ok):
                        continue
                    masked = np.where(ok, score, -1e9)
                    k = int(np.argmax(masked))
                    if best is None or masked[k] > best["score"]:
                        best = {
                            "score": float(masked[k]),
                            "count": int(count),
                            "step": float(step),
                            "scale": float(sc),
                            "x": float(base_x[k]),
                        }
        return best

    best = _search(False)
    if best is None:
        # fallback: one card may be mid-animation / hovered / brighter than
        # the rest — accept a row when count-1 cards fit the card grid.
        best = _search(True)
    if best is None:
        return None

    count = best["count"]
    step = best["step"]
    scale = best["scale"]
    x0 = best["x"]

    # Refine centres / scale / step from the actual border peaks
    peaks = []
    for i in range(count):
        cx = x0 + (i - (count - 1) / 2.0) * step * scale * l
        band_i = None
        for bi, pref in enumerate(bands):
            if float(_edge_curve(pref, cx, scale * l)) >= 18.0:
                band_i = bi
                break
        if band_i is None:
            continue
        pref = bands[band_i]
        diffs = np.diff(pref[np.arange(1, len(pref))]) if False else None
        # slope array: pref[e+1]-pref[e] for e in 0..w-1
        slope = np.diff(pref)
        pos = []
        for sign in (-100.0, 100.0):
            n0 = int(max(0, round(cx + (sign - 9.0) * scale * l)))
            n1 = int(min(w, round(cx + (sign + 9.0) * scale * l) + 1))
            if n1 <= n0:
                pos.append(math.nan)
                continue
            seg = slope[n0:n1]
            mn = float(seg.min())
            wts = (seg - mn) ** 2
            tot = float(wts.sum())
            if tot <= 1e-9:
                pos.append(math.nan)
                continue
            e_idx = np.arange(n0, n1, dtype=np.float64) + 0.5
            pos.append(float((wts * e_idx).sum() / tot))
        if len(pos) == 2 and pos[1] > pos[0]:
            peaks.append({"index": i, "half": (pos[1] - pos[0]) / 2.0, "x": (pos[0] + pos[1]) / 2.0})

    if len(peaks) > 1:
        first, last = peaks[0], peaks[-1]
        d_index = last["index"] - first["index"]
        if d_index > 0:
            r = (last["x"] - first["x"]) / d_index
            scale = sum(p["half"] for p in peaks) / len(peaks) / 100.0 / l
            if scale > 0:
                step = r / scale / l
                x0 = sum(p["x"] - (p["index"] - (count - 1) / 2.0) * r for p in peaks) / len(peaks)

    # Find the vertical centre y from the horizontal card borders
    p = scale * l
    centers = x0 + (np.arange(count, dtype=np.float64) - (count - 1) / 2.0) * step * p
    half_w = 60.0 * p
    half_h = 4.0 * p
    if half_w >= 1.0:
        es = np.arange(0.3 * h, 0.6 * h, 0.5)
        if len(es) == 0:
            return None
        I1 = np.zeros((h + 1, w + 1), dtype=np.float64)
        I1[1:, 1:] = lum360.cumsum(0).cumsum(1)

        def box_mean(cx, cy):
            x0i = np.clip(np.round(cx - half_w), 0, w).astype(np.int64)
            x1i = np.clip(np.round(cx + half_w), 0, w).astype(np.int64)
            y0i = np.clip(np.round(cy - half_h), 0, h).astype(np.int64)
            y1i = np.clip(np.round(cy + half_h), 0, h).astype(np.int64)
            x1i = np.maximum(x1i, x0i + 1)
            y1i = np.maximum(y1i, y0i + 1)
            s = I1[y1i, x1i] - I1[y0i, x1i] - I1[y1i, x0i] + I1[y0i, x0i]
            return s / ((x1i - x0i) * (y1i - y0i)).astype(np.float64)

        cxs = np.repeat(centers, len(es))
        e_grid = np.tile(es, count)
        v_top = box_mean(cxs, e_grid - CARD_HALF_H * p) - box_mean(cxs, e_grid - 0.86 * CARD_HALF_H * p)
        v_bot = box_mean(cxs, e_grid + CARD_HALF_H * p) - box_mean(cxs, e_grid + 0.86 * CARD_HALF_H * p)
        vc = np.minimum(v_top, v_bot).reshape(count, len(es))
        if count > 2:
            # mean of the strongest count-1 cards at each y: one hovered /
            # vertically shifted card must not move or hide the row centre
            v = (vc.sum(axis=0) - vc.min(axis=0)) / float(count - 1)
        else:
            v = vc.max(axis=0)
        wmax = float(v.max())
        if wmax <= 20.0:
            return None
        good = es[v > 0.93 * wmax]
        y = float(good.mean()) if len(good) else float(es[int(np.argmax(v))])
    else:
        return None

    return {"count": float(count), "scale": float(scale), "step": float(step), "x": float(x0), "y": y}


# ---------------------------------------------------------------------------
# Name text matcher (optional, pure numpy FFT NCC)
# ---------------------------------------------------------------------------

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\malgun.ttf",                 # 맑은 고딕 (Windows; what ONNJ renders with)
    r"C:\Windows\Fonts\malgunsl.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJKkr-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
]


def find_korean_font(explicit: Optional[str] = None) -> Optional[str]:
    for cand in ([explicit] if explicit else []) + [os.environ.get("ARAM_MAYHEM_FONT")] + FONT_CANDIDATES:
        if cand and Path(cand).exists():
            return cand
    return None


def _integral(a: np.ndarray) -> np.ndarray:
    out = np.zeros((a.shape[0] + 1, a.shape[1] + 1), dtype=np.float64)
    out[1:, 1:] = a.cumsum(0).cumsum(1)
    return out


class _NccContext:
    """Normalised cross-correlation (TM_CCOEFF_NORMED) between a fixed crop and
    many zero-mean templates that share one shape."""

    def __init__(self, crop: np.ndarray, tmpl_shape: tuple[int, int]):
        self.crop = crop.astype(np.float32)
        h, w = tmpl_shape
        self.h = h
        self.w = w
        H, W = self.crop.shape
        self.valid = h <= H and w <= W
        if not self.valid:
            return
        fh = 1 << int(math.ceil(math.log2(H + h)))
        fw = 1 << int(math.ceil(math.log2(W + w)))
        self.shape = (fh, fw)
        self.F_crop = np.fft.rfft2(self.crop, (fh, fw))
        I1 = _integral(self.crop)
        I2 = _integral(self.crop * self.crop)
        self.s1 = I1[h:, w:] - I1[:-h, w:] - I1[h:, :-w] + I1[:-h, :-w]
        self.s2 = I2[h:, w:] - I2[:-h, w:] - I2[h:, :-w] + I2[:-h, :-w]
        self.area = float(h * w)

    def ncc_max(self, tmpl: np.ndarray) -> float:
        if not self.valid:
            return -1.0
        t = tmpl.astype(np.float32)
        t = t - float(t.mean())
        t_norm2 = float((t * t).sum())
        if t_norm2 <= 1e-6:
            return -1.0
        F_t = np.fft.rfft2(t[::-1, ::-1], self.shape)
        corr = np.fft.irfft2(self.F_crop * F_t, self.shape)[
            self.h - 1:self.crop.shape[0], self.w - 1:self.crop.shape[1]
        ]
        var = self.s2 - self.s1 * self.s1 / self.area
        var = np.maximum(var, 1e-3)
        ncc = corr / np.sqrt(var * t_norm2)
        return float(ncc.max())


class TextMatcher:
    """Renders candidate augment names with a Korean font and correlates them
    with the card's name area. Used only to disambiguate shared icons."""

    def __init__(
        self,
        store,
        font_path: Optional[str] = None,
        min_score: float = 0.45,
        min_margin: float = 0.05,
    ):
        self.store = store
        self.font_path = find_korean_font(font_path)
        self.enabled = self.font_path is not None
        self.min_score = min_score
        self.min_margin = min_margin
        self._fonts: dict[int, Any] = {}
        self._tmpl_cache: dict[Any, np.ndarray] = {}

    def _font(self, px: int):
        px = max(6, int(px))
        f = self._fonts.get(px)
        if f is None:
            f = ImageFont.truetype(self.font_path, px)
            self._fonts[px] = f
        return f

    @staticmethod
    def _wrap_lines(text: str, font, wrap_over: float, wrap_max: float) -> list[str]:
        if font.getlength(text) <= wrap_over:
            return [text]
        words = text.split(" ")
        if len(words) < 2:
            return [text]
        first = ""
        rest = list(words)
        while len(rest) > 1:
            trial = (first + " " + rest[0]).strip()
            if font.getlength(trial) <= wrap_max:
                first = trial
                rest.pop(0)
            else:
                break
        if not first:
            return [text]
        return [first, " ".join(rest)]

    def _render_template(self, text: str, scale: float, unit: float, font_k: float) -> np.ndarray:
        """Template image (float32) for a name; width fixed at 188*scale*unit px.

        Rendered templates are cached by their exact pixel layout so the
        every-name NCC fallback does not re-render hundreds of Korean strings
        on every captured frame.
        """
        w = max(8, int(round(188.0 * scale * unit)))
        px = max(6, int(round(NAME_FONT_PX * scale * unit * font_k)))
        font = self._font(px)
        lines = self._wrap_lines(text, font, NAME_WRAP_OVER * scale * unit, NAME_WRAP_MAX * scale * unit)
        if len(lines) == 1:
            h = max(8, int(round(30.0 * scale * unit)))
        else:
            h = max(8, int(round((30.0 + NAME_LINE2_DY) * scale * unit)))
        key = (str(text), int(w), int(h), int(px), tuple(lines))
        cached = self._tmpl_cache.get(key)
        if cached is not None:
            return cached
        if len(lines) == 1:
            img = Image.new("L", (w, h), 0)
            ImageDraw.Draw(img).text((w / 2.0, h / 2.0), lines[0], fill=255, font=font, anchor="mm")
            arr = np.asarray(img, dtype=np.float32)
        else:
            img = Image.new("L", (w, h), 0)
            d = ImageDraw.Draw(img)
            d.text((w / 2.0, 15.0 * scale * unit), lines[0], fill=255, font=font, anchor="mm")
            d.text((w / 2.0, (15.0 + NAME_LINE2_DY) * scale * unit), lines[1], fill=255, font=font, anchor="mm")
            arr = np.asarray(img, dtype=np.float32)
        if len(self._tmpl_cache) > 3000:
            self._tmpl_cache.clear()
        self._tmpl_cache[key] = arr
        return arr

    @staticmethod
    def _crop_name_area(gray: np.ndarray, card: CardMatch, unit: float) -> np.ndarray:
        C = card.scale * unit
        cx = card.x * unit
        cy = card.y * unit + NAME_CENTER_DY * C
        half_w = 104.0 * C
        top = cy - 36.0 * C
        bottom = cy + 42.0 * C
        H, W = gray.shape
        x0 = int(max(0, round(cx - half_w)))
        x1 = int(min(W, round(cx + half_w)))
        y0 = int(max(0, round(top)))
        y1 = int(min(H, round(bottom)))
        if x1 - x0 < 8 or y1 - y0 < 8:
            return np.zeros((8, 8), dtype=np.float32)
        return gray[y0:y1, x0:x1].astype(np.float32)

    def match_ids(
        self, gray: np.ndarray, card: CardMatch, unit: float, ids: list[int],
        *, font_ks: tuple[float, ...] = (0.9, 1.0, 1.1),
        deadline: Optional[float] = None,
    ) -> list[tuple[int, float]]:
        crop = self._crop_name_area(gray, card, unit)
        if crop.shape[0] < 12 or crop.shape[1] < 12:
            return []
        ctxs: dict[tuple[int, int], _NccContext] = {}
        results: list[tuple[int, float]] = []
        for aid in ids:
            if deadline is not None and time.perf_counter() >= deadline:
                break
            aug = self.store.augment(int(aid))
            if not aug:
                continue
            name = aug.get("name", "")
            best = -1.0
            for font_k in font_ks:
                tmpl = self._render_template(name, card.scale, unit, font_k)
                key = tmpl.shape
                ctx = ctxs.get(key)
                if ctx is None:
                    ctx = _NccContext(crop, key)
                    ctxs[key] = ctx
                s = ctx.ncc_max(tmpl)
                if s > best:
                    best = s
            results.append((int(aid), float(best)))
        results.sort(key=lambda t: -t[1])
        return results

    def refine(self, gray: np.ndarray, unit: float, cards: list[CardMatch], all_listed_ids: list[int]) -> None:
        if not self.enabled:
            self._icon_only(cards)
            return
        # One budget for the whole refine call, so several weak cards cannot
        # multiply the stall.
        fallback_deadline = time.perf_counter() + float(TEXT_FALLBACK_BUDGET_SEC)
        for card in cards:
            if card.augment_id is not None:
                continue
            ids = list(card.candidates)
            # Fast path: one confident unique icon candidate → no NCC needed.
            if len(ids) == 1 and card.icon_score >= 0.80:
                self._icon_only([card])
                continue
            res = self.match_ids(gray, card, unit, ids) if ids else []
            if res and res[0][1] >= self.min_score:
                best_id, best_s = res[0]
                second = res[1][1] if len(res) > 1 else 0.0
                if best_s - second >= self.min_margin or len(res) == 1:
                    card.augment_id = best_id
                    card.name_score = best_s
                    card.name_margin = best_s - second
                    card.ambiguous = False
                    card.method = "icon+text"
                    continue
            # Weak / ambiguous: search every listed augment name, but only when
            # the icon was not a confident unique match and OCR did not already
            # produce readable text (then the text matcher was the signal).
            if (len(ids) > 1 or card.icon_score < 0.80) and not win_ocr.normalize_name(card.ocr_text):
                # One font scale + a shared hard time budget keeps weak cards
                # from stalling the capture loop for seconds (previously the
                # 235-name x 3-scale FFT sweep could take multiple seconds).
                res_all = self.match_ids(
                    gray, card, unit, all_listed_ids,
                    font_ks=(1.0,), deadline=fallback_deadline,
                )
                if res_all and res_all[0][1] >= self.min_score + 0.08:
                    best_id, best_s = res_all[0]
                    second = res_all[1][1] if len(res_all) > 1 else 0.0
                    if best_s - second >= self.min_margin:
                        card.augment_id = best_id
                        card.name_score = best_s
                        card.name_margin = best_s - second
                        card.ambiguous = False
                        card.method = "text"
                        continue
            self._icon_only([card])

    @staticmethod
    def _icon_only(cards: list[CardMatch]) -> None:
        for card in cards:
            if len(card.candidates) == 1:
                card.augment_id = card.candidates[0]
                card.ambiguous = False
            else:
                card.augment_id = None
                card.ambiguous = True


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def _icon_samples(gray: np.ndarray, cx: float, cy: float, art_size: float) -> list[np.ndarray]:
    """9 sub-samples of the icon art region (shifted by ±3 units like ONNJ)."""
    H, W = gray.shape
    half = art_size / 2.0
    out: list[np.ndarray] = []
    shift = art_size * (3.0 / 107.0)
    for dy in (-shift, 0.0, shift):
        for dx in (-shift, 0.0, shift):
            x0 = int(round(cx + dx - half))
            y0 = int(round(cy + dy - half))
            x1 = int(round(cx + dx + half))
            y1 = int(round(cy + dy + half))
            x0 = max(0, x0)
            y0 = max(0, y0)
            x1 = min(W, x1)
            y1 = min(H, y1)
            if x1 - x0 < 4 or y1 - y0 < 4:
                continue
            patch = Image.fromarray(gray[y0:y1, x0:x1]).resize((MATCH_VEC, MATCH_VEC), Image.BILINEAR)
            out.append(_normalize_vec(np.asarray(patch, dtype=np.float32)))
    return out


def _name_crop_rgb(img_rgb: np.ndarray, card: CardMatch, unit: float) -> np.ndarray:
    """RGB crop of one card's name text (generous vertical padding for 2 lines)."""
    C = card.scale * unit
    cx = card.x * unit
    cy = card.y * unit + NAME_CENTER_DY * C
    half_w = (NAME_BOX_W / 2.0 + OCR_NAME_PAD_X) * C
    top = cy - (NAME_BOX_H / 2.0 + OCR_NAME_PAD_TOP) * C
    bottom = cy + (NAME_BOX_H / 2.0 + OCR_NAME_PAD_BOTTOM) * C
    H, W = img_rgb.shape[:2]
    x0 = max(0, int(round(cx - half_w)))
    x1 = min(W, int(round(cx + half_w)))
    y0 = max(0, int(round(top)))
    y1 = min(H, int(round(bottom)))
    if x1 - x0 < 8 or y1 - y0 < 8:
        return np.zeros((8, 8, 3), dtype=np.uint8)
    return np.ascontiguousarray(img_rgb[y0:y1, x0:x1])


def _ocr_candidate_names(
    augment_names: Any,
    text_matcher: Optional[TextMatcher],
    all_listed_ids: Optional[list[int]],
) -> list[tuple[int, str]]:
    """Normalise the candidate (id, name) list used for OCR name matching."""
    src = augment_names
    if src is None and text_matcher is not None:
        store = getattr(text_matcher, "store", None)
        if store is not None:
            src = [(int(a["id"]), a.get("name", "")) for a in getattr(store, "listed_augments", [])]
    if not src:
        return []
    items: list[tuple[int, str]] = []
    if isinstance(src, dict):
        pairs = src.items()
    else:
        pairs = src
    for item in pairs:
        try:
            aid = int(item[0])
            name = str(item[1] or "")
        except Exception:
            continue
        if name:
            items.append((aid, name))
    if all_listed_ids:
        allowed = {int(x) for x in all_listed_ids}
        filtered = [(i, n) for i, n in items if i in allowed]
        if filtered:
            items = filtered
    return items


def _apply_win_ocr(
    ocr_engine: Any,
    img_rgb: np.ndarray,
    cards: list[CardMatch],
    unit: float,
    candidates: list[tuple[int, str]],
    min_score: float = win_ocr.DEFAULT_MIN_SCORE,
    min_margin: float = 0.06,
    min_icon_score: float = 0.55,
    diag: Optional[dict[str, Any]] = None,
) -> bool:
    """Recognise card names with Windows OCR and override confident cards.

    All card name crops are recognised as one batch (win_ocr now awaits them
    concurrently). The names are the only signal that rejects stat-anvil
    screens and overrides a mis-matched icon, so no card is skipped here.

    Returns True when the OCR engine actually ran (is_available() and the crop
    batch was passed to it), so the caller knows to label the detection as
    OCR-assisted. Cards whose OCR text is empty/weak are left untouched for the
    existing icon + TextMatcher fallback to resolve.
    """
    if ocr_engine is None or not cards or not candidates:
        return False
    avail = getattr(ocr_engine, "is_available", None)
    try:
        if callable(avail) and not avail():
            return False
    except Exception:
        return False
    need = list(range(len(cards)))
    if diag is not None:
        diag["ocr_crops"] = len(need)
    crops = [_name_crop_rgb(img_rgb, cards[i], unit) for i in need]
    t0 = time.perf_counter()
    try:
        texts = ocr_engine.recognize_name_crops(crops)
    except Exception:
        if diag is not None:
            diag["ocr_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        return False
    if diag is not None:
        diag["ocr_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
    if not texts:
        return False
    for idx, text in zip(need, texts):
        card = cards[idx]
        raw = str(text or "").strip()
        card.ocr_text = raw
        if not raw:
            continue
        res = win_ocr.match_augment_name(
            raw, candidates, icon_candidates=card.candidates, min_score=min_score,
        )
        if res is None:
            continue
        aid, score, margin = res
        if aid not in card.candidates:
            # OCR disagrees with the icon cell -> require strong text evidence;
            # when the icon match itself is unusable the bar is lower because
            # the text is the only remaining signal.
            required = (OCR_WEAK_ICON_OVERRIDE_MIN_SCORE
                        if float(getattr(card, "icon_score", 1.0)) < float(min_icon_score)
                        else OCR_OVERRIDE_MIN_SCORE)
            if score < required or margin < OCR_OVERRIDE_MIN_MARGIN:
                continue
        if len(candidates) > 1 and margin < min_margin:
            continue
        card.augment_id = int(aid)
        card.name_score = float(score)
        card.name_margin = float(margin)
        card.method = "win_ocr"
        card.ambiguous = False
    return True


def detect_reroll_buttons(img_rgb: np.ndarray, cards: list[CardMatch], unit: float) -> list[bool]:
    """Per-card check for a visible reroll button under each augment card.

    Augment cards show reroll tokens/buttons below the card; a stat-anvil
    choice screen has none.  Returns one bool per card (False on any error).
    """
    flags: list[bool] = [False] * len(cards)
    try:
        rgb = img_rgb.astype(np.float32)
        h, w = rgb.shape[:2]
        for i, card in enumerate(cards):
            C = card.scale * unit
            cx = card.x * unit
            cy = card.y * unit + REROLL_BOX_DY * C
            xa = int(max(0, round(cx - REROLL_BOX_W * C / 2)))
            xb = int(min(w, round(cx + REROLL_BOX_W * C / 2)))
            ya = int(max(0, round(cy - REROLL_BOX_H * C / 2)))
            yb = int(min(h, round(cy + REROLL_BOX_H * C / 2)))
            if xb > xa and yb > ya:
                patch = rgb[ya:yb, xa:xb]
                delta = float((patch[:, :, 0] - patch[:, :, 2]).mean())
                flags[i] = bool(delta > REROLL_RB_DELTA)
    except Exception:
        pass
    return flags


def has_reroll_buttons(cards: list[CardMatch]) -> bool:
    """True when at least one card shows a reroll button below it."""
    return any(bool(getattr(c, "has_reroll", False)) for c in cards)


def is_anvil_text(text: str) -> bool:
    """True when card text looks like a stat-anvil option rather than an augment name."""
    raw = str(text or "")
    if not raw.strip():
        return False
    norm = win_ocr.normalize_name(raw)
    compact = re.sub(r"\s+", "", raw)
    if any(w in norm for w in ANVIL_WORDS):
        return True
    if _STAT_NUMBER_RE.search(compact):
        return True
    return any(w in norm for w in STAT_WORDS)


def _candidate_name_norms(candidates: Any) -> list[str]:
    src = candidates or []
    pairs = src.items() if isinstance(src, dict) else src
    out: list[str] = []
    for item in pairs:
        try:
            nm = win_ocr.normalize_name(str(item[1] or ""))
        except Exception:
            continue
        if nm:
            out.append(nm)
    return out


def _best_name_similarity(text: str, names_norm: list[str]) -> float:
    norm = win_ocr.normalize_name(text)
    if not norm or not names_norm:
        return 0.0
    best = 0.0
    for nm in names_norm:
        if norm == nm:
            return 1.0
        s = win_ocr.name_similarity(norm, nm)
        if s > best:
            best = s
    return best


def _anvil_card_kind(card: CardMatch, names_norm: list[str]) -> Optional[str]:
    """Classify one OCR-read card as a stat-anvil option: 'strong'/'weak'/None.

    * 'strong' — explicit anvil wording (`모루`, `파편`) or a stat value like
      `공격력 +4` / `치명타 확률 20%`: never an augment name.
    * 'weak' — only a bare stat wording (`방어력`, `강인함`) that barely
      resembles any real augment name. A real augment whose name contains a
      stat word (e.g. `능력치 더하기`) read with a small OCR typo stays above
      `ANVIL_BARE_TEXT_SIM` and is not an anvil card.
    """
    text = str(getattr(card, "ocr_text", "") or "").strip()
    if not text or not is_anvil_text(text):
        return None
    sim = _best_name_similarity(text, names_norm)
    if sim >= 0.999:
        return None          # exact augment name (e.g. '체력 회복 광선', '능력치!')
    norm = win_ocr.normalize_name(text)
    compact = re.sub(r"\s+", "", text)
    if any(w in norm for w in ANVIL_WORDS) or _STAT_NUMBER_RE.search(compact):
        return "strong"       # '능력치 모루', '공격력 +4', '치명타 확률 20%' …
    return "weak" if sim < ANVIL_BARE_TEXT_SIM else None


def is_anvil_card(card: CardMatch, names_norm: list[str]) -> bool:
    """True when one OCR-read card looks like a stat-anvil option."""
    return _anvil_card_kind(card, names_norm) is not None


def filter_anvil_cards(
    cards: list[CardMatch], candidates: Any = (), *, in_offer_round: bool = False,
    diag: Optional[dict[str, Any]] = None,
) -> list[CardMatch]:
    """Reject stat-anvil screens so they never reach the overlay / pick state.

    * a card reading as a strong stat/anvil option (`공격력 +4`, `능력치 모루`)
      marks the whole frame as an anvil screen → []. Bare stat wording that
      barely resembles an augment name only rejects the frame when at least two
      cards read that way (an actual anvil row) — one weak misread alongside
      real augment names is an OCR typo, not an anvil screen.
    * no reroll button on any card is NOT enough to reject a frame: once every
      slot has used its reroll the augment row itself shows no reroll buttons.
      Without any OCR name text the row is kept when at least one card matched
      an augment icon with a plausible icon score
      (>= ANVIL_NO_REROLL_ICON_MIN), or with any matched icon when the offer is
      already on screen (in_offer_round). Only a noise-level icon row with no
      text and no buttons is dropped.
    """
    if not cards:
        return []
    names_norm = _candidate_name_norms(candidates)
    kinds = [_anvil_card_kind(c, names_norm) for c in cards]
    strong = sum(1 for k in kinds if k == "strong")
    weak = sum(1 for k in kinds if k == "weak")
    weak_reject = weak >= (1 if len(cards) == 1 else 2)
    if strong > 0 or weak_reject:
        if isinstance(diag, dict):
            diag["anvil"] = True
            diag["anvil_kind"] = "text"
            diag["anvil_cards"] = int(strong + weak)
        return []
    if all(getattr(c, "has_reroll", None) is False for c in cards):
        has_text = any(str(getattr(c, "ocr_text", "") or "").strip() for c in cards)
        if not has_text:
            threshold = 0.0 if in_offer_round else ANVIL_NO_REROLL_ICON_MIN
            matched = any(
                c.augment_id is not None and float(c.icon_score) >= threshold
                for c in cards
            )
            if not matched:
                if isinstance(diag, dict):
                    diag["anvil"] = True
                    diag["anvil_kind"] = "no_reroll"
                return []
    return list(cards)


def detect_cards(
    img_rgb: np.ndarray,
    bank: IconBank,
    *,
    text_matcher: Optional[TextMatcher] = None,
    all_listed_ids: Optional[list[int]] = None,
    roi: Optional[tuple[int, int, int, int]] = None,
    min_icon_score: float = 0.55,
    read_reroll_badge: bool = True,
    origin: tuple[int, int] = (0, 0),
    ocr_engine: Optional[Any] = None,
    augment_names: Optional[Any] = None,
    ocr_min_score: float = win_ocr.DEFAULT_MIN_SCORE,
    ocr_min_margin: float = 0.06,
    in_offer_round: bool = False,
    diag: Optional[dict[str, Any]] = None,
) -> Optional[Detection]:
    """Find the 3-4 augment cards on a screenshot and recognise their icons.

    `img_rgb` : HxWx3 uint8 RGB array (full monitor or ROI source).
    `roi`     : optional (x, y, w, h) inside img_rgb to restrict the search.
    `origin`  : virtual-screen (x, y) of img_rgb's top-left pixel, so the
                returned `Detection.card_rects()` are global screen px.
    `ocr_engine` : optional win_ocr.WinOcrEngine (or compatible stub). When
                available, the card name crops are read with Windows built-in
                OCR first and confident matches override the icon result; the
                rest falls back to IconBank + TextMatcher.
    `augment_names` : optional (id, name) list / {id: name} dict of all listed
                augments for OCR matching (defaults to text_matcher's store).
    `in_offer_round` : True when the overlay is already showing this offer
                (a reroll in progress); a no-reroll-button row is then kept as
                long as an icon matched, never mistaken for an anvil screen.
    `diag` : optional dict filled with the outcome stage / per-card scores / OCR
                texts for `overlay_detect.log` and the 설정 status line. The
                returned `Detection` is unchanged.
    Returns a `Detection` or None when no card row / icon match is found.
    """
    t0 = time.perf_counter()
    dd = diag if isinstance(diag, dict) else None

    def _d(key: str, value: Any) -> None:
        if dd is not None:
            dd[key] = value

    if img_rgb is None or getattr(img_rgb, "ndim", 0) != 3:
        _d("stage", "no_frame")
        return None
    h0, w0 = img_rgb.shape[:2]
    roi_used = None
    if roi:
        rx, ry, rw, rh = [int(v) for v in roi]
        rx = max(0, min(w0 - 8, rx))
        ry = max(0, min(h0 - 8, ry))
        rw = max(8, min(w0 - rx, rw))
        rh = max(8, min(h0 - ry, rh))
        img_rgb = img_rgb[ry:ry + rh, rx:rx + rw]
        roi_used = (rx, ry, rw, rh)
    h, w = img_rgb.shape[:2]
    if h < 120 or w < 200:
        _d("stage", "too_small")
        return None

    gray_img = Image.fromarray(img_rgb).convert("L")
    gray = np.asarray(gray_img, dtype=np.float32)          # full resolution

    # --- row detection on a 360-px tall frame ---
    w360 = max(16, int(round(w * (ANALYSIS_HEIGHT / h))))
    lum360 = np.asarray(gray_img.resize((w360, int(ANALYSIS_HEIGHT)), Image.BILINEAR), dtype=np.float32)
    row = find_card_row(lum360)
    if row is None:
        _d("stage", "no_row")
        return None

    count = int(row["count"])
    scale = float(row["scale"])
    step = float(row["step"])
    x0 = float(row["x"])
    y0 = float(row["y"])          # name centre (analysis px)
    l = ANALYSIS_HEIGHT / 720.0   # 0.5
    unit = h / REF_HEIGHT         # full-res px per 720p unit

    cards: list[CardMatch] = []
    card_centers: list[tuple[float, float, float]] = []
    for i in range(count):
        cx360 = x0 + (i - (count - 1) / 2.0) * step * scale * l
        cy360 = y0 - ICON_CENTER_ABOVE_NAME * scale * l
        # to 720p units
        cu = 2.0 / l / 2.0  # 360-px analysis -> 720p units = / l
        xu = cx360 / l
        yu = cy360 / l
        card_centers.append((xu, yu, scale))

    samples = []
    for (xu, yu, sc) in card_centers:
        art_px = ICON_ART_REF * sc * unit
        samples.append(_icon_samples(gray, xu * unit, yu * unit, art_px))

    matches = bank.match_sample_sets(samples)
    if len(matches) != count:
        _d("stage", "row_mismatch")
        return None

    # Keep every detected card even when its icon score is below the bar: OCR /
    # the name-template matcher can still identify it by name (a damaged,
    # animated or hovered icon no longer throws away the whole 3-4 card row).
    for (xu, yu, sc), (cell, score, margin) in zip(card_centers, matches):
        cards.append(
            CardMatch(
                x=xu,
                y=yu,
                size=ICON_ART_REF * sc,
                scale=sc,
                cell=int(cell),
                icon_score=float(score),
                icon_margin=float(margin),
                candidates=list(bank.cell_to_ids.get(int(cell), [])),
            )
        )

    # --- augment names: Windows OCR first, icon/text matcher as fallback ---
    ocr_candidates = _ocr_candidate_names(augment_names, text_matcher, all_listed_ids)
    ocr_ran = _apply_win_ocr(
        ocr_engine, img_rgb, cards, unit, ocr_candidates,
        min_score=ocr_min_score, min_margin=ocr_min_margin,
        min_icon_score=min_icon_score, diag=dd,
    )
    unresolved_ocr = [c for c in cards if c.method != "win_ocr"] if ocr_ran else cards
    if unresolved_ocr:
        t_ref = time.perf_counter()
        if text_matcher is not None and text_matcher.enabled and all_listed_ids:
            text_matcher.refine(gray, unit, unresolved_ocr, all_listed_ids)
        else:
            TextMatcher._icon_only(unresolved_ocr)
        _d("refine_ms", round((time.perf_counter() - t_ref) * 1000.0, 1))

    _d("count", int(count))
    _d("row", {k: round(float(v), 3) for k, v in row.items()})
    _d("scores", [round(float(c.icon_score), 3) for c in cards])
    _d("ocr_texts", [str(c.ocr_text or "") for c in cards])
    _d("ocr_ran", bool(ocr_ran))
    _d("methods", [str(c.method) for c in cards])
    _d("ids", [c.augment_id for c in cards])

    def _text_resolved(c: CardMatch) -> bool:
        return bool(
            c.augment_id is not None
            and c.name_score > 0.0
            and c.method in ("win_ocr", "text", "icon+text")
        )

    weak = [
        i for i, c in enumerate(cards)
        if c.icon_score < min_icon_score and not _text_resolved(c)
    ]
    if weak:
        _d("stage", "icon_low")
        _d("weak", weak)
        return None
    _d("rescued", [i for i, c in enumerate(cards) if c.icon_score < min_icon_score])

    if read_reroll_badge:
        try:
            flags = detect_reroll_buttons(img_rgb, cards, unit)
            for card, flag in zip(cards, flags):
                card.has_reroll = flag
        except Exception:
            pass

    # stat-anvil (능력치 모루) screens are not augment picks → reject the frame
    cards = filter_anvil_cards(cards, ocr_candidates, in_offer_round=in_offer_round, diag=dd)
    if not cards:
        if dd is not None and not dd.get("anvil"):
            dd["anvil"] = True
            dd["anvil_kind"] = "unknown"
        _d("stage", "anvil")
        return None

    if ocr_ran:
        method = "win_ocr+icon"
    else:
        method = "icon+text" if (text_matcher is not None and text_matcher.enabled) else "icon"
    det = Detection(
        cards=cards,
        method=method,
        screen_size=(w, h),
        roi=roi_used,
        row={"count": count, "scale": scale, "step": step, "x": x0, "y": y0},
        took_ms=(time.perf_counter() - t0) * 1000.0,
        origin=(int(origin[0]), int(origin[1])),
        unit=float(unit),
    )
    _d("stage", "ok")
    _d("method", method)
    _d("took_ms", round(float(det.took_ms), 1))
    return det


# ---------------------------------------------------------------------------
# Resolve detected cells to augment ids using the current game state
# ---------------------------------------------------------------------------


def resolve_detection(
    store,
    detection: Detection,
    rarity: Optional[int] = None,
    picked: Iterable[int] = (),
) -> tuple[list[int], list[CardMatch]]:
    """Turn a Detection into augment ids for the overlay's state.

    For ambiguous cards (shared sprite icon) it narrows `candidates` by the
    given rarity / already-picked list. Returns (ids, unresolved_cards); an
    unresolved card's id in `ids` is the first remaining candidate.
    """
    picked_set = {int(x) for x in picked}
    ids: list[int] = []
    unresolved: list[CardMatch] = []
    for card in detection.cards:
        if card.augment_id is not None:
            ids.append(int(card.augment_id))
            continue
        cands = [c for c in card.candidates if c not in picked_set]
        if rarity:
            same = [c for c in cands if int(store.rarity_of(c)) == int(rarity)]
            if same:
                cands = same
        if len(cands) == 1:
            ids.append(int(cands[0]))
        else:
            ids.append(int(cands[0]) if cands else -1)
            unresolved.append(card)
    return ids, unresolved


# ---------------------------------------------------------------------------
# CLI: selftest / debug capture
# ---------------------------------------------------------------------------


def _print_detection(det: Optional[Detection], store=None) -> None:
    if det is None:
        print("no cards detected")
        return
    print(f"detected {det.count} cards (method={det.method}, confidence={det.confidence:.3f}, {det.took_ms:.0f} ms)")
    if det.row:
        print("  row:", {k: round(v, 3) for k, v in det.row.items()})
    for i, c in enumerate(det.cards):
        name = store.augment_name(c.augment_id) if (store is not None and c.augment_id) else "?"
        print(
            f"  [{i}] cell={c.cell} icon={c.icon_score:.3f} name={c.name_score:.3f} scale={c.scale:.2f} "
            f"id={c.augment_id} '{name}' method={c.method} candidates={c.candidates} "
            f"ocr='{c.ocr_text}' ambiguous={c.ambiguous} reroll={c.has_reroll}"
        )


def make_synthetic_screen(store, augment_ids: list[int], *, width: int = 1920, height: int = 1080,
                          scale: float = 1.0, draw_text: bool = True,
                          reroll_buttons: Optional[list[bool]] = None) -> np.ndarray:
    """Render a fake augment-pick screen following the site's geometry
    (cards 200 x 338 units, icon 107 units above the name, 3-4 cards per row).

    Used by `--selftest` and the unit tests; not needed during normal play.
    """
    sprite_img = Image.open(store.sprite_path).convert("RGB")
    img = Image.new("RGB", (width, height), (12, 16, 28))
    draw = ImageDraw.Draw(img)
    unit = height / REF_HEIGHT
    n = len(augment_ids)
    step = 236.4 if n == 3 else 236.4
    cx_row = width / 2.0
    cy = height * 0.57
    font = None
    fp = find_korean_font()
    if draw_text and fp:
        font = ImageFont.truetype(fp, max(8, int(round(NAME_FONT_PX * scale * unit))))
    half_w = CARD_HALF_W * scale * unit
    half_h = CARD_HALF_H * scale * unit
    for i, aid in enumerate(augment_ids):
        cx = cx_row + (i - (n - 1) / 2.0) * step * scale * unit
        # card body (dark body, bright border like the in-game card)
        draw.rounded_rectangle(
            [cx - half_w, cy - half_h, cx + half_w, cy + half_h],
            radius=int(18 * unit), fill=(12, 16, 32), outline=(245, 245, 250), width=max(2, int(round(4 * unit))),
        )
        # icon art
        cell = store.sprite_cell[int(aid)]
        art = int(round(ICON_ART_REF * scale * unit))
        icon = crop_sprite_cell(sprite_img, cell).resize((art, art), Image.BILINEAR)
        mask = Image.new("L", (art, art), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, art - 1, art - 1], radius=max(2, int(12 * unit)), fill=255)
        ix = int(round(cx - art / 2.0))
        iy = int(round(cy - ICON_CENTER_ABOVE_NAME * scale * unit - art / 2.0))
        img.paste(icon, (ix, iy), mask)
        # name text
        if font is not None:
            name = store.augment_name(int(aid))
            draw.text((cx, cy - 5.5 * scale * unit), name, fill=(232, 232, 238), font=font, anchor="mm")
        # reroll button below the card (red-ish badge → detect_reroll_buttons sees it)
        if reroll_buttons is not None and i < len(reroll_buttons) and reroll_buttons[i]:
            by = cy - ICON_CENTER_ABOVE_NAME * scale * unit + REROLL_BOX_DY * scale * unit
            bw = REROLL_BOX_W * scale * unit / 2.0
            bh = REROLL_BOX_H * scale * unit / 2.0
            draw.rounded_rectangle(
                [cx - bw, by - bh, cx + bw, by + bh],
                radius=max(2, int(4 * unit)), fill=(226, 72, 72),
            )
        # description lines (visual noise like the real card)
        if draw_text and fp:
            small = ImageFont.truetype(fp, max(7, int(round(9.0 * scale * unit))))
            text = store.augment(int(aid)).get("text", "") or "증강 설명 텍스트"
            draw.text((cx, cy + 50.0 * scale * unit), text[:24], fill=(86, 92, 106), font=small, anchor="mm")
            draw.text((cx, cy + 66.0 * scale * unit), text[24:48], fill=(86, 92, 106), font=small, anchor="mm")
    return np.asarray(img)


def _selftest() -> int:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from engine import DataStore

    store = DataStore.load()
    bank = IconBank.from_store(store)
    matcher = TextMatcher(store)
    all_listed = [int(a["id"]) for a in store.listed_augments]

    unique = [aid for aid in all_listed if len(store.cell_augments.get(store.sprite_cell[aid], [])) == 1][:3]
    arr = make_synthetic_screen(store, unique)
    det = detect_cards(arr, bank, text_matcher=matcher, all_listed_ids=all_listed)
    print("== unique-icon cards ==")
    _print_detection(det, store)
    ok1 = det is not None and det.ids() == unique

    # a shared-icon augment (disambiguated by the optional text matcher)
    shared = None
    for a in store.listed_augments:
        cell = store.sprite_cell[int(a["id"])]
        if len(store.cell_augments.get(cell, [])) > 1:
            shared = int(a["id"])
            break
    arr2 = make_synthetic_screen(store, [shared, unique[0], unique[1]])
    det2 = detect_cards(arr2, bank, text_matcher=matcher, all_listed_ids=all_listed)
    print("== shared-icon card (text matcher) ==")
    _print_detection(det2, store)
    ok2 = det2 is not None and det2.ids()[0] == shared if matcher.enabled else True
    print("selftest:", "OK" if (ok1 and ok2) else "FAILED")
    return 0 if (ok1 and ok2) else 1


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="ARAM: Mayhem 화면 인식 테스트")
    p.add_argument("--selftest", action="store_true", help="합성 화면으로 인식 자가 테스트")
    p.add_argument("--capture", metavar="OUT.png", help="현재 모니터를 캡처해서 저장하고 인식")
    p.add_argument("--detect", metavar="IN.png", help="저장된 이미지에서 카드 인식")
    p.add_argument("--monitor", type=int, default=1, help="mss 모니터 번호 (기본 1=주 모니터)")
    p.add_argument("--roi", nargs=4, type=int, metavar=("X", "Y", "W", "H"))
    p.add_argument("--no-text", action="store_true", help="이름 글자 매칭 끄기 (아이콘만)")
    p.add_argument("--no-ocr", action="store_true", help="Windows 내장 OCR 끄기 (아이콘+템플릿만)")
    args = p.parse_args(argv)

    if args.selftest:
        return _selftest()

    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from engine import DataStore

    store = DataStore.load()
    bank = IconBank.from_store(store)
    matcher = None if args.no_text else TextMatcher(store)
    all_listed = [int(a["id"]) for a in store.listed_augments]
    names = [(int(a["id"]), str(a.get("name", ""))) for a in store.listed_augments]
    ocr = None if (args.no_text or args.no_ocr) else win_ocr.WinOcrEngine()
    if not args.no_text and not args.no_ocr:
        print("OCR:", ocr.status_reason())
    roi = tuple(args.roi) if args.roi else None

    if args.capture:
        grabber = ScreenGrabber(args.monitor, roi)
        arr = grabber.grab()
        Image.fromarray(arr).save(args.capture)
        print("saved", args.capture, arr.shape)
        det = detect_cards(
            arr, bank, text_matcher=matcher, all_listed_ids=all_listed,
            ocr_engine=ocr, augment_names=names, roi=roi,
        )
        _print_detection(det, store)
        return 0

    if args.detect:
        arr = np.asarray(Image.open(args.detect).convert("RGB"))
        det = detect_cards(
            arr, bank, text_matcher=matcher, all_listed_ids=all_listed,
            ocr_engine=ocr, augment_names=names, roi=roi,
        )
        _print_detection(det, store)
        return 0

    p.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
