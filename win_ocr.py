# -*- coding: utf-8 -*-
"""Windows built-in OCR (Windows.Media.Ocr) name recognizer for ARAM: Mayhem.

Primary augment-name recognizer:
  * Uses the OCR language pack already installed in Windows 10/11 through the
    `winrt` Python projection (no downloaded ML model, no external service).
  * Only the 3-4 small card-name crops are recognised per frame (never the
    whole screen), reusing one `OcrEngine` singleton.
  * When `winrt` is missing or the Korean OCR language pack isn't installed,
    `is_available()` returns False with a human-readable `status_reason()` and
    `vision.py` falls back to icon (+ name-template) matching.

Optional dependencies (installed on Windows only, see requirements.txt):
  winrt-Windows.Media.Ocr, winrt-Windows.Graphics.Imaging,
  winrt-Windows.Storage.Streams, winrt-Windows.Globalization
"""
from __future__ import annotations

import asyncio
import io
import re
import sys
import unicodedata
from difflib import SequenceMatcher
from types import SimpleNamespace
from typing import Any, Iterable, Optional

import numpy as np
from PIL import Image, ImageFilter, ImageOps

# Bonus added to a candidate that shares the icon sprite cell of the card.
ICON_BONUS = 0.15
# Minimum name similarity accepted by `match_augment_name`.
DEFAULT_MIN_SCORE = 0.52
# Per-crop OCR call timeout (seconds): a hung WinRT call must never freeze the
# capture thread; the crop just returns "" and the icon/text fallback runs.
RECOGNIZE_TIMEOUT_SEC = 2.0

KOREAN_LANG = "ko"
KOREAN_OCR_HINT = (
    "Windows 설정 > 시간 및 언어 > 언어 및 지역 > 한국어 > 옵션 > "
    "광학 문자 인식(OCR) 설치"
)

# Keep Hangul syllables, ASCII letters and digits; drop spaces/punctuation
# (·, :, !, ?, quotes, commas, newlines ...) that OCR may add or miss.
_NON_WORD_RE = re.compile(r"[^0-9a-z\uac00-\ud7a3]+")
# Glyphs OCR regularly swaps inside Latin/digit fragments (RISE → R1SE, 0 ↔ O,
# I ↔ l). Folding both the OCR text and the candidate name keeps them equal.
_CONFUSABLE_TRANS = str.maketrans({"0": "o", "1": "l", "i": "l", "|": "l"})


def _hangul_jamo(norm: str) -> str:
    """Split Hangul syllables into conjoining jamo (NFD) for finer comparison."""
    return unicodedata.normalize("NFD", norm)


