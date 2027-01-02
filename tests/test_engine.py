# -*- coding: utf-8 -*-
"""Unit tests for engine.py (pure logic, no GUI/network needed).

Run with:  python -m unittest discover -s tests -v
       or: python -m pytest tests -q
"""
from __future__ import annotations

import os
import json
import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import engine  # noqa: E402

DATA_PATH = ROOT / "data" / "mayhem_data.json"


class TempDataTests(unittest.TestCase):
    """Tests against tiny handcrafted data (no files needed)."""

    # tiers rows: S=[1,2], A=[3,4], B=[5,6], C=[7,8], D=[9,10]
    tiers = [[1, 2], [3, 4], [5, 6], [7, 8], [9, 10]]
    # synergy[5]: 3 groups -> [good(-2), good(-1), bad(+1)]; 4th group (+2) for 9
    synergy = {
        5: [[3], [4], [7], [9]],
        6: [[3], [4], [7], [9]],
        7: [[1], [2], [3], [4]],
        1: [[3], [4], [7], [9]],
        2: [[3], [4], [7], [9]],
        3: [[5, 6], [7], [8], [9]],
        4: [[5, 6], [7], [8], [9]],
        8: [[1, 2], [3], [4], [9]],
        9: [[5], [6], [7], [8]],
        10: [[5, 6], [7], [8], [9]],
    }

    def test_base_tier_and_clamp(self):
        rows = engine.score_cards([5], [], self.tiers, self.synergy)
        self.assertEqual(rows[0]["tier"], "B")
        self.assertEqual(rows[0]["base"], "B")
        self.assertEqual(rows[0]["score"], 2)
        self.assertEqual(rows[0]["raw"], 2)

        # pick 3 -> first synergy group of 5 -> -2 -> B(2) - 2 = 0 -> S
        rows = engine.score_cards([5], [3], self.tiers, self.synergy)
        self.assertEqual(rows[0]["tier"], "S")
        self.assertEqual(rows[0]["base"], "B")
        self.assertEqual(rows[0]["score"], 0)
        self.assertEqual(rows[0]["raw"], 0)
        self.assertEqual(rows[0]["good"], [3])

        # pick 4 -> second group -> -1 -> A
        rows = engine.score_cards([5], [4], self.tiers, self.synergy)
        self.assertEqual(rows[0]["tier"], "A")
        self.assertEqual(rows[0]["good"], [4])

        # pick 7 -> third group -> +1 -> C, bad
        rows = engine.score_cards([5], [7], self.tiers, self.synergy)
        self.assertEqual(rows[0]["tier"], "C")
        self.assertEqual(rows[0]["bad"], [7])
        self.assertEqual(rows[0]["good"], [])

        # pick 9 -> fourth group -> +2 -> D
        rows = engine.score_cards([5], [9], self.tiers, self.synergy)
        self.assertEqual(rows[0]["tier"], "D")
        self.assertEqual(rows[0]["score"], 4)

        # clamped at 4: S card + 2 bad picks -> stays 4, raw 4
        rows = engine.score_cards([1], [7, 9], self.tiers, self.synergy)
        # 1's synergy: 7 -> idx2 (+1), 9 -> idx3 (+2) => raw 0+3 = 3 -> C
        self.assertEqual(rows[0]["score"], 3)
        self.assertEqual(rows[0]["tier"], "C")
        # clamped low: 9 (D=4) with two -2 partners? 9's groups: [5],[6],[7],[8]
        rows = engine.score_cards([9], [5], self.tiers, self.synergy)
        self.assertEqual(rows[0]["tier"], "B")   # 4 - 2 = 2

    def test_pick_without_synergy_entry_is_neutral(self):
        # 2 has synergy entry; pick 10 not listed in synergy[1] groups -> 0
        rows = engine.score_cards([1], [10], self.tiers, self.synergy)
        self.assertEqual(rows[0]["tier"], "S")
        self.assertEqual(rows[0]["good"], [])
        self.assertEqual(rows[0]["bad"], [])
        # augment with no synergy entry at all -> 0
        rows = engine.score_cards([4], [999], self.tiers, self.synergy)
        self.assertEqual(rows[0]["score"], 1)
        self.assertEqual(rows[0]["tier"], "A")

    def test_unknown_augment_last(self):
        rows = engine.score_cards([99, 8, 7], [], self.tiers, self.synergy)
        self.assertEqual(rows[-1]["id"], 99)
        self.assertIsNone(rows[-1]["tier"])
        self.assertIsNone(rows[-1]["base"])
        self.assertEqual(rows[-1]["score"], 5)
        self.assertEqual({r["id"] for r in rows[:2]}, {7, 8})

    def test_sorting_tiebreakers(self):
        # Same score and same raw: tier-list index decides (7 before 8)
        rows = engine.score_cards([8, 7], [], self.tiers, self.synergy)
        self.assertEqual([r["id"] for r in rows], [7, 8])
        # raw tie-break: 5 (B, raw 2) vs 8 (C, raw 3)? scores differ. Construct raw tie:
        # 5 with pick 7 -> raw 3 score 3; 8 raw 3 score 3 -> tie on score & raw; 5 is earlier
        # in the flattened tier list so 5 wins.
        rows = engine.score_cards([8, 5], [7], self.tiers, self.synergy)
        self.assertEqual(rows[0]["id"], 5)
        self.assertEqual(rows[0]["raw"], 3)
        self.assertEqual(rows[1]["raw"], 3)
        # lower (better) score always first
        rows = engine.score_cards([1, 9], [], self.tiers, self.synergy)
        self.assertEqual([r["id"] for r in rows], [1, 9])

    def test_verdict_take_best_when_nothing_better(self):
        # top card is S already -> no pool augment can beat it -> take top
        slots = [
            {"id": 1, "left": 1, "rarity": 3, "bonus": 0},
            {"id": 7, "left": 1, "rarity": 3, "bonus": 0},
            {"id": 9, "left": 1, "rarity": 3, "bonus": 0},
        ]
        v = engine.verdict(slots, [], self.tiers, self.synergy, [2, 3, 4, 5, 6])
        self.assertEqual(v["take"], 1)
        self.assertEqual(v["reroll"], [])
        self.assertEqual(v["better"], 0)

    def test_verdict_reroll_non_top_slots(self):
        # top: 5 (B=2); pool has 1 (S) which is better; cards 7, 9 have rerolls left
        slots = [
            {"id": 5, "left": 0, "rarity": 2, "bonus": 0},
            {"id": 7, "left": 1, "rarity": 2, "bonus": 0},
            {"id": 9, "left": 1, "rarity": 2, "bonus": 0},
        ]
        v = engine.verdict(slots, [], self.tiers, self.synergy, [1, 2, 3])
        self.assertIsNone(v["take"])
        self.assertEqual(v["reroll"], [7, 9])
        self.assertEqual(v["better"], 3)
        self.assertEqual(v["total"], 3)

    def test_verdict_reroll_top_only_when_ev_positive(self):
        # Only the top card has a reroll left; top = 5 (B=2), second = 7 (C=3)
        # pool: 1 (S=0) and 3 (A=1) -> expected min(score,3) = (0+1)/2 = 0.5 < 2 -> reroll top
        slots = [
            {"id": 5, "left": 1, "rarity": 2, "bonus": 0},
            {"id": 7, "left": 0, "rarity": 2, "bonus": 0},
            {"id": 8, "left": 0, "rarity": 2, "bonus": 0},
        ]
        v = engine.verdict(slots, [], self.tiers, self.synergy, [1, 3])
        self.assertIsNone(v["take"])
        self.assertEqual(v["reroll"], [5])

        # pool: 1 (S=0) and 3 (A=1)... make EV not better: pool = [3 (A=1), 4 (A=1)]?
        # EV = 1 < 2 still. Use pool with score >= 2 mostly: [3 (A=1)] is better.
        # EV of [1(S=0), 3(A=1), 5? excluded(taken)] -> need EV >= 2: pool [3(A=1), 2(S=0)?]
        # Instead: top=7 (C=3), second=8 (C=3), pool=[1(S=0)] -> EV=0<3 reroll.
        # For "keep": top=5 (B=2), second=7 (C=3), pool = [1(S=0), 4(A=1)?] EV=0.5<2.
        # take keep case: pool = [3 (A=1), 7? taken] with second=3 -> EV = 1 < 2 ...
        # Use second=3 (A) and pool=[1(S=0), 3(A=1)? 3 would be taken?] ->
        # simplest keep case: top card itself has no rerolls left -> take top
        slots = [
            {"id": 5, "left": 0, "rarity": 2, "bonus": 0},
            {"id": 7, "left": 0, "rarity": 2, "bonus": 0},
            {"id": 8, "left": 0, "rarity": 2, "bonus": 0},
        ]
        v = engine.verdict(slots, [], self.tiers, self.synergy, [1, 3])
        self.assertEqual(v["take"], 5)
        self.assertEqual(v["reroll"], [])

    def test_verdict_keep_top_when_expected_value_equal(self):
        # top=5 (B=2) with reroll left, second=7 (C=3)
        # pool = [3 (A=1), 8? 8 is on the table -> excluded] ...
        # pool [1(S=0), 2(S=0), 3(A=1)] -> EV=(0+0+1)/3=0.33 < 2 => reroll.
        # To get EV == top score (no reroll): top=6 (B=2), second=8 (C=3),
        # pool=[1(S=0), 4(A=1), 3(A=1)]: EV=0.67 <2. Hard to hit; use pool where
        # all scores are 2: pool=[5]? taken. Use top=7(C=3), second=8(C=3),
        # pool=[3(A=1), 4(A=1), 6(B=2)] -> EV=(1+1+2)/3=1.33<3 reroll.
        # Equal case: top=5(B=2) left=1, second=7(C=3), pool=[3(A=1), 4(A=1), 2? no]
        # EV=(1+1+k)/n = 2 when k=2 -> need an item with score 2 e.g. 6(B=2):
        # pool=[3,4,6] -> EV=(1+1+2)/3=1.33. pool=[3,6,6...] duplicates not allowed.
        # Use pool=[3(A=1), 6(B=2)] -> EV=1.5<2. pool=[6(B=2)] -> EV=2 == 2 -> keep!
        slots = [
            {"id": 5, "left": 1, "rarity": 2, "bonus": 0},
            {"id": 7, "left": 0, "rarity": 2, "bonus": 0},
            {"id": 8, "left": 0, "rarity": 2, "bonus": 0},
        ]
        v = engine.verdict(slots, [], self.tiers, self.synergy, [6])
        # better = 0 (6 has score 2 == top score 2) -> take top
        self.assertEqual(v["take"], 5)
        # now add something better: pool [1 (0), 6 (2)] -> better=1, EV=(0+2)/2=1 < 2 -> reroll top
        v = engine.verdict(slots, [], self.tiers, self.synergy, [1, 6])
        self.assertIsNone(v["take"])
        self.assertEqual(v["reroll"], [5])

    def test_verdict_with_picks_synergy(self):
        # picked 3 (B) turns card 5 (B) into S via synergy; nothing beats it
        slots = [
            {"id": 5, "left": 1, "rarity": 2, "bonus": 0},
            {"id": 7, "left": 1, "rarity": 2, "bonus": 0},
            {"id": 10, "left": 1, "rarity": 2, "bonus": 0},
        ]
        v = engine.verdict(slots, [3], self.tiers, self.synergy, [1, 2])
        top = v["ranked"][0]
        self.assertEqual(top["id"], 5)
        self.assertEqual(top["tier"], "S")
        self.assertEqual(v["take"], 5)

    def test_risky_pick(self):
        # C tier card (7: base C score 3) with partners in synergy[7][0] = [1] only -> not >1
        entry = {"id": 7, "base": "C", "tier": "C", "score": 3, "good": [], "bad": []}
        self.assertIsNone(engine.risky_pick(entry, [], self.tiers, self.synergy, 2))
        # 3: base A (1) not risky because score < 3 even with many partners
        entry = {"id": 3, "base": "A", "tier": "A", "score": 1, "good": [], "bad": []}
        self.assertIsNone(engine.risky_pick(entry, [], self.tiers, self.synergy, 2))
        # 8: C (3), synergy[8][0] = [1, 2] -> 2 partners, reach = max(0, 3-2*2) = 0 -> "S"
        entry = {"id": 8, "base": "C", "tier": "C", "score": 3, "good": [], "bad": []}
        r = engine.risky_pick(entry, [], self.tiers, self.synergy, 2)
        self.assertEqual(r, {"tier": "S", "partners": [1, 2]})
        # rounds_left 1 -> reach = 3-2 = 1 -> "A"
        r = engine.risky_pick(entry, [], self.tiers, self.synergy, 1)
        self.assertEqual(r["tier"], "A")
        # rounds_left 0 -> None
        self.assertIsNone(engine.risky_pick(entry, [], self.tiers, self.synergy, 0))
        # partner already picked -> fewer than 2 left -> None
        self.assertIsNone(engine.risky_pick(entry, [1], self.tiers, self.synergy, 2))
        # D tier (4): rounds 2 -> 4-4=0 -> S ; rounds 1 -> 4-2=2 -> no warning
        entry = {"id": 9, "base": "D", "tier": "D", "score": 4, "good": [], "bad": []}
        # synergy[9][0] = [5] -> only 1 partner -> None. Use 10: synergy[10][0] = [5, 6]
        entry = {"id": 10, "base": "D", "tier": "D", "score": 4, "good": [], "bad": []}
        self.assertEqual(engine.risky_pick(entry, [], self.tiers, self.synergy, 2)["tier"], "S")
        self.assertIsNone(engine.risky_pick(entry, [], self.tiers, self.synergy, 1))

    def test_append_exclusive(self):
        self.assertEqual(engine.append_exclusive([1, 2, 2], [2, 3, 1]), [1, 2, 3])
        # 3074 already present -> 3748, 6631, 6698 (same group) are skipped
        out = engine.append_exclusive([3074], [3748, 6631, 6698, 3046, 3046])
        self.assertEqual(out, [3074, 3046])
        # group clash only blocks items of the same group
        out = engine.append_exclusive([3084], [3084, 3046, 3074, 3748, 3036, 3033])
        self.assertEqual(out, [3084, 3046, 3074, 3036])
        # both sides of group [3102, 3814]
        self.assertEqual(engine.append_exclusive([3102], [3814, 3046]), [3102, 3046])
        # Immolate: Sunfire Aegis and Hollow Radiance cannot be bought together
        self.assertEqual(engine.append_exclusive([3068], [6664, 3084]), [3068, 3084])
        self.assertEqual(engine.append_exclusive([], [3068, 6664, 3084]), [3068, 3084])
        self.assertTrue(engine.exclusive_conflict([3068, 6664]))
        self.assertTrue(engine.exclusive_conflict([3004, 3003]))       # Manaflow / Tear
        self.assertFalse(engine.exclusive_conflict([3068, 3084]))
        self.assertEqual(engine.filter_exclusive([3068], [6664, 3084, 3084]), [3084])
        self.assertEqual(engine.filter_exclusive([3036], [3033, 3153]), [3153])

    def test_exclusive_groups_validated_against_item_names(self):
        s = engine.DataStore.load()
        names = set(s.item_names.keys())
        # every ID in every group must exist in mayhem_data.json itemNames
        for group in engine.EXCLUSIVE_GROUPS:
            self.assertGreaterEqual(len(group), 2)
            for iid in group:
                self.assertIn(int(iid), names)
        # key groups required by the user's report
        self.assertIn([3068, 6664], engine.EXCLUSIVE_GROUPS)             # Immolate
        self.assertTrue(any({3003, 3004, 3119, 2526} <= set(g) for g in engine.EXCLUSIVE_GROUPS))  # Manaflow
        self.assertTrue(any({3102, 3814} <= set(g) for g in engine.EXCLUSIVE_GROUPS))              # Annul
        # Energized items are NOT purchase-restricted in LoL -> must not be grouped
        for g in engine.EXCLUSIVE_GROUPS:
            self.assertFalse({3094, 3087} <= set(g))

    def test_aggregate_with_items(self):
        # item 100 appears twice (places 0 and 1); 200 once at place 0; 300 once at place 2
        out = engine.aggregate_with_items([[100, 200, 300], [100, 400]])
        self.assertEqual(out[0], 100)          # count 2
        # count 1 items sorted by place/count: 200 (0) and 400 (1) before 300 (2)
        self.assertEqual(out[1], 200)
        self.assertEqual(out[2], 400)
        self.assertEqual(out[3], 300)

    def test_build_for_picks_synthetic(self):
        champ = {
            "id": "T", "name": "테스트", "key": 1,
            "tiers": [[1], [2], [3], [4], [5]],
            "must": [], "weapon": {"items": [900], "strong": False},
            "items": [501, 502, 503, 504, 505, 506],
            "camps": None,
            "orders": [
                {"ids": [501, 502, 503], "win": 55.0},
                {"ids": [501, 502, 504], "win": 54.0},
                {"ids": [501, 502, 503, 504], "win": 60.0},   # blocked by out
            ],
            "pool": [
                {"id": 505, "value": 1.0, "pick": 20.0},
                {"id": 506, "value": 2.0, "pick": 10.0},      # pick < 15 & no gain -> excluded
                {"id": 507, "value": 0.5, "pick": 5.0},
            ],
            "gain": {"10": {"507": 1.0, "501": 0.5}},
            "out": {"10": [504]},
            "with": {"11": [501, 502, 503, 504]},
            "builds": [
                {"type": "ap", "items": [601, 602], "fill": [603, 604], "moved": {}},
            ],
        }
        # no picks, no build type: champion.items -> best allowed order [501,502,503] win 55
        res = engine.build_for_picks(champ, [])
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["camp"], None)
        # no picks -> best order is the 4-item one (win 60) -> item 504 allowed here
        self.assertEqual(res[0]["items"][:4], [501, 502, 503, 504])
        self.assertEqual(res[0]["steps"], 4)
        self.assertIn(505, res[0]["items"])       # pool pick>=15
        self.assertNotIn(507, res[0]["items"])    # gain > 0? no picks -> gain empty -> 507 excluded
        self.assertNotIn(506, res[0]["items"])
        # with pick 10: out has 504 -> order 3 removed; gain 507=+1 -> 507 included; steps=3
        res = engine.build_for_picks(champ, [10])
        self.assertEqual(res[0]["items"][:3], [501, 502, 503])
        self.assertEqual(res[0]["steps"], 3)
        self.assertIn(507, res[0]["items"])
        self.assertNotIn(504, res[0]["items"])
        self.assertNotIn(506, res[0]["items"])   # pick 10 < 15 and no gain
        # no hardcoded augment→item map any more: 1152 adds no item of its own
        res = engine.build_for_picks(champ, [1152])
        self.assertNotIn(3084, res[0]["items"])
        self.assertEqual(res[0]["items"][:4], [501, 502, 503, 504])
        self.assertEqual(res[0]["steps"], 4)
        # weapon augment 3081 -> weapon item first + hint text
        res = engine.build_for_picks(champ, [3081])
        self.assertEqual(res[0]["items"][0], 900)
        self.assertEqual(res[0]["weapon"], {"items": [900], "strong": False})
        self.assertEqual(engine.weapon_hint(res, {900: "운명의 무기"}), "운명의 무기 추천: 운명의 무기")
        # build type ap -> build items + fill, camp None
        res = engine.build_for_picks(champ, [11], build_type="ap")
        self.assertEqual(res[0]["camp"], None)
        self.assertEqual(res[0]["items"], [601, 602, 603, 604])
        self.assertEqual(res[0]["steps"], 0)   # no order fits the build's item set
        # with augment 11, no build type -> aggregated with-items first
        res = engine.build_for_picks(champ, [11])
        self.assertEqual(res[0]["items"][:4], [501, 502, 503, 504])

    def test_build_camps_and_exclusive(self):
        champ = {
            "id": "C", "name": "캠프", "key": 2,
            "tiers": [[1], [2], [3], [4], [5]], "must": [],
            "weapon": {"items": [900], "strong": True},
            "items": [601, 602, 603, 604, 605, 606],
            "camps": {"ap": [601, 602, 603, 605], "ad": [701, 702, 703, 704]},
            "orders": [
                {"ids": [601, 602, 603], "win": 56.0},
                {"ids": [701, 702, 703], "win": 53.0},
            ],
            "pool": [{"id": 605, "value": 1.0, "pick": 30.0}],
            "gain": {}, "out": {}, "with": {}, "builds": [],
        }
        res = engine.build_for_picks(champ, [])
        # items start with 601 (ap) -> ap camp first, then ad
        self.assertEqual([r["camp"] for r in res], ["ap", "ad"])
        self.assertEqual(res[0]["items"][:3], [601, 602, 603])
        self.assertEqual(res[0]["steps"], 3)
        self.assertEqual(res[1]["items"][:3], [701, 702, 703])
        self.assertEqual(res[1]["steps"], 3)

    def test_default_slot_left(self):
        self.assertEqual(engine.default_slot_left([]), 1)
        self.assertEqual(engine.default_slot_left([1004]), 1)
        self.assertEqual(engine.default_slot_left([1004, 1402]), 2)

    def test_rarity_labels(self):
        self.assertEqual(engine.STANDARD_OFFERS, 3)
        self.assertEqual(engine.ROUND_COUNT, 4)
        self.assertFalse(hasattr(engine, "encounter_list"))
        self.assertFalse(hasattr(engine, "encounter_by_id"))
        self.assertEqual(engine.rarity_label(1), "실버")
        self.assertEqual(engine.rarity_label(2), "골드")
        self.assertEqual(engine.rarity_label(3), "프리즘")


