# -*- coding: utf-8 -*-
"""Unit tests for win_ocr.py (Windows built-in OCR wrapper) and its
integration with vision.detect_cards.

WinRT itself only runs on Windows, so the WinRT calls are exercised through a
small fake API object; preprocessing, fuzzy name matching and the vision
integration run for real.

Run with:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import engine  # noqa: E402
import vision  # noqa: E402
import win_ocr  # noqa: E402

DATA_PATH = ROOT / "data" / "mayhem_data.json"

_FONT_PATHS = [
    vision.find_korean_font(),
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJKkr-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Regular.ttf",
    "/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Bold.ttf",
    "C:/Windows/Fonts/malgun.ttf",
]


def _korean_font(px: int):
    for p in _FONT_PATHS:
        if p and Path(p).exists():
            try:
                return ImageFont.truetype(p, px)
            except Exception:
                continue
    return None


def _text_crop(text: str, bg=(14, 20, 42), fg=(236, 238, 244), size=(280, 80), px=26) -> np.ndarray:
    img = Image.new("RGB", size, bg)
    font = _korean_font(px)
    if font is None:
        raise unittest.SkipTest("no Korean font available to render the test crop")
    ImageDraw.Draw(img).text((size[0] / 2.0, size[1] / 2.0), text, fill=fg, font=font, anchor="mm")
    return np.asarray(img)


# ---------------------------------------------------------------------------
# Preprocessing
# ---------------------------------------------------------------------------


class PreprocessTests(unittest.TestCase):
    def assert_dark_on_white(self, out: Image.Image, src_w: int, src_h: int):
        self.assertIsInstance(out, Image.Image)
        self.assertEqual(out.mode, "L")
        # upscaled 2x-3x + white padding border
        self.assertGreater(out.width, src_w * 2)
        self.assertGreater(out.height, src_h * 2)
        arr = np.asarray(out)
        border = np.concatenate([arr[0, :], arr[-1, :], arr[:, 0], arr[:, -1]])
        self.assertGreaterEqual(float(border.mean()), 250.0)
        # background became white, glyphs became dark
        self.assertGreaterEqual(float(np.median(arr)), 240.0)
        self.assertLessEqual(int(arr.min()), 40)
        dark_frac = float((arr < 128).mean())
        self.assertGreater(dark_frac, 0.005)
        self.assertLess(dark_frac, 0.35)

    def test_light_text_on_dark_is_inverted_and_upscaled(self):
        crop = _text_crop("가속 추구")
        out = win_ocr.preprocess_name_crop(crop)
        self.assert_dark_on_white(out, crop.shape[1], crop.shape[0])

    def test_dark_text_on_light_also_becomes_dark_on_white(self):
        crop = _text_crop("가속 추구", bg=(242, 242, 240), fg=(22, 22, 26))
        out = win_ocr.preprocess_name_crop(crop)
        self.assert_dark_on_white(out, crop.shape[1], crop.shape[0])

    def test_two_line_name_crop(self):
        crop = _text_crop("업그레이드: 죽음불꽃\n손아귀", size=(300, 110), px=24)
        out = win_ocr.preprocess_name_crop(crop)
        self.assert_dark_on_white(out, crop.shape[1], crop.shape[0])

    def test_accepts_grayscale_and_rejects_bad_input(self):
        crop = _text_crop("전환: 골드")
        gray = np.asarray(Image.fromarray(crop).convert("L"))
        out = win_ocr.preprocess_name_crop(gray)
        self.assert_dark_on_white(out, crop.shape[1], crop.shape[0])
        with self.assertRaises(ValueError):
            win_ocr.preprocess_name_crop(None)
        with self.assertRaises(ValueError):
            win_ocr.preprocess_name_crop(np.zeros((1, 1, 3), dtype=np.uint8))


# ---------------------------------------------------------------------------
# Fuzzy name matching
# ---------------------------------------------------------------------------


@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class MatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = engine.DataStore.load()
        cls.candidates = [(int(a["id"]), a.get("name", "")) for a in cls.store.listed_augments]
        cls.by_name = {a.get("name", ""): int(a["id"]) for a in cls.store.listed_augments}

    def test_exact_match_and_whitespace_punctuation_tolerance(self):
        cid = self.by_name["전환: 골드"]
        for text in ("전환: 골드", "전환골드", "전환 골드!", "  전환 : 골드  "):
            res = win_ocr.match_augment_name(text, self.candidates)
            self.assertIsNotNone(res, text)
            aid, score, margin = res
            self.assertEqual(aid, cid, text)
            self.assertGreaterEqual(score, 0.99)
            self.assertGreater(margin, 0.1)

        cid2 = self.by_name["떴다, 징크스"]
        res2 = win_ocr.match_augment_name("떴다 징크스", self.candidates)
        self.assertIsNotNone(res2)
        self.assertEqual(res2[0], cid2)

    def test_dict_candidates_supported(self):
        name = "빵과 버터"
        if name not in self.by_name:
            self.skipTest("augment data changed")
        d = {self.by_name[name]: name, 1: "빵과 잼"}
        res = win_ocr.match_augment_name(name, d)
        self.assertIsNotNone(res)
        self.assertEqual(res[0], self.by_name[name])

    def test_one_char_ocr_typo_recovery(self):
        target_name = "가속 추구"
        if target_name not in self.by_name:
            target_name = self.store.listed_augments[0]["name"]
        target = self.by_name[target_name]
        # drop the space + 1-syllable OCR substitution (구 -> 궁)
        typo = target_name.replace(" ", "")[:-1] + "궁"
        res = win_ocr.match_augment_name(typo, self.candidates)
        self.assertIsNotNone(res, typo)
        aid, score, _ = res
        self.assertEqual(aid, target)
        self.assertGreaterEqual(score, win_ocr.DEFAULT_MIN_SCORE)

    def test_icon_candidate_bonus_breaks_tie(self):
        # same normalised length (4) -> "빵과" gives identical base similarity
        cands = [(1, "빵과 버터"), (2, "빵과 치즈"), (3, "빵과 케익")]
        plain = win_ocr.match_augment_name("빵과", cands)
        self.assertIsNotNone(plain)
        self.assertAlmostEqual(plain[2], 0.0, delta=1e-6)
        with_icon = win_ocr.match_augment_name("빵과", cands, icon_candidates=[2])
        self.assertIsNotNone(with_icon)
        aid, score, margin = with_icon
        self.assertEqual(aid, 2)
        self.assertAlmostEqual(margin, win_ocr.ICON_BONUS, delta=0.02)
        self.assertLessEqual(score, 1.0)

    def test_shared_icon_cell_disambiguation_with_real_data(self):
        cell = None
        for c, ids in self.store.cell_augments.items():
            names = [self.store.augment_name(i) for i in ids]
            if "빵과 잼" in names and "빵과 버터" in names:
                cell = c
                break
        if cell is None:
            self.skipTest("shared 빵과 cell not present in this data patch")
        ids = list(self.store.cell_augments[cell])
        target = self.by_name["빵과 잼"]
        res = win_ocr.match_augment_name("빵과 잼", self.candidates, icon_candidates=ids)
        self.assertIsNotNone(res)
        self.assertEqual(res[0], target)
        self.assertGreater(res[2], 0.2)

    def test_low_score_and_empty_text_rejected(self):
        self.assertIsNone(win_ocr.match_augment_name("완전히 무관한 문장입니다", self.candidates))
        self.assertIsNone(win_ocr.match_augment_name("!!! ???", self.candidates))
        self.assertIsNone(win_ocr.match_augment_name("달", self.candidates))
        self.assertIsNone(win_ocr.match_augment_name("", self.candidates))
        # min_score threshold is honoured
        self.assertIsNone(win_ocr.match_augment_name("가속 추궁", self.candidates, min_score=0.999))

    def test_jamo_level_typo_and_short_name_recovery(self):
        # 어↔여 vowel error and a dropped 받침 are one-jamo errors: syllable-level
        # similarity alone rejects short names, jamo similarity must recover them.
        if "돌진" in self.by_name:
            res = win_ocr.match_augment_name("돌징", self.candidates)
            self.assertIsNotNone(res, "2-syllable name with 1-jamo typo must match")
            self.assertEqual(res[0], self.by_name["돌진"])
        if "보강" in self.by_name:
            res = win_ocr.match_augment_name("보갓", self.candidates)
            self.assertIsNotNone(res)
            self.assertEqual(res[0], self.by_name["보강"])
        # 받침 탈락: final consonant lost
        target = "가속 추구" if "가속 추구" in self.by_name else None
        if target is not None:
            res = win_ocr.match_augment_name("가속 추궁", self.candidates)
            self.assertIsNotNone(res)
            self.assertEqual(res[0], self.by_name[target])
            res2 = win_ocr.match_augment_name("가속 추구", self.candidates)
            self.assertEqual(res2[0], self.by_name[target])

    def test_long_typod_title_still_matches(self):
        # longest augment name with a 1-syllable OCR substitution
        long_aug = max(self.store.listed_augments, key=lambda a: len(win_ocr.normalize_name(a["name"])))
        name = str(long_aug["name"])
        aid = int(long_aug["id"])
        typo = name[:-1] + "궁"
        res = win_ocr.match_augment_name(typo, self.candidates)
        self.assertIsNotNone(res, (name, typo))
        self.assertEqual(res[0], aid)
        self.assertGreaterEqual(res[1], win_ocr.DEFAULT_MIN_SCORE)

    def test_confusable_latin_digit_glyphs(self):
        if "RISE" not in self.by_name:
            self.skipTest("RISE augment not in this data patch")
        rid = self.by_name["RISE"]
        for text in ("RISE", "R1SE", "RI5E", "RlSE", "rlse"):
            res = win_ocr.match_augment_name(text, [(rid, "RISE"), (1, "다른 증강")])
            self.assertIsNotNone(res, text)
            self.assertEqual(res[0], rid, text)

    def test_bare_stat_anvil_words_stay_low_similarity(self):
        # anvil wording must not be pulled up by the jamo similarity into
        # looking like a real augment name (that would keep an anvil screen)
        for text in ("방어력", "강인함", "마나 재생", "체력", "관통력"):
            nt = win_ocr.normalize_name(text)
            best = max(win_ocr.name_similarity(nt, win_ocr.normalize_name(n)) for _, n in self.candidates)
            self.assertLess(best, vision.ANVIL_BARE_TEXT_SIM, (text, best))


# ---------------------------------------------------------------------------
# WinOcrEngine status / graceful fallback / fake WinRT API
# ---------------------------------------------------------------------------


class _FakeBuffer:
    def __init__(self, data: bytes):
        self.data = bytes(data)


class _FakeDataWriter:
    def __init__(self):
        self._buf = b""

    def write_bytes(self, b):
        self._buf += bytes(b)

    def detach_buffer(self):
        return _FakeBuffer(self._buf)


class _FakeStream:
    def __init__(self):
        self.buf = b""

    async def write_async(self, ibuf):
        await asyncio.sleep(0)
        self.buf = ibuf.data
        return len(self.buf)

    def seek(self, pos):
        return None


class _FakeResult:
    def __init__(self, text):
        self.text = text
        self.lines = []


def _make_fake_api(script, supported=("ko",), fail_copy=False, fail_decoder=False):
    calls = {"recognize": 0, "decoder": 0}

    class FakeLanguage:
        def __init__(self, code):
            self.code = code

    class FakePixelFormat:
        RGBA8 = "RGBA8"

    class FakeSoftwareBitmap:
        def __init__(self, buf, fmt, w, h):
            self.data = buf.data
            self.fmt = fmt
            self.width = w
            self.height = h

        @classmethod
        def create_copy_from_buffer(cls, buf, fmt, w, h):
            if fail_copy:
                raise RuntimeError("copy_from_buffer failed")
            return cls(buf, fmt, w, h)

    class FakeOcrEngine:
        def __init__(self, lang):
            self.lang = lang

        @staticmethod
        def is_language_supported(lang):
            return lang.code in supported

        @classmethod
        def try_create_from_language(cls, lang):
            return cls(lang) if cls.is_language_supported(lang) else None

        @classmethod
        def try_create_from_user_profile_languages(cls):
            for code in supported:
                return cls(code)
            return None

        async def recognize_async(self, bitmap):
            await asyncio.sleep(0)
            idx = calls["recognize"]
            calls["recognize"] += 1
            item = script[idx] if idx < len(script) else ""
            if isinstance(item, Exception):
                raise item
            return _FakeResult(item)

    class FakeDecoder:
        @classmethod
        async def create_async(cls, stream):
            await asyncio.sleep(0)
            if fail_decoder:
                raise RuntimeError("decoder failed")
            return cls()

        async def get_software_bitmap_async(self):
            await asyncio.sleep(0)
            calls["decoder"] += 1
            return FakeSoftwareBitmap(_FakeBuffer(b""), "BGRA8", 1, 1)

    api = SimpleNamespace(
        Language=FakeLanguage,
        BitmapDecoder=FakeDecoder,
        BitmapPixelFormat=FakePixelFormat,
        SoftwareBitmap=FakeSoftwareBitmap,
        OcrEngine=FakeOcrEngine,
        DataWriter=_FakeDataWriter,
        InMemoryRandomAccessStream=_FakeStream,
    )
    return api, calls


class WinOcrEngineTests(unittest.TestCase):
    def _crop(self):
        return _text_crop("가속 추구")

    def _engine(self, api=None):
        eng = win_ocr.WinOcrEngine(api=api)
        self.addCleanup(eng.close)
        return eng

    def test_unavailable_when_winrt_missing(self):
        with mock.patch.object(win_ocr.sys, "platform", "win32"), \
                mock.patch.object(win_ocr, "_load_winrt_api", side_effect=ImportError("no winrt")):
            eng = self._engine()
        self.assertFalse(eng.is_available())
        self.assertIn("winrt", eng.status_reason())
        self.assertEqual(eng.recognize_name_crops([self._crop(), self._crop()]), ["", ""])

    def test_unavailable_on_non_windows(self):
        if sys.platform.startswith("win"):
            self.skipTest("running on Windows")
        eng = self._engine()
        self.assertFalse(eng.is_available())
        self.assertIn("Windows", eng.status_reason())
        self.assertEqual(eng.recognize_name_crops([self._crop()]), [""])
        self.assertEqual(eng.recognize_name_crops([]), [])

    def test_unavailable_without_korean_language_pack(self):
        api, _ = _make_fake_api(["가속 추구"], supported=("en-US",))
        eng = self._engine(api=api)
        self.assertFalse(eng.is_available())
        self.assertIn("한국어", eng.status_reason())
        self.assertIn("설정", eng.status_reason())

    def test_recognize_batch_with_fake_winrt_api(self):
        script = ["가속 추구", "전환: 골드", ""]
        api, calls = _make_fake_api(script)
        eng = self._engine(api=api)
        self.assertTrue(eng.is_available())
        crops = [self._crop(), self._crop(), self._crop()]
        texts = eng.recognize_name_crops(crops)
        self.assertEqual(texts, script)
        self.assertEqual(calls["recognize"], 3)
        # engine singleton reused across calls
        texts2 = eng.recognize_name_crops([self._crop()])
        self.assertEqual(texts2, [""])
        self.assertEqual(calls["recognize"], 4)

    def test_per_crop_error_is_isolated(self):
        script = [RuntimeError("winrt hiccup"), "빵과 잼"]
        api, _ = _make_fake_api(script)
        eng = self._engine(api=api)
        texts = eng.recognize_name_crops([self._crop(), self._crop()])
        self.assertEqual(texts, ["", "빵과 잼"])

    def test_decoder_fallback_when_copy_from_buffer_fails(self):
        script = ["돌진", "흡수"]
        api, calls = _make_fake_api(script, fail_copy=True)
        eng = self._engine(api=api)
        texts = eng.recognize_name_crops([self._crop(), self._crop()])
        self.assertEqual(texts, script)
        self.assertEqual(calls["decoder"], 2)

    def test_failed_processing_never_raises(self):
        api, _ = _make_fake_api(["x"], fail_copy=True, fail_decoder=True)
        eng = self._engine(api=api)
        texts = eng.recognize_name_crops([self._crop()])
        self.assertEqual(texts, [""])

    def test_hanging_ocr_call_times_out_to_empty_text(self):
        api, _ = _make_fake_api(["지연"])

        async def slow_recognize(self, bitmap):
            await asyncio.sleep(0.5)
            return _FakeResult("지연")

        api.OcrEngine.recognize_async = slow_recognize
        eng = self._engine(api=api)
        with mock.patch.object(win_ocr, "RECOGNIZE_TIMEOUT_SEC", 0.05):
            texts = eng.recognize_name_crops([self._crop(), self._crop()])
        self.assertEqual(texts, ["", ""])
        # engine still usable afterwards
        self.assertTrue(eng.is_available())


# ---------------------------------------------------------------------------
# vision.detect_cards integration with a fake OCR engine
# ---------------------------------------------------------------------------


class _FakeOcrEngine:
    def __init__(self, texts, available=True):
        self.texts = list(texts)
        self.available = available
        self.crops = None

    def is_available(self):
        return self.available

    def recognize_name_crops(self, crops):
        self.crops = [np.asarray(c) for c in crops]
        return list(self.texts)


@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class VisionOcrIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = engine.DataStore.load()
        cls.bank = vision.IconBank.from_store(cls.store)
        cls.matcher = vision.TextMatcher(cls.store)
        cls.listed = [int(a["id"]) for a in cls.store.listed_augments]
        cls.names = [(int(a["id"]), a.get("name", "")) for a in cls.store.listed_augments]
        listed_set = set(cls.listed)
        cls.unique = [
            aid for aid in cls.listed if len(cls.store.cell_augments[cls.store.sprite_cell[aid]]) == 1
        ]
        cls.shared_groups = [
            [int(i) for i in ids]
            for ids in cls.store.cell_augments.values()
            if len(ids) > 1 and all(int(i) in listed_set for i in ids)
        ]

    def _shared_pair(self):
        # prefer a group where the second candidate differs from the default first
        for ids in sorted(self.shared_groups, key=len):
            if len(ids) >= 2:
                return ids, sorted(ids)[1]
        self.skipTest("no shared icon group in data")

    def test_ocr_resolves_shared_icon_and_falls_back_for_empty_text(self):
        ids, target = self._shared_pair()
        unique_ids = self.unique[:2]
        arr = vision.make_synthetic_screen(self.store, [target, unique_ids[0], unique_ids[1]])
        fake = _FakeOcrEngine([self.store.augment_name(target), "", ""])
        det = vision.detect_cards(
            arr, self.bank, text_matcher=None, all_listed_ids=self.listed,
            ocr_engine=fake, augment_names=self.names,
        )
        self.assertIsNotNone(det)
        self.assertEqual(det.count, 3)
        self.assertEqual(det.method, "win_ocr+icon")
        # only the 3 small name crops were sent to OCR (never the full frame)
        self.assertIsNotNone(fake.crops)
        self.assertEqual(len(fake.crops), 3)
        for crop in fake.crops:
            self.assertEqual(crop.ndim, 3)
            self.assertEqual(crop.shape[2], 3)
            self.assertEqual(crop.dtype, np.uint8)
            self.assertLess(crop.shape[1], arr.shape[1] // 2)
            self.assertLess(crop.shape[0], arr.shape[0] // 2)

        c0 = det.cards[0]
        self.assertEqual(c0.cell, self.store.sprite_cell[target])
        self.assertGreater(len(c0.candidates), 1)
        self.assertEqual(c0.augment_id, target)
        self.assertEqual(c0.method, "win_ocr")
        self.assertFalse(c0.ambiguous)
        self.assertGreaterEqual(c0.name_score, 0.9)
        self.assertGreater(c0.name_margin, 0.05)
        self.assertEqual(c0.ocr_text, self.store.augment_name(target))

        # OCR returned "" for the other cards -> existing icon matcher resolves them
        for card, uid in zip(det.cards[1:], unique_ids):
            self.assertEqual(card.augment_id, uid)
            self.assertFalse(card.ambiguous)
            self.assertNotEqual(card.method, "win_ocr")
            self.assertEqual(card.ocr_text, "")

    def test_ocr_resolves_first_shared_candidate_too(self):
        ids, _ = self._shared_pair()
        target = sorted(ids)[0]
        arr = vision.make_synthetic_screen(self.store, [target, self.unique[0], self.unique[1]])
        fake = _FakeOcrEngine([self.store.augment_name(target), "", ""])
        det = vision.detect_cards(
            arr, self.bank, text_matcher=None, ocr_engine=fake, augment_names=self.names,
            all_listed_ids=self.listed,
        )
        self.assertIsNotNone(det)
        self.assertEqual(det.cards[0].augment_id, target)
        self.assertEqual(det.cards[0].method, "win_ocr")
        self.assertFalse(det.cards[0].ambiguous)

    def test_empty_ocr_falls_back_to_text_matcher_same_as_without_ocr(self):
        ids, target = self._shared_pair()
        unique_ids = self.unique[:2]
        arr = vision.make_synthetic_screen(self.store, [target, unique_ids[0], unique_ids[1]])
        base = vision.detect_cards(
            arr, self.bank, text_matcher=self.matcher, all_listed_ids=self.listed,
        )
        fake = _FakeOcrEngine(["", "", ""])
        det = vision.detect_cards(
            arr, self.bank, text_matcher=self.matcher, all_listed_ids=self.listed,
            ocr_engine=fake, augment_names=self.names,
        )
        self.assertIsNotNone(base)
        self.assertIsNotNone(det)
        self.assertEqual(det.method, "win_ocr+icon")
        for a, b in zip(base.cards, det.cards):
            self.assertEqual(a.augment_id, b.augment_id)
            self.assertEqual(a.ambiguous, b.ambiguous)
            self.assertEqual(a.method, b.method)
            self.assertNotEqual(b.method, "win_ocr")

    def test_unavailable_ocr_engine_is_never_called(self):
        ids, target = self._shared_pair()
        arr = vision.make_synthetic_screen(self.store, [target, self.unique[0], self.unique[1]])
        base = vision.detect_cards(arr, self.bank, text_matcher=None, all_listed_ids=self.listed)
        fake = _FakeOcrEngine(["빵과 잼", "x", "y"], available=False)
        det = vision.detect_cards(
            arr, self.bank, text_matcher=None, all_listed_ids=self.listed,
            ocr_engine=fake, augment_names=self.names,
        )
        self.assertIsNone(fake.crops)
        self.assertIsNotNone(det)
        self.assertEqual(det.method, "icon")
        self.assertEqual([c.augment_id for c in det.cards], [c.augment_id for c in base.cards])
        self.assertTrue(det.cards[0].ambiguous)

    def test_strong_ocr_text_overrides_icon_cell_mismatch(self):
        arr = vision.make_synthetic_screen(self.store, self.unique[:3])
        other = self.unique[5]
        fake = _FakeOcrEngine([self.store.augment_name(other), "", ""])
        det = vision.detect_cards(
            arr, self.bank, text_matcher=None, all_listed_ids=self.listed,
            ocr_engine=fake, augment_names=self.names,
        )
        self.assertIsNotNone(det)
        c0 = det.cards[0]
        self.assertNotEqual(c0.cell, self.store.sprite_cell[other])
        self.assertEqual(c0.augment_id, other)
        self.assertEqual(c0.method, "win_ocr")
        self.assertFalse(c0.ambiguous)
        self.assertGreaterEqual(c0.name_score, 0.9)
        self.assertGreaterEqual(c0.name_margin, vision.OCR_OVERRIDE_MIN_MARGIN)

    def test_weak_or_ambiguous_ocr_text_keeps_icon_result(self):
        arr = vision.make_synthetic_screen(self.store, self.unique[:3])
        for text in ("완전히 무관한 문장입니다", ""):
            fake = _FakeOcrEngine([text, "", ""])
            det = vision.detect_cards(
                arr, self.bank, text_matcher=None, all_listed_ids=self.listed,
                ocr_engine=fake, augment_names=self.names,
            )
            self.assertIsNotNone(det)
            c0 = det.cards[0]
            self.assertEqual(c0.augment_id, self.unique[0])
            self.assertEqual(c0.method, "icon")
            self.assertFalse(c0.ambiguous)
            self.assertEqual(c0.ocr_text, text)

    def test_ocr_engine_exception_falls_back_to_icon_matching(self):
        class _BrokenOcr:
            def is_available(self):
                return True

            def recognize_name_crops(self, crops):
                raise RuntimeError("winrt broke")

        ids = self.unique[:3]
        arr = vision.make_synthetic_screen(self.store, ids)
        det = vision.detect_cards(
            arr, self.bank, text_matcher=None, all_listed_ids=self.listed,
            ocr_engine=_BrokenOcr(), augment_names=self.names,
        )
        self.assertIsNotNone(det)
        self.assertEqual(det.count, 3)
        self.assertEqual(det.ids(), ids)
        self.assertEqual(det.method, "icon")

    def test_ambiguous_partial_ocr_text_is_rejected_for_shared_icon(self):
        # find the 빵과 family (several augments starting with 빵과 on one cell)
        group = None
        for ids in self.shared_groups:
            names = [self.store.augment_name(i) for i in ids]
            if sum(1 for n in names if n.startswith("빵과")) >= 2:
                group = ids
                break
        if group is None:
            self.skipTest("빵과 family not present in this data patch")
        target = sorted(group)[0]
        arr = vision.make_synthetic_screen(self.store, [target, self.unique[0], self.unique[1]])
        fake = _FakeOcrEngine(["빵과", "", ""])
        det = vision.detect_cards(
            arr, self.bank, text_matcher=None, all_listed_ids=self.listed,
            ocr_engine=fake, augment_names=self.names,
        )
        self.assertIsNotNone(det)
        c0 = det.cards[0]
        # partial text matches several shared-icon candidates equally -> rejected
        self.assertIsNone(c0.augment_id)
        self.assertTrue(c0.ambiguous)
        self.assertNotEqual(c0.method, "win_ocr")


if __name__ == "__main__":
    unittest.main(verbosity=2)
