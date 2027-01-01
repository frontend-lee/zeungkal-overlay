# -*- coding: utf-8 -*-
"""Unit tests for the 8-point feedback redesign (pure logic, no Qt needed).

Covers:
  * #6  rarity-agnostic unified augment search (`DataStore.search_augments_unified`)
  * #5  Tab-hold tooltip OCR text matching + consecutive-frame watcher
  * #5  cursor tooltip crop helper (`vision.crop_around_point`)
  * #8  Live Client `/playeritems` parsing (`riot_api.parse_playeritems`)
  * #1  synergy summary lines shown on the in-game view page
"""
from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import engine  # noqa: E402
import riot_api  # noqa: E402
import vision  # noqa: E402
import win_ocr  # noqa: E402

DATA_PATH = ROOT / "data" / "mayhem_data.json"


@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class UnifiedSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = engine.DataStore.load()

    def test_search_crosses_all_rarities_with_one_query(self):
        s = self.store
        rows = s.search_augments_unified("무한")
        self.assertTrue(rows)
        self.assertLessEqual(len(rows), 10)
        # "무한" matches both a prismatic and a gold augment if present — the
        # point is that no rarity filter is applied.
        all_matches = s.search_augments("무한", rarity=None)
        self.assertEqual(len(rows), min(10, len(all_matches)))
        rarities = {int(a.get("rarity", 0)) for a in rows}
        self.assertGreaterEqual(len(rarities), 2, rarities)
        # a query that exists only in a specific rarity still finds it
        for rarity in (1, 2, 3):
            pool = [a for a in s.listed_augments if int(a.get("rarity", 0)) == rarity]
            if not pool:
                continue
            sample = pool[0]
            found = s.search_augments_unified(sample["name"][:2], limit=12)
            self.assertIn(int(sample["id"]), [int(a["id"]) for a in found],
                          f"rarity {rarity} augment missing from unified search")

    def test_unified_search_limit_exclude_and_ranking(self):
        s = self.store
        self.assertEqual(s.search_augments_unified(""), [])
        self.assertEqual(s.search_augments_unified("   "), [])
        rows = s.search_augments_unified("의", limit=5)
        self.assertEqual(len(rows), 5)
        # exclude removes picked augments
        first = rows[0]
        rows2 = s.search_augments_unified("의", exclude=[int(first["id"])], limit=5)
        self.assertNotIn(int(first["id"]), [int(a["id"]) for a in rows2])
        # exact-ish prefix beats a late substring: query "무한의" ranks
        # "무한의 대검 ..." style names first
        q = "무한의"
        res = s.search_augments_unified(q, limit=10)
        self.assertTrue(res)
        self.assertTrue(res[0]["name"].lower().replace(" ", "").startswith(q),
                       [a["name"] for a in res])
        # 초성 search still works through the unified entry point
        res_cho = s.search_augments_unified("ㅁㅎ")
        self.assertTrue(res_cho)
        # only listed augments, never unlisted ones
        listed = {int(a["id"]) for a in s.listed_augments}
        for a in s.search_augments_unified("ㅇ", limit=10):
            self.assertIn(int(a["id"]), listed)


@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class SynergySummaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = engine.DataStore.load()

    def test_pairs_are_reported_once_with_synergy_text(self):
        s = self.store
        # find a pair where b sits in a's tier-up group (index 0) AND vice versa is not required
        pair = None
        for a in s.listed_augments:
            aid = int(a["id"])
            groups = s.synergy.get(aid) or []
            if not groups or not groups[0]:
                continue
            for b in groups[0]:
                if b != aid and int(b) in s.augment_by_id:
                    pair = (aid, int(b))
                    break
            if pair:
                break
        self.assertIsNotNone(pair)
        aid, bid = pair
        lines = engine.augment_synergy_summary(s, [aid, bid])
        self.assertTrue(lines)
        self.assertTrue(any(l["kind"] == "synergy" for l in lines))
        syn = next(l for l in lines if l["kind"] == "synergy")
        # ultra-compact chip: `A · B (+2)` — colour already says synergy, so no
        # arrow / 시너지 / 역시너지 / '단계' wording at all
        self.assertEqual(syn["text"], f"{s.augment_name(aid)} · {s.augment_name(bid)} (+2)")
        for banned in ("시너지", "역시너지", "단계", "→", "↗", "↘", "↑", "↓", "▲", "▼", "↔"):
            self.assertNotIn(banned, syn["text"], syn["text"])
        # single / empty picks → nothing
        self.assertEqual(engine.augment_synergy_summary(s, []), [])
        self.assertEqual(engine.augment_synergy_summary(s, [aid]), [])

    def test_anti_synergy_chip_uses_minus_steps_and_bucket_value(self):
        s = self.store
        # find a pair where b sits in a's tier-down group (index 2 or 3)
        pair = None
        for a in s.listed_augments:
            aid = int(a["id"])
            groups = s.synergy.get(aid) or []
            for gi in (2, 3):
                if gi < len(groups) and groups[gi]:
                    b = next((int(x) for x in groups[gi] if int(x) != aid and int(x) in s.augment_by_id), None)
                    if b is not None:
                        pair = (aid, b, gi)
                        break
            if pair:
                break
        if pair is None:
            self.skipTest("no anti-synergy pair in this data patch")
        aid, bid, gi = pair
        lines = engine.augment_synergy_summary(s, [aid, bid])
        anti = [l for l in lines if l["kind"] == "anti"]
        self.assertTrue(anti, lines)
        steps = "(-1)" if gi == 2 else "(-2)"
        self.assertEqual(anti[0]["text"], f"{s.augment_name(aid)} · {s.augment_name(bid)} {steps}")
        for banned in ("시너지", "단계", "→", "↗", "↘"):
            self.assertNotIn(banned, anti[0]["text"], anti[0]["text"])