class ReasonAndItemSetTests(unittest.TestCase):
    """Reason lines (card_reasons) and the LCU shop item set builder."""

    class _FakeStore:
        names = {1: "증강하나", 3: "증강셋", 4: "증강넷", 7: "증강칠", 8: "증강팔", 11: "운명의 무기"}
        items = {3074: "선체 파괴자", 3748: "거대한 아홉이", 6698: "죽음의 춤", 3084: "강철심장", 2517: "운명템"}

        def augment_name(self, aid):
            return self.names.get(int(aid), f"#{aid}")

        def item_name(self, iid):
            return self.items.get(int(iid), f"아이템 {iid}")

    def test_score_cards_exposes_pick_deltas_buckets(self):
        tiers = TempDataTests.tiers
        synergy = TempDataTests.synergy
        rows = engine.score_cards([5], [3, 4, 7], tiers, synergy)
        # 5's groups: [[3], [4], [7], [9]] -> deltas -2, -1, +1
        self.assertEqual(rows[0]["pick_deltas"], [(3, -2), (4, -1), (7, 1)])
        self.assertEqual(rows[0]["good"], [3, 4])
        self.assertEqual(rows[0]["bad"], [7])

    def test_synergy_and_anti_synergy_reason_lines(self):
        s = self._FakeStore()
        rs = engine.card_reasons(
            s, aug_id=5, tier="S", pick_deltas=[(3, -2), (4, -1)],
        )
        self.assertEqual(len(rs), 1)
        self.assertEqual(rs[0]["kind"], engine.REASON_SYNERGY)
        self.assertEqual(rs[0]["text"], "이미 고른 '증강셋', '증강넷' 증강 (+3)")
        rs = engine.card_reasons(s, aug_id=5, tier="C", pick_deltas=[(7, 1)])
        self.assertEqual(rs[0]["kind"], engine.REASON_ANTI)
        self.assertEqual(rs[0]["text"], "이미 고른 '증강칠' 증강 (-1)")
        # both directions together
        rs = engine.card_reasons(s, aug_id=5, tier="B", pick_deltas=[(3, -2), (7, 1)])
        self.assertEqual([r["kind"] for r in rs], [engine.REASON_SYNERGY, engine.REASON_ANTI])
        self.assertIn("(+2)", rs[0]["text"])
        self.assertIn("(-1)", rs[1]["text"])
        # colour badge already says synergy/anti: no word / arrow / '단계' left
        for r in rs:
            for banned in ("시너지", "역시너지", "단계", "→", "↗", "↘", "↑", "↓", "▲", "▼"):
                self.assertNotIn(banned, r["text"], r["text"])

    def test_build_fit_reason_lines(self):
        s = self._FakeStore()
        rs = engine.card_reasons(s, aug_id=5, tier="A", build_type="tank", build_fit=-1)
        self.assertEqual(rs[0]["kind"], engine.REASON_FIT)
        self.assertEqual(rs[0]["text"], "선택한 탱커 빌드에 잘 맞아요.")
        rs = engine.card_reasons(s, aug_id=5, tier="C", build_type="crit", build_fit=2)
        self.assertEqual(rs[0]["kind"], engine.REASON_FIT_BAD)
        self.assertEqual(rs[0]["text"], "선택한 치명타 빌드와 안 맞아요.")
        # neutral fit adds nothing, and a plain A-tier gets no filler line either
        rs = engine.card_reasons(s, aug_id=5, tier="A", build_type="tank", build_fit=0)
        self.assertEqual(rs, [])

    def test_fixed_item_reason_line(self):
        s = self._FakeStore()
        # the hardcoded augment→item map is gone: 2141 has no item reason now
        self.assertEqual(engine.card_reasons(s, aug_id=2141, tier="A"), [])
        # 3081 (운명의 무기) -> champion's onnj.gg weapon item
        champ = {"weapon": {"items": [2517], "strong": False}}
        rs = engine.card_reasons(s, aug_id=3081, tier="B", champion=champ)
        self.assertEqual(len(rs), 1)
        self.assertEqual(rs[0]["kind"], engine.REASON_ITEM)
        self.assertEqual(rs[0]["text"], "이 증강을 고르면 운명템 아이템을 함께 올려요.")
        # plain mid-tier augment → no reason line at all (no filler text)
        for tier in ("A", "B", "C"):
            self.assertEqual(engine.card_reasons(s, aug_id=5, tier=tier), [], tier)
        # tier-restating sentences are gone: S / D / must never repeat the badge
        for tier in ("S", "D", "E"):
            self.assertEqual(engine.card_reasons(s, aug_id=5, tier=tier), [], tier)
        # special notes are still emitted next to an extreme tier
        rs = engine.card_reasons(s, aug_id=5, tier="S", pick_deltas=[(3, -2)])
        self.assertEqual([r["kind"] for r in rs], [engine.REASON_SYNERGY])

    def test_no_filler_reason_lines_anywhere(self):
        """Tier-restating filler lines are gone for every tier."""
        s = self._FakeStore()
        banned = ("무난하게", "무난해요", "남기기 좋아요", "지금 가장 좋은 선택",
                  "우선순위가 낮은 증강이에요.", "낮은 증강이에요", "최우선 추천",
                  "평균", "핵심 증강이에요", "전체 기준", "티어예요")
        for tier in ("S", "A", "B", "C", "D", "E"):
            for kw in (dict(), dict(build_fit=0, build_type="tank")):
                rs = engine.card_reasons(s, aug_id=5, tier=tier, **kw)
                self.assertEqual(rs, [], (tier, kw))
                for r in rs:
                    for bad in banned:
                        self.assertNotIn(bad, r["text"], (tier, r))
        # the removed constant must not come back
        self.assertFalse(hasattr(engine, "REASON_TIER"))

    def test_risky_and_no_data_reason_lines(self):
        s = self._FakeStore()
        rs = engine.card_reasons(s, aug_id=5, tier="C", risky={"tier": "S", "partners": ["X", "Y"]})
        self.assertEqual(rs[0]["kind"], engine.REASON_RISKY)
        self.assertEqual(rs[0]["text"], "다음 증강에서 'X', 'Y' 같은 짝이 뜨면 최대 S티어예요.")
        # partners capped at 3
        rs = engine.card_reasons(s, aug_id=5, tier="C", risky={"tier": "A", "partners": ["a", "b", "c", "d"]})
        self.assertEqual(rs[0]["text"], "다음 증강에서 'a', 'b', 'c' 같은 짝이 뜨면 최대 A티어예요.")
        rs = engine.card_reasons(s, aug_id=5, tier=None)
        # no champion tier, no global stats → one short grey no-data note
        self.assertEqual(rs, [{"kind": engine.REASON_NO_DATA,
                               "text": "표본 부족 · 추천 데이터 없음"}], rs)

    def test_no_champion_tier_never_restates_average_and_marks_only_truly_no_data(self):
        """tier is None → no '평균 X티어예요' line; only a truly stat-less card gets nodata."""
        base = self._FakeStore

        # ① global tier aggregate exists → the `전체 평균 C` pill says it; no reason line
        class _GlobalStore(base):
            def global_augment_stats(self, aid):
                return {"id": int(aid), "count": 87, "avg_index": 3.09, "avg_tier": "C"}

            def augment(self, aid):
                return {"id": int(aid), "name": "X", "text": "<b>설명</b>도 있지만 티어 집계 우선."}

        rs = engine.card_reasons(_GlobalStore(), aug_id=5, tier=None)
        self.assertEqual(rs, [])

        # ② no aggregate → genuinely lacking stats: short nodata note (no description summary)
        class _TextOnlyStore(base):
            def global_augment_stats(self, aid):
                return None

            def augment(self, aid):
                return {
                    "id": int(aid), "name": "X",
                    "text": "<b>추가 체력</b>이 물리 관통력으로 전환됩니다. 물리 관통력을 얻습니다.",
                }

        rs = engine.card_reasons(_TextOnlyStore(), aug_id=5, tier=None)
        self.assertEqual(rs, [{"kind": engine.REASON_NO_DATA,
                               "text": "표본 부족 · 추천 데이터 없음"}])
        self.assertLessEqual(len(rs[0]["text"]), 20)

        # ③ neither tier stats nor a description → same short nodata note
        class _EmptyStore(base):
            def global_augment_stats(self, aid):
                return None

            def augment(self, aid):
                return {"id": int(aid), "name": "X", "unlisted": True, "text": ""}

        rs = engine.card_reasons(_EmptyStore(), aug_id=5, tier=None)
        self.assertEqual(rs, [{"kind": engine.REASON_NO_DATA,
                               "text": "표본 부족 · 추천 데이터 없음"}])

        # ④ a special note beats the no-data note (the card is explained already)
        rs = engine.card_reasons(_EmptyStore(), aug_id=5, tier=None, pick_deltas=[(3, -2)])
        self.assertEqual([r["kind"] for r in rs], [engine.REASON_SYNERGY])

    def test_card_reasons_are_short_without_tier_shift_phrases(self):
        """Every reason line is one concise sentence — no 'tier up/down' arithmetic tails."""
        s = self._FakeStore()
        banned = [
            "한 티어", "티어 올라", "티어 내려", "티어 상승", "티어 하락",
            "평가가 올라", "평가가 내려", "단계 올라", "단계 내려", "단계 더",
            "단계 낮게", "기본 티어보다", "무난하게", "남기기 좋아요",
            "지금 가장 좋은 선택",
        ]
        cases = [
            dict(aug_id=5, tier="S", pick_deltas=[(3, -2)]),
            dict(aug_id=5, tier="B", build_type="tank", build_fit=-1),
            dict(aug_id=5, tier="A", pick_deltas=[(3, -2), (4, -1)]),
            dict(aug_id=5, tier="C", pick_deltas=[(7, 1)]),
            dict(aug_id=5, tier="B", pick_deltas=[(3, -2), (7, 1)]),
            dict(aug_id=5, tier="A", build_type="tank", build_fit=-1),
            dict(aug_id=5, tier="C", build_type="crit", build_fit=2),
            dict(aug_id=3081, tier="B", champion={"weapon": {"items": [2517]}}),
            dict(aug_id=5, tier="C", risky={"tier": "S", "partners": ["X", "Y"]}),
            dict(aug_id=5, tier="D", pick_deltas=[(7, 1)]),
        ]
        for kw in cases:
            rs = engine.card_reasons(s, **kw)
            self.assertTrue(rs, kw)
            for r in rs:
                for bad in banned:
                    self.assertNotIn(bad, r["text"], (kw, r["text"]))
                self.assertLessEqual(len(r["text"]), 70, (kw, r["text"]))

    def test_only_special_notes_remain_in_reason_lines(self):
        """특이사항(시너지·역시너지·빌드 궁합·운명의 무기·고점)만 남고 나머지는 빈 목록."""
        s = self._FakeStore()
        # S/A/B/C/D + must concept (pill only) with no specials → empty
        for tier in ("S", "A", "B", "C", "D"):
            self.assertEqual(engine.card_reasons(s, aug_id=5, tier=tier), [], tier)
        # special notes still come out exactly as before
        self.assertEqual(
            engine.card_reasons(s, aug_id=5, tier="B", pick_deltas=[(3, -2)]),
            [{"kind": engine.REASON_SYNERGY, "text": "이미 고른 '증강셋' 증강 (+2)"}],
        )
        self.assertEqual(
            engine.card_reasons(s, aug_id=5, tier="B", pick_deltas=[(7, 1)]),
            [{"kind": engine.REASON_ANTI, "text": "이미 고른 '증강칠' 증강 (-1)"}],
        )
        self.assertEqual(
            engine.card_reasons(s, aug_id=5, tier="A", build_type="tank", build_fit=-1),
            [{"kind": engine.REASON_FIT, "text": "선택한 탱커 빌드에 잘 맞아요."}],
        )
        self.assertEqual(
            engine.card_reasons(s, aug_id=5, tier="A", build_type="tank", build_fit=1),
            [{"kind": engine.REASON_FIT_BAD, "text": "선택한 탱커 빌드와 안 맞아요."}],
        )
        self.assertEqual(
            engine.card_reasons(s, aug_id=3081, tier="B", champion={"weapon": {"items": [2517]}}),
            [{"kind": engine.REASON_ITEM,
              "text": "이 증강을 고르면 운명템 아이템을 함께 올려요."}],
        )
        risky = engine.card_reasons(s, aug_id=5, tier="C", risky={"tier": "S", "partners": ["X", "Y"]})
        self.assertEqual([r["kind"] for r in risky], [engine.REASON_RISKY])
        # no tier-restating constant or description-summary helper is left behind
        self.assertFalse(hasattr(engine, "REASON_TIER"))
        self.assertFalse(hasattr(engine, "_augment_text_summary"))

    def test_build_shop_item_set_structure(self):
        class _S:
            item_name = staticmethod(lambda i: f"item{i}")

        view = {
            "recommended": {
                "builds": [{
                    "camp": None, "steps": 3,
                    "items": [
                        {"id": 3084, "name": "강철심장", "order": 1, "dim": False},
                        {"id": 3046, "name": "유령 무희", "order": 2, "dim": False},
                        {"id": 3036, "name": "도미닉", "order": 3, "dim": False},
                        {"id": 3031, "name": "무한의 대검", "order": None, "dim": True},
                    ],
                    "weapon": {"items": [2517, 9999], "strong": False},
                }],
                "weapon_hint": "운명의 무기 추천: item2517",
            }
        }
        s = engine.build_shop_item_set(view, 86, "가렌")
        self.assertIsNotNone(s)
        self.assertEqual(s["title"], "[ARAM Mayhem] 가렌")
        self.assertEqual(s["uid"], engine.ITEM_SET_UID)
        self.assertEqual(s["type"], "custom")
        self.assertEqual(s["map"], "any")
        self.assertEqual(s["mode"], "any")
        self.assertFalse(s["priority"])
        self.assertEqual(s["sortrank"], 0)
        self.assertEqual(s["associatedChampions"], [86])
        self.assertEqual([b["type"] for b in s["blocks"]],
                         ["추천 코어 순서", "이후 후보", "운명의 무기"])
        self.assertEqual(s["blocks"][0]["items"], [
            {"id": "3084", "count": 1}, {"id": "3046", "count": 1}, {"id": "3036", "count": 1},
        ])
        self.assertEqual(s["blocks"][1]["items"], [{"id": "3031", "count": 1}])
        self.assertEqual(s["blocks"][2]["items"], [{"id": "2517", "count": 1}, {"id": "9999", "count": 1}])
        # JSON-serialisable (this is what goes over the LCU HTTP PUT)
        json.dumps(s)

    def test_build_shop_item_set_title_prefix_and_empty(self):
        view = {"main_build": {"title": "t", "builds": [{
            "steps": 0, "items": [{"id": 1001}, {"id": 1002}], "weapon": None,
        }]}}
        s = engine.build_shop_item_set(view, None, "가렌")
        self.assertEqual(s["title"], "[ARAM Mayhem] 가렌")
        self.assertEqual([b["type"] for b in s["blocks"]], ["추천 아이템"])
        self.assertNotIn("associatedChampions", s)
        s2 = engine.build_shop_item_set(view, 86, "가렌", title="내 가렌 빌드")
        self.assertEqual(s2["title"], "[ARAM Mayhem] 내 가렌 빌드")
        s3 = engine.build_shop_item_set(view, 86, "가렌", title="[ARAM Mayhem] 이미 붙음")
        self.assertEqual(s3["title"], "[ARAM Mayhem] 이미 붙음")
        self.assertIsNone(engine.build_shop_item_set(None, 86, "가렌"))
        self.assertIsNone(engine.build_shop_item_set({}, 86, "가렌"))
        self.assertIsNone(engine.build_shop_item_set({"recommended": {"builds": [{"items": []}]}}, 86, "가렌"))


