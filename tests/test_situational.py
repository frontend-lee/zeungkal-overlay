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
        self.assertIn("치유 많음", an["labels"])                       # DrMundo healer champion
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
        self.assertIn("치유 많음", rec["hint_text"])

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
        self.assertIn("치명타 높음", rec_ad["hint_text"])
        self.assertIn("AD 우세", rec_ad["hint_text"])
        # feeding enemy vs fed enemy: same champions, different growth → different weight
        base = [_enemy(s, "Jinx", 10, [3046], 1, 6, 2), _enemy(s, "Lux", 10, [3089], 1, 6, 2)]
        fed = [_enemy(s, "Jinx", 16, [3031, 3046, 3036, 3085, 3094], 12, 1, 6), _enemy(s, "Lux", 10, [3089], 1, 6, 2)]
        an_base = situational.analyze_enemies(s, base)
        an_fed = situational.analyze_enemies(s, fed)
        self.assertGreater(an_fed["norm"]["crit_threat"], 0.35)
        self.assertIn("치명타 높음", an_fed["labels"])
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
        self.assertIn("마저 높음", rec["hint_text"])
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


@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class DirectionDynamicBuildTests(unittest.TestCase):
    """#2/#4 build direction buttons (<= 6 char labels) and #8 dynamic build."""

    @classmethod
    def setUpClass(cls):
        cls.store = engine.DataStore.load()

    def _opts(self, champ, **kw):
        ch = self.store.champion(champ) if isinstance(champ, str) else champ
        return situational.build_direction_options(self.store, champion=ch, **kw)

    def _armor_tanks(self):
        s = self.store
        return [
            _enemy(s, "Rammus", 15, [3110, 3075, 3143, 3742], 4, 2, 6),
            _enemy(s, "Malphite", 14, [3110, 3075, 3143], 2, 3, 7),
        ]

    # ------------------------------------------------------------------
    def test_archetype_labels_are_short_and_onnj_builds_only(self):
        s = self.store
        enemies = [
            _enemy(s, "Lux", 15, [3089, 6655, 3135], 9, 2, 4),
            _enemy(s, "DrMundo", 15, [3083, 3084, 3075, 3065], 5, 1, 5),
        ]
        # no rule-based ~대응 buttons remain — labels are the onnj.gg build types only
        for label in situational.DIRECTION_LABELS.values():
            self.assertLessEqual(len(label), 6, label)
            self.assertNotIn(" ", label)
            self.assertNotIn("대응", label)
        self.assertEqual(situational.DIRECTION_LABELS["default"], "기본")
        self.assertEqual(situational.DIRECTION_LABELS["lethality"], "방관")
        self.assertEqual(set(situational.DIRECTION_LABELS),
                         {"default", "ap", "ad", "crit", "speed", "lethality", "tank"})
        for ch in s.champions:
            want_types = []
            for b in ch.get("builds") or []:
                t = str(b.get("type") or "")
                if t and t not in want_types:
                    want_types.append(t)
            for en in ([], enemies, self._armor_tanks()):
                rec = situational.build_direction_options(s, champion=ch, enemies=en)
                opts = rec["options"]
                if want_types:
                    # multi-build champion: exactly 기본 + the champion's own builds[].type
                    self.assertTrue(rec["show_directions"], ch["id"])
                    self.assertEqual([o["id"] for o in opts], ["default"] + want_types, ch["id"])
                    self.assertLessEqual(len(opts), 5, ch["id"])
                    labels = [o["label"] for o in opts]
                    self.assertEqual(len(labels), len(set(labels)))
                    self.assertEqual(opts[0]["id"], "default")
                    for o in opts:
                        self.assertLessEqual(len(o["label"]), 6, (ch["id"], o["label"]))
                        self.assertNotIn(" ", o["label"])
                        self.assertNotIn("대응", o["label"])
                        self.assertIn(o["id"], situational.DIRECTION_LABELS)
                    self.assertIn(rec["selected"], [o["id"] for o in opts])
                    self.assertEqual(rec["selected"], rec["auto"])
                else:
                    # single-build champion → NO 기본 button/label row at all
                    self.assertFalse(rec["show_directions"], ch["id"])
                    self.assertEqual(opts, [], ch["id"])
                    self.assertEqual(rec["selected"], "default")
                    self.assertEqual(rec["auto"], "default")
                self.assertEqual(len(rec["slots"]), 6)
        # 79 single-build champions exist in the current data set
        single = sum(1 for ch in s.champions if not situational.build_direction_options(s, champion=ch)["show_directions"])
        self.assertEqual(single, 79)
        # no champion → no direction row, no crash
        rec = situational.build_direction_options(s, champion=None)
        self.assertFalse(rec["show_directions"])
        self.assertEqual(rec["options"], [])
        self.assertEqual(rec["slots"], [])

    def test_auto_from_owned_build_items_and_manual_selection_persists(self):
        s = self.store
        aps = [
            _enemy(s, "Lux", 15, [3089, 6655, 3135], 10, 1, 5),
            _enemy(s, "Xerath", 14, [4645, 6655, 4646], 7, 2, 4),
        ]
        rec = self._opts("Jinx", enemies=aps)
        # no owned items → 기본 is auto & selected; Jinx's builds are 치명타/방관
        self.assertEqual(rec["auto"], "default")
        self.assertEqual(rec["selected"], "default")
        self.assertEqual([o["id"] for o in rec["options"]], ["default", "crit", "lethality"])
        self.assertEqual(sum(1 for o in rec["options"] if o["auto"]), 1)
        # owned crit item (3036) → crit build becomes auto & selected
        rec_owned = self._opts("Jinx", owned_items=[3036])
        self.assertEqual(rec_owned["auto"], "crit")
        self.assertEqual(rec_owned["selected"], "crit")
        self.assertTrue(next(o for o in rec_owned["options"] if o["id"] == "crit")["auto"])
        # user presses another archetype → selection persists even though auto differs
        rec2 = self._opts("Jinx", enemies=aps, selected="lethality")
        self.assertEqual(rec2["selected"], "lethality")
        self.assertEqual(rec2["auto"], "default")
        self.assertNotEqual(rec2["slots"], rec["slots"])
        # explicit 기본 stays 기본 even when owned items point at crit
        rec3 = self._opts("Jinx", owned_items=[3036], selected="default")
        self.assertEqual(rec3["selected"], "default")
        self.assertEqual(rec3["auto"], "crit")
        # an id that is not one of this champion's onnj.gg archetypes is ignored
        rec4 = self._opts("Jinx", enemies=aps, selected="shield")
        self.assertEqual(rec4["selected"], rec4["auto"])
        self.assertNotIn("shield", [o["id"] for o in rec4["options"]])
        # Garen: 기본 + 치명타/탱커/AD, owned tank items → 탱커 auto
        g = self._opts("Garen", owned_items=[3084, 3083])
        self.assertEqual([o["id"] for o in g["options"]], ["default", "crit", "tank", "ad"])
        self.assertEqual(g["auto"], "tank")
        self.assertEqual(g["selected"], "tank")

    def test_owned_items_pinned_front_and_never_repeated(self):
        s = self.store
        rec = self._opts("Jinx", owned_items=[3031, 3036])
        self.assertEqual(rec["owned"], [3031, 3036])
        self.assertEqual([c["id"] for c in rec["slots"][:2]], [3031, 3036])
        self.assertTrue(all(c["owned"] and c["bought"] for c in rec["slots"][:2]))
        self.assertIsNone(rec["slots"][0]["order"])
        # remaining items are numbered 1..N and contain no owned item
        rest = rec["slots"][2:]
        self.assertEqual([c["order"] for c in rest], list(range(1, len(rest) + 1)))
        rem_ids = [c["id"] for c in rest]
        self.assertNotIn(3031, rem_ids)
        self.assertNotIn(3036, rem_ids)
        for opt in rec["options"]:
            self.assertNotIn(3031, opt["items"])
            self.assertNotIn(3036, opt["items"])
            self.assertLessEqual(len(opt["items"]), 4)
            self.assertEqual(len(opt["slots"]), 6)
        # owned item outside the champion plan still occupies a slot once (pinned front)
        rec2 = self._opts("Jinx", owned_items=[3118, 3036])
        self.assertEqual([c["id"] for c in rec2["slots"][:2]], [3118, 3036])
        self.assertEqual([c["id"] for c in rec2["slots"]].count(3118), 1)
        self.assertEqual([c["id"] for c in rec2["slots"]].count(3036), 1)
        # owned items + recommendations never exceed 6 slots
        self.assertEqual(len(rec2["slots"]), 6)

    def test_exclusive_groups_respected_against_owned_items(self):
        s = self.store
        # Jinx owns Mortal Reminder (3033, Fatality) → LDR (3036) must disappear
        # from EVERY direction's recommendation
        rec = self._opts("Jinx", owned_items=[3033], enemies=self._armor_tanks())
        self.assertEqual(rec["slots"][0]["id"], 3033)
        for opt in rec["options"]:
            self.assertNotIn(3036, opt["items"], opt["label"])
            self.assertNotIn(3033, opt["items"], opt["label"])
            self.assertFalse(engine.exclusive_conflict([3033] + list(opt["items"]), ignore_duplicates=True))
        # tank owns Sunfire Aegis (3068, Immolate) → Hollow Radiance (6664) excluded
        rec2 = self._opts("Leona", owned_items=[3068], selected="ap")
        self.assertEqual(rec2["slots"][0]["id"], 3068)
        for opt in rec2["options"]:
            self.assertNotIn(6664, opt["items"], opt["label"])
            self.assertNotIn(3068, opt["items"], opt["label"])
        # owned Manaflow item (3004) blocks Archangel's (3003) / Winter's (3119)
        rec3 = self._opts("Lux", owned_items=[3004], enemies=self._armor_tanks())
        # Lux has a single onnj.gg build → no direction row, but the 6 slots still respect exclusivity
        self.assertEqual(rec3["options"], [])
        all_ids = [i for o in rec3["options"] for i in o["items"]]
        slot_non_owned = [c["id"] for c in rec3["slots"] if not c["owned"]]
        self.assertNotIn(3003, all_ids + slot_non_owned)
        self.assertNotIn(3119, all_ids + slot_non_owned)
        self.assertNotIn(3004, slot_non_owned)
        self.assertFalse(engine.exclusive_conflict(
            [c["id"] for c in rec3["slots"]], ignore_duplicates=True))
        # every option is internally exclusive-safe and duplicate-free
        for opt in rec3["options"]:
            ids = [opt["slots"][0]] + list(opt["items"])
            self.assertEqual(len(opt["items"]), len(set(opt["items"])))
            self.assertFalse(engine.exclusive_conflict(ids, ignore_duplicates=True))

    def test_direction_switch_recalculates_only_remaining_slots(self):
        s = self.store
        enemies = [
            _enemy(s, "Lux", 15, [3089, 6655, 3135], 9, 2, 4),
            _enemy(s, "DrMundo", 15, [3083, 3084, 3075, 3065], 5, 1, 5),
        ]
        owned = [3036, 3046]
        base = self._opts("Jinx", owned_items=owned, enemies=enemies)
        for did in [o["id"] for o in base["options"] if o["id"] != base["selected"]]:
            alt = self._opts("Jinx", owned_items=owned, enemies=enemies, selected=did)
            self.assertEqual(alt["selected"], did)
            # owned/pinned front slots identical
            self.assertEqual([c["id"] for c in alt["slots"][:2]], owned)
            self.assertTrue(all(c["owned"] for c in alt["slots"][:2]))
            # remaining slots still 4, filled from the new direction with no duplicate
            rest = [c["id"] for c in alt["slots"][2:]]
            self.assertEqual(len(rest), 4)
            self.assertEqual(len(rest), len(set(rest)))
            self.assertFalse(engine.exclusive_conflict(owned + rest, ignore_duplicates=True))
        # Jinx's onnj.gg archetypes (치명타 / 방관) give different remaining slots
        crit = self._opts("Jinx", owned_items=owned, enemies=enemies, selected="crit")
        leth = self._opts("Jinx", owned_items=owned, enemies=enemies, selected="lethality")
        self.assertNotEqual([c["id"] for c in crit["slots"][2:]], [c["id"] for c in leth["slots"][2:]])

    def test_infer_build_type_from_already_bought_items(self):
        s = self.store
        self.assertEqual(situational.infer_build_type(s.champion("Garen"), [3084, 3083]), "tank")
        self.assertEqual(situational.infer_build_type(s.champion("Garen"), [3046, 3031, 3036]), "crit")
        self.assertIsNone(situational.infer_build_type(s.champion("Garen"), []))
        self.assertIsNone(situational.infer_build_type(s.champion("Lux"), [3089]))  # no builds at all
        self.assertIsNone(situational.infer_build_type(None, [3084]))
        # owned tank items select Garen's 탱커 archetype automatically
        rec = self._opts("Garen", owned_items=[3084, 3083])
        self.assertEqual(rec["selected"], "tank")
        self.assertEqual(rec["build_type"], "tank")
        self.assertEqual([c["id"] for c in rec["slots"][:2]], [3084, 3083])
        # explicit archetype (user pressed a build button) wins over inference
        rec2 = self._opts("Garen", owned_items=[3084, 3083], selected="crit")
        self.assertEqual(rec2["selected"], "crit")
        self.assertEqual(rec2["build_type"], "crit")
        # build_type param also works when no explicit archetype is selected
        rec3 = self._opts("Garen", owned_items=[3084, 3083], build_type="crit")
        self.assertEqual(rec3["selected"], "crit")
        # explicit 기본 uses the champion default build, not the inferred one
        rec4 = self._opts("Garen", owned_items=[3084, 3083], selected="default")
        self.assertEqual(rec4["selected"], "default")
        self.assertIsNone(rec4["build_type"])

    def test_unknown_owned_ids_and_components_are_ignored(self):
        s = self.store
        # 3006/1001 are real LoL item ids (boots/components) not in mayhem itemNames
        self.assertNotIn(3006, s.item_names)
        rec = self._opts("Jinx", owned_items=[3006, 1001, 3036])
        self.assertEqual(rec["owned"], [3036])
        self.assertEqual(rec["slots"][0]["id"], 3036)
        ids = [c["id"] for c in rec["slots"]]
        self.assertNotIn(3006, ids)
        self.assertNotIn(1001, ids)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(i in s.item_names for i in ids))

    def test_situational_items_carry_short_reason_for_right_alt_area(self):
        s = self.store
        rec = situational.recommend_situational(
            s, champion=s.champion("Jinx"), owned_items=(), enemies=mr_enemies(s), max_items=2)
        self.assertLessEqual(len(rec["items"]), 2)
        self.assertTrue(rec["items"])
        for it in rec["items"]:
            self.assertTrue(it["short"])
            self.assertLessEqual(len(it["short"]), 22, it["short"])
            self.assertTrue(it["reason"])
            # `이유 - 챔피언명` format with real enemy champion names
            self.assertIn(" - ", it["short"])
            self.assertIn(" - ", it["reason"])
            self.assertTrue(it["contributors"])

    def test_alt_reason_labels_name_the_contributing_enemy_champion(self):
        s = self.store

        def rec(champ, enemies, role=None):
            return situational.recommend_situational(
                s, champion=s.champion(champ), enemies=enemies, role=role, max_items=3)

        # heal threat -> 치감 - 피오라
        heal = [_enemy(s, "Fiora", 15, [3072], 10, 1, 5), _enemy(s, "Lulu", 10, [3102], 1, 6, 3)]
        r = rec("Jinx", heal)
        self.assertEqual(r["items"][0]["short"], "치감 필요 - 피오라")
        self.assertIn("고통스러운 상처", r["items"][0]["reason"])
        self.assertTrue(r["items"][0]["reason"].endswith("- 피오라"))
        # two heal contributors -> both names after the dash
        heal2 = [_enemy(s, "Soraka", 14, [3074, 6617], 0, 3, 12),
                 _enemy(s, "Aatrox", 14, [3074, 6333], 6, 2, 3)]
        r2 = rec("Jinx", heal2)
        self.assertEqual(r2["items"][0]["short"], "치감 필요 - 아트록스, 소라카")
        # crit threat -> 치명타 - 징크스
        crit = [_enemy(s, "Jinx", 16, [3031, 3046, 3036, 3085, 3094], 11, 1, 5),
                _enemy(s, "Lux", 10, [3089], 1, 6, 3)]
        r3 = rec("Jinx", crit)
        self.assertEqual(r3["items"][0]["short"], "치명타 높음 - 징크스")
        self.assertIn("치명타 높음 - 징크스", [it["short"] for it in r3["items"]])
        # AP threat -> AP↑ - 럭스, 제라스
        aps = [_enemy(s, "Lux", 15, [3089, 6655, 3135], 9, 2, 4),
               _enemy(s, "Xerath", 14, [4645, 6655], 6, 3, 5)]
        r4 = rec("Jinx", aps)
        self.assertEqual(r4["items"][0]["short"], "AP 높음 - 럭스, 제라스")
        # high-HP tanks -> 고체력 - 초가스, 문도 박사
        hp = [_enemy(s, "Chogath", 15, [3083, 3084, 6664, 3075], 7, 1, 5),
              _enemy(s, "DrMundo", 14, [3084, 3083, 3065], 3, 2, 5)]
        r5 = rec("Jinx", hp)
        self.assertEqual(r5["items"][0]["short"], "체력 높음 - 초가스, 문도 박사")
        # armor stack -> 방어↑ - 말파이트, 람머스
        armor = [_enemy(s, "Malphite", 15, [3110, 3075, 3143, 3742], 5, 1, 5),
                 _enemy(s, "Rammus", 13, [3110, 3075], 2, 4, 6)]
        r6 = rec("Jinx", armor)
        self.assertEqual(r6["items"][0]["short"], "방어 높음 - 말파이트, 람머스")
        # MR stack -> 마저↑ - 갈리오, 레오나
        mr = [_enemy(s, "Galio", 15, [3065, 2504, 6664, 4401], 5, 1, 5),
              _enemy(s, "Leona", 13, [3065, 2504], 1, 5, 6)]
        r7 = rec("Lux", mr)
        self.assertEqual(r7["items"][0]["short"], "마저 높음 - 갈리오, 레오나")
        # shield threat (ad_fighter rule) -> 보호막 - 룰루, 잔나
        shield = [_enemy(s, "Lulu", 15, [3102, 3190, 3053], 2, 1, 12),
                  _enemy(s, "Janna", 14, [3102, 3156], 1, 2, 13)]
        r8 = rec("Jinx", shield, role="ad_fighter")
        self.assertIn("보호막 많음 - 룰루, 잔나", [it["short"] for it in r8["items"]])

        # no arrow glyphs (↑/↓) anywhere in short tags / reasons / labels / hint
        for rr in (r, r2, r3, r4, r5, r6, r7, r8):
            for txt in [it["short"] for it in rr["items"]] + [it["reason"] for it in rr["items"]] + \
                       [x for x in (rr.get("labels") or [])] + [rr.get("hint_text") or ""]:
                self.assertNotIn("↑", txt)
                self.assertNotIn("↓", txt)
        self.assertIn("치감 필요 - 피오라", [it["short"] for it in r["items"]])
        self.assertTrue(any("높음" in it["short"] or "필요" in it["short"] for it in r6["items"]))
        # analyze_enemies records contributors + top_champs per axis
        an = situational.analyze_enemies(s, heal)
        self.assertEqual(an["top_champs"]["heal_threat"], ["피오라"])
        self.assertGreater(an["contributors"]["heal_threat"][0]["share"], 0.0)
        self.assertEqual(an["top_champs"]["crit_threat"], [])

        # no contributors for an axis -> keep the short reason only, never ` - `
        base = rec("Sona", aps)
        base_items = [it for it in base["items"] if it["axis"] == "base"]
        self.assertTrue(base_items)
        for it in base_items:
            self.assertEqual(it["short"], "기본 방어·유틸")
            self.assertEqual(it["reason"], "기본 방어·유틸")
            self.assertEqual(it["contributors"], [])
        self.assertFalse(any(it["short"].rstrip().endswith("-") for it in base["items"]))
        self.assertEqual(situational._with_champs("치감 필요", []), "치감 필요")
        self.assertEqual(situational._with_champs("치감 필요", ["", " "]), "치감 필요")
        self.assertEqual(situational._with_champs("치감 필요", ["피오라"]), "치감 필요 - 피오라")

    def test_enemy_summary_and_ingame_tips(self):
        s = self.store
        enemies = [
            _enemy(s, "Lux", 15, [3089, 6655, 3135], 9, 2, 4),
            _enemy(s, "Xerath", 14, [4645, 6655], 6, 3, 5),
            _enemy(s, "Leona", 14, [3110, 3075, 3143, 3068], 2, 2, 9),
            _enemy(s, "DrMundo", 13, [3083, 3084, 3075, 3065], 3, 1, 6),
        ]
        rec = self._opts("Jinx", enemies=enemies, owned_items=[3036])
        es = situational.enemy_summary(rec["threats"])
        self.assertTrue(es["has_data"])
        self.assertEqual(es["count"], 4)
        self.assertGreater(es["ap_share"], es["ad_share"])
        self.assertTrue(es["threats"])
        self.assertEqual(es["top"]["name"], es["threats"][0]["name"])
        text = "\n".join(es["lines"])
        self.assertIn("피해 비중", text)
        self.assertIn("잘 큰 위협", text)
        self.assertIn("AP", text)
        tips = situational.ingame_tips(
            s, direction=rec, enemies_summary=es,
            picks=[], owned_items=[3036],
        )
        self.assertTrue(1 <= len(tips) <= 3)
        self.assertTrue(any("치감" in t or "보호막" in t or "AP" in t for t in tips))
        self.assertTrue(any("다음 추천" in t for t in tips))
        # no enemy data → waiting message, no crash
        empty = situational.enemy_summary(None)
        self.assertFalse(empty["has_data"])
        self.assertIn("대기", empty["lines"][0])
        tips2 = situational.ingame_tips(s, direction=rec, enemies_summary=empty, picks=[], owned_items=[])
        self.assertTrue(tips2)
        self.assertIn("게임이 시작되면", tips2[0])

    def test_enemy_threat_bars_and_tip_chips(self):
        s = self.store
        enemies = [
            _enemy(s, "Fiora", 15, [3072], 10, 1, 5),
            _enemy(s, "Lux", 15, [3089, 6655, 3135], 9, 2, 4),
            _enemy(s, "Jinx", 14, [3031, 3046, 3036, 3085], 8, 2, 4),
        ]
        an = situational.analyze_enemies(s, enemies)
        bars = situational.enemy_threat_bars(an)
        self.assertTrue(1 <= len(bars) <= 6)
        # strongest first, 0..100 relative bar values, axis colors + champs
        self.assertEqual(bars[0]["value"], 100)
        self.assertTrue(all(0 < b["value"] <= 100 for b in bars))
        self.assertEqual([b["value"] for b in bars], sorted([b["value"] for b in bars], reverse=True))
        keys = {b["key"]: b for b in bars}
        self.assertIn("heal_threat", keys)
        self.assertEqual(keys["heal_threat"]["label"], "치유 많음")
        self.assertTrue(keys["heal_threat"]["color"].startswith("#"))
        self.assertIn("피오라", keys["heal_threat"]["champs"])
        self.assertEqual(keys["ap_threat"]["label"], "AP")
        self.assertIn("럭스", keys["ap_threat"]["champs"])
        self.assertEqual(keys["crit_threat"]["label"], "치명타 높음")
        self.assertIn("징크스", keys["crit_threat"]["champs"])
        self.assertEqual(situational.enemy_threat_bars(None), [])
        self.assertEqual(situational.enemy_threat_bars(situational.analyze_enemies(s, [])), [])
        # enemy_summary exposes the same bars for the in-game view
        es = situational.enemy_summary(an)
        self.assertEqual(len(es["bars"]), len(bars))
        # tip chips are short keywords (full explanation only in tooltip text)
        chips = situational.ingame_tip_chips(s, direction={"remaining": [3156]}, enemies_summary=es, picks=[], owned_items=[])
        self.assertTrue(1 <= len(chips) <= 4)
        for c in chips:
            self.assertTrue(c["label"])
            self.assertLessEqual(len(c["label"]), 16, c["label"])
            self.assertTrue(c["text"])
        labels = [c["label"] for c in chips]
        self.assertTrue(any("치감" in x for x in labels), labels)
        # next-item text is intentionally NOT repeated as a chip (numbered icon covers it)
        self.assertFalse(any("다음" in x for x in labels), labels)

    def test_enemy_topic_groups_three_purposes_and_bulk_100(self):
        s = self.store
        enemies = [
            _enemy(s, "Fiora", 15, [3072], 10, 1, 5),          # heal
            _enemy(s, "Lux", 15, [3089, 6655, 3135], 9, 2, 4),  # AP
            _enemy(s, "Jinx", 14, [3031, 3046, 3036, 3085], 8, 2, 4),  # crit
            _enemy(s, "Malphite", 13, [3110, 3075, 3143, 3742], 3, 2, 7),  # armor
        ]
        an = situational.analyze_enemies(s, enemies)
        g = situational.enemy_topic_groups(an)
        self.assertTrue(g["has_data"])
        # ① 피해 구성 — AP+AD split always sums to exactly 100% + crit share
        dmg = g["damage"]
        self.assertEqual(dmg["ap_pct"] + dmg["ad_pct"], 100)
        self.assertGreater(dmg["ap_pct"], 0)
        self.assertGreater(dmg["ad_pct"], 0)
        self.assertIn("럭스", dmg["ap_champs"])
        self.assertTrue(any(n in dmg["ad_champs"] for n in ("징크스", "피오라")))
        self.assertEqual(dmg["crit_champs"], ["징크스"])
        self.assertGreater(dmg["crit_pct"], 0)
        self.assertLessEqual(dmg["crit_pct"], 100)
        self.assertIn("100%", g["hints"]["damage"])
        # ② 맷집 — 체력 + 방어 + 마저 = 100% (group share only)
        bulk = {r["key"]: r for r in g["bulk"]}
        self.assertEqual(set(bulk), {"hp_tank", "armor_tank", "mr_stack"})
        self.assertEqual(bulk["armor_tank"]["label"], "방어 높음")
        self.assertEqual(bulk["hp_tank"]["label"], "체력 높음")
        self.assertEqual(bulk["mr_stack"]["label"], "마저 높음")
        self.assertTrue(g["has_bulk"])
        self.assertEqual(sum(r["pct"] for r in g["bulk"]), 100)
        self.assertGreater(bulk["armor_tank"]["pct"], 0)
        self.assertIn("말파이트", bulk["armor_tank"]["champs"])
        self.assertIn("체력+방어+마저", g["hints"]["bulk"])
        # ③ 변수 — 치유/보호막 only for axes that exist, group sums to 100%
        util = {r["key"]: r for r in g["utility"]}
        self.assertEqual(set(util), {"heal_threat", "shield_threat"})
        self.assertEqual(util["heal_threat"]["label"], "치유 많음")
        self.assertEqual(util["shield_threat"]["label"], "보호막 많음")
        self.assertIn("피오라", util["heal_threat"]["champs"])
        self.assertIn("럭스", util["shield_threat"]["champs"])
        self.assertEqual(util["heal_threat"]["pct"] + util["shield_threat"]["pct"], 100)
        self.assertGreater(util["heal_threat"]["pct"], 0)
        # ④ 우선 제압 is completely removed
        self.assertNotIn("priority", g)
        self.assertNotIn("priority", g["hints"])

    def test_bulk_zero_bug_fixed_tank_champion_and_components(self):
        """Regression: 맷집 used to stay at 0% — tank champs & components now count."""
        s = self.store
        # (a) tank champions with NO completed tank items yet (early game): role or
        #     onnj.gg tank build must count → 맷집 is present and > 0%
        for cid in ("Ornn", "Malphite", "Sett"):
            an = situational.analyze_enemies(s, [_enemy(s, cid, 6, [], 1, 2, 1)])
            g = situational.enemy_topic_groups(an)
            self.assertTrue(g["has_bulk"], cid)
            self.assertGreater(sum(r["pct"] for r in g["bulk"]), 0, cid)
            self.assertEqual(sum(r["pct"] for r in g["bulk"]), 100, cid)
            self.assertTrue(an["enemies"][0]["tank"], cid)
        # (b) early/mid game component items (루비 수정·천 갑옷·마법무효화 망토) count
        comp = [
            _enemy(s, "Lux", 6, [1028], 1, 1, 1),
            _enemy(s, "Jinx", 6, [1029], 1, 1, 1),
            _enemy(s, "Zed", 6, [1033], 1, 1, 1),
        ]
        an = situational.analyze_enemies(s, comp)
        g = situational.enemy_topic_groups(an)
        bulk = {r["key"]: r for r in g["bulk"]}
        self.assertTrue(g["has_bulk"])
        self.assertGreater(bulk["hp_tank"]["pct"], 0)
        self.assertGreater(bulk["armor_tank"]["pct"], 0)
        self.assertGreater(bulk["mr_stack"]["pct"], 0)
        self.assertEqual(sum(r["pct"] for r in g["bulk"]), 100)
        # (c) item ids given as strings / dicts still match (no str-vs-int miss)
        weird = [{"champion_key": "Lux", "champion_name": "Lux", "raw_champion_name": "",
                  "level": 10, "items": ["1031", {"itemID": 3065}, "\xb7\xa6"],
                  "kills": 1, "deaths": 2, "assists": 3, "creep_score": 0.0, "team": "CHAOS"}]
        an2 = situational.analyze_enemies(s, weird)
        g2 = situational.enemy_topic_groups(an2)
        bulk2 = {r["key"]: r for r in g2["bulk"]}
        self.assertGreater(bulk2["armor_tank"]["pct"], 0)
        self.assertGreater(bulk2["mr_stack"]["pct"], 0)
        self.assertEqual(sum(r["pct"] for r in g2["bulk"]), 100)
        # (d) truly no tank data → has_bulk False (UI hides the section, no 0% rows)
        an3 = situational.analyze_enemies(s, [
            _enemy(s, "Lux", 12, [3089, 6655], 5, 2, 3),
            _enemy(s, "Jinx", 12, [3031, 3046], 5, 2, 3),
        ])
        g3 = situational.enemy_topic_groups(an3)
        self.assertFalse(g3["has_bulk"])
        self.assertEqual(sum(r["pct"] for r in g3["bulk"]), 0)

    def test_enemy_topic_groups_empty_and_no_utility(self):
        s = self.store
        empty = situational.enemy_topic_groups(None)
        self.assertFalse(empty["has_data"])
        self.assertEqual(empty["bulk"], [])
        self.assertFalse(empty["has_bulk"])
        self.assertNotIn("priority", empty)
        # plain tank enemy (no heal/shield source) → utility section hidden ([])
        tank = _enemy(s, "Malphite", 12, [3110, 3075], 1, 4, 6)
        an = situational.analyze_enemies(s, [tank])
        g = situational.enemy_topic_groups(an)
        self.assertTrue(g["has_data"])
        self.assertFalse(any(r["key"] == "heal_threat" for r in g["utility"]))
        self.assertFalse(any(r["key"] == "shield_threat" for r in g["utility"]))
        self.assertTrue(g["has_bulk"])
        self.assertEqual(sum(r["pct"] for r in g["bulk"]), 100)
        # AP-only single enemy: AP 100% / AD 0%
        lux = _enemy(s, "Lux", 14, [3089, 6655], 5, 2, 3)
        g2 = situational.enemy_topic_groups(situational.analyze_enemies(s, [lux]))
        self.assertEqual(g2["damage"]["ap_pct"] + g2["damage"]["ad_pct"], 100)
        self.assertGreater(g2["damage"]["ap_pct"], 50)


if __name__ == "__main__":
    unittest.main(verbosity=2)