def normalize_name(text: str) -> str:
    """Normalise a Korean/English augment name for tolerant comparison."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", str(text)).lower().translate(_CONFUSABLE_TRANS)
    return _NON_WORD_RE.sub("", s)


def name_similarity(norm_text: str, norm_name: str) -> float:
    """Similarity 0..1 between two already-normalised names.

    Combines syllable-level SequenceMatcher with a Hangul jamo-level ratio so
    one misread syllable (어↔여, a dropped 받침) still scores high instead of
    counting as a completely different character, plus substring containment
    for truncated OCR text.
    """
    if not norm_text or not norm_name:
        return 0.0
    if norm_text == norm_name:
        return 1.0
    syl_ratio = SequenceMatcher(None, norm_text, norm_name).ratio()
    jamo_ratio = SequenceMatcher(None, _hangul_jamo(norm_text), _hangul_jamo(norm_name)).ratio()
    ratio = max(syl_ratio, 0.5 * syl_ratio + 0.5 * jamo_ratio)
    if norm_text in norm_name or norm_name in norm_text:
        short, long = sorted((len(norm_text), len(norm_name)))
        # Substring containment: strong signal, scaled by how much of the
        # longer name the shorter one covers.
        contain = 0.72 + 0.26 * (short / float(long))
        ratio = max(ratio, contain)
    return float(ratio)


def _normalized_candidates(candidates: Any) -> list[tuple[int, str]]:
    if isinstance(candidates, dict):
        items: Iterable = candidates.items()
    else:
        items = candidates or []
    out: list[tuple[int, str]] = []
    for item in items:
        try:
            aid = int(item[0])
            norm = normalize_name(str(item[1] or ""))
        except Exception:
            continue
        if norm:
            out.append((aid, norm))
    return out


def match_augment_name(
    text: str,
    candidates: list[tuple[int, str]],
    icon_candidates: Optional[Iterable[int]] = None,
    min_score: float = DEFAULT_MIN_SCORE,
) -> Optional[tuple[int, float, float]]:
    """Match OCR text against augment names.

    Returns `(augment_id, best_score, margin)` or None when no candidate
    reaches `min_score`.  `best_score` is capped at 1.0 for display; `margin`
    (best - second best) is computed on the raw score including the icon
    candidate bonus so equally-good mentions of shared-icon augments stay
    distinguishable.
    """
    norm_text = normalize_name(text)
    if len(norm_text) < 2:
        return None
    cands = _normalized_candidates(candidates)
    if not cands:
        return None
    icon_set: set[int] = set()
    for x in icon_candidates or ():
        try:
            icon_set.add(int(x))
        except Exception:
            pass

    scored: list[tuple[float, int]] = []
    for aid, norm_name in cands:
        base = name_similarity(norm_text, norm_name)
        if base <= 0.0:
            continue
        raw = base + (ICON_BONUS if aid in icon_set else 0.0)
        scored.append((raw, aid))
    if not scored:
        return None
    scored.sort(key=lambda t: (-t[0], t[1]))
    best_raw, best_id = scored[0]
    second_raw = scored[1][0] if len(scored) > 1 else 0.0
    best_score = min(1.0, float(best_raw))
    if best_score < float(min_score):
        return None
    margin = max(0.0, float(best_raw - second_raw))
    return int(best_id), best_score, margin


def match_tooltip_text(
    text: str,
    candidates: Any,
    min_score: float = 0.60,
    min_margin: float = 0.05,
) -> Optional[tuple[int, float, float]]:
    """Match the OCR text of a Tab-hold augment tooltip against augment names.

    The in-game tooltip shows the augment **name** on its first line followed
    by a longer description.  Unlike card names, a description line can
    contain an augment name inside a long sentence, so lines much longer than
    a name are ignored (`name_similarity` rewards substring containment).

    Returns `(augment_id, score, margin)` for the best matching line, or None
    when nothing reaches `min_score` / `min_margin`.
    """
    lines = [ln.strip() for ln in re.split(r"[\r\n]+", str(text or "")) if ln.strip()]
    cands = _normalized_candidates(candidates)
    if not lines or not cands:
        return None

    best_overall: Optional[tuple[int, float, float]] = None
    for ln in lines:
        norm_line = normalize_name(ln)
        if len(norm_line) < 2:
            continue
        scored: list[tuple[float, int]] = []
        for aid, norm_name in cands:
            # Skip description-length lines: a tooltip name is short.
            if len(norm_line) > len(norm_name) + 8:
                continue
            sim = name_similarity(norm_line, norm_name)
            if sim > 0.0:
                scored.append((sim, aid))
        if not scored:
            continue
        scored.sort(key=lambda t: (-t[0], t[1]))
        best_raw, best_id = scored[0]
        second_raw = scored[1][0] if len(scored) > 1 else 0.0
        score = min(1.0, float(best_raw))
        margin = max(0.0, float(best_raw - second_raw))
        if score < float(min_score) or margin < float(min_margin):
            continue
        if best_overall is None or score > best_overall[1]:
            best_overall = (int(best_id), score, margin)
    return best_overall


class TooltipAugmentWatcher:
    """Consecutive-frame confirmation for Tab-hold tooltip OCR (§5).

    Only feed this while Tab is held.  The same augment id must be matched in
    `min_confirm` consecutive frames before it is reported (anti-false-positive)
    and each augment is reported once until `reset()` is called or another
    augment takes over.  Augments already in `already_picked` are ignored.
    """

    def __init__(self, min_confirm: int = 2, min_score: float = 0.60, min_margin: float = 0.05):
        self.min_confirm = max(1, int(min_confirm))
        self.min_score = float(min_score)
        self.min_margin = float(min_margin)
        self._last_id: Optional[int] = None
        self._streak = 0
        self._reported: set[int] = set()

    def reset(self) -> None:
        self._last_id = None
        self._streak = 0

    def reset_all(self) -> None:
        self.reset()
        self._reported.clear()

    @property
    def streak(self) -> int:
        return self._streak

    def update(
        self,
        text: str,
        candidates: Any,
        already_picked: Iterable[int] = (),
    ) -> Optional[int]:
        picked = set()
        for p in already_picked or ():
            try:
                picked.add(int(p))
            except (TypeError, ValueError):
                continue
        res = match_tooltip_text(
            text, candidates, min_score=self.min_score, min_margin=self.min_margin,
        )
        if res is None:
            self.reset()
            return None
        aid = int(res[0])
        if aid in picked or aid in self._reported:
            self.reset()
            return None
        if aid == self._last_id:
            self._streak += 1
        else:
            self._last_id = aid
            self._streak = 1
        if self._streak >= self.min_confirm:
            self._reported.add(aid)
            return aid
        return None


# ---------------------------------------------------------------------------
# Crop preprocessing for League augment card titles
# ---------------------------------------------------------------------------


def preprocess_name_crop(crop_rgb: np.ndarray) -> Image.Image:
    """Turn a small card-name crop into a crisp dark-on-white OCR image.

    League card titles are bright text on a dark navy card body.  The crop is
    converted to grayscale, the text polarity is detected automatically, the
    local background is removed (handles gradients / card artwork), contrast
    is stretched so the glyphs become dark on white, and the image is gently
    upscaled (2x-3x) with a white border so Windows OCR reads Hangul sharply.
    """
    if crop_rgb is None:
        raise ValueError("empty crop")
    arr = np.asarray(crop_rgb)
    if arr.ndim == 2:
        gray_img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="L")
    elif arr.ndim == 3 and arr.shape[2] >= 3:
        rgb = arr[:, :, :3]
        if rgb.dtype != np.uint8:
            rgb = np.clip(rgb, 0, 255).astype(np.uint8)
        gray_img = Image.fromarray(rgb, mode="RGB").convert("L")
    else:
        raise ValueError("crop must be HxW or HxWx3")
    w, h = gray_img.size
    if w < 2 or h < 2:
        raise ValueError("crop too small")

    gray = np.asarray(gray_img, dtype=np.float32)
    # Polarity: compare the bright tail against the dark tail around median.
    p_lo, p_mid, p_hi = np.percentile(gray, [1.0, 50.0, 99.0])
    light_text = float(p_hi - p_mid) >= float(p_mid - p_lo)

    # Local background (Gaussian blur much wider than a glyph stroke).
    radius = max(3.0, min(w, h) / 6.0)
    bg_img = gray_img.filter(ImageFilter.GaussianBlur(radius=radius))
    bg = np.asarray(bg_img, dtype=np.float32)
    ink = (gray - bg) if light_text else (bg - gray)

    hi = float(np.percentile(ink, 99.5))
    if hi < 8.0:
        hi = max(8.0, float(ink.max()))
    lo = hi * 0.12
    v = np.clip((ink - lo) / max(1e-6, hi - lo), 0.0, 1.0)
    out = (255.0 * (1.0 - v)).astype(np.uint8)        # dark glyphs on white
    img = Image.fromarray(out, mode="L")

    scale = 3.0 if h < 48 else 2.0
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))
    img = img.resize((new_w, new_h), Image.BICUBIC)
    pad = max(10, int(round(new_h * 0.08)))
    img = ImageOps.expand(img, border=pad, fill=255)
    return img


# ---------------------------------------------------------------------------
# WinRT loading
# ---------------------------------------------------------------------------


def _load_winrt_api() -> SimpleNamespace:
    """Import the WinRT namespaces needed for OCR.

    Imports are done lazily so the module stays importable on Linux / macOS
    and when the `winrt-Windows.*` packages are not installed.
    """
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapDecoder, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    return SimpleNamespace(
        Language=Language,
        BitmapDecoder=BitmapDecoder,
        BitmapPixelFormat=BitmapPixelFormat,
        SoftwareBitmap=SoftwareBitmap,
        OcrEngine=OcrEngine,
        DataWriter=DataWriter,
        InMemoryRandomAccessStream=InMemoryRandomAccessStream,
    )


def _ocr_result_text(result: Any) -> str:
    if result is None:
        return ""
    text = getattr(result, "text", None)
    if text:
        return str(text).strip()
    lines = getattr(result, "lines", None) or []
    parts = [str(getattr(line, "text", "") or "") for line in lines]
    return "\n".join(p for p in parts if p).strip()


class WinOcrEngine:
    """Singleton wrapper around `Windows.Media.Ocr.OcrEngine` (Korean).

    `is_available()` is False on non-Windows systems, when the `winrt` packages
    are not installed, or when the Korean OCR language pack is missing;
    `status_reason()` explains why in plain Korean.
    """

    def __init__(self, lang: str = KOREAN_LANG, api: Any = None):
        self.lang = str(lang or KOREAN_LANG)
        self._api = None
        self._engine: Any = None
        self._reason = ""
        self._loop: Optional[asyncio.AbstractEventLoop] = None

        if api is None and not sys.platform.startswith("win"):
            self._reason = "Windows에서만 사용할 수 있는 내장 OCR입니다"
            return
        if api is None:
            try:
                api = _load_winrt_api()
            except ImportError:
                self._reason = "winrt OCR 패키지가 없습니다 (pip install -r requirements.txt)"
                return
            except Exception as e:  # pragma: no cover - depends on Windows env
                self._reason = f"Windows OCR 모듈 로드 실패: {e}"
                return
        self._api = api
        self._init_engine()

    def _init_engine(self) -> None:
        api = self._api
        try:
            language = api.Language(self.lang)
            try:
                supported = bool(api.OcrEngine.is_language_supported(language))
            except Exception:
                supported = False
            if not supported:
                self._reason = f"Windows 한국어 OCR 언어 팩이 없습니다 — {KOREAN_OCR_HINT}"
                return
            engine = api.OcrEngine.try_create_from_language(language)
            if engine is None:
                engine = api.OcrEngine.try_create_from_user_profile_languages()
            if engine is None:
                self._reason = f"Windows OCR 엔진을 만들 수 없습니다 — {KOREAN_OCR_HINT}"
                return
            self._engine = engine
            self._reason = ""
        except Exception as e:  # pragma: no cover - depends on Windows env
            self._engine = None
            self._reason = f"Windows OCR 초기화 실패: {e}"

    # -- status -------------------------------------------------------------
    def is_available(self) -> bool:
        return self._engine is not None

    def status_reason(self) -> str:
        if self._engine is not None:
            return "Windows 내장 OCR 사용 가능 (한국어)"
        return self._reason or "Windows OCR을 사용할 수 없습니다"

    # -- recognition --------------------------------------------------------
    def recognize_name_crops(self, crops_rgb: list[np.ndarray]) -> list[str]:
        """Recognise a batch of card-name crops (RGB arrays) -> texts.

        Always returns a list with the same length as the input; any crop that
        cannot be processed yields "".  Never raises.
        """
        n = len(crops_rgb) if crops_rgb is not None else 0
        if self._engine is None or n == 0:
            return [""] * n
        images: list[Optional[Image.Image]] = []
        for crop in crops_rgb:
            try:
                images.append(preprocess_name_crop(crop))
            except Exception:
                images.append(None)
        try:
            texts = self._run(self._recognize_all(images))
        except Exception:
            return [""] * n
        if not isinstance(texts, list) or len(texts) != n:
            return [""] * n
        return [str(t or "") for t in texts]

    def recognize_tooltip(self, crop_rgb: np.ndarray) -> str:
        """Recognise one tooltip crop (RGB array around the cursor) -> raw text.

        Returns "" when the engine is unavailable or the crop cannot be read.
        Never raises.
        """
        if self._engine is None or crop_rgb is None:
            return ""
        try:
            texts = self.recognize_name_crops([crop_rgb])
        except Exception:
            return ""
        return str(texts[0] or "") if texts else ""

    async def _recognize_all(self, images: list[Optional[Image.Image]]) -> list[str]:
        """Recognise all crops concurrently (3-4 small name crops).

        Previously the crops were awaited one after another, so 3 cards cost
        3x the OCR latency and a slow/hanging call blocked the rest until its
        2 s timeout. `asyncio.gather` keeps the input order and isolates each
        crop's own error/timeout to an empty string.
        """
        timeout = float(RECOGNIZE_TIMEOUT_SEC or 0.0)

        async def _one(img: Optional[Image.Image]) -> str:
            if img is None:
                return ""
            try:
                bitmap = await self._software_bitmap(img)

                async def _call(bm=bitmap):
                    return await self._engine.recognize_async(bm)

                if timeout > 0:
                    result = await asyncio.wait_for(_call(), timeout=timeout)
                else:
                    result = await _call()
                return _ocr_result_text(result)
            except Exception:
                return ""

        if not images:
            return []
        return list(await asyncio.gather(*(_one(img) for img in images)))

    async def _software_bitmap(self, img: Image.Image) -> Any:
        api = self._api
        rgba = img.convert("RGBA")
        try:
            # Fast path: copy raw RGBA pixels straight into a SoftwareBitmap.
            writer = api.DataWriter()
            writer.write_bytes(rgba.tobytes())
            buf = writer.detach_buffer()
            return api.SoftwareBitmap.create_copy_from_buffer(
                buf, api.BitmapPixelFormat.RGBA8, rgba.width, rgba.height
            )
        except Exception:
            pass
        # Fallback: PNG bytes -> in-memory stream -> BitmapDecoder.
        bio = io.BytesIO()
        img.save(bio, format="PNG")
        writer = api.DataWriter()
        writer.write_bytes(bio.getvalue())
        stream = api.InMemoryRandomAccessStream()
        await stream.write_async(writer.detach_buffer())
        stream.seek(0)
        decoder = await api.BitmapDecoder.create_async(stream)
        return await decoder.get_software_bitmap_async()

    def _run(self, coro: Any) -> Any:
        loop = self._loop
        if loop is None or loop.is_closed():
            loop = asyncio.new_event_loop()
            self._loop = loop
        try:
            asyncio.set_event_loop(loop)
        except Exception:
            pass
        return loop.run_until_complete(coro)

    def close(self) -> None:
        if self._loop is not None:
            try:
                self._loop.close()
            except Exception:
                pass
            self._loop = None
        self._engine = None