@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class RealDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = engine.DataStore.load()

    def test_counts_and_metadata(self):
        s = self.store
        self.assertEqual(len(s.champions), 173)
        self.assertEqual(len(s.augments), 326)
        self.assertEqual(len(s.listed_augments), 235)
        self.assertEqual(len(s.synergy), 235)
        self.assertEqual(len(s.item_names), 102)
        self.assertEqual(len(s.sprite_icons), 197)
        self.assertTrue(s.version)
        self.assertTrue(s.sprite_path and Path(s.sprite_path).exists())
        # every listed augment maps to a sprite cell
        missing = [a["id"] for a in s.listed_augments if s.sprite_cell.get(int(a["id"]), -1) < 0]
        self.assertEqual(missing, [])
        # 19 shared cells / 62 listed augments share icons, 173 are unique
        unique = [aid for aid, cell in s.sprite_cell.items() if len(s.cell_augments[cell]) == 1]
        shared = [aid for aid, cell in s.sprite_cell.items() if len(s.cell_augments[cell]) > 1]
        self.assertEqual((len(unique), len(shared)), (178, 57))

    def test_all_champions_consistency(self):
        s = self.store
        for ch in s.champions:
            self.assertEqual(len(ch["tiers"]), 5, ch["id"])
            self.assertLessEqual(len(ch["items"]), 6)
            for b in ch.get("builds", []) or []:
                self.assertIn(b["type"], engine.BUILD_TYPE_LABELS)
            res = engine.build_for_picks(ch, [])
            self.assertTrue(res, ch["id"])
            for r in res:
                self.assertLessEqual(len(r["items"]), 6)
                self.assertLessEqual(r["steps"], len(r["items"]))
                # no duplicate items
                self.assertEqual(len(r["items"]), len(set(r["items"])))

    def test_golden_verdict_matches_site_js(self):
        """These exact outputs were produced by running the original ONNJ
        client chunk functions in a JS engine (quickjs) against the same data."""
        s = self.store
        garen = s.champion("Garen")
        slots = [
            {"id": 2100, "left": 1, "bonus": 0, "rarity": 2},
            {"id": 3063, "left": 1, "bonus": 0, "rarity": 1},
            {"id": 3075, "left": 0, "bonus": 0, "rarity": 2},
        ]
        pool3 = s.pool_for_rarity(3)
        v = engine.verdict(slots, [], garen["tiers"], s.synergy, pool3)
        self.assertEqual(v["better"], 40)
        self.assertEqual(v["total"], 47)
        self.assertIsNone(v["take"])
        self.assertEqual(v["reroll"], [3063])
        self.assertEqual(
            [(e["id"], e["base"], e["tier"], e["score"]) for e in v["ranked"]],
            [(2100, "D", "D", 4), (3063, "D", "D", 4), (3075, None, None, 5)],
        )

    def test_golden_build_matches_site_js(self):
        """Stats-only build: no hardcoded augment→item map; only the onnj.gg
        weapon item (3081) is added, and EXCLUSIVE_GROUPS still filters clashes."""
        s = self.store
        garen = s.champion("Garen")
        r = engine.build_for_picks(garen, [1152, 2141, 3081], None)[0]
        self.assertEqual(r["items"], [2517, 3084, 6631, 3046])
        self.assertEqual(len(r["items"]), len(set(r["items"])))
        self.assertFalse(engine.exclusive_conflict(r["items"], ignore_duplicates=True))
        self.assertEqual(r["steps"], 4)
        self.assertEqual(r["weapon"], {"items": [2517], "strong": False})

        r = engine.build_for_picks(garen, [1152, 2141, 3081], "crit")[0]
        self.assertEqual(r["items"], [2517, 3084, 6631, 3046])
        self.assertEqual(r["steps"], 4)
        self.assertFalse(engine.exclusive_conflict(r["items"], ignore_duplicates=True))

        r = engine.build_for_picks(garen, [1361, 3081], "tank")[0]
        # 1361 no longer injects Immolate items; the build is pure onnj.gg stats
        self.assertEqual(r["items"], [2517, 3084, 3083, 3075, 2502, 3065])
        self.assertNotIn(3068, r["items"])
        self.assertNotIn(6664, r["items"])
        self.assertEqual(r["steps"], 0)
        self.assertFalse(engine.exclusive_conflict(r["items"], ignore_duplicates=True))

    def test_build_for_picks_filters_orders_pool_and_shop_item_set_exclusive(self):
        """Sunfire Aegis + Hollow Radiance must never be recommended together,
        and orders/pool/shop item set all pass through the exclusive filter."""
        s = self.store
        for champ in s.champions[:40]:
            for picks in ([1361], [1361, 3081], [2141]):
                for bt in [None] + [b.get("type") for b in (champ.get("builds") or [])]:
                    res = engine.build_for_picks(champ, picks, bt)
                    for r in res:
                        ids = [int(x) for x in r["items"]]
                        self.assertEqual(len(ids), len(set(ids)))
                        self.assertFalse(engine.exclusive_conflict(ids, ignore_duplicates=True), (champ["id"], picks, bt, ids))
                        self.assertFalse(3068 in ids and 6664 in ids, (champ["id"], picks, bt))
        # pool/order stage: a fake champion whose best order clashes with its
        # onnj.gg weapon item (3081) must fall back to an exclusive-safe order
        champ = {
            "id": "T", "name": "테스트", "key": 1,
            "tiers": [[1], [2], [3], [4], [5]],
            "must": [], "weapon": {"items": [3068], "strong": False},
            "items": [9998, 9997, 9996, 9995, 9994, 9993],
            "camps": None,
            "orders": [
                {"ids": [6664, 9998, 9997], "win": 99.0},   # clashes with weapon 3068 (Immolate)
                {"ids": [9998, 9997, 9996], "win": 40.0},   # safe alternative
            ],
            "pool": [
                {"id": 6664, "value": 9.0, "pick": 50.0},   # clashes with weapon 3068
                {"id": 9995, "value": 1.0, "pick": 20.0},
            ],
            "gain": {}, "out": {}, "with": {},
        }
        r = engine.build_for_picks(champ, [3081])[0]
        self.assertEqual(r["items"][0], 3068)          # weapon item kept first
        self.assertNotIn(6664, r["items"])             # clashing order/pool item dropped
        self.assertIn(9995, r["items"])
        self.assertEqual(r["items"], [3068, 9998, 9997, 9996, 9995])
        self.assertEqual(r["steps"], 4)                # weapon + safe 3-item order
        # shop item set guard: even a pre-built view with both is filtered
        view = {"recommended": {"builds": [{"steps": 2, "items": [
            {"id": 3068}, {"id": 6664}, {"id": 3084}, {"id": 3068},
        ], "weapon": {"items": [6664, 3110]}}]}}
        iset = engine.build_shop_item_set(view, 86, "가렌")
        set_ids = [i["id"] for b in iset["blocks"] for i in b["items"]]
        self.assertEqual(set_ids, ["3068", "3084", "3110"])

    def test_golden_risky_matches_site_js(self):
        s = self.store
        garen = s.champion("Garen")
        ranked = engine.score_cards([1392], [], garen["tiers"], s.synergy)
        self.assertEqual(ranked[0]["tier"], "C")
        r = engine.risky_pick(ranked[0], [], garen["tiers"], s.synergy, 2)
        self.assertEqual(r["tier"], "S")
        self.assertEqual(r["partners"], [1329, 12317])

    def test_view_model_flow(self):
        s = self.store
        st = engine.empty_state()
        self.assertEqual(engine.current_step(s, st), "champion")
        st["champion"] = "Garen"
        # 등급 step removed: the champion leads straight to the unified 증강 offers
        self.assertEqual(engine.current_step(s, st), "offers")
        st["rarity"] = 2
        self.assertEqual(engine.current_step(s, st), "offers")
        pool = s.pool_for_rarity(2)
        for aid in pool[:3]:
            st = engine.pick_offer_augment(s, st, aid)
        self.assertEqual(len(st["slots"]), 3)
        self.assertEqual(engine.current_step(s, st), "verdict")
        view = engine.compute_view(s, st)
        self.assertEqual(view["step"], "verdict")
        self.assertEqual(len(view["cards"]), 3)
        v = view["verdict"]
        actions = {c["id"]: c["action"] for c in view["cards"]}
        if v["take"] is not None:
            self.assertEqual(actions[v["take"]], "take")
            self.assertTrue(view["headline"].endswith("고르세요!"))
        else:
            self.assertTrue(view["subline"])
            for rid in v["reroll"]:
                self.assertEqual(actions[rid], "reroll")
        # taking a card adds it to picks and clears the offers
        st2 = engine.take_card(s, st, st["slots"][0]["id"])
        self.assertEqual(st2["picks"], [st["slots"][0]["id"]])
        self.assertEqual(st2["slots"], [])
        self.assertEqual(engine.current_step(s, st2), "offers")
        # each card has a 6-slot build with names
        for card in view["cards"]:
            self.assertTrue(card["build"])
            self.assertLessEqual(len(card["build"][0]["items"]), 6)
            self.assertTrue(all(it["name"] for it in card["build"][0]["items"]))

    def test_rarity_is_derived_without_a_grade_step(self):
        """No 등급 step: rarity 0 + offered slots → rarity from the slots themselves."""
        s = self.store
        pool = s.pool_for_rarity(2)
        st = engine.empty_state(champion="Garen")
        for aid in pool[:3]:
            st = engine.pick_offer_augment(s, st, aid)
        self.assertEqual(st["rarity"], 0)
        self.assertEqual(engine.state_rarity(s, st), 2)
        view = engine.compute_view(s, st)
        self.assertEqual(view["step"], "verdict")
        self.assertEqual(view["offers_rarity"], 2)
        self.assertEqual(len(view["cards"]), 3)
        # mixed rarities: the most common one wins
        pooled = list(s.pool_for_rarity(2)[:2]) + list(s.pool_for_rarity(3)[:1])
        st2 = engine.empty_state(champion="Garen")
        for aid in pooled:
            st2 = engine.pick_offer_augment(s, st2, aid)
        self.assertEqual(engine.state_rarity(s, st2), 2)
        # no slots and no rarity → still 0 (offers page, nothing to judge yet)
        self.assertEqual(engine.state_rarity(s, engine.empty_state(champion="Garen")), 0)

    def test_reroll_flow(self):
        s = self.store
        st = engine.empty_state(champion="Garen", rarity=2)
        pool = s.pool_for_rarity(2)
        for aid in pool[:3]:
            st = engine.pick_offer_augment(s, st, aid)
        st = engine.start_reroll(st, 1)
        self.assertEqual(st["replacing"], 1)
        self.assertEqual(engine.current_step(s, st), "offers")
        # after reroll, offers stay at the same rarity (no automatic upgrade)
        view = engine.compute_view(s, st)
        self.assertEqual(view["offers_rarity"], 2)
        new_aug = s.pool_for_rarity(2)[10]
        st = engine.pick_offer_augment(s, st, new_aug)
        self.assertEqual(st["replacing"], None)
        self.assertEqual(st["rerolls"], 1)
        self.assertEqual(st["slots"][1]["id"], new_aug)
        self.assertEqual(st["slots"][1]["left"], 0)

    def test_offers_are_capped_at_three_cards(self):
        s = self.store
        st = engine.empty_state(champion="Garen", rarity=2)
        pool = s.pool_for_rarity(2)
        for aid in pool[:4]:
            st = engine.pick_offer_augment(s, st, aid)
        self.assertEqual(len(st["slots"]), engine.STANDARD_OFFERS)
        self.assertEqual(engine.compute_view(s, st)["offers"], 3)
        self.assertEqual(engine.compute_view(s, st)["rounds"], engine.ROUND_COUNT)

    def test_random_draw_and_detection_apply(self):
        s = self.store
        rng = random.Random(7)
        st = engine.empty_state(champion="Garen", rarity=2)
        st = engine.random_draw(s, st, rng)
        self.assertEqual(len(st["slots"]), 3)
        self.assertEqual(len({x["id"] for x in st["slots"]}), 3)
        for x in st["slots"]:
            self.assertEqual(s.rarity_of(x["id"]), 2)
        # apply detection: new set of 3 augments (rarity 2), one of them was on the table
        seeded = engine.empty_state(champion="Garen", rarity=2)
        pool2 = s.pool_for_rarity(2)
        for aid in pool2[:3]:
            seeded = engine.pick_offer_augment(s, seeded, aid)
        new_ids = [pool2[0], pool2[20], pool2[21]]
        st2 = engine.apply_detected_cards(s, seeded, new_ids)
        self.assertIsNotNone(st2)
        self.assertEqual([x["id"] for x in st2["slots"]], new_ids)
        self.assertEqual(st2["rarity"], 2)
        self.assertEqual(st2["rerolls"], 1)   # overlapped old slots -> reroll counted
        # detection containing an already-picked augment is rejected
        st3 = engine.take_card(s, st2, new_ids[0])
        self.assertIsNone(engine.apply_detected_cards(s, st3, new_ids))

    def test_search(self):
        s = self.store
        self.assertTrue(engine.match_query("가렌", "가렌"))
        self.assertTrue(engine.match_query("가렌", "ㄱㄹ"))
        self.assertTrue(engine.match_query("가라앉은 자의 축복", "ㄱㄹㅇ"))
        self.assertFalse(engine.match_query("가렌", "ㅋㅋ"))
        res = s.search_champions("ㄱㄹ")
        self.assertTrue(any(c["id"] == "Garen" for c in res))
        res = s.search_augments(rarity=3, exclude=[2054])
        self.assertTrue(all(a["rarity"] == 3 for a in res))
        self.assertNotIn(2054, [a["id"] for a in res])

    def test_risky_text_in_view(self):
        s = self.store
        st = engine.empty_state(champion="Garen", rarity=1)
        # put 1392 (C tier for Garen) on the table along with 2 others
        pool1 = s.pool_for_rarity(1)
        others = [a for a in pool1 if a != 1392][:2]
        for aid in [1392] + others:
            st = engine.pick_offer_augment(s, st, aid)
        view = engine.compute_view(s, st)
        card = next(c for c in view["cards"] if c["id"] == 1392)
        self.assertIsNotNone(card["risky"])
        self.assertIn("승리를 보장하지 않습니다", card["risky"]["text"])
        self.assertIn("최대 S티어", card["risky"]["text"])
        # new: machine-readable reason lines under the card
        kinds = [r["kind"] for r in card["reasons"]]
        self.assertIn(engine.REASON_RISKY, kinds)
        risky_line = next(r["text"] for r in card["reasons"] if r["kind"] == engine.REASON_RISKY)
        self.assertTrue(risky_line.startswith("다음 증강에서 '"))
        self.assertIn("최대 S티어예요.", risky_line)
        self.assertEqual(card["reasons_text"], [r["text"] for r in card["reasons"]])

    def test_view_reasons_synergy_lines_real_data(self):
        s = self.store
        garen = s.champion("Garen")
        tier_ids = [int(x) for row in garen["tiers"] for x in row]
        listed = {int(a["id"]): a for a in s.listed_augments}
        # find (offer a, pick p) where p sits in a's first synergy group (-2 buckets)
        found_good = None
        for a_id in tier_ids:
            if a_id not in listed:
                continue
            for g_idx, group in enumerate(s.synergy.get(a_id, [])):
                if g_idx == 0 and len(group) >= 1:
                    p = next((x for x in group if x in listed and x != a_id), None)
                    if p is not None:
                        found_good = (a_id, p)
                        break
            if found_good:
                break
        self.assertIsNotNone(found_good, "no synergy pair found for Garen")
        a_id, p_id = found_good
        rarity = s.rarity_of(a_id) or 2
        same_rarity = [x for x in s.pool_for_rarity(rarity) if x not in (a_id, p_id)][:2]
        st = engine.empty_state(champion="Garen", rarity=rarity, picks=[p_id])
        for aid in [a_id] + same_rarity:
            st = engine.pick_offer_augment(s, st, aid)
        view = engine.compute_view(s, st)
        card = next(c for c in view["cards"] if c["id"] == a_id)
        syn = [r for r in card["reasons"] if r["kind"] == engine.REASON_SYNERGY]
        self.assertEqual(len(syn), 1, card["reasons"])
        self.assertEqual(syn[0]["text"], f"이미 고른 '{s.augment_name(p_id)}' 증강 (+2)")
        # per-pick deltas exposed with the real bucket value
        self.assertIn([int(p_id), -2], card["pick_deltas"])

    def test_view_reasons_build_fit_and_fixed_item_real_data(self):
        s = self.store
        # a champion that has build types with 'moved' tier shifts
        target = None
        for ch in s.champions:
            for b in ch.get("builds", []) or []:
                moved = b.get("moved") or {}
                for k, v in moved.items():
                    try:
                        aid = int(k)
                    except ValueError:
                        continue
                    base_idx = next((i for i, row in enumerate(ch["tiers"]) if aid in row), -1)
                    if base_idx >= 0 and int(v) != base_idx and aid in s.augment_by_id:
                        target = (ch, b["type"], aid, int(v) - base_idx)
                        break
                if target:
                    break
            if target:
                break
        self.assertIsNotNone(target, "no build-type tier shift found")
        ch, btype, aid, delta = target
        rarity = s.rarity_of(aid) or 2
        others = [x for x in s.pool_for_rarity(rarity) if x != aid][:2]
        st = engine.empty_state(champion=ch["id"], build=btype, rarity=rarity)
        for x in [aid] + others:
            st = engine.pick_offer_augment(s, st, x)
        view = engine.compute_view(s, st)
        card = next(c for c in view["cards"] if c["id"] == aid)
        fit_kind = engine.REASON_FIT if delta < 0 else engine.REASON_FIT_BAD
        fit_lines = [r["text"] for r in card["reasons"] if r["kind"] == fit_kind]
        self.assertEqual(len(fit_lines), 1, card["reasons"])
        label = engine.BUILD_TYPE_LABELS[btype]
        if delta < 0:
            self.assertEqual(fit_lines[0], f"선택한 {label} 빌드에 잘 맞아요.")
        else:
            self.assertEqual(fit_lines[0], f"선택한 {label} 빌드와 안 맞아요.")

        # weapon item line from onnj.gg champion.weapon (3081 -> Garen's 2517)
        garen = s.champion("Garen")
        rar = s.rarity_of(3081) or 2
        st2 = engine.empty_state(champion="Garen", rarity=rar)
        for x in [3081] + [p for p in s.pool_for_rarity(rar) if p != 3081][:2]:
            st2 = engine.pick_offer_augment(s, st2, x)
        view2 = engine.compute_view(s, st2)
        card2 = next(c for c in view2["cards"] if c["id"] == 3081)
        item_lines = [r["text"] for r in card2["reasons"] if r["kind"] == engine.REASON_ITEM]
        self.assertEqual(len(item_lines), 1)
        self.assertTrue(item_lines[0].startswith("이 증강을 고르면 "))
        self.assertIn(s.item_name(2517), item_lines[0])
        _ = garen

    def test_view_reasons_global_tier_when_champion_tier_none(self):
        s = self.store
        garen = s.champion("Garen")
        known = s.tier_set(garen)
        unknown = next(int(a["id"]) for a in s.listed_augments if int(a["id"]) not in known)
        rarity = s.rarity_of(unknown) or 2
        others = [x for x in s.pool_for_rarity(rarity) if x != unknown][:2]
        st = engine.empty_state(champion="Garen", rarity=rarity)
        for x in [unknown] + others:
            st = engine.pick_offer_augment(s, st, x)
        view = engine.compute_view(s, st)
        card = next(c for c in view["cards"] if c["id"] == unknown)
        self.assertIsNone(card["tier"])
        stats = s.global_augment_stats(unknown)
        self.assertIsNotNone(stats)
        self.assertEqual(card["global_tier"], stats["avg_tier"])
        # the `전체 평균 X` pill says the tier — no reason line repeats it
        self.assertEqual(card["reasons"], [])

    def test_global_stats_and_no_data_note_real_data(self):
        s = self.store
        # global tier aggregate covers most listed augments and is bounded by the roster
        with_stats = [a for a in s.augments if s.global_augment_stats(int(a["id"]))]
        self.assertGreaterEqual(len(with_stats), 200)
        for a in with_stats:
            aid = int(a["id"])
            st = s.global_augment_stats(aid)
            self.assertEqual(st["id"], aid)
            self.assertGreater(st["count"], 0)
            self.assertLessEqual(st["count"], len(s.champions))
            self.assertIn(st["avg_tier"], engine.TIER_LETTERS)
            # global average lives in the header pill only — never as a reason sentence
            self.assertEqual(engine.card_reasons(s, aug_id=aid, tier=None), [], aid)
        # spot-check one count against a direct scan of every champion's tiers
        sample = int(with_stats[0]["id"])
        manual = sum(1 for c in s.champions if any(sample in row for row in c["tiers"]))
        self.assertEqual(s.global_augment_stats(sample)["count"], manual)
        # augment without any stats → one short grey no-data note
        nodata = [a for a in s.augments if not s.global_augment_stats(int(a["id"]))]
        if nodata:
            rs = engine.card_reasons(s, aug_id=int(nodata[0]["id"]), tier=None)
            self.assertEqual(rs, [{"kind": engine.REASON_NO_DATA,
                                   "text": "표본 부족 · 추천 데이터 없음"}])

    def test_recommended_and_item_set_real_data(self):
        s = self.store
        garen = s.champion("Garen")
        st = engine.empty_state(champion="Garen", rarity=2)
        view = engine.compute_view(s, st)
        # recommended build is available from the start (before any pick)
        self.assertIn("recommended", view)
        self.assertTrue(view["recommended"]["builds"])
        item_set = engine.build_shop_item_set(view, garen["key"], garen["name"])
        self.assertIsNotNone(item_set)
        self.assertEqual(item_set["title"], "[ARAM Mayhem] 가렌")
        self.assertEqual(item_set["uid"], engine.ITEM_SET_UID)
        self.assertEqual(item_set["associatedChampions"], [86])
        self.assertGreaterEqual(len(item_set["blocks"]), 1)
        self.assertTrue(all(b["items"] for b in item_set["blocks"]))

        # golden build case: fixed Hydra/Immolate duplicates are now filtered out
        # (auto mode keeps recommending past round 4 → 4 picks still give the
        # same recommended build / shop item set)
        st2 = engine.empty_state(champion="Garen", rarity=2, picks=[1152, 2141, 3081, 1392])
        view2 = engine.compute_view(s, st2)
        self.assertEqual(view2["step"], "offers")
        self.assertNotIn("encounter", view2)
        item_set2 = engine.build_shop_item_set(view2, garen["key"], garen["name"])
        self.assertIsNotNone(item_set2)
        ids2 = [i["id"] for b in item_set2["blocks"] for i in b["items"]]
        self.assertEqual(ids2, ["2517", "3084", "6631", "3046"])
        self.assertEqual(len(ids2), len(set(ids2)))
        int_ids = [int(x) for x in ids2]
        self.assertFalse(engine.exclusive_conflict(int_ids, ignore_duplicates=True))
        self.assertNotIn("6664", ids2)
        # weapon block is not duplicated when the weapon item is already in the core list
        self.assertNotIn("운명의 무기", [b["type"] for b in item_set2["blocks"]])


