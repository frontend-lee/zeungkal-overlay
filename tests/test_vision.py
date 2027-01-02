# -*- coding: utf-8 -*-
"""Unit tests for vision.py using synthetic 16:9 screens drawn with the same
geometry the in-game card row uses (see vision.make_synthetic_screen).

Run with:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import engine  # noqa: E402
import vision  # noqa: E402
import win_ocr  # noqa: E402

DATA_PATH = ROOT / "data" / "mayhem_data.json"


@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class VisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = engine.DataStore.load()
        cls.bank = vision.IconBank.from_store(cls.store)
        cls.matcher = vision.TextMatcher(cls.store)
        cls.listed = [int(a["id"]) for a in cls.store.listed_augments]
        cls.unique = [
            aid for aid in cls.listed if len(cls.store.cell_augments[cls.store.sprite_cell[aid]]) == 1
        ]
        cls.shared = [
            aid for aid in cls.listed if len(cls.store.cell_augments[cls.store.sprite_cell[aid]]) > 1
        ]

    def detect(self, arr, **kw):
        return vision.detect_cards(arr, self.bank, text_matcher=self.matcher, all_listed_ids=self.listed, **kw)

    def test_icon_bank(self):
        b = self.bank
        self.assertEqual(len(b.cells), 197)
        self.assertEqual(b.matrix.shape, (197, vision.MATCH_VEC * vision.MATCH_VEC))
        norms = np.linalg.norm(b.matrix, axis=1)
        self.assertTrue(np.allclose(norms, 1.0, atol=1e-3))
        # cells map to listed augment ids
        for cell, ids in list(b.cell_to_ids.items())[:10]:
            self.assertTrue(all(isinstance(i, int) for i in ids))
            self.assertTrue(len(ids) >= 1)

    def test_detect_three_unique_cards(self):
        ids = self.unique[:3]
        arr = vision.make_synthetic_screen(self.store, ids, width=1920, height=1080)
        det = self.detect(arr)
        self.assertIsNotNone(det)
        self.assertEqual(det.count, 3)
        self.assertEqual(det.ids(), ids)
        self.assertEqual(det.row["count"], 3)
        # cards ordered left to right
        xs = [c.x for c in det.cards]
        self.assertEqual(xs, sorted(xs))
        for c in det.cards:
            self.assertGreater(c.icon_score, 0.8)
            self.assertFalse(c.ambiguous)

    def test_detect_four_cards(self):
        ids = self.unique[3:7]
        arr = vision.make_synthetic_screen(self.store, ids, width=1920, height=1080)
        det = self.detect(arr)
        self.assertIsNotNone(det)
        self.assertEqual(det.count, 4)
        self.assertEqual(det.ids(), ids)

    def test_detect_other_resolutions_and_scales(self):
        ids = self.unique[7:10]
        for (w, h, sc) in ((2560, 1440, 1.0), (1600, 900, 1.0), (1920, 1080, 0.85), (1920, 1080, 1.2)):
            arr = vision.make_synthetic_screen(self.store, ids, width=w, height=h, scale=sc)
            det = self.detect(arr)
            self.assertIsNotNone(det, f"{w}x{h} scale={sc}")
            self.assertEqual(det.ids(), ids, f"{w}x{h} scale={sc}")
            self.assertAlmostEqual(det.cards[0].scale, sc, delta=0.08)

    def test_roi(self):
        ids = self.unique[10:13]
        screen = vision.make_synthetic_screen(self.store, ids, width=1920, height=1080)
        # embed the screen into a bigger canvas and search only inside the ROI
        big = np.zeros((1400, 2400, 3), dtype=np.uint8)
        big[100:100 + 1080, 200:200 + 1920] = screen
        det = vision.detect_cards(
            big, self.bank, text_matcher=self.matcher, all_listed_ids=self.listed,
            roi=(200, 100, 1920, 1080), read_reroll_badge=False,
        )
        self.assertIsNotNone(det)
        self.assertEqual(det.ids(), ids)
        self.assertEqual(det.roi, (200, 100, 1920, 1080))

    def test_blank_screen_returns_none(self):
        arr = np.full((1080, 1920, 3), 20, dtype=np.uint8)
        self.assertIsNone(self.detect(arr))
        rng = np.random.default_rng(0)
        noise = rng.integers(0, 40, size=(1080, 1920, 3), dtype=np.uint8)
        self.assertIsNone(self.detect(noise))

    def test_shared_icon_disambiguation(self):
        aid = self.shared[0]
        ids = [aid, self.unique[0], self.unique[1]]
        arr = vision.make_synthetic_screen(self.store, ids, width=1920, height=1080)
        det = self.detect(arr)
        self.assertIsNotNone(det)
        self.assertEqual(det.cards[0].cell, self.store.sprite_cell[aid])
        self.assertGreater(len(det.cards[0].candidates), 1)
        if self.matcher.enabled:
            # the optional name-text matcher resolves the shared icon
            self.assertEqual(det.cards[0].augment_id, aid, det.cards[0].to_dict())
            self.assertEqual(det.ids(), ids)
        else:
            self.assertIsNone(det.cards[0].augment_id)
            self.assertTrue(det.cards[0].ambiguous)
        # icon-only mode keeps the shared card unresolved, unique ones resolved
        det_icon = vision.detect_cards(arr, self.bank, text_matcher=None)
        self.assertIsNotNone(det_icon)
        self.assertIsNone(det_icon.cards[0].augment_id)
        self.assertTrue(det_icon.cards[0].ambiguous)
        self.assertEqual(det_icon.ids()[1:], [self.unique[0], self.unique[1]])

    def test_resolve_detection(self):
        # craft a Detection with one ambiguous card sharing a cell
        cell = None
        for c, augs in self.store.cell_augments.items():
            if len(augs) > 1:
                # find a shared cell whose augments include >1 rarity to test the filter
                if len({self.store.rarity_of(a) for a in augs}) > 1:
                    cell = c
                    break
        if cell is None:
            self.skipTest("no shared cell with mixed rarities")
        augs = self.store.cell_augments[cell]
        card = vision.CardMatch(
            x=100, y=100, size=107, scale=1.0, cell=cell, icon_score=0.9, icon_margin=0.1,
            candidates=list(augs),
        )
        det = vision.Detection(cards=[card], method="icon", screen_size=(1920, 1080))
        rarities = sorted({self.store.rarity_of(a) for a in augs})
        ids, unresolved = vision.resolve_detection(self.store, det, rarity=rarities[0])
        expected = [a for a in augs if self.store.rarity_of(a) == rarities[0]]
        if len(expected) == 1:
            self.assertEqual(ids, expected)
            self.assertEqual(unresolved, [])
        else:
            self.assertEqual(ids, [expected[0]])
            self.assertEqual(len(unresolved), 1)
        # excluding picked narrows down too
        ids2, _ = vision.resolve_detection(self.store, det, rarity=None, picked=augs[:-1])
        self.assertEqual(ids2, [augs[-1]])

    def test_detection_dict_serialisable(self):
        ids = self.unique[:3]
        arr = vision.make_synthetic_screen(self.store, ids)
        det = self.detect(arr)
        d = det.to_dict()
        self.assertEqual(d["count"], 3)
        self.assertEqual(d["method"], "icon+text" if self.matcher.enabled else "icon")
        self.assertTrue(0.0 < d["confidence"] <= 1.0)

    def test_card_screen_rects_with_origin(self):
        """Detection carries global virtual-screen geometry for the overlay badges."""
        ids = self.unique[:3]
        arr = vision.make_synthetic_screen(self.store, ids, width=1920, height=1080)
        det = vision.detect_cards(
            arr, self.bank, text_matcher=self.matcher, all_listed_ids=self.listed, origin=(320, 40),
        )
        self.assertIsNotNone(det)
        self.assertEqual(det.origin, (320, 40))
        self.assertAlmostEqual(det.unit, 1080.0 / 720.0, delta=0.01)
        rects = det.card_rects()
        self.assertEqual(len(rects), 3)
        xs = [r["center_x"] for r in rects]
        self.assertEqual(xs, sorted(xs))
        # synthetic row is centred on the screen: local 960 + origin 320
        self.assertAlmostEqual(sum(xs) / 3.0, 320 + 960.0, delta=25.0)
        sc = det.cards[0].scale
        for r in rects:
            # synthetic card centre y = 0.57 * 1080 = 615.6 (+ origin 40)
            self.assertAlmostEqual(r["center_y"], 40 + 615.6, delta=16.0)
            self.assertAlmostEqual(r["width"], 200.0 * sc * 1.5, delta=8.0)
            self.assertAlmostEqual(r["height"], 338.0 * sc * 1.5, delta=12.0)
        # neighbouring card rects never overlap (spacing 236.4 units > card width 200)
        for a, b in zip(rects, rects[1:]):
            self.assertLessEqual(a["left"] + a["width"], b["left"] + 1.0)
        d = det.to_dict()
        self.assertEqual(d["origin"], [320, 40])
        self.assertIn("screen_rect", d["cards"][0])

    def test_card_screen_rects_include_roi_offset(self):
        ids = self.unique[10:13]
        screen = vision.make_synthetic_screen(self.store, ids, width=1920, height=1080)
        big = np.zeros((1400, 2400, 3), dtype=np.uint8)
        big[100:100 + 1080, 200:200 + 1920] = screen
        det_roi = vision.detect_cards(
            big, self.bank, text_matcher=self.matcher, all_listed_ids=self.listed,
            roi=(200, 100, 1920, 1080), read_reroll_badge=False, origin=(0, 0),
        )
        det_direct = vision.detect_cards(
            screen, self.bank, text_matcher=self.matcher, all_listed_ids=self.listed, read_reroll_badge=False,
        )
        self.assertIsNotNone(det_roi)
        r_roi = det_roi.card_rects()
        r_direct = det_direct.card_rects()
        for a, b in zip(r_direct, r_roi):
            self.assertAlmostEqual(a["center_x"] + 200.0, b["center_x"], delta=3.0)
            self.assertAlmostEqual(a["center_y"] + 100.0, b["center_y"], delta=3.0)
            self.assertAlmostEqual(a["width"], b["width"], delta=4.0)

    # -- stat anvil (능력치 모루) screen rejection ---------------------------
    def _fake_card(self, aug_id=0, *, ocr_text="", has_reroll=False, icon_score=0.95, augment_id=None):
        cell = self.store.sprite_cell.get(int(aug_id), 0)
        return vision.CardMatch(
            x=100, y=100, size=107, scale=1.0, cell=cell, icon_score=icon_score, icon_margin=0.1,
            candidates=[int(aug_id)] if aug_id else [], augment_id=augment_id,
            ocr_text=ocr_text, has_reroll=has_reroll,
        )

    def _candidate_names(self):
        return [(int(a["id"]), str(a.get("name", ""))) for a in self.store.listed_augments]

    def test_anvil_stat_text_cards_are_filtered(self):
        names = self._candidate_names()
        for text in ("공격력 +4", "주문력 8%", "방어력", "마법 저항력 +10", "공격 속도 15%",
                     "스킬 가속 +5", "이동 속도 2%", "치명타 확률 +8%", "체력 +50",
                     "체력 재생 +2", "마나 재생", "강인함", "관통력 +6",
                     "능력치 모루", "프리즘 모루", "파편"):
            cards = [self._fake_card(self.unique[i], ocr_text=text, has_reroll=False) for i in range(3)]
            self.assertTrue(vision.is_anvil_text(text), text)
            self.assertEqual(vision.filter_anvil_cards(cards, names), [], text)
        # even with reroll buttons visible, stat text rejects the frame
        cards = [self._fake_card(self.unique[0], ocr_text="공격력 +4", has_reroll=True)]
        self.assertEqual(vision.filter_anvil_cards(cards, names), [])

    def test_real_augment_cards_pass_even_after_rerolls_exhausted(self):
        names = self._candidate_names()
        # stat-looking but real augment names are exact matches → kept
        stat_named = [a for a in self.store.listed_augments
                      if any(k in str(a["name"]) for k in ("능력치", "체력", "마나", "흡혈"))]
        self.assertTrue(stat_named)
        for aug in stat_named[:6]:
            aid = int(aug["id"])
            card = self._fake_card(aid, ocr_text=str(aug["name"]), has_reroll=False, augment_id=aid)
            self.assertTrue(vision.is_anvil_text(str(aug["name"])), "still a stat-word name")
            kept = vision.filter_anvil_cards([card], names)
            self.assertEqual([c.augment_id for c in kept], [aid], aug["name"])
        # normal augment card, already rerolled (no reroll button) → kept
        ids = self.unique[:3]
        cards = [self._fake_card(aid, ocr_text=self.store.augment_name(aid), has_reroll=False, augment_id=aid)
                 for aid in ids]
        self.assertEqual([c.augment_id for c in vision.filter_anvil_cards(cards, names)], ids)
        # reroll buttons visible → kept
        cards = [self._fake_card(aid, ocr_text="", has_reroll=True, augment_id=aid) for aid in ids]
        self.assertEqual([c.augment_id for c in vision.filter_anvil_cards(cards, names)], ids)

    def test_no_reroll_buttons_and_weak_icons_without_text_is_filtered(self):
        ids = self.unique[:3]
        weak = [self._fake_card(aid, ocr_text="", has_reroll=False, icon_score=0.60, augment_id=None)
                for aid in ids]
        self.assertEqual(vision.filter_anvil_cards(weak, self._candidate_names()), [])
        # even with a matched id, a noise-level icon score (0.60) with no text and
        # no reroll buttons outside an offer round is dropped
        noise = [self._fake_card(aid, ocr_text="", has_reroll=False, icon_score=0.60, augment_id=aid)
                 for aid in ids]
        self.assertEqual(vision.filter_anvil_cards(noise, self._candidate_names()), [])
        # without reroll buttons but strong icon matches (exhausted rerolls) → kept
        strong = [self._fake_card(aid, ocr_text="", has_reroll=False, icon_score=0.95, augment_id=aid)
                  for aid in ids]
        self.assertEqual(len(vision.filter_anvil_cards(strong, self._candidate_names())), 3)

    def test_exhausted_rerolls_weak_icon_cards_are_kept_not_anvil(self):
        """3개 다 리롤한 화면: 리롤 버튼 0개 + OCR 빈 텍스트 + 아이콘 점수 0.72~0.80.

        Previously filtered out as an anvil screen (threshold 0.85) so the whole
        augment row vanished after the 3rd reroll.
        """
        names = self._candidate_names()
        ids = self.unique[:3]
        for score in (0.72, 0.76, 0.80):
            cards = [self._fake_card(aid, ocr_text="", has_reroll=False, icon_score=score, augment_id=aid)
                     for aid in ids]
            kept = vision.filter_anvil_cards(cards, names)
            self.assertEqual([c.augment_id for c in kept], ids, f"icon_score={score}")
        # mid-offer (offer already on screen) keeps any icon-matched row, even at 0.60
        cards = [self._fake_card(aid, ocr_text="", has_reroll=False, icon_score=0.60, augment_id=aid)
                 for aid in ids]
        self.assertEqual([c.augment_id for c in vision.filter_anvil_cards(cards, names, in_offer_round=True)], ids)
        # explicit anvil text is still rejected even inside an offer round
        anvil = [self._fake_card(ids[0], ocr_text="공격력 +20", has_reroll=False, icon_score=0.95, augment_id=ids[0])]
        self.assertEqual(vision.filter_anvil_cards(anvil, names, in_offer_round=True), [])

    def test_detect_cards_keeps_three_card_row_after_all_rerolls_spent(self):
        """E2E vision: no reroll buttons + empty OCR + icons degraded to 0.72~0.80."""
        from PIL import Image

        class _EmptyOcr:
            def is_available(self):
                return True

            def recognize_name_crops(self, crops):
                return ["" for _ in crops]

        ids = self.unique[:3]
        width, height = 1920, 1080
        arr = vision.make_synthetic_screen(
            self.store, ids, width=width, height=height, reroll_buttons=[False, False, False],
        )
        # degrade the icon art (like the fading reroll animation) so the real
        # icon match score falls into the 0.72~0.80 range
        img = Image.fromarray(arr)
        unit = height / 720.0
        art = int(round(vision.ICON_ART_REF * unit))
        cy_card = height * 0.57
        for i in range(3):
            cx = width / 2.0 + (i - 1) * 236.4 * unit
            icy = cy_card - vision.ICON_CENTER_ABOVE_NAME * unit
            x0 = int(round(cx - art / 2))
            y0 = int(round(icy - art / 2))
            crop = img.crop((x0, y0, x0 + art, y0 + art))
            small = crop.resize((art // 24, art // 24), Image.BILINEAR).resize((art, art), Image.NEAREST)
            img.paste(small, (x0, y0))
        weak = np.asarray(img)
        det = vision.detect_cards(
            weak, self.bank, text_matcher=self.matcher, all_listed_ids=self.listed,
            ocr_engine=_EmptyOcr(), augment_names=self._candidate_names(),
        )
        self.assertIsNotNone(det, "3-card row after all rerolls must not be dropped as anvil")
        self.assertEqual(det.count, 3)
        self.assertFalse(vision.has_reroll_buttons(det.cards))
        for c in det.cards:
            self.assertEqual(c.ocr_text, "")
            self.assertGreaterEqual(c.icon_score, vision.ANVIL_NO_REROLL_ICON_MIN)
            self.assertLess(c.icon_score, vision.CONFIDENT_ICON_SCORE)
            self.assertLess(c.icon_score, 0.85)

    def test_detect_cards_rejects_anvil_ocr_frame_and_keeps_real_augments(self):
        class _FakeOcr:
            def __init__(self, texts):
                self.texts = list(texts)

            def is_available(self):
                return True

            def recognize_name_crops(self, crops):
                out = [self.texts[i] if i < len(self.texts) else "" for i in range(len(crops))]
                return out

        ids = self.unique[:3]
        arr = vision.make_synthetic_screen(self.store, ids, width=1920, height=1080)
        # anvil stat options read by OCR → whole frame rejected
        det = self.detect(arr, ocr_engine=_FakeOcr(["공격력 +4", "체력 +50", "능력치 모루"]))
        self.assertIsNone(det)
        # real augment names read by OCR → frame kept, even with no reroll buttons
        names = [self.store.augment_name(a) for a in ids]
        det2 = self.detect(arr, ocr_engine=_FakeOcr(names))
        self.assertIsNotNone(det2)
        self.assertEqual(det2.ids(), ids)
        self.assertFalse(vision.has_reroll_buttons(det2.cards))

    # -- recognition-rate regressions --------------------------------------
    def test_bright_card_interior_still_finds_the_row(self):
        """A bright/busy card interior (prism glow, artwork) must not hide the border."""
        ids = self.unique[:3]
        width, height = 1920, 1080
        unit = height / 720.0
        arr = vision.make_synthetic_screen(self.store, ids, width=width, height=height)
        bright = arr.copy()
        for i in range(3):
            cx = width / 2.0 + (i - 1) * 236.4 * unit
            x0 = int(cx - 90 * unit)
            y0 = int(height * 0.57 - 140 * unit)
            region = bright[y0:y0 + int(280 * unit), x0:x0 + int(180 * unit)].astype(np.int16)
            bright[y0:y0 + int(280 * unit), x0:x0 + int(180 * unit)] = np.clip(region + 90, 0, 255).astype(np.uint8)
        det = self.detect(bright)
        self.assertIsNotNone(det, "bright card interior must still detect")
        self.assertEqual(det.ids(), ids)

    def test_one_hovered_scaled_card_does_not_drop_the_row(self):
        """One card scaled/shifted (hover/animation) must not lose the other cards."""
        from PIL import Image

        ids = self.unique[:3]
        width, height = 1920, 1080
        unit = height / 720.0
        arr = vision.make_synthetic_screen(self.store, ids, width=width, height=height)
        img = Image.fromarray(arr)
        cx = width / 2.0 - 236.4 * unit
        cy = height * 0.57
        w, h = int(200 * unit), int(338 * unit)
        crop = img.crop((int(cx - w / 2), int(cy - h / 2), int(cx + w / 2), int(cy + h / 2)))
        crop = crop.resize((int(w * 1.08), int(h * 1.08)), Image.BILINEAR)
        img.paste(crop, (int(cx - w * 1.08 / 2), int(cy - h * 1.08 / 2 - 12)))
        det = self.detect(np.asarray(img))
        self.assertIsNotNone(det, "one deviating card must not drop the whole row")
        self.assertEqual(det.count, 3)
        # the two untouched cards resolve exactly
        self.assertEqual(det.ids()[1:], ids[1:])

    def test_ultrawide_and_dpi_scaled_resolutions(self):
        for (w, h, n, sc) in (
            (3440, 1440, 3, 1.0), (3440, 1440, 4, 1.0),
            (3840, 2160, 3, 1.0), (2560, 1440, 4, 1.0),
            (2400, 1350, 3, 1.0),   # 1920x1080 @ 125% DPI capture
            (1536, 864, 3, 1.0),    # 1920x1080 @ 150% effective
            (1920, 1080, 3, 0.85), (1920, 1080, 4, 1.15),
        ):
            ids = self.unique[:n]
            arr = vision.make_synthetic_screen(self.store, ids, width=w, height=h, scale=sc)
            diag = {}
            det = vision.detect_cards(arr, self.bank, text_matcher=None, diag=diag)
            self.assertIsNotNone(det, f"{w}x{h} n={n} sc={sc} diag={diag}")
            self.assertEqual(det.ids(), ids, f"{w}x{h} n={n} sc={sc}")
            self.assertEqual(det.count, n)

    def test_occluded_icon_is_rescued_by_ocr_name_instead_of_dropping_row(self):
        ids = self.unique[3:7]
        width, height = 2560, 1440
        unit = height / 720.0
        arr = vision.make_synthetic_screen(self.store, ids, width=width, height=height).copy()
        # wipe card index 2's icon art (glow / animation frame)
        cx = width / 2.0 + (2 - 1.5) * 236.4 * unit
        cy = height * 0.57 - vision.ICON_CENTER_ABOVE_NAME * unit
        art = int(vision.ICON_ART_REF * unit)
        x0, y0 = int(cx - art / 2), int(cy - art / 2)
        arr[y0:y0 + art, x0:x0 + art] = 200

        class _Ocr:
            def __init__(self, texts):
                self.texts = list(texts)

            def is_available(self):
                return True

            def recognize_name_crops(self, crops):
                return list(self.texts)

        # no OCR text → the weak card fails the icon bar with a clear reason
        diag = {}
        det = vision.detect_cards(arr, self.bank, augment_names=self._candidate_names(),
                                  ocr_engine=_Ocr([""] * 4), diag=diag)
        self.assertIsNone(det)
        self.assertEqual(diag.get("stage"), "icon_low")
        self.assertEqual(diag.get("weak"), [2])
        self.assertLess(diag["scores"][2], 0.55)

        # a typo'd OCR title for the occluded card rescues the whole 4-card row
        name = self.store.augment_name(ids[2])
        typo = name[:-1] + "궁"
        diag2 = {}
        det2 = vision.detect_cards(
            arr, self.bank, augment_names=self._candidate_names(),
            ocr_engine=_Ocr(["", "", typo, ""]), diag=diag2,
        )
        self.assertIsNotNone(det2, diag2)
        self.assertEqual(det2.ids(), ids)
        self.assertEqual(diag2.get("stage"), "ok")
        self.assertEqual(diag2.get("rescued"), [2])
        self.assertEqual(det2.cards[2].method, "win_ocr")

    def test_single_weak_stat_misread_is_not_an_anvil_screen(self):
        names = self._candidate_names()
        ids = self.unique[:3]
        # one card reads a bare stat word (OCR typo), the other two read real names
        cards = [
            self._fake_card(ids[0], ocr_text="방어력", has_reroll=False, augment_id=ids[0]),
            self._fake_card(ids[1], ocr_text=self.store.augment_name(ids[1]), has_reroll=False, augment_id=ids[1]),
            self._fake_card(ids[2], ocr_text=self.store.augment_name(ids[2]), has_reroll=False, augment_id=ids[2]),
        ]
        kept = vision.filter_anvil_cards(cards, names)
        self.assertEqual([c.augment_id for c in kept], ids)
        # all three bare stat words → real anvil row
        weak = [self._fake_card(a, ocr_text="방어력", has_reroll=False, augment_id=a) for a in ids]
        self.assertEqual(vision.filter_anvil_cards(weak, names), [])
        # a real stat-word augment name with a 1-syllable OCR typo must stay
        stat_aug = next((a for a in self.store.listed_augments
                         if "능력치" in str(a["name"]) and len(win_ocr.normalize_name(a["name"])) >= 5), None)
        if stat_aug is not None:
            norm = win_ocr.normalize_name(str(stat_aug["name"]))
            typo = norm[:-1] + ("허" if norm[-1] != "허" else "하")
            card = self._fake_card(int(stat_aug["id"]), ocr_text=typo, has_reroll=False,
                                   augment_id=int(stat_aug["id"]))
            self.assertTrue(vision.is_anvil_text(typo), typo)
            self.assertFalse(vision.is_anvil_card(card, vision._candidate_name_norms(names)),
                             (stat_aug["name"], typo))
            kept_stat = vision.filter_anvil_cards([card], names)
            self.assertEqual([c.augment_id for c in kept_stat], [int(stat_aug["id"])])

    def test_detect_diag_reports_stage_for_misses_and_success(self):
        diag = {}
        self.assertIsNone(vision.detect_cards(np.full((1080, 1920, 3), 20, dtype=np.uint8),
                                              self.bank, diag=diag))
        self.assertEqual(diag.get("stage"), "no_row")

        class _Ocr:
            def __init__(self, texts):
                self.texts = list(texts)

            def is_available(self):
                return True

            def recognize_name_crops(self, crops):
                return list(self.texts)

        ids = self.unique[:3]
        arr = vision.make_synthetic_screen(self.store, ids, width=1920, height=1080)
        diag2 = {}
        det = vision.detect_cards(arr, self.bank, augment_names=self._candidate_names(),
                                  ocr_engine=_Ocr(["공격력 +4", "체력 +50", "능력치 모루"]), diag=diag2)
        self.assertIsNone(det)
        self.assertEqual(diag2.get("stage"), "anvil")
        self.assertEqual(diag2.get("anvil_kind"), "text")

        diag3 = {}
        det3 = vision.detect_cards(arr, self.bank, text_matcher=None, diag=diag3)
        self.assertIsNotNone(det3)
        self.assertEqual(diag3.get("stage"), "ok")
        self.assertEqual(diag3.get("count"), 3)
        self.assertEqual(diag3.get("ids"), ids)



class TextMatcherSpeedTests(unittest.TestCase):
    """Regression: the every-name NCC fallback must never stall a frame for seconds."""

    @classmethod
    def setUpClass(cls):
        cls.store = engine.DataStore.load()
        font = vision.find_korean_font() or "/usr/share/fonts/opentype/unifont/unifont.otf"
        if not Path(font).exists():
            raise unittest.SkipTest("no font available for TextMatcher")
        cls.tm = vision.TextMatcher(cls.store, font_path=font)
        cls.listed = [int(a["id"]) for a in cls.store.listed_augments]
        cls.gray = np.zeros((1080, 1920), dtype=np.float32)

    def _weak_card(self, ocr_text=""):
        return vision.CardMatch(x=640.0, y=300.0, size=107.0, scale=1.0, cell=0,
                                icon_score=0.50, icon_margin=0.1, candidates=[], ocr_text=ocr_text)

    def test_template_render_is_cached(self):
        self.tm._tmpl_cache.clear()
        a = self.tm._render_template("최상급 조준경 부착", 1.0, 1.5, 1.0)
        b = self.tm._render_template("최상급 조준경 부착", 1.0, 1.5, 1.0)
        self.assertIs(a, b)
        self.assertGreaterEqual(len(self.tm._tmpl_cache), 1)

    def test_all_name_fallback_respects_time_budget(self):
        card = self._weak_card()
        t0 = time.perf_counter()
        self.tm.refine(self.gray, 1.5, [card], self.listed)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, vision.TEXT_FALLBACK_BUDGET_SEC + 0.35)
        self.assertEqual(vision.TEXT_FALLBACK_BUDGET_SEC, 0.35)
        # zeros image cannot match any real name
        self.assertIsNone(card.augment_id)

    def test_all_name_fallback_skipped_when_ocr_text_exists(self):
        card = self._weak_card(ocr_text="최상급 조준경 부착")
        seen = []
        orig = self.tm.match_ids

        def spy(gray, c, unit, ids, **kw):
            seen.append((len(ids), kw.get("font_ks")))
            return orig(gray, c, unit, ids, **kw)

        with mock.patch.object(self.tm, "match_ids", side_effect=spy):
            self.tm.refine(self.gray, 1.5, [card], self.listed)
        # candidates is empty -> only the cheap candidates call (none); the
        # 235-name image sweep is skipped because OCR already read text.
        self.assertFalse(any(n == len(self.listed) for n, _ in seen))

    def test_confident_unique_icon_skips_ncc(self):
        card = vision.CardMatch(x=640.0, y=300.0, size=107.0, scale=1.0, cell=0,
                                icon_score=0.93, icon_margin=0.2, candidates=[1152])
        called = []
        with mock.patch.object(self.tm, "match_ids", side_effect=lambda *a, **k: called.append(1) or []):
            self.tm.refine(self.gray, 1.5, [card], self.listed)
        self.assertEqual(called, [])
        self.assertEqual(card.augment_id, 1152)


if __name__ == "__main__":
    unittest.main(verbosity=2)