class TooltipOcrTests(unittest.TestCase):
    CANDIDATES = [
        (101, "불굴의 결의"),
        (202, "메아리 시전"),
        (303, "데굴데굴 눈덩이!"),
        (404, "판도라의 상자"),
    ]

    def test_tooltip_name_line_is_matched(self):
        res = win_ocr.match_tooltip_text("메아리 시전\n스킬을 사용하면 2번 더 시전합니다.", self.CANDIDATES)
        self.assertIsNotNone(res)
        aid, score, margin = res
        self.assertEqual(aid, 202)
        self.assertGreaterEqual(score, 0.6)
        self.assertGreater(margin, 0.0)
        # one-character OCR typo is tolerated
        res2 = win_ocr.match_tooltip_text("메아리 시전!\n설명", self.CANDIDATES)
        self.assertEqual(res2[0], 202)
        # punctuation / spaces are ignored
        res3 = win_ocr.match_tooltip_text("데굴데굴눈덩이", self.CANDIDATES)
        self.assertEqual(res3[0], 303)

    def test_long_description_line_never_matches_by_containment(self):
        # the description contains the augment name inside a long sentence —
        # this must NOT count as a match for that line
        desc = "적을 처치하면 판도라의 상자가 열리며 무작위 증강을 하나 더 얻습니다 그리고 추가 효과가 발동합니다 정말 깁니다"
        res = win_ocr.match_tooltip_text(desc, self.CANDIDATES)
        self.assertIsNone(res)
        # but a tooltip text whose *first line* is the name still matches
        res2 = win_ocr.match_tooltip_text("판도라의 상자\n" + desc, self.CANDIDATES)
        self.assertIsNotNone(res2)
        self.assertEqual(res2[0], 404)

    def test_low_score_and_garbage_are_rejected(self):
        self.assertIsNone(win_ocr.match_tooltip_text("", self.CANDIDATES))
        self.assertIsNone(win_ocr.match_tooltip_text("ㅋㅋㅋㅋㅋㅋ", self.CANDIDATES))
        self.assertIsNone(win_ocr.match_tooltip_text("게임 시간 12:34", self.CANDIDATES))
        self.assertIsNone(win_ocr.match_tooltip_text("메아리 시전", []))

    def test_watcher_requires_two_consecutive_frames(self):
        w = win_ocr.TooltipAugmentWatcher(min_confirm=2)
        text = "메아리 시전\n스킬을 사용하면 2번 더 시전합니다."
        self.assertIsNone(w.update(text, self.CANDIDATES))
        self.assertEqual(w.streak, 1)
        # a mismatch frame resets the streak
        self.assertIsNone(w.update("게임 시간 12:34", self.CANDIDATES))
        self.assertEqual(w.streak, 0)
        self.assertIsNone(w.update(text, self.CANDIDATES))
        # second consecutive identical match → confirmed exactly once
        self.assertEqual(w.update(text, self.CANDIDATES), 202)
        self.assertIsNone(w.update(text, self.CANDIDATES))   # no spam
        self.assertEqual(w.update(text, self.CANDIDATES), None)
        # reset_all allows re-detection (e.g. after the user cleared picks)
        w.reset_all()
        self.assertIsNone(w.update(text, self.CANDIDATES))
        self.assertEqual(w.update(text, self.CANDIDATES), 202)

    def test_watcher_ignores_already_picked_and_switches_targets(self):
        w = win_ocr.TooltipAugmentWatcher(min_confirm=2)
        text = "메아리 시전\n설명"
        self.assertIsNone(w.update(text, self.CANDIDATES, already_picked=[202]))
        self.assertIsNone(w.update(text, self.CANDIDATES, already_picked=[202]))
        self.assertIsNone(w.update(text, self.CANDIDATES, already_picked=[202]))
        # different augment → new streak, then confirmed
        other = "불굴의 결의\n방어력이 증가합니다."
        self.assertIsNone(w.update(other, self.CANDIDATES))
        self.assertEqual(w.update(other, self.CANDIDATES), 101)
        # switching to a third augment works after the first was reported
        third = "판도라의 상자\n설명"
        self.assertIsNone(w.update(third, self.CANDIDATES))
        self.assertEqual(w.update(third, self.CANDIDATES), 404)

    def test_vision_crop_around_point_clamps_to_frame(self):
        import numpy as np
        frame = np.zeros((600, 800, 3), dtype=np.uint8)
        frame[:, :] = (10, 20, 30)
        crop = vision.crop_around_point(frame, 400, 300, half_w=100, half_h=50)
        self.assertEqual(crop.shape, (100, 200, 3))
        self.assertEqual(int(crop[0, 0, 0]), 10)
        # near the top-left corner → clamped, never negative indices
        crop2 = vision.crop_around_point(frame, 5, 5, half_w=100, half_h=50)
        self.assertEqual(crop2.shape[0], 55)
        self.assertEqual(crop2.shape[1], 105)
        # near the bottom-right corner → clamped to frame bounds
        crop3 = vision.crop_around_point(frame, 795, 595, half_w=100, half_h=50)
        self.assertEqual(crop3.shape, (55, 105, 3))
        # unusable input → safe tiny crop, no crash
        self.assertEqual(vision.crop_around_point(None, 0, 0).shape, (8, 8, 3))
        self.assertEqual(vision.crop_around_point(np.zeros((2, 2, 3), dtype=np.uint8), 1, 1).shape, (8, 8, 3))