@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class HighestScopeSearchTests(unittest.TestCase):
    """Regression: searching '최상급조준경' must find '최상급 조준경 부착' (id 1115)."""

    @classmethod
    def setUpClass(cls):
        cls.s = engine.DataStore.load()

    def test_highest_scope_name_has_spaces_and_is_listed(self):
        aug = self.s.augment(1115)
        self.assertIsNotNone(aug)
        self.assertEqual(aug["name"], "최상급 조준경 부착")
        self.assertEqual(int(aug["rarity"]), 3)
        self.assertFalse(aug.get("unlisted"))

    def test_search_variants_find_it(self):
        for q in ("최상급조준경", "최상급 조준경", "최상급", "조준경", "ㅊㅅㄱ", "ㅊㅅㄱㅈㅈㄱ", "ctrwwr"):
            ids = [int(a["id"]) for a in self.s.search_augments_unified(q, limit=10)]
            self.assertIn(1115, ids, q)
            plain = [int(a["id"]) for a in self.s.search_augments(q)]
            self.assertIn(1115, plain, q)

    def test_decomposed_nfd_query_still_matches(self):
        import unicodedata
        q = unicodedata.normalize("NFD", "최상급조준경")
        self.assertNotEqual(q, "최상급조준경")
        rows = self.s.search_augments_unified(q, limit=10)
        self.assertIn(1115, [int(a["id"]) for a in rows])

    def test_excluded_pick_is_the_only_filter(self):
        rows = self.s.search_augments_unified("최상급조준경", exclude=[1115], limit=10)
        self.assertNotIn(1115, [int(a["id"]) for a in rows])
        # excluding some other id never hides it
        rows = self.s.search_augments_unified("최상급조준경", exclude=[1170, 1071], limit=10)
        self.assertIn(1115, [int(a["id"]) for a in rows])


