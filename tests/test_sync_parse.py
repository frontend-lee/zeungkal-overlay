# -*- coding: utf-8 -*-
"""Offline tests for sync_data's parsing helpers (no network requests)."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import sync_data  # noqa: E402


def _make_html(payload: dict, flight_extra: str = "") -> str:
    # Mimic how Next.js embeds the RSC flight text inside push([1,"..."]) chunks
    text = flight_extra + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    mid = len(text) // 2
    parts = [text[:mid], text[mid:]]
    pushes = []
    for p in parts:
        esc = json.dumps(p)  # gives a JSON string with escapes, without the outer quotes
        pushes.append(f'<script>self.__next_f.push([1,{esc}])</script>')
    return "<html><head></head><body>" + "".join(pushes) + "</body></html>"


class SyncParseTests(unittest.TestCase):
    def _payload(self):
        champs = [{"id": f"C{i}", "key": i, "name": f"챔프{i}", "tiers": [[], [], [], [], []]} for i in range(60)]
        augs = [{"id": 1000 + i, "name": f"증강{i}", "rarity": 1 + i % 3, "unlisted": False, "icon": f"x{i}.png", "text": ""} for i in range(60)]
        return {
            "champions": champs,
            "augments": augs,
            "synergy": {"1000": [[1001], [1002], [1003], [1004]]},
            "itemNames": {"1001": "아이템"},
            "version": "9.9.9",
            "initial": None,
        }

    def test_extract_flight_and_parse(self):
        payload = self._payload()
        payload["champions"][0]["pool"] = [{"id": 1001, "value": "$-0", "pick": 10.0}]
        html = _make_html(payload)
        flight = sync_data.extract_flight(html)
        self.assertIn('"champions":[', flight)
        obj = sync_data.parse_pick_payload(html)
        self.assertEqual(len(obj["champions"]), 60)
        self.assertEqual(len(obj["augments"]), 60)
        self.assertEqual(obj["version"], "9.9.9")
        # RSC negative-zero string is normalised back to a number
        self.assertEqual(obj["champions"][0]["pool"][0]["value"], 0.0)
        self.assertIsInstance(obj["champions"][0]["pool"][0]["value"], float)

    def test_parse_rejects_broken_page(self):
        with self.assertRaises(sync_data.SyncError):
            sync_data.parse_pick_payload("<html><body>no data here</body></html>")

    def test_parse_rejects_too_few_champions(self):
        payload = self._payload()
        payload["champions"] = payload["champions"][:3]
        with self.assertRaises(sync_data.SyncError):
            sync_data.parse_pick_payload(_make_html(payload))

    def test_extract_page_scripts(self):
        flight = 'foo "src":"/_next/static/immutable/chunks/aaa.js","async":true bar "src":"/_next/static/immutable/chunks/bbb.js"'
        urls = sync_data.extract_page_scripts(flight, "")
        self.assertEqual(urls, ["/_next/static/immutable/chunks/aaa.js", "/_next/static/immutable/chunks/bbb.js"])

    def test_extract_sprite_icons(self):
        js = 'x=1,90774,(e,l,a)=>{l.exports=["adamant_small","adapt_small"]},y=2'
        self.assertEqual(sync_data.extract_sprite_icons(js), ["adamant_small", "adapt_small"])
        self.assertIsNone(sync_data.extract_sprite_icons("no module here"))

    def test_user_agent_is_descriptive(self):
        ua = sync_data.USER_AGENT
        self.assertTrue(ua.startswith("ARAMMayhemOverlay/"))
        self.assertIn("personal", ua)
        self.assertTrue(sync_data.PAGE_URL.endswith("/aram-mayhem/pick"))

    def test_status_without_cache(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            msgs = []
            rc = sync_data.status(Path(d), log=msgs.append)
            self.assertEqual(rc, 1)
            self.assertTrue(any("캐시된 데이터가 없습니다" in m for m in msgs))


if __name__ == "__main__":
    unittest.main(verbosity=2)