class PlayerItemsTests(unittest.TestCase):
    def test_parse_playeritems_list_and_dict_payloads(self):
        payload = [
            {"itemID": 3031, "count": 1, "displayName": "Infinity Edge"},
            {"itemID": 3036, "count": 1},
            {"itemID": 3031, "count": 1},          # duplicate → dropped
            {"itemID": 0, "count": 1},             # empty slot → ignored
            {"itemID": 2003, "count": 0},          # count 0 → ignored
            {"itemID": "3046", "count": 2},        # string id → parsed
            "garbage",
        ]
        self.assertEqual(riot_api.parse_playeritems(payload), [3031, 3036, 3046])
        self.assertEqual(riot_api.parse_playeritems({"items": payload}), [3031, 3036, 3046])
        self.assertEqual(riot_api.parse_playeritems(None), [])
        self.assertEqual(riot_api.parse_playeritems({"items": "nope"}), [])

    def test_fetch_live_player_items_uses_localhost_and_query(self):
        seen = {}

        class _Resp(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=None, context=None):
            seen["url"] = req.full_url
            seen["timeout"] = timeout
            seen["context"] = context
            return _Resp(json.dumps([{"itemID": 3068, "count": 1}]).encode())

        with mock.patch.object(riot_api.urllib.request, "urlopen", fake_urlopen):
            items = riot_api.fetch_live_player_items("Acu#KR1")
        self.assertEqual(items, [3068])
        self.assertTrue(seen["url"].startswith("https://127.0.0.1:2999/liveclientdata/playeritems"))
        self.assertIn("summonerName=Acu%23KR1", seen["url"])
        # quiet when no game is listening
        with mock.patch.object(riot_api.urllib.request, "urlopen", side_effect=OSError("refused")):
            self.assertEqual(riot_api.fetch_live_player_items("Acu#KR1"), [])

    def test_parse_live_game_still_exposes_owned_items(self):
        payload = {
            "activePlayer": {"summonerName": "Me", "level": 13, "riotId": "Acu#KR1"},
            "allPlayers": [
                {"summonerName": "Me", "riotId": "Acu#KR1", "team": "ORDER", "championName": "Jinx", "level": 13,
                 "items": [{"itemID": 3031, "count": 1}, {"itemID": 3036, "count": 1}, {"itemID": 0, "count": 1}]},
            ],
            "gameData": {"gameMode": "ARAM", "gameTime": 650.0, "playerTeam": "ORDER"},
        }
        info = riot_api.parse_live_game(payload)
        self.assertEqual(info["owned_item_ids"], [3031, 3036])
        self.assertEqual(info["summoner_name"], "Me")


if __name__ == "__main__":
    unittest.main()