@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class DirectionOptionsTests(unittest.TestCase):
    """Stats-only build direction (onnj.gg archetypes) + owned-item dynamic build."""

    @classmethod
    def setUpClass(cls):
        cls.s = engine.DataStore.load()

    def test_archetypes_only_from_onnj_builds(self):
        jinx = self.s.champion("Jinx")
        rec = engine.build_direction_options(self.s, champion=jinx)
        self.assertEqual([o["id"] for o in rec["options"]], ["default", "crit", "lethality"])
        self.assertEqual([o["label"] for o in rec["options"]], ["기본", "치명타", "방관"])
        self.assertNotIn("role", rec)
        self.assertNotIn("threats", rec)
        self.assertNotIn("labels", rec)
        self.assertNotIn("has_enemies", rec)
        for o in rec["options"]:
            self.assertLessEqual(len(o["label"]), engine.MAX_DIRECTION_LABEL_LEN)
            self.assertNotIn(" ", o["label"])
            self.assertNotIn("대응", o["label"])

    def test_single_build_champion_hides_directions(self):
        lux = self.s.champion("Lux")
        rec = engine.build_direction_options(self.s, champion=lux)
        self.assertEqual(engine.archetype_ids(lux), ["default"])
        self.assertFalse(rec["show_directions"])
        self.assertEqual(rec["options"], [])
        self.assertEqual(len(rec["slots"]), 6)

    def test_owned_items_pinned_front_and_exclusive_excluded(self):
        jinx = self.s.champion("Jinx")
        rec = engine.build_direction_options(self.s, champion=jinx, owned_items=[3036])
        self.assertEqual(rec["slots"][0]["id"], 3036)
        self.assertTrue(rec["slots"][0]["owned"])
        self.assertIsNone(rec["slots"][0]["order"])
        self.assertEqual(rec["auto"], "crit")  # inferred from onnj.gg crit build items
        self.assertEqual(rec["selected"], "crit")
        self.assertEqual(len(rec["slots"]), 6)
        for o in rec["options"]:
            self.assertNotIn(3036, o["items"])
            self.assertNotIn(3033, o["items"])  # same Fatality group as 3036
            self.assertFalse(engine.exclusive_conflict([3036] + list(o["items"]), ignore_duplicates=True))

    def test_infer_build_type_uses_only_onnj_build_items(self):
        garen = self.s.champion("Garen")
        # blatantly non-onnj item id never infers a build type
        self.assertIsNone(engine.infer_build_type(garen, [999999]))
        tank_build = next((b for b in garen.get("builds") or [] if b.get("type") == "tank"), None)
        self.assertIsNotNone(tank_build)
        first = int((tank_build.get("items") or [0])[0])
        self.assertEqual(engine.infer_build_type(garen, [first]), "tank")

    def test_selected_build_type_and_explicit_selection(self):
        jinx = self.s.champion("Jinx")
        rec = engine.build_direction_options(self.s, champion=jinx, build_type="lethality")
        self.assertEqual(rec["selected"], "lethality")
        rec = engine.build_direction_options(self.s, champion=jinx, selected="crit")
        self.assertEqual(rec["selected"], "crit")
        # invalid selection falls back to auto/default
        rec = engine.build_direction_options(self.s, champion=jinx, selected="bogus")
        self.assertEqual(rec["selected"], "default")


