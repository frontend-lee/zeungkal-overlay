# -*- coding: utf-8 -*-
"""Unit tests for situational.py (enemy-composition situational item recommendation).

Pure local logic on data/mayhem_data.json + Live Client enemy payloads — no
network, no Qt required.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import engine  # noqa: E402
import situational  # noqa: E402

DATA_PATH = ROOT / "data" / "mayhem_data.json"


def _enemy(store, champ, level, items, k=0, d=0, a=0, creep=0.0, team="CHAOS"):
    c = store.champion(champ) if champ else None
    return {
        "champion_key": c["id"] if c else (champ or ""),
        "champion_name": c["id"] if c else (champ or ""),
        "raw_champion_name": "",
        "level": level,
        "items": list(items),
        "kills": k,
        "deaths": d,
        "assists": a,
        "creep_score": creep,
        "team": team,
    }


@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class SituationalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = engine.DataStore.load()

    def _rec(self, champ, enemies, owned=(), role=None, max_items=3):
        ch = self.store.champion(champ) if champ else None
        return situational.recommend_situational(
            self.store, champion=ch, owned_items=owned, enemies=enemies, role=role, max_items=max_items,
        )

    # ------------------------------------------------------------------
    def test_role_classification(self):
        s = self.store
        expect = {
            "Jinx": "marksman", "Caitlyn": "marksman",
            "Garen": "tank", "Leona": "tank",
            "Lux": "ap_mage", "Zed": "ad_fighter",
            "Sona": "enchanter", "Soraka": "enchanter",
        }
        for cid, role in expect.items():
            ch = s.champion(cid)
            self.assertIsNotNone(ch, cid)
            self.assertEqual(situational.classify_role(s, ch), role, cid)
        # override pins the role regardless of heuristic
        self.assertEqual(situational.classify_role(s, s.champion("Jinx"), override="tank"), "tank")
        self.assertEqual(situational.ROLE_LABELS["marksman"], "원딜")
        self.assertEqual(situational.ROLE_LABELS["tank"], "탱커")

    def test_growth_threat_uses_kda_level_and_core_items(self):
        weak = situational.growth_threat(10, [3084], 1, 5, 2)
        strong = situational.growth_threat(15, [3084, 3083, 3075, 3065, 3143], 8, 1, 5)
        self.assertGreater(strong, weak * 2.5)
        self.assertAlmostEqual(situational.growth_threat(0, [], 0, 0, 0), 1.0)
        # same KDA & level: more owned core items = higher threat weight
        self.assertGreater(
            situational.growth_threat(12, [1, 2, 3, 4], 2, 2, 2),
            situational.growth_threat(12, [1], 2, 2, 2),
        )
        # same level & items: better K/D/A = higher weight
        self.assertGreater(
            situational.growth_threat(12, [1, 2], 8, 1, 5),
            situational.growth_threat(12, [1, 2], 1, 5, 2),
        )

    def test_analyze_enemies_weighted_axes(self):
        s = self.store
        enemies = [
            _enemy(s, "Lux", 15, [3089, 6655, 3135], 10, 1, 5),
            _enemy(s, "Xerath", 14, [4645, 6655, 4646], 7, 2, 4),
            _enemy(s, "DrMundo", 15, [3083, 3084, 3075, 3065], 3, 1, 6),
            _enemy(s, "Leona", 11, [3084, 2502], 1, 5, 8),
            _enemy(s, "Ashe", 10, [3046], 1, 6, 3),
        ]
        an = situational.analyze_enemies(s, enemies)
        self.assertEqual(an["count"], 5)
        self.assertEqual(an["labels"][0], "AP 우세")
        self.assertIn("치유↑", an["labels"])                       # DrMundo healer champion
        self.assertGreater(an["axes"]["ap_threat"], an["axes"]["ad_threat"] * 2)
        self.assertGreater(an["axes"]["heal_threat"], 0)
        infos = {i["champion_id"]: i for i in an["enemies"]}
        # fed enemies (K/D/A + level + items) outweigh feeding ones
        self.assertGreater(infos["Lux"]["threat"], infos["Ashe"]["threat"])
        self.assertGreater(infos["DrMundo"]["threat"], infos["Leona"]["threat"])
        self.assertEqual(infos["Lux"]["role"], "ap_mage")
        # empty enemy data
        empty = situational.analyze_enemies(s, [])
        self.assertEqual(empty["count"], 0)
        self.assertEqual(empty["labels"], [])
        self.assertEqual(empty["total_threat"], 0.0)

    # ------------------------------------------------------------------
    def test_marksman_hp_armor_ap_heal(self):
        s = self.store
        # 1) high-HP tanks → Blade of the Ruined King (3153)
        tanks = [
            _enemy(s, "DrMundo", 15, [3083, 3084, 3075, 3065], 5, 1, 5),
            _enemy(s, "Zac", 14, [3084, 2502, 3083], 2, 2, 9),
        ]
        rec = self._rec("Jinx", tanks)
        ids = [i["id"] for i in rec["items"]]
        self.assertEqual(rec["role"], "marksman")
        self.assertEqual(rec["role_label"], "원딜")
        self.assertIn(3153, ids)
        self.assertIn("몰락한 왕의 검", rec["hint_text"])

        # 2) high-armor tanks → Lord Dominik's Regards (3036); never also Mortal Reminder (same Fatality group)
        armor = [
            _enemy(s, "Rammus", 15, [3110, 3075, 3143, 3742], 4, 2, 6),
            _enemy(s, "Malphite", 14, [3110, 3075, 3143], 2, 3, 7),
        ]
        rec = self._rec("Jinx", armor)
        ids = [i["id"] for i in rec["items"]]
        self.assertIn(3036, ids)
        self.assertIn("도미닉", rec["hint_text"])
        self.assertNotIn(3033, ids)

        # 3) AP mages → Maw of Malmortius (3156) + Mercurial Scimitar (3139)
        aps = [
            _enemy(s, "Lux", 15, [3089, 6655, 3135], 9, 2, 4),
            _enemy(s, "Xerath", 14, [4645, 6655, 4646], 7, 3, 5),
        ]
        rec = self._rec("Jinx", aps)
        ids = [i["id"] for i in rec["items"]]
        self.assertIn(3156, ids)
        self.assertEqual(rec["labels"][0], "AP 우세")
        self.assertIn("AP 우세", rec["hint_text"])

        # 4) healers / lifesteal → Mortal Reminder (3033) with the heal threat label
        heal = [
            _enemy(s, "DrMundo", 15, [3083, 3084, 3075], 5, 1, 4),
            _enemy(s, "Soraka", 13, [6617, 6621, 3504], 0, 3, 12),
            _enemy(s, "Aatrox", 14, [3074, 6333], 6, 2, 3),
        ]
        rec = self._rec("Jinx", heal)
        ids = [i["id"] for i in rec["items"]]
        self.assertIn(3033, ids)
        self.assertIn("치유↑", rec["hint_text"])

    def test_tank_fed_ap_vs_fed_crit_ad(self):
        s = self.store
        # a fed AP carry dominates the enemy team → MR tank items
        fed_ap = [
            _enemy(s, "Lux", 16, [3089, 6655, 3135, 4646, 3157], 12, 1, 6),
            _enemy(s, "Leona", 11, [3084], 0, 5, 6),
        ]
        rec_ap = self._rec("Leona", fed_ap)
        self.assertEqual(rec_ap["role"], "tank")
        names_ap = [i["name"] for i in rec_ap["items"]]
        self.assertIn("케이닉 루컨", names_ap)
        self.assertTrue(any(n in names_ap for n in ("대자연의 힘", "정령의 형상")), names_ap)
        self.assertIn("AP 우세", rec_ap["hint_text"])

        # a fed crit AD carry dominates → Randuin / Frozen Heart
        fed_ad = [
            _enemy(s, "Jinx", 16, [3031, 3046, 3036, 3085, 3094], 11, 1, 5),
            _enemy(s, "Lux", 11, [3089], 1, 5, 3),
        ]
        rec_ad = self._rec("Leona", fed_ad)
        names_ad = [i["name"] for i in rec_ad["items"]]
        self.assertIn("란두인의 예언", names_ad)
        self.assertIn("얼어붙은 심장", names_ad)
        self.assertIn("치명타↑", rec_ad["hint_text"])
        self.assertIn("AD 우세", rec_ad["hint_text"])
        # feeding enemy vs fed enemy: same champions, different growth → different weight
        base = [_enemy(s, "Jinx", 10, [3046], 1, 6, 2), _enemy(s, "Lux", 10, [3089], 1, 6, 2)]
        fed = [_enemy(s, "Jinx", 16, [3031, 3046, 3036, 3085, 3094], 12, 1, 6), _enemy(s, "Lux", 10, [3089], 1, 6, 2)]
        an_base = situational.analyze_enemies(s, base)
        an_fed = situational.analyze_enemies(s, fed)
        self.assertGreater(an_fed["norm"]["crit_threat"], 0.35)
        self.assertIn("치명타↑", an_fed["labels"])
        self.assertEqual(an_fed["labels"][0], "AD 우세")
        self.assertNotIn("AD 우세", an_base["labels"])

    def test_ap_mage_mr_stack_and_ad_assassin(self):
        s = self.store
        mr = [
            _enemy(s, "DrMundo", 15, [3065, 2504, 6664, 4401, 3102], 5, 1, 4),
            _enemy(s, "Leona", 14, [3065, 2504, 6664], 2, 2, 8),
        ]
        rec = self._rec("Lux", mr)
        self.assertEqual(rec["role"], "ap_mage")
        ids = [i["id"] for i in rec["items"]]
        self.assertIn(3135, ids)                       # Void Staff
        self.assertIn("공허의 지팡이", rec["hint_text"])
        self.assertIn("고마저", rec["hint_text"])
        self.assertFalse(3135 in ids and 3137 in ids)  # Blight group → only one

        ad_assassin = [
            _enemy(s, "Zed", 16, [126697, 6696, 6699, 6694, 3814], 13, 1, 4),
            _enemy(s, "Rengar", 15, [3142, 6696, 126697], 9, 2, 3),
        ]
        rec = self._rec("Lux", ad_assassin)
        ids = [i["id"] for i in rec["items"]]
        self.assertIn(3157, ids)                       # Zhonya's Hourglass
        self.assertIn("존야의 모래시계", rec["hint_text"])

    def test_owned_and_exclusive_groups_excluded(self):
        s = self.store
        # armor tanks would give Jinx LDR (3036), but 3033 (Mortal Reminder, same
        # Fatality group) is already owned → neither 3033 nor 3036 may be recommended
        armor = [
            _enemy(s, "Rammus", 15, [3110, 3075, 3143, 3742], 4, 2, 6),
            _enemy(s, "Malphite", 14, [3110, 3075, 3143], 2, 3, 7),
        ]
        rec = self._rec("Jinx", armor, owned=[3033])
        ids = [i["id"] for i in rec["items"]]
        self.assertNotIn(3036, ids)
        self.assertNotIn(3033, ids)
        for it in rec["items"]:
            self.assertFalse(situational._clashes(it["id"], [3033]))

        # tank: owned Sunfire Aegis (3068) blocks Hollow Radiance (6664, Immolate)
        rec2 = self._rec(
            "Leona",
            [_enemy(s, "Lux", 15, [3089, 6655, 3135], 9, 2, 4),
             _enemy(s, "DrMundo", 14, [3083, 3084, 3065], 4, 1, 5)],
            owned=[3068, 3084],
        )
        ids2 = [i["id"] for i in rec2["items"]]
        self.assertNotIn(6664, ids2)
        self.assertNotIn(3068, ids2)
        self.assertNotIn(3084, ids2)
        # owned Manaflow item (3004) blocks Archangel's Staff (3003) / Winter's Approach (3119)
        rec3 = self._rec("Lux", mr_enemies(s), owned=[3004])
        for it in rec3["items"]:
            self.assertFalse(situational._clashes(it["id"], [3004]))

        # exclusivity helper checks (Immolate / Blight / no clash)
        self.assertTrue(situational._clashes(6664, [3068]))
        self.assertTrue(situational._clashes(3137, [3135]))
        self.assertFalse(situational._clashes(3084, [3068]))

        # every result list is exclusive-safe against owned items and internally
        for owned in ([], [3033], [3068, 3084], [3004]):
            for cid in ("Jinx", "Garen", "Lux", "Leona", "Sona"):
                r = self._rec(cid, mr_enemies(s) + armor, owned=owned)
                ids = [i["id"] for i in r["items"]]
                self.assertFalse(engine.exclusive_conflict(list(owned) + ids, ignore_duplicates=True), (cid, owned, ids))
                self.assertEqual(len(ids), len(set(ids)))

    def test_no_enemies_and_item_existence_and_hint(self):
        s = self.store
        # no enemies → nothing to suggest, hint hidden
        rec = self._rec("Jinx", [])
        self.assertEqual(rec["items"], [])
        self.assertEqual(rec["hint_text"], "")
        self.assertEqual(rec["summary"], "")
        self.assertFalse(rec["threats"]["labels"])

        enemies = mr_enemies(s)
        for cid in ("Jinx", "Garen", "Lux", "Leona", "Sona"):
            rec = self._rec(cid, enemies)
            self.assertLessEqual(len(rec["items"]), 3)
            for it in rec["items"]:
                # only items that actually exist in mayhem_data.json itemNames
                self.assertIn(it["id"], s.item_names)
                self.assertEqual(it["name"], s.item_name(it["id"]))
                self.assertTrue(it["reason"])
                self.assertTrue(it["axis"])
            if rec["items"]:
                self.assertTrue(rec["hint_text"].startswith("적 위협:"))
                self.assertIn("→", rec["hint_text"])
                self.assertEqual(rec["hint_text"], rec["summary"])
                self.assertIn(rec["items"][0]["name"], rec["hint_text"])

        # role override + max_items respect
        rec = self._rec("Jinx", enemies, role="ad_fighter", max_items=2)
        self.assertEqual(rec["role"], "ad_fighter")
        self.assertLessEqual(len(rec["items"]), 2)

        # owns everything → no recommendations, hint stays empty
        all_items = mr_enemies(s) + [_enemy(s, "Jinx", 15, [3031, 3046, 3036, 3032, 3085], 9, 1, 5)]
        rec = self._rec("Jinx", all_items, owned=list(range(1, 10000)))
        self.assertEqual(rec["items"], [])
        self.assertEqual(rec["hint_text"], "")

        # store=None handled gracefully (no crash, nothing recommended)
        out = situational.recommend_situational(None, champion=None, owned_items=[], enemies=[])
        self.assertEqual(out["items"], [])
        self.assertEqual(out["hint_text"], "")

    def test_riot_api_enemies_flow_into_recommendation(self):
        """parse_live_game enemy payloads (team-filtered) feed recommend_situational."""
        s = self.store
        payload = {
            "activePlayer": {"summonerName": "Me", "level": 13, "riotId": "Acu#KR1"},
            "allPlayers": [
                {"summonerName": "Me", "riotId": "Acu#KR1", "team": "ORDER", "championName": "Jinx", "level": 13,
                 "items": [{"itemID": 3031, "count": 1}],
                 "scores": {"kills": 4, "deaths": 1, "assists": 3, "creepScore": 30}},
                {"summonerName": "Ally", "team": "ORDER", "championName": "Lulu", "level": 11,
                 "items": [{"itemID": 3504, "count": 1}],
                 "scores": {"kills": 0, "deaths": 3, "assists": 12, "creepScore": 8}},
                {"summonerName": "E1", "team": "CHAOS", "championName": "Lux", "level": 16,
                 "items": [{"itemID": 3089, "count": 1}, {"itemID": 6655, "count": 1}, {"itemID": 3135, "count": 1}],
                 "scores": {"kills": 11, "deaths": 1, "assists": 5, "creepScore": 44}},
                {"summonerName": "E2", "team": "CHAOS", "championName": "Xerath", "level": 14,
                 "items": [{"itemID": 4645, "count": 1}, {"itemID": 6655, "count": 1}],
                 "scores": {"kills": 7, "deaths": 3, "assists": 4, "creepScore": 39}},
            ],
            "gameData": {"gameMode": "ARAM", "gameTime": 650.0, "mapNumber": 12, "playerTeam": "ORDER"},
        }
        import riot_api
        info = riot_api.parse_live_game(payload, store=s)
        self.assertEqual(len(info["enemies"]), 2)
        rec = self._rec("Jinx", info["enemies"], owned=info["owned_item_ids"])
        ids = [i["id"] for i in rec["items"]]
        self.assertIn(3156, ids)                      # fed AP → Maw of Malmortius
        self.assertNotIn(3031, ids)                   # owned item excluded
        self.assertIn("적 위협:", rec["hint_text"])
        self.assertIn("맬모셔스의 아귀", rec["hint_text"])


def mr_enemies(store):
    return [
        _enemy(store, "DrMundo", 15, [3065, 2504, 6664, 4401, 3102], 5, 1, 4),
        _enemy(store, "Leona", 14, [3065, 2504, 6664], 2, 2, 8),
        _enemy(store, "Lux", 15, [3089, 6655, 3135], 9, 2, 4),
    ]


if __name__ == "__main__":
    unittest.main(verbosity=2)
