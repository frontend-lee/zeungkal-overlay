# -*- coding: utf-8 -*-
"""Unit tests for riot_api.py (no network / no game needed — urllib is mocked).

Run with:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import base64
import json
import os
import ssl
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import riot_api  # noqa: E402
import engine  # noqa: E402

DATA_PATH = ROOT / "data" / "mayhem_data.json"


class _FakeResp:
    def __init__(self, payload, status: int = 200):
        if isinstance(payload, (bytes, bytearray)):
            self._body = bytes(payload)
        elif isinstance(payload, str):
            self._body = payload.encode("utf-8")
        else:
            self._body = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _live_payload() -> dict:
    return {
        "activePlayer": {"summonerName": "Hide on bush", "level": 12, "riotId": "Acu#KR1"},
        "allPlayers": [
            {
                "summonerName": "Other",
                "championName": "Lux",
                "items": [{"itemID": 1056, "count": 1}],
                "level": 5,
            },
            {
                "summonerName": "Hide on bush",
                "riotId": "Acu#KR1",
                "championName": "Garen",
                "rawChampionName": "game_character_displayname_Garen",
                "items": [
                    {"itemID": 3084, "count": 1},
                    {"itemID": 0, "count": 0},
                    {"itemID": 3074, "count": 1, "displayName": "선체 파괴자"},
                    {"itemID": 3084, "count": 1},
                    {"itemID": 2003, "count": 0},
                ],
                "level": 12,
            },
        ],
        "gameData": {"gameMode": "ARAM", "gameTime": 512.5, "mapNumber": 12, "playerTeam": "ORDER"},
    }


class LiveClientParseTests(unittest.TestCase):
    def test_parse_live_game_extracts_active_player(self):
        info = riot_api.parse_live_game(_live_payload())
        self.assertIsNotNone(info)
        self.assertTrue(info["in_game"])
        self.assertEqual(info["champion_name"], "Garen")
        self.assertEqual(info["raw_champion_name"], "game_character_displayname_Garen")
        self.assertEqual(info["level"], 12)
        self.assertAlmostEqual(info["game_time"], 512.5)
        self.assertEqual(info["game_mode"], "ARAM")
        # own items only (not Lux's 1056), zero / zero-count entries dropped, duplicates removed
        self.assertEqual(info["owned_item_ids"], [3084, 3074])
        self.assertEqual(info["summoner_name"], "Hide on bush")

    def test_parse_live_game_matches_by_riot_id_when_summoner_name_differs(self):
        data = _live_payload()
        del data["activePlayer"]["summonerName"]
        info = riot_api.parse_live_game(data)
        self.assertEqual(info["champion_name"], "Garen")
        self.assertEqual(info["owned_item_ids"], [3084, 3074])

    def test_parse_live_game_falls_back_to_first_player(self):
        data = _live_payload()
        data["activePlayer"] = {}
        info = riot_api.parse_live_game(data)
        self.assertEqual(info["champion_name"], "Lux")
        self.assertEqual(info["owned_item_ids"], [1056])

    def test_parse_live_game_rejects_garbage(self):
        self.assertIsNone(riot_api.parse_live_game({}))          # no players at all
        self.assertIsNone(riot_api.parse_live_game(None))
        self.assertIsNone(riot_api.parse_live_game("not json"))
        self.assertIsNone(riot_api.parse_live_game({"allPlayers": []}))

    def test_fetch_live_game_is_quiet_when_no_game(self):
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("refused")):
            self.assertIsNone(riot_api.fetch_live_game())

    def test_fetch_live_game_raw_uses_localhost_unverified_ssl(self):
        captured = {}

        def fake_urlopen(req, timeout=None, context=None):
            captured["url"] = req.full_url
            captured["context"] = context
            captured["timeout"] = timeout
            return _FakeResp(_live_payload())

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            raw = riot_api.fetch_live_game_raw(timeout=0.5)
        self.assertEqual(captured["url"], "https://127.0.0.1:2999/liveclientdata/allgamedata")
        self.assertEqual(captured["timeout"], 0.5)
        ctx = captured["context"]
        self.assertIsInstance(ctx, ssl.SSLContext)
        self.assertEqual(ctx.verify_mode, ssl.CERT_NONE)
        self.assertFalse(ctx.check_hostname)
        self.assertEqual(raw["gameData"]["gameMode"], "ARAM")

    def test_ssl_for_rejects_remote_hosts(self):
        with self.assertRaises(ValueError):
            riot_api._ssl_for("https://example.com/foo")
        self.assertIsNone(riot_api._ssl_for("http://127.0.0.1:2999/x"))


@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class ChampionResolveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = engine.DataStore.load()

    def test_by_live_champion_name(self):
        self.assertEqual(riot_api.resolve_champion_key(self.store, champion_name="Garen"), "Garen")

    def test_by_raw_champion_name(self):
        key = riot_api.resolve_champion_key(
            self.store, champion_name="", raw_champion_name="game_character_displayname_Garen"
        )
        self.assertEqual(key, "Garen")

    def test_by_korean_and_english_display_name(self):
        self.assertEqual(riot_api.resolve_champion_key(self.store, champion_name="가렌"), "Garen")
        self.assertEqual(riot_api.resolve_champion_key(self.store, champion_name="garen"), "Garen")

    def test_by_champ_select_champion_id(self):
        self.assertEqual(riot_api.resolve_champion_key(self.store, champion_id=86), "Garen")

    def test_unknown_champion_returns_none(self):
        self.assertIsNone(riot_api.resolve_champion_key(self.store, champion_name="NotAChampion"))
        self.assertIsNone(riot_api.resolve_champion_key(self.store, champion_id=999999))


class LockfileTests(unittest.TestCase):
    def test_parse_lockfile(self):
        info = riot_api.parse_lockfile("LeagueClient:12345:54321:secretpass:https\n")
        self.assertEqual(info, {
            "name": "LeagueClient", "pid": 12345, "port": 54321,
            "password": "secretpass", "protocol": "https",
        })

    def test_parse_lockfile_rejects_broken(self):
        self.assertIsNone(riot_api.parse_lockfile(""))
        self.assertIsNone(riot_api.parse_lockfile("a:b:c"))
        self.assertIsNone(riot_api.parse_lockfile("LeagueClient:1:notaport:pw:https"))

    def test_read_lockfile(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "lockfile"
            p.write_text("LeagueClient:777:51234:pw123:https", encoding="utf-8")
            info = riot_api.read_lockfile(p)
            self.assertEqual(info["port"], 51234)
            self.assertEqual(info["password"], "pw123")
            self.assertEqual(info["path"], str(p))

    def test_parse_process_command_line(self):
        cmd = (
            '"C:\\Riot Games\\League of Legends\\LeagueClientUx.exe" '
            '"--riotclient-auth-token=xyz" "--remoting-auth-token=abc123" '
            '"--app-port=54321" "--install-directory=C:\\Riot Games\\League of Legends"'
        )
        out = riot_api.parse_process_command_line(cmd)
        self.assertEqual(out["port"], 54321)
        self.assertEqual(out["password"], "abc123")
        self.assertEqual(out["install_directory"], "C:\\Riot Games\\League of Legends")

    def test_env_lockfile_override(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "lockfile"
            p.write_text("LeagueClient:5:49999:envpw:https", encoding="utf-8")
            with mock.patch.dict(os.environ, {"ARAM_MAYHEM_LOCKFILE": str(p)}):
                with mock.patch.object(riot_api, "_process_lock_info", return_value=None):
                    self.assertEqual(riot_api.find_lockfile(), p)
                    info = riot_api.lockfile_info()
        self.assertEqual(info["port"], 49999)
        self.assertEqual(info["password"], "envpw")

    def test_process_cmdline_fallback_when_no_lockfile(self):
        proc = {"port": 55555, "password": "procpw", "install_directory": "Z:\\nowhere"}
        with mock.patch.dict(os.environ, {"ARAM_MAYHEM_LOCKFILE": ""}):
            with mock.patch.object(riot_api, "default_install_dirs", return_value=[]):
                with mock.patch.object(riot_api, "_process_lock_info", return_value=proc):
                    info = riot_api.lockfile_info()
        self.assertEqual(info["port"], 55555)
        self.assertEqual(info["password"], "procpw")


class ItemSetMergeTests(unittest.TestCase):
    def test_merge_replaces_only_our_set_and_preserves_user_sets(self):
        user1 = {"title": "내 AP 빌드", "type": "custom", "blocks": [{"type": "첫 코어", "items": [{"id": "3089", "count": 1}]}]}
        user2 = {"title": "Mayhem fun build", "blocks": []}     # similar word, NOT our prefix
        old_ours = {"title": "[ARAM Mayhem] 가렌 (옛날)", "uid": riot_api.LCU_ITEM_SET_UID, "blocks": []}
        user3 = {"title": "서폿", "blocks": []}
        new_set = {"title": "[ARAM Mayhem] 가렌", "uid": riot_api.LCU_ITEM_SET_UID,
                   "blocks": [{"type": "추천 코어 순서", "items": [{"id": "3084", "count": 1}]}]}
        merged = riot_api.merge_item_sets([user1, old_ours, user2, user3], new_set)
        self.assertEqual(len(merged), 4)
        self.assertEqual(merged[0], user1)
        self.assertEqual(merged[1], new_set)
        self.assertEqual(merged[2], user2)
        self.assertEqual(merged[3], user3)
        # user sets untouched (same objects/order)
        titles = [s["title"] for s in merged]
        self.assertEqual(titles, ["내 AP 빌드", "[ARAM Mayhem] 가렌", "Mayhem fun build", "서폿"])

    def test_merge_appends_when_missing(self):
        user = {"title": "내 빌드", "blocks": []}
        new_set = {"title": "[ARAM Mayhem] 가렌", "blocks": [{"type": "x", "items": []}]}
        merged = riot_api.merge_item_sets([user], new_set)
        self.assertEqual(merged[0], user)
        self.assertEqual(merged[1]["title"], "[ARAM Mayhem] 가렌")
        self.assertEqual(merged[1]["uid"], riot_api.LCU_ITEM_SET_UID)

    def test_merge_matches_uid_even_with_custom_title(self):
        ours = {"title": "바뀐 제목", "uid": riot_api.LCU_ITEM_SET_UID, "blocks": []}
        new_set = {"title": "[ARAM Mayhem] 가렌", "uid": riot_api.LCU_ITEM_SET_UID, "blocks": []}
        merged = riot_api.merge_item_sets([ours], new_set)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["title"], "[ARAM Mayhem] 가렌")

    def test_merge_drops_duplicate_leftovers_of_our_set(self):
        a = {"title": "[ARAM Mayhem] a", "blocks": []}
        b = {"title": "[ARAM Mayhem] b", "blocks": []}
        user = {"title": "user", "blocks": []}
        merged = riot_api.merge_item_sets([a, user, b], {"title": "[ARAM Mayhem] new", "blocks": []})
        self.assertEqual([s["title"] for s in merged], ["[ARAM Mayhem] new", "user"])


class LCUClientTests(unittest.TestCase):
    def _client(self):
        return riot_api.LCUClient({"port": 54321, "password": "secretpass", "protocol": "https"}, timeout=1.0)

    def test_basic_auth_header_and_localhost_base_url(self):
        c = self._client()
        self.assertEqual(c.base_url, "https://127.0.0.1:54321")
        expected = "Basic " + base64.b64encode(b"riot:secretpass").decode("ascii")
        self.assertEqual(c.auth_header, expected)

    def test_get_current_summoner_id(self):
        seen = {}

        def fake_urlopen(req, timeout=None, context=None):
            seen["url"] = req.full_url
            seen["auth"] = req.get_header("Authorization")
            seen["method"] = req.get_method()
            return _FakeResp({"summonerId": 12345, "displayName": "Hide on bush"})

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            sid = self._client().get_current_summoner_id()
        self.assertEqual(sid, 12345)
        self.assertTrue(seen["url"].endswith("/lol-summoner/v1/current-summoner"))
        self.assertEqual(seen["auth"], "Basic " + base64.b64encode(b"riot:secretpass").decode("ascii"))
        self.assertEqual(seen["method"], "GET")

    def test_get_champ_select_champion_id(self):
        session = {
            "localPlayerCellId": 2,
            "myTeam": [
                {"cellId": 1, "championId": 0},
                {"cellId": 2, "championId": 86},
                {"cellId": 3, "championId": 22},
            ],
        }
        with mock.patch("urllib.request.urlopen", return_value=_FakeResp(session)):
            self.assertEqual(self._client().get_champ_select_champion_id(), 86)
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.HTTPError(
                "https://127.0.0.1:54321/lol-champ-select/v1/session", 404, "Not Found", {}, None)):
            self.assertIsNone(self._client().get_champ_select_champion_id())

    def test_push_item_set_merges_and_puts_full_payload(self):
        user1 = {"title": "내 AP 빌드", "type": "custom", "blocks": [{"type": "코어", "items": [{"id": "3089", "count": 1}]}]}
        user2 = {"title": "내 탱커 빌드", "blocks": []}
        old = {"title": "[ARAM Mayhem] 가렌", "uid": riot_api.LCU_ITEM_SET_UID, "blocks": []}
        new_set = {
            "title": "[ARAM Mayhem] 가렌", "uid": riot_api.LCU_ITEM_SET_UID,
            "type": "custom", "map": "any", "mode": "any", "priority": False, "sortrank": 0,
            "blocks": [{"type": "추천 코어 순서", "items": [{"id": "3084", "count": 1}]}],
        }
        calls = []

        def fake_urlopen(req, timeout=None, context=None):
            calls.append({
                "method": req.get_method(), "url": req.full_url,
                "auth": req.get_header("Authorization"),
                "body": json.loads(req.data.decode("utf-8")) if req.data else None,
            })
            if req.get_method() == "GET":
                return _FakeResp({"accountId": 1, "itemSets": [user1, old, user2], "timestamp": 111})
            return _FakeResp({})

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            ok, msg = self._client().push_item_set(12345, new_set)
        self.assertTrue(ok, msg)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["method"], "GET")
        self.assertTrue(calls[0]["url"].endswith("/lol-item-sets/v1/item-sets/12345/sets"))
        self.assertEqual(calls[1]["method"], "PUT")
        self.assertTrue(calls[1]["url"].endswith("/lol-item-sets/v1/item-sets/12345/sets"))
        body = calls[1]["body"]
        self.assertEqual(body["timestamp"], 111)          # rest of the payload preserved
        sets = body["itemSets"]
        self.assertEqual(len(sets), 3)
        self.assertEqual(sets[0], user1)                  # user set untouched
        self.assertEqual(sets[1]["blocks"][0]["items"][0]["id"], "3084")   # ours replaced
        self.assertEqual(sets[2], user2)                  # user set untouched

    def test_push_item_set_appends_when_our_set_absent(self):
        user = {"title": "내 빌드", "blocks": []}
        new_set = {"title": "[ARAM Mayhem] 가렌", "uid": riot_api.LCU_ITEM_SET_UID, "blocks": [{"type": "x", "items": []}]}
        bodies = []

        def fake_urlopen(req, timeout=None, context=None):
            if req.get_method() == "GET":
                return _FakeResp({"itemSets": [user]})
            bodies.append(json.loads(req.data.decode("utf-8")))
            return _FakeResp({})

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            ok, _ = self._client().push_item_set(12345, new_set)
        self.assertTrue(ok)
        self.assertEqual(len(bodies[0]["itemSets"]), 2)
        self.assertEqual(bodies[0]["itemSets"][0], user)
        self.assertEqual(bodies[0]["itemSets"][1]["title"], "[ARAM Mayhem] 가렌")

    def test_push_item_set_reports_get_failure(self):
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("refused")):
            ok, msg = self._client().push_item_set(12345, {"title": "[ARAM Mayhem] x", "blocks": [{"type": "a", "items": []}]})
        self.assertFalse(ok)
        self.assertIn("읽지 못했습니다", msg)

    def test_push_item_set_reports_put_failure(self):
        new_set = {"title": "[ARAM Mayhem] x", "uid": riot_api.LCU_ITEM_SET_UID, "blocks": [{"type": "a", "items": []}]}

        def fake_urlopen(req, timeout=None, context=None):
            if req.get_method() == "GET":
                return _FakeResp({"itemSets": []})
            return _FakeResp({}, status=500)

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            ok, msg = self._client().push_item_set(12345, new_set)
        self.assertFalse(ok)
        self.assertIn("쓰기 실패", msg)

    def test_push_item_set_via_lcu_end_to_end_with_temp_lockfile(self):
        new_set = {"title": "[ARAM Mayhem] 가렌", "uid": riot_api.LCU_ITEM_SET_UID, "blocks": [{"type": "x", "items": []}]}
        with tempfile.TemporaryDirectory() as d:
            lf = Path(d) / "lockfile"
            lf.write_text("LeagueClient:99:41111:pw999:https", encoding="utf-8")
            urls = []

            def fake_urlopen(req, timeout=None, context=None):
                urls.append((req.get_method(), req.full_url))
                if req.full_url.endswith("/lol-summoner/v1/current-summoner"):
                    return _FakeResp({"summonerId": 777})
                if req.get_method() == "GET":
                    return _FakeResp({"itemSets": [{"title": "user set", "blocks": []}]})
                return _FakeResp({})

            with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
                ok, msg = riot_api.push_item_set_via_lcu(new_set, lockfile=lf)
        self.assertTrue(ok, msg)
        self.assertEqual(urls[0][1], "https://127.0.0.1:41111/lol-summoner/v1/current-summoner")
        self.assertEqual(urls[1][1], "https://127.0.0.1:41111/lol-item-sets/v1/item-sets/777/sets")
        self.assertEqual(urls[2][0], "PUT")

    def test_push_item_set_via_lcu_without_client(self):
        with mock.patch.object(riot_api, "lockfile_info", return_value=None):
            ok, msg = riot_api.push_item_set_via_lcu({"title": "[ARAM Mayhem] x", "blocks": [{"type": "a", "items": []}]})
        self.assertFalse(ok)
        self.assertIn("찾지 못했습니다", msg)
        ok2, msg2 = riot_api.push_item_set_via_lcu(None)
        self.assertFalse(ok2)


class LiveClientEnemyTests(unittest.TestCase):
    def _payload(self):
        return {
            "activePlayer": {"summonerName": "Me", "level": 13, "riotId": "Acu#KR1"},
            "allPlayers": [
                {"summonerName": "Ally", "team": "ORDER", "championName": "Lulu", "level": 11,
                 "items": [{"itemID": 3504, "count": 1}],
                 "scores": {"kills": 1, "deaths": 2, "assists": 10, "creepScore": 12}},
                {"summonerName": "Me", "riotId": "Acu#KR1", "team": "ORDER", "championName": "Jinx",
                 "rawChampionName": "game_character_displayname_Jinx", "level": 13,
                 "items": [{"itemID": 3031, "count": 1}],
                 "scores": {"kills": 5, "deaths": 1, "assists": 3, "creepScore": 40}},
                {"summonerName": "E1", "team": "CHAOS", "championName": "Lux",
                 "rawChampionName": "game_character_displayname_Lux", "level": 15,
                 "items": [{"itemID": 3089, "count": 1}, {"itemID": 6655, "count": 1}, {"itemID": 0, "count": 0}],
                 "scores": {"kills": 9, "deaths": 2, "assists": 4, "creepScore": 55}},
                {"summonerName": "E2", "team": "CHAOS", "championName": "Leona", "level": 12,
                 "items": [{"itemID": 3110, "count": 1}],
                 "scores": {"kills": 1, "deaths": 5, "assists": 8, "creepScore": 21}},
            ],
            "gameData": {"gameMode": "ARAM", "gameTime": 600.0, "mapNumber": 12, "playerTeam": "ORDER"},
        }

    def test_parse_live_game_adds_enemies_with_items_and_scores(self):
        info = riot_api.parse_live_game(self._payload())
        self.assertIsNotNone(info)
        # existing fields stay backward compatible
        self.assertEqual(info["champion_name"], "Jinx")
        self.assertEqual(info["owned_item_ids"], [3031])
        self.assertEqual(info["team"], "ORDER")
        # only the opposing team is listed (ally Lulu and me are excluded)
        self.assertEqual(len(info["enemies"]), 2)
        e1, e2 = info["enemies"]
        self.assertEqual(e1["champion_name"], "Lux")
        self.assertEqual(e1["raw_champion_name"], "game_character_displayname_Lux")
        self.assertEqual(e1["champion_key"], "Lux")
        self.assertEqual(e1["level"], 15)
        self.assertEqual(e1["items"], [3089, 6655])       # zero itemID/count dropped
        self.assertEqual((e1["kills"], e1["deaths"], e1["assists"]), (9, 2, 4))
        self.assertEqual(e1["creep_score"], 55.0)
        self.assertEqual(e1["team"], "CHAOS")
        self.assertEqual(e2["champion_name"], "Leona")
        self.assertEqual(e2["items"], [3110])
        self.assertEqual(e2["champion_key"], "Leona")

    def test_parse_live_game_resolves_enemy_key_with_store(self):
        store = engine.DataStore.load()
        info = riot_api.parse_live_game(self._payload(), store=store)
        for e in info["enemies"]:
            self.assertIsNotNone(store.champion(e["champion_key"]), e)
        data = self._payload()
        data["allPlayers"][2]["championName"] = ""
        info2 = riot_api.parse_live_game(data, store=store)
        self.assertEqual(info2["enemies"][0]["champion_name"], "Lux")   # derived from rawChampionName
        self.assertEqual(info2["enemies"][0]["champion_key"], "Lux")

    def test_parse_live_game_without_team_info_returns_no_enemies(self):
        # old fixture has playerTeam but no per-player "team" -> cannot tell allies apart safely
        info = riot_api.parse_live_game(_live_payload())
        self.assertEqual(info["enemies"], [])

    def test_fetch_live_game_passes_store(self):
        payload = self._payload()
        with mock.patch("urllib.request.urlopen", return_value=_FakeResp(payload)):
            info = riot_api.fetch_live_game(store=engine.DataStore.load())
        self.assertEqual(len(info["enemies"]), 2)
        self.assertEqual(info["enemies"][0]["champion_key"], "Lux")


if __name__ == "__main__":
    unittest.main(verbosity=2)