@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class RerollDetectionTests(unittest.TestCase):
    """Auto-detect per-slot rerolls from the screen diff and stop offering rerolls."""

    @classmethod
    def setUpClass(cls):
        cls.store = engine.DataStore.load()

    def _garen_state(self):
        s = self.store
        pool = s.pool_for_rarity(2)
        st = engine.empty_state(champion="Garen", rarity=2)
        for i in (0, 10, 20):
            st = engine.pick_offer_augment(s, st, pool[i])
        return st, pool

    def test_single_slot_reroll_is_detected_and_never_gets_reroll_badge(self):
        s = self.store
        st, pool = self._garen_state()
        self.assertEqual(st["rerolled_slots"], [False, False, False])
        new_ids = [pool[0], pool[11], pool[20]]
        st2 = engine.apply_detected_cards(s, st, new_ids)
        self.assertIsNotNone(st2)
        self.assertEqual([x["id"] for x in st2["slots"]], new_ids)
        self.assertEqual(st2["rerolled_slots"], [False, True, False])
        self.assertEqual([x["left"] for x in st2["slots"]], [1, 0, 1])
        self.assertEqual(st2["rerolls"], 1)
        # re-detecting the same cards is idempotent (no extra reroll counted)
        st2b = engine.apply_detected_cards(s, st2, new_ids)
        self.assertEqual(st2b["rerolls"], 1)
        self.assertEqual(st2b["rerolled_slots"], [False, True, False])
        view = engine.compute_view(s, st2)
        card1 = next(c for c in view["cards"] if c["id"] == pool[11])
        self.assertTrue(card1["rerolled"])
        self.assertEqual(card1["left"], 0)
        self.assertNotEqual(card1["action"], "reroll")
        self.assertNotIn("리롤", card1["action_label"] or "")
        reroll_cards = [c for c in view["cards"] if c["action"] == "reroll"]
        self.assertNotIn(pool[11], [c["id"] for c in reroll_cards])

    def test_rerolled_or_spent_card_never_shows_keep_badge(self):
        """A card whose slot was already rerolled (or has no reroll left) never
        gets a 유지 / keep badge — even when it is the top-ranked card."""
        s = self.store
        pool = s.pool_for_rarity(2)
        st = engine.empty_state(champion="Garen", rarity=2)
        for i in (0, 10, 20):
            st = engine.pick_offer_augment(s, st, pool[i])
        # reroll ONLY slot 1 → its card is rerolled=True/left=0 while slots 0,2
        # can still reroll (so the round is NOT in the no-rerolls-left state)
        new_ids = [pool[0], pool[11], pool[20]]
        st2 = engine.apply_detected_cards(s, st, new_ids)
        view = engine.compute_view(s, st2)
        card = next(c for c in view["cards"] if c["id"] == pool[11])
        self.assertTrue(card["rerolled"])
        self.assertEqual(card["left"], 0)
        self.assertNotIn(card["action"], ("keep", "pick"))
        self.assertIsNone(card["action_label"])
        # force a variant where the rerolled card is the TOP ranked card too
        top_id = view["verdict"]["ranked"][0]["id"]
        st_top = {
            **st2,
            "slots": [
                {"id": top_id, "left": 0, "bonus": 0},
                {"id": pool[1], "left": 1, "bonus": 0},
                {"id": pool[2], "left": 1, "bonus": 0},
            ],
            "rerolled_slots": [True, False, False],
        }
        view_top = engine.compute_view(s, st_top)
        top_card = next(c for c in view_top["cards"] if c["id"] == top_id)
        self.assertTrue(top_card["rerolled"])
        self.assertNotEqual(top_card["action"], "keep")
        self.assertNotIn(top_card["action_label"], ("유지", "남기기"))
        # every rerolled / spent card in every state stays free of keep labels
        for v in (view, view_top):
            for c in v["cards"]:
                if c["rerolled"] or c["left"] <= 0:
                    self.assertNotEqual(c["action"], "keep")
                    self.assertNotIn(c["action_label"] or "", ("유지", "남기기"))
        # the card overlay never paints a keep pill for a rerolled card either
        try:
            import overlay
        except Exception:
            overlay = None
        if overlay is not None:
            rerolled_card = {
                "name": "x", "tier": "A", "base": "A", "tier_changed": False,
                "action": "keep", "action_label": "유지", "rerolled": True,
                "must": False, "reasons": [],
            }
            kinds = [s[0] for s in overlay.CardOverlayWindow._panel_specs(rerolled_card)]
            self.assertNotIn("action_keep", kinds)
            # a fresh top card that is NOT rerolled can still show 남기기
            fresh_card = {**rerolled_card, "rerolled": False, "action_label": "남기기"}
            kinds2 = [s[0] for s in overlay.CardOverlayWindow._panel_specs(fresh_card)]
            self.assertIn("action_keep", kinds2)

    def test_all_slots_rerolled_switches_to_pick_and_resets_on_new_round(self):
        s = self.store
        st, pool = self._garen_state()
        ids = [pool[0], pool[10], pool[20]]
        # reroll one slot at a time, each detected as a single-slot screen diff
        for k, new_aug in ((0, pool[11]), (1, pool[12]), (2, pool[13])):
            ids[k] = new_aug
            st2 = engine.apply_detected_cards(s, st, list(ids))
            self.assertIsNotNone(st2)
            st = st2
        self.assertEqual(st["rerolled_slots"], [True, True, True])
        self.assertEqual([int(x["left"]) for x in st["slots"]], [0, 0, 0])
        view = engine.compute_view(s, st)
        self.assertEqual(view["verdict"]["reroll"], [])
        top_id = view["verdict"]["ranked"][0]["id"]
        # only the top recommended card gets the 고르세요 badge; the other two stay silent
        self.assertEqual(
            [c["action"] for c in view["cards"]],
            ["pick" if c["id"] == top_id else None for c in view["cards"]],
        )
        top = next(c for c in view["cards"] if c["id"] == top_id)
        self.assertEqual(top["action"], "pick")
        self.assertEqual(top["action_label"], "★ 고르세요")
        others = [c for c in view["cards"] if c["id"] != top_id]
        self.assertEqual(len(others), 2)
        for c in others:
            self.assertIsNone(c["action"])
            self.assertIsNone(c["action_label"])
        self.assertEqual(sum(1 for c in view["cards"] if c["action"] == "reroll"), 0)
        self.assertEqual(sum(1 for c in view["cards"] if "리롤" in (c["action_label"] or "")), 0)
        labels = [c["action_label"] for c in view["cards"]]
        self.assertEqual(sum(1 for l in labels if "고르세요" in (l or "")), 1)
        self.assertIn("고르세요", view["headline"])
        self.assertIn("더 이상 리롤할 수 없어요", view["subline"] or "")
        # all 3 cards replaced (no overlap) → new round: flags and left reset
        fresh = [pool[30], pool[31], pool[32]]
        st_new = engine.apply_detected_cards(s, st, fresh)
        self.assertIsNotNone(st_new)
        self.assertEqual(st_new["rerolled_slots"], [False, False, False])
        self.assertEqual([int(x["left"]) for x in st_new["slots"]], [1, 1, 1])
        self.assertEqual(st_new["rerolls"], st["rerolls"])  # new round is not a reroll
        view_new = engine.compute_view(s, st_new)
        self.assertIn(view_new["step"], ("verdict",))
        self.assertTrue(all(not c["rerolled"] for c in view_new["cards"]))
        # confirming a pick resets the offer round state as well
        picked = engine.take_card(s, st, pool[13])
        self.assertEqual(picked["rerolled_slots"], [])
        self.assertEqual(picked["slots"], [])
        self.assertEqual(len(picked["picks"]), 1)

    def test_manual_reroll_marks_slot_and_full_reroll_resets_every_slot(self):
        s = self.store
        st, pool = self._garen_state()
        st = engine.start_reroll(st, 1)
        st = engine.pick_offer_augment(s, st, pool[11])
        self.assertEqual(st["rerolled_slots"], [False, True, False])
        self.assertEqual(st["slots"][1]["left"], 0)

    # ------------------------------------------------------------------ auto mode
    def test_auto_mode_accepts_three_or_four_card_offers(self):
        """The screen is the source of truth: 3 or 4 detected cards all become offers."""
        s = self.store
        pool = [int(x) for x in s.pool_for_rarity(2)]
        ids4 = pool[40:44]
        st = engine.empty_state(champion="Garen", rarity=2)
        st2 = engine.apply_detected_cards(s, st, ids4)
        self.assertIsNotNone(st2)
        self.assertEqual([x["id"] for x in st2["slots"]], ids4)
        self.assertEqual(len(st2["slots"]), 4)          # never truncated to 3
        view = engine.compute_view(s, st2)
        self.assertEqual(view["step"], "verdict")
        self.assertEqual(len(view["cards"]), 4)
        self.assertEqual(sorted(c["id"] for c in view["cards"]), sorted(ids4))
        self.assertEqual(view["rounds"], 4)
        # state has no encounter key any more
        self.assertNotIn("encounter", st2)
        # 3-card row works unchanged
        st3 = engine.apply_detected_cards(
            s, engine.empty_state(champion="Garen", rarity=2), ids4[:3])
        self.assertIsNotNone(st3)
        self.assertEqual(len(st3["slots"]), 3)
        self.assertEqual(len(engine.compute_view(s, st3)["cards"]), 3)
        # actual card rarities drive the round automatically:
        # a prismatic row detected after a reroll updates rarity without a manual choice
        p3 = [int(x) for x in s.pool_for_rarity(3)][:3]
        st_r = engine.apply_detected_cards(
            s, engine.empty_state(champion="Garen"), p3)
        self.assertIsNotNone(st_r)
        self.assertEqual(st_r["rarity"], 3)
        view_r = engine.compute_view(s, st_r)
        self.assertEqual(view_r["offers_rarity"], 3)
        self.assertEqual(view_r["rarity_label"], "프리즘")

    def test_auto_mode_keeps_recommending_past_round_limit(self):
        """Picks already at 4 do not block the 5th offer (no strict round lock)."""
        s = self.store
        pool = [int(x) for x in s.pool_for_rarity(2)]
        picks = pool[50:54]
        ids = pool[60:63]
        st = engine.empty_state(champion="Garen", rarity=2, picks=picks)
        self.assertEqual(len(picks), 4)                  # == default ROUND_COUNT
        st2 = engine.apply_detected_cards(s, st, ids)
        self.assertIsNotNone(st2)
        self.assertEqual([x["id"] for x in st2["slots"]], ids)
        view = engine.compute_view(s, st2)
        self.assertEqual(view["step"], "verdict")
        self.assertEqual(len(view["cards"]), 3)
        self.assertEqual(view["round_text"], "5번째 증강")
        # a 4-card row on the 5th round is accepted too
        st4 = engine.apply_detected_cards(s, st, pool[60:64])
        self.assertIsNotNone(st4)
        self.assertEqual(len(engine.compute_view(s, st4)["cards"]), 4)
        # taking the 5th pick is allowed as well
        st3 = engine.take_card(s, st2, ids[0])
        self.assertEqual(st3["picks"], picks + [ids[0]])
        self.assertEqual(st3["slots"], [])
        self.assertEqual(engine.current_step(s, st3), "offers")


@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class ChoseongSearchTests(unittest.TestCase):
    """초성 search: 두벌식 English keystrokes, composite jamo split, old behaviour."""

    @classmethod
    def setUpClass(cls):
        cls.store = engine.DataStore.load()

    def test_beolsik_to_jamo_and_double_jamo_decomposition(self):
        self.assertEqual(engine.beolsik_to_jamo("qt"), "ㅂㅅ")
        self.assertEqual(engine.beolsik_to_jamo("rk"), "ㄱㅏ")
        self.assertEqual(engine.beolsik_to_jamo("Q"), "ㅃ")
        self.assertEqual(engine.decompose_double_jamo("ㅄ"), "ㅂㅅ")
        self.assertEqual(engine.decompose_double_jamo("ㄺ"), "ㄹㄱ")
        self.assertEqual(engine.decompose_double_jamo("ㄳㄵㄶㄻㄼㄽㄾㄿㅀ"),
                         "ㄱㅅㄴㅈㄴㅎㄹㅁㄹㅂㄹㅅㄹㅌㄹㅍㄹㅎ")

    def test_double_jamo_query_matches_choseong(self):
        s = self.store
        by_s_bs = [a["name"] for a in s.listed_augments if "ㅂㅅ" in engine.to_choseong(a["name"])]
        self.assertTrue(by_s_bs, "data should have augments with 초성 ㅂㅅ")
        for q in ("ㅄ", "ㅂㅅ", "qt"):
            names = [a["name"] for a in s.search_augments_unified(q, limit=10)]
            self.assertTrue(names, q)
            # every hit contains the ㅂㅅ 초성 sequence
            for n in names:
                self.assertIn("ㅂㅅ", engine.to_choseong(n), (q, n))
            self.assertTrue(set(names) <= set(by_s_bs), q)
            self.assertTrue(set(names) & set(by_s_bs), q)
        # ㅄ and two-beolsik qt give the exact same result set
        self.assertEqual(
            [a["id"] for a in s.search_augments_unified("ㅄ", limit=10)],
            [a["id"] for a in s.search_augments_unified("qt", limit=10)],
        )

    def test_existing_korean_choseong_english_search_still_works(self):
        s = self.store
        # plain Korean substring
        ko = [a["name"] for a in s.search_augments_unified("무한", limit=5)]
        self.assertTrue(ko)
        self.assertTrue(all("무한" in n for n in ko))
        # Korean choseong
        cho = [a["name"] for a in s.search_augments_unified("ㅁㅎ", limit=5)]
        self.assertTrue(cho)
        self.assertTrue(set(cho) <= set(ko))
        # two-beolsik for the same choseong (a=ㅁ, g=ㅎ)
        eng = [a["name"] for a in s.search_augments_unified("ag", limit=5)]
        self.assertTrue(set(eng) <= set(ko))
        # English champion id still matches (Jinx / Lux …)
        self.assertIn("Lux", [c["id"] for c in s.search_champions("lux")])
        self.assertTrue(s.search_champions(""))
        # champion search also accepts ㅄ / qt → ㅂㅅ 초성
        for q in ("ㅄ", "qt"):
            champs = s.search_champions(q)
            self.assertTrue(champs, q)
            for c in champs:
                self.assertIn("ㅂㅅ", engine.to_choseong(c["name"]), (q, c["name"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
