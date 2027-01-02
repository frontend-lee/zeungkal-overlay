# -*- coding: utf-8 -*-
"""Single main view · waiting screen · game-lifecycle reset · topic enemies.

Covers the final structure: no 초기 세팅/인게임 뷰 tabs, ⚙ 설정 holds 조우자 +
모니터 + onnj.gg sync, 대기 중 screen when not in a game, automatic round reset
on game start/end (and F10), and the 4 grouped enemy-composition topics.
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATA_PATH = ROOT / "data" / "mayhem_data.json"

try:
    import overlay
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtWidgets import QApplication, QGridLayout, QLabel, QPushButton, QScrollArea

    _QT_OK = True
    _QT_ERR = ""
except Exception as e:  # pragma: no cover
    _QT_OK = False
    _QT_ERR = str(e)


@unittest.skipUnless(_QT_OK, f"PySide6 not available: {_QT_ERR}")
@unittest.skipUnless(DATA_PATH.exists(), "data/mayhem_data.json not synced yet")
class SingleViewAndTopicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._save_patch = mock.patch.object(overlay, "save_settings", lambda s: None)
        cls._save_patch.start()
        cls._icon_patch = mock.patch.object(overlay.ItemIconStore, "request", lambda self, iid: None)
        cls._icon_patch.start()
        cls._champ_icon_patch = mock.patch.object(overlay.ChampionIconStore, "request", lambda self, cid: None)
        cls._champ_icon_patch.start()
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyleSheet(overlay.QSS)
        cls.store = overlay.engine.DataStore.load()

    @classmethod
    def tearDownClass(cls):
        cls.app.processEvents()
        for p in (cls._champ_icon_patch, cls._icon_patch, cls._save_patch):
            try:
                p.stop()
            except Exception:
                pass

    def setUp(self):
        self._wins = []

    def tearDown(self):
        for w in self._wins:
            try:
                w._quitting = True
                w.close()
            except Exception:
                pass
        self._wins = []
        self._pump()

    def _pump(self, n: int = 5) -> None:
        for _ in range(n):
            self.app.processEvents()

    def _window(self):
        w = overlay.ControlWindow(
            self.store, monitor=1, roi=None, start_manual=False,
            start_capture=False, start_live=False, settings={},
        )
        self._wins.append(w)
        w.show_panel()
        self._pump()
        return w

    def _enemy(self, champ, level, items, k, d, a):
        c = self.store.champion(champ)
        return {
            "champion_key": c["id"] if c else champ, "champion_name": c["id"] if c else champ,
            "raw_champion_name": "", "level": level, "items": items,
            "kills": k, "deaths": d, "assists": a, "creep_score": 0.0, "team": "CHAOS",
        }

    # ------------------------------------------------------------------ tabs
    def test_no_tabs_single_main_view_and_settings_contents(self):
        w = self._window()
        self.assertFalse(hasattr(w, "btn_tab_setup"))
        self.assertFalse(hasattr(w, "btn_tab_ingame"))
        self.assertEqual(w.page_stack.count(), 2)          # main view + ⚙ 설정 only
        bar_texts = [b.text() for b in w.top_bar.findChildren(QPushButton)]
        self.assertEqual(bar_texts, ["⚙", "—", "✕"])
        self.assertNotIn("초기 세팅", bar_texts)
        self.assertNotIn("인게임 뷰", bar_texts)
        # main page hosts the single main view (waiting / HUD / hidden picker)
        main_inner = w.page_stack.widget(0).widget()
        self.assertIsNotNone(main_inner.findChild(overlay.WaitingView))
        self.assertIsNotNone(main_inner.findChild(overlay.InGameView))
        self.assertTrue(w.champ_picker.isHidden())
        # ⚙ 설정 has 모니터 설정 + onnj.gg 최신 데이터 가져오기 (+ 최근 인식 상태), no 조우자
        settings = w.page_stack.widget(1).widget()
        self.assertEqual(w.current_page, 0)
        for gone in ("enc_grid", "enc_buttons", "enc_note", "choose_encounter"):
            self.assertFalse(hasattr(w, gone), gone)
        buttons = settings.findChildren(QPushButton)
        self.assertIn(w.btn_sync, buttons)
        self.assertEqual(w.btn_sync.text(), "onnj.gg 최신 데이터 가져오기")
        self.assertIn(w.monitor_combo, settings.findChildren(type(w.monitor_combo)))
        labels = [l.text() for l in settings.findChildren(QLabel)]
        self.assertNotIn("조우자", labels)
        self.assertIn("모니터 설정", labels)
        self.assertIn("최근 인식: 대기 중", labels)
        # ⚙ toggles 설정 and back to the single main view
        w.btn_settings.click()
        self._pump()
        self.assertEqual(w.current_page, 1)
        self.assertTrue(w.btn_sync.isVisible())
        self.assertTrue(w.detect_status_label.isVisible())
        w.btn_settings.click()
        self._pump()
        self.assertEqual(w.current_page, 0)
        self.assertFalse(hasattr(w, "panel"))

    # ---------------------------------------------------------------- waiting
    def test_waiting_screen_idle_and_pick_champion_portrait(self):
        w = self._window()
        # idle (no game / no pick): clean 대기 중 screen with default message
        self.assertFalse(w.in_game)
        self.assertTrue(w.waiting_view.isVisible())
        self.assertFalse(w.ingame_view.isVisible())
        self.assertEqual(w.waiting_view.title_label.text(), "대기 중")
        self.assertEqual(w.waiting_view.status_label.text(), "LoL 게임·픽창 대기 중")
        self.assertTrue(w.waiting_view.champ_name.isHidden())
        # pick screen (LCU champion detected) → portrait + name + 게임 시작 대기 중
        w.apply_live_update({"in_game": False, "lcu": True, "champ_select_champion": 86})
        self._pump()
        self.assertFalse(w.in_game)
        self.assertTrue(w.waiting_view.isVisible())
        self.assertFalse(w.ingame_view.isVisible())
        self.assertEqual(w.state["champion"], "Garen")
        self.assertEqual(w.waiting_view.champ_name.text(), self.store.champion("Garen")["name"])
        self.assertEqual(w.waiting_view.status_label.text(), "게임 시작 대기 중")
        pm = w.waiting_view.champ_portrait.pixmap()
        self.assertIsNotNone(pm)
        self.assertFalse(pm.isNull())
        # no empty enemy/build skeleton in the waiting screen
        self.assertFalse(w.ingame_view.isVisible())

    # -------------------------------------------------------------- lifecycle
    def _start_game(self, w, champion="Garen", **kw):
        info = {
            "in_game": True, "champion_name": champion, "raw_champion_name": "",
            "level": 12, "game_time": 100.0, "game_mode": "ARAM",
            "owned_item_ids": [], "enemies": [],
        }
        info.update(kw)
        w.apply_live_update(info)
        self._pump()

    def test_game_start_resets_previous_round_and_shows_hud(self):
        from tests.test_overlay_smoke import _fake_detection
        w = self._window()
        w.choose_champion("Garen")
        pool = [int(x) for x in self.store.pool_for_rarity(2)]
        # simulate leftovers of a previous round
        w.state = {
            **w.state,
            "picks": pool[:2],
            "slots": [{"id": pool[10], "left": 1, "bonus": 0},
                      {"id": pool[11], "left": 0, "bonus": 0},
                      {"id": pool[12], "left": 1, "bonus": 0}],
            "rerolled_slots": [False, True, False],
            "rarity": 2,
        }
        w.last_detection = _fake_detection(pool[10:13], store=self.store)
        w.refresh()
        self._pump()
        self.assertEqual(len(w.state["picks"]), 2)
        self.assertEqual(len(w.state["slots"]), 3)
        self.assertEqual(w.state["rerolled_slots"], [False, True, False])
        # in_game False → True: previous leftovers reset, just-detected champion kept
        self._start_game(w, champion="Garen", level=3, owned_item_ids=[])
        self.assertTrue(w.in_game)
        self.assertEqual(w.state["champion"], "Garen")
        self.assertEqual(w.state["picks"], [])
        self.assertEqual(w.state["slots"], [])
        self.assertEqual(w.state["rerolled_slots"], [])
        self.assertEqual(w.enemies, [])
        self.assertIsNone(w.last_detection)
        self.assertTrue(w.ingame_view.isVisible())
        self.assertFalse(w.waiting_view.isVisible())
        self.assertEqual(w.ingame_view.champ_name.text(), self.store.champion("Garen")["name"])
        # a different champion detected at game start is kept (not the old one)
        w.apply_live_update({"in_game": False, "lcu": False, "champ_select_champion": None})
        self._pump()
        self._start_game(w, champion="Lux", level=4, game_time=20.0)
        self.assertEqual(w.state["champion"], "Lux")
        self.assertEqual(w.state["picks"], [])
        self.assertTrue(w.ingame_view.isVisible())

    def test_game_end_resets_round_and_returns_to_waiting(self):
        from tests.test_overlay_smoke import _fake_detection
        w = self._window()
        enemies = [self._enemy("Lux", 15, [3089, 6655, 3135], 9, 2, 4)]
        self._start_game(w, champion="Jinx", level=13, owned_item_ids=[3031],
                         enemies=enemies, game_time=400.0)
        pool = [int(x) for x in self.store.pool_for_rarity(2)]
        w.state = {
            **w.state,
            "picks": pool[:2],
            "slots": [{"id": pool[10], "left": 1, "bonus": 0},
                      {"id": pool[11], "left": 0, "bonus": 0},
                      {"id": pool[12], "left": 1, "bonus": 0}],
            "rerolled_slots": [True, False, False],
        }
        w.last_detection = _fake_detection(pool[10:13], store=self.store)
        w.refresh()
        self._pump()
        self.assertTrue(w.item_bar.isVisible())
        self.assertTrue(w.ingame_view.isVisible())
        # game end: everything automatically reset + clean 대기 중 screen
        w.apply_live_update({"in_game": False, "lcu": False, "champ_select_champion": None})
        self._pump()
        self.assertFalse(w.in_game)
        self.assertEqual(w.state["picks"], [])
        self.assertEqual(w.state["slots"], [])
        self.assertEqual(w.state["rerolled_slots"], [])
        self.assertIsNone(w.state["champion"])
        self.assertEqual(w.enemies, [])
        self.assertEqual(w.owned_item_ids, set())
        self.assertIsNone(w.last_detection)
        self.assertFalse(w.card_overlay.isVisible())
        self.assertEqual(w.card_overlay.entries, [])
        self.assertFalse(w.item_bar.isVisible())
        self.assertTrue(w.waiting_view.isVisible())
        self.assertFalse(w.ingame_view.isVisible())
        self.assertEqual(w.waiting_view.status_label.text(), "LoL 게임·픽창 대기 중")
        # settings page open at game end also returns to the waiting screen
        self._start_game(w, champion="Jinx", level=5, game_time=10.0)
        w.toggle_settings(True)
        self.assertEqual(w.current_page, 1)
        w.apply_live_update({"in_game": False, "lcu": False, "champ_select_champion": None})
        self._pump()
        self.assertEqual(w.current_page, 0)
        self.assertTrue(w.waiting_view.isVisible())

    def test_f10_new_game_resets_same_round_fields(self):
        w = self._window()
        self._start_game(w, champion="Garen", level=8, game_time=200.0)
        pool = [int(x) for x in self.store.pool_for_rarity(2)]
        w.state = {
            **w.state,
            "picks": pool[:1],
            "slots": [{"id": pool[10], "left": 0, "bonus": 0}],
            "rerolled_slots": [True],
            "rarity": 2,
        }
        w.last_detection = object()
        w.new_game()
        self._pump()
        self.assertEqual(w.state["picks"], [])
        self.assertEqual(w.state["slots"], [])
        self.assertEqual(w.state["rerolled_slots"], [])
        self.assertIsNone(w.last_detection)
        self.assertEqual(w.state["champion"], "Garen")
        self.assertTrue(w.in_game)
        self.assertTrue(w.ingame_view.isVisible())

    # ----------------------------------------------------------- enemy topics
    def test_enemy_topics_render_grouped_without_overflow(self):
        w = self._window()
        enemies = [
            self._enemy("Fiora", 15, [3072], 10, 1, 5),
            self._enemy("Lux", 15, [3089, 6655, 3135], 9, 2, 4),
            self._enemy("Jinx", 14, [3031, 3046, 3036, 3085], 8, 2, 4),
            self._enemy("Malphite", 13, [3110, 3075, 3143, 3742], 3, 2, 7),
        ]
        self._start_game(w, champion="Jinx", level=13, owned_item_ids=[3031],
                         enemies=enemies, game_time=520.0)
        ing = w.ingame_view
        self.assertTrue(ing.enemy_card.isVisible())
        # ① 피해 구성: AP+AD stacked split == 100% + crit contributor tags
        bar = ing.damage_split_bar
        self.assertIsNotNone(bar)
        self.assertEqual(bar.ap_pct() + bar.ad_pct(), 100)
        self.assertEqual(ing.damage_ap_label.text(), f"AP {bar.ap_pct()}%")
        self.assertEqual(ing.damage_ad_label.text(), f"AD {bar.ad_pct()}%")
        self.assertIn("징크스", [t.text() for t in ing.crit_tag_labels])
        # ② 맷집: 체력/방어/마저 3분할 비율 바 (합계 100%) + champion tags
        self.assertEqual([r["key"] for r in ing.bulk_rows], ["hp_tank", "armor_tank", "mr_stack"])
        self.assertIn("말파이트", {c for r in ing.bulk_rows for c in r["champs"]})
        self.assertIsNotNone(ing.bulk_ratio_bar)
        self.assertEqual(ing.bulk_ratio_bar.total(), 100)
        self.assertEqual(sum(r["pct"] for r in ing.bulk_rows), 100)
        self.assertGreater(ing.bulk_ratio_bar.pct_for("armor_tank"), 0)
        self.assertEqual(ing.bulk_ratio_bar.pct_for("armor_tank"),
                         next(r["pct"] for r in ing.bulk_rows if r["key"] == "armor_tank"))
        # ③ 변수: 치유/보호막 (present)
        util_keys = [r["key"] for r in ing.utility_rows]
        self.assertIn("heal_threat", util_keys)
        self.assertIn("shield_threat", util_keys)
        self.assertEqual(sum(r["pct"] for r in ing.utility_rows), 100)
        # ④ 우선 제압 is completely gone
        self.assertFalse(hasattr(ing, "priority_rows"))
        labels_now = " ".join(l.text() for l in ing.findChildren(QLabel))
        self.assertNotIn("우선 제압", labels_now)
        # 100% basis hints are shown in short strings + tooltips
        hint_text = " ".join(h.text() for h in ing.topic_hints)
        self.assertIn("AP+AD 합계 100%", hint_text)
        self.assertIn("체력+방어+마저 합계 100%", hint_text)
        self.assertTrue(all(h.toolTip() for h in ing.topic_hints))
        # FlowLayout tags wrap and there is zero horizontal overflow at min width
        for width in (w.width(), w.minimumWidth()):
            w.resize(width, w.height())
            self._pump()
            page = w.page_stack.widget(0)
            inner = page.widget()
            self.assertIsInstance(page, QScrollArea)
            self.assertLessEqual(inner.width(), page.viewport().width() + 1, width)
            self.assertLessEqual(inner.minimumSizeHint().width(), page.viewport().width() + 1, width)
            self.assertEqual(page.horizontalScrollBar().maximum(), 0, width)
            for lbl in inner.findChildren(QLabel):
                if not lbl.isVisible():
                    continue
                g = lbl.mapTo(inner, QPoint(0, 0))
                self.assertLessEqual(g.x() + lbl.width(), inner.width() + 2, (width, lbl.text()[:30]))

    # ------------------------------------------------- enemy topic alignment
    def test_enemy_topic_bars_align_labels_and_tags_with_color_positions(self):
        w = self._window()
        enemies = [
            self._enemy("Fiora", 15, [3072], 10, 1, 5),
            self._enemy("Lux", 15, [3089, 6655, 3135], 9, 2, 4),
            self._enemy("Jinx", 14, [3031, 3046, 3036, 3085], 8, 2, 4),
            self._enemy("Malphite", 13, [3110, 3075, 3143, 3742], 3, 2, 7),
        ]
        self._start_game(w, champion="Jinx", level=13, owned_item_ids=[3031],
                         enemies=enemies, game_time=520.0)
        self._pump()
        ing = w.ingame_view

        # ① 피해 구성: AP label+tags on the left, AD label+tags on the right
        ap_lbl, ad_lbl = ing.damage_ap_label, ing.damage_ad_label
        self.assertTrue(ap_lbl.text().startswith("AP "), ap_lbl.text())
        self.assertTrue(ad_lbl.text().startswith("AD "), ad_lbl.text())
        self.assertEqual(ap_lbl.alignment() & Qt.AlignLeft, Qt.AlignLeft)
        self.assertEqual(ad_lbl.alignment() & Qt.AlignRight, Qt.AlignRight)
        bar = ing.damage_split_bar
        bar_pos = bar.mapTo(ing, QPoint(0, 0))
        ap_pos = ap_lbl.mapTo(ing, QPoint(0, 0))
        ad_pos = ad_lbl.mapTo(ing, QPoint(0, 0))
        mid = bar_pos.x() + bar.width() // 2
        self.assertGreaterEqual(ap_pos.x(), bar_pos.x() - 2)
        self.assertLess(ap_pos.x(), mid)
        self.assertGreater(ad_pos.x(), mid)
        self.assertLessEqual(ad_pos.x() + ad_lbl.width(), bar_pos.x() + bar.width() + 4)
        ap_tags = [t for t in ing.threat_tag_labels if "AP 기여" in t.toolTip()]
        ad_tags = [t for t in ing.threat_tag_labels if "AD 기여" in t.toolTip()]
        self.assertTrue(ap_tags)
        self.assertTrue(ad_tags)
        for t in ap_tags:
            self.assertLess(t.mapTo(ing, QPoint(0, 0)).x(), mid)
        for t in ad_tags:
            px = t.mapTo(ing, QPoint(0, 0)).x() + t.width()
            self.assertGreater(px, mid)

        # ② 맷집: 3 segments → left / center / right aligned columns
        self.assertEqual([r["align"] for r in ing.bulk_rows], ["left", "center", "right"])
        expected_flags = [Qt.AlignLeft, Qt.AlignHCenter, Qt.AlignRight]
        for row, flag in zip(ing.bulk_rows, expected_flags):
            self.assertEqual(row["pct_label"].alignment() & flag, flag, row["key"])
        xs = [r["widget"].mapTo(ing, QPoint(0, 0)).x() for r in ing.bulk_rows]
        self.assertEqual(xs, sorted(xs))

        # ② 맷집 with 2 segments → aligned left / right
        # ③ 변수 with both → heal left / shield right; with one → its own color side
        fake_topics = {
            "has_data": True,
            "hints": {"damage": "AP+AD 합계 100%", "bulk": "체력+방어+마저 합계 100%",
                      "utility": "치유+보호막 합계 100%"},
            "damage": {"ap_pct": 50, "ad_pct": 50, "label": "", "ap_champs": ["Lux"],
                       "ad_champs": ["Jinx"], "crit_pct": 0, "crit_champs": []},
            "bulk": [
                {"key": "hp_tank", "label": "체력 높음", "color": "#34d399", "pct": 60, "champs": ["Malphite"]},
                {"key": "armor_tank", "label": "방어 높음", "color": "#93c5fd", "pct": 40, "champs": ["Fiora"]},
            ],
            "has_bulk": True,
            "utility": [
                {"key": "heal_threat", "label": "치유 많음", "color": "#10b981", "pct": 60, "champs": ["Fiora"]},
                {"key": "shield_threat", "label": "보호막 많음", "color": "#38bdf8", "pct": 40, "champs": ["Lux"]},
            ],
            "has_utility": True,
        }
        ing._render_enemies({"enemy_topics": fake_topics})
        self._pump()
        self.assertEqual([r["align"] for r in ing.bulk_rows], ["left", "right"])
        self.assertEqual(ing.bulk_rows[0]["pct_label"].alignment() & Qt.AlignLeft, Qt.AlignLeft)
        self.assertEqual(ing.bulk_rows[1]["pct_label"].alignment() & Qt.AlignRight, Qt.AlignRight)
        self.assertIsInstance(ing.utility_split_bar, overlay.SplitBar)
        self.assertEqual((ing.utility_split_bar.ap_pct(), ing.utility_split_bar.ad_pct()), (60, 40))
        heal_row, shield_row = ing.utility_rows
        self.assertEqual((heal_row["key"], shield_row["key"]), ("heal_threat", "shield_threat"))
        self.assertEqual(heal_row["pct_label"].alignment() & Qt.AlignLeft, Qt.AlignLeft)
        self.assertEqual(shield_row["pct_label"].alignment() & Qt.AlignRight, Qt.AlignRight)
        ubar = ing.utility_split_bar
        ubar_pos = ubar.mapTo(ing, QPoint(0, 0))
        umid = ubar_pos.x() + ubar.width() // 2
        heal_pos = heal_row["widget"].mapTo(ing, QPoint(0, 0))
        shield_pos = shield_row["widget"].mapTo(ing, QPoint(0, 0))
        self.assertLess(heal_pos.x(), umid)
        self.assertGreater(shield_pos.x() + shield_row["widget"].width(), umid)

        # only shield → right side (its own color position), bar all shield
        fake_topics["utility"] = [
            {"key": "shield_threat", "label": "보호막 많음", "color": "#38bdf8", "pct": 100, "champs": ["Lux"]}
        ]
        ing._render_enemies({"enemy_topics": fake_topics})
        self._pump()
        self.assertEqual(len(ing.utility_rows), 1)
        only = ing.utility_rows[0]
        self.assertEqual(only["key"], "shield_threat")
        self.assertEqual(only["pct_label"].alignment() & Qt.AlignRight, Qt.AlignRight)
        self.assertEqual((ing.utility_split_bar.ap_pct(), ing.utility_split_bar.ad_pct()), (0, 100))
        obar = ing.utility_split_bar
        obar_pos = obar.mapTo(ing, QPoint(0, 0))
        opos = only["widget"].mapTo(ing, QPoint(0, 0))
        self.assertGreater(opos.x() + only["widget"].width(), obar_pos.x() + obar.width() // 2)

        # only heal → left side
        fake_topics["utility"] = [
            {"key": "heal_threat", "label": "치유 많음", "color": "#10b981", "pct": 100, "champs": ["Fiora"]}
        ]
        ing._render_enemies({"enemy_topics": fake_topics})
        self._pump()
        only = ing.utility_rows[0]
        self.assertEqual(only["key"], "heal_threat")
        self.assertEqual(only["pct_label"].alignment() & Qt.AlignLeft, Qt.AlignLeft)
        self.assertEqual((ing.utility_split_bar.ap_pct(), ing.utility_split_bar.ad_pct()), (100, 0))
        obar_pos = ing.utility_split_bar.mapTo(ing, QPoint(0, 0))
        opos = only["widget"].mapTo(ing, QPoint(0, 0))
        self.assertLess(opos.x(), obar_pos.x() + obar.width() // 2)

    # ------------------------------------------------------------- search
    def test_augment_and_champion_search_accepts_beolsik_and_double_jamo(self):
        from PySide6.QtWidgets import QLineEdit
        w = self._window()
        w.choose_champion("Garen")
        w.in_game = True
        w._render_main_view()
        self._pump()
        ing = w.ingame_view
        ing.aug_search.setText("qt")
        self._pump()
        eng_ids = [int(r["id"]) for r in ing.aug_results]
        self.assertTrue(eng_ids)
        for r in ing.aug_results:
            self.assertIn("ㅂㅅ", overlay.engine.to_choseong(r["name"]))
        ing.aug_search.setText("ㅄ")
        self._pump()
        self.assertEqual([int(r["id"]) for r in ing.aug_results], eng_ids)
        self.assertEqual(len(ing.aug_result_buttons), len(eng_ids))
        # Korean partial + choseong + English champion search still work
        ing.aug_search.setText("무한")
        self._pump()
        self.assertTrue(ing.aug_results)
        ing.aug_search.setText("")
        w.open_champion_picker()
        self._pump()
        picker = w.champ_picker
        picker.search.setText("qt")
        self._pump()
        self.assertTrue(picker.results.count())
        for i in range(picker.results.count()):
            name = picker.results.item(i).text()
            self.assertIn("ㅂㅅ", overlay.engine.to_choseong(name))
        picker.search.setText("ㅄ")
        self._pump()
        self.assertEqual(
            [picker.results.item(i).text() for i in range(picker.results.count())],
            [picker.results.item(i).text() for i in range(picker.results.count())],
        )
        self.assertTrue(picker.results.count())
        picker.search.setText("럭스")
        self._pump()
        self.assertIn("럭스", [picker.results.item(i).text() for i in range(picker.results.count())])
        picker.close_picker()

    # --------------------------------------------- compact, uniform buttons
    def test_direction_buttons_are_small_and_uniform(self):
        w = self._window()
        w.choose_champion("Garen")          # 기본/치명타/탱커/AD
        self._pump()
        bar = w.item_bar
        # the mini bar has no direction buttons at all
        self.assertEqual(bar.direction_buttons_state(), [])
        self.assertEqual(bar._pad(), 5)
        self.assertEqual(bar.height(), bar.SLOT + 2 * bar.PAD)
        w.in_game = True
        w._render_main_view()
        self._pump()
        ing = w.ingame_view
        self.assertTrue(ing.arch_buttons)
        heights = {b.height() for b in ing.arch_buttons}
        self.assertEqual(len(heights), 1)               # uniform height
        self.assertLessEqual(max(heights), 20)
        widths = {b.text(): b.width() for b in ing.arch_buttons}
        self.assertIn("기본", widths)
        self.assertEqual(widths["기본"], widths["탱커"])
        self.assertLessEqual(widths["기본"], 38)

    # ------------------------------------------------------------- item bar fit
    def test_item_bar_tight_fit_without_direction_buttons(self):
        from PySide6.QtCore import QRect
        w = self._window()
        w.choose_champion("Lux")            # single build → no direction buttons
        self._pump()
        bar = w.item_bar
        self.assertEqual(bar.direction_buttons_state(), [])
        self.assertEqual(bar._pad(), 5)
        self.assertEqual(bar.height(), bar.SLOT + 2 * bar.PAD)
        self.assertEqual(bar.width(), 6 * bar.SLOT + 5 * bar.GAP + 2 * bar.PAD)
        self.assertEqual((bar.width(), bar.height()), (228, 43))
        self.assertEqual(bar._metrics()["pad_x"], 5.0)
        self.assertEqual(bar._slot_rect(0).top(), float(bar.PAD))
        self.assertEqual(bar._slot_rect(0).left(), float(bar.PAD))
        self.assertEqual(bar._slot_rect(5).bottom(), float(bar.height() - bar.PAD))
        self.assertEqual(bar._slot_rect(5).right(), float(bar.width() - bar.PAD))
        # fixed size: min == max == the locked 6-slot size (cannot shrink)
        self.assertEqual(bar._min_size(), (228, 43))
        self.assertEqual((bar.minimumWidth(), bar.minimumHeight()), (228, 43))
        self.assertEqual((bar.maximumWidth(), bar.maximumHeight()), (228, 43))
        # an old padded saved rect (171x40) is not pinned — it comes back at the
        # fixed size with the bottom edge kept
        bar2 = overlay.ItemBarWindow(None)
        bar2.set_build([{"id": 3031 + i, "name": str(i), "order": i + 1} for i in range(6)],
                       6, owned_ids=set(), directions=[], selected="", auto="")
        bar2.place(QRect(0, 0, 1920, 1080), 1.0, None,
                   saved_rect={"x": 300, "y": 600, "w": 171, "h": 40})
        self.assertEqual((bar2.width(), bar2.height()), (228, 43))
        self.assertEqual(bar2.y() + bar2.height(), 640)      # bottom edge kept
        # direction lists passed for a multi-build champion are ignored: the mini
        # bar stays a fixed 6-slot icon band (buttons live only in InGameView)
        bar2.set_build([{"id": 3031 + i, "name": str(i), "order": i + 1} for i in range(6)],
                       6, owned_ids=set(),
                       directions=[{"id": "default", "label": "기본", "auto": True},
                                   {"id": "tank", "label": "탱커", "auto": False}],
                       selected="default", auto="default")
        self.assertEqual(bar2._pad(), 5)
        self.assertEqual(bar2.direction_buttons_state(), [])
        self.assertEqual(bar2.height(), bar2.SLOT + 2 * bar2.PAD)
        self.assertEqual(bar2._slot_rect(0).top(), float(bar2.PAD))
        for i in range(6):
            r = bar2._slot_rect(i)
            self.assertEqual(r.left(), float(bar2.PAD) + i * (bar2.SLOT + bar2.GAP))
            self.assertLessEqual(r.right(), bar2.width() - bar2.PAD + 0.01)
            self.assertLessEqual(r.bottom(), bar2.height() - bar2.PAD + 0.01)

    # --------------------------------------------- no empty states / no arrows
    def test_no_empty_state_text_and_no_arrow_glyphs(self):
        w = self._window()
        # one enemy without heal/shield → utility section hidden entirely
        tank = self._enemy("Malphite", 12, [3110, 3075], 1, 4, 6)
        self._start_game(w, champion="Lux", level=9, enemies=[tank], game_time=60.0)
        pool = [int(x) for x in self.store.pool_for_rarity(2)]
        w.add_pick(pool[0], notify=False)
        w.add_pick(pool[1], notify=False)
        self._pump()
        ing = w.ingame_view
        self.assertIsNone(ing.utility_section)
        self.assertTrue(ing.alt_card.isHidden() or ing.alt_cards or ing.tip_chips)
        labels = [l.text() for l in w.findChildren(QLabel)] + [b.text() for b in w.findChildren(QPushButton)]
        tips = [x.toolTip() for x in w.findChildren(QLabel) + w.findChildren(QPushButton)]
        joined = "\n".join(labels + tips)
        for banned in ("시너지 없음", "대안 없음", "특이사항 없음", "팁 없음",
                       "검색 결과 없음", "아직 인식된 증강이 없어요",
                       "↑", "↓"):
            self.assertNotIn(banned, joined, banned)
        # no-pick state: no `아직 인식된 증강이 없어요` label visible
        w.clear_picks()
        self._pump()
        self.assertTrue(ing.picks_label.isHidden())
        self.assertFalse(ing.synergy_row.isVisible())
        # natural Korean wording instead of arrows
        w.apply_live_update({
            "in_game": True, "champion_name": "Lux", "raw_champion_name": "", "level": 9,
            "game_time": 120.0, "owned_item_ids": [],
            "enemies": [
                self._enemy("Fiora", 15, [3072], 10, 1, 5),
                self._enemy("Lux", 15, [3089, 6655, 3135], 9, 2, 4),
            ],
        })
        self._pump()
        tips_txt = " ".join(l.text() + " " + l.toolTip() for l in w.findChildren(QLabel))
        self.assertNotIn("↑", tips_txt)
        self.assertNotIn("↓", tips_txt)
        self.assertTrue(any(x in tips_txt for x in ("치감 필요", "마저 필요", "방어 필요", "보호막 파괴")))
        alt_short = [c["tag"] for c in ing.alt_cards]
        self.assertTrue(alt_short)
        for tag in alt_short:
            self.assertNotIn("↑", tag)
            self.assertNotIn("↓", tag)

    # ------------------------------------------------------------- card reasons
    def test_card_reasons_have_no_filler_lines(self):
        from tests.test_overlay_smoke import _fake_detection
        w = self._window()
        self._start_game(w, champion="Garen", level=3, game_time=10.0)
        pool = [int(x) for x in self.store.pool_for_rarity(2)]
        w.on_detected(_fake_detection(pool[10:13], store=self.store))
        self._pump()
        self.assertEqual(w.view["step"], "verdict")
        self.assertEqual(len(w.view["cards"]), 3)
        filler = ("무난하게", "무난해요", "남기기 좋아요", "지금 가장 좋은 선택",
                  "시너지 없음", "특이사항 없음")
        texts = []
        for c in w.view["cards"]:
            for r in c["reasons"]:
                texts.append(r["text"])
                for bad in filler:
                    self.assertNotIn(bad, r["text"])
        # plain mid-tier A/B/C augments without any special reason stay empty
        for tier in ("A", "B", "C"):
            self.assertEqual(overlay.engine.card_reasons(self.store, aug_id=pool[0], tier=tier), [])
        # the drawn overlay/card labels contain no filler either
        labels = [l.text() for l in w.findChildren(QLabel)]
        joined = "\n".join(labels + texts)
        for bad in filler:
            self.assertNotIn(bad, joined)

    # ------------------------------------------- compact synergy chips (+n)/(-n)
    BANNED_CHIP = ("시너지", "역시너지", "단계", "→", "↗", "↘", "↑", "↓", "▲", "▼", "↔")

    def _synergy_pairs(self):
        s = self.store
        syn = anti = None
        for a in s.listed_augments:
            aid = int(a["id"])
            groups = s.synergy.get(aid) or []
            if syn is None and groups and groups[0]:
                b = next((int(x) for x in groups[0] if int(x) != aid and int(x) in s.augment_by_id), None)
                if b is not None:
                    syn = (aid, b)
            if anti is None:
                for gi in (2, 3):
                    if gi < len(groups) and groups[gi]:
                        b = next((int(x) for x in groups[gi] if int(x) != aid and int(x) in s.augment_by_id), None)
                        if b is not None:
                            anti = (aid, b, gi)
                            break
            if syn and anti:
                break
        return syn, anti

    def test_synergy_chips_are_compact_with_green_red_badges_only(self):
        syn, anti = self._synergy_pairs()
        self.assertIsNotNone(syn, "no synergy pair in data")
        w = self._window()
        self._start_game(w, champion="Garen")
        ing = w.ingame_view

        # green synergy chip: `A · B (+2)` — colour alone says 시너지
        aid, bid = syn
        w.add_pick(aid, notify=False)
        w.add_pick(bid, notify=False)
        self._pump()
        chips = ing.synergy_row.findChildren(QLabel)
        self.assertTrue(chips)
        syn_chips = [c for c in chips if c.objectName() == "synergyChip"]
        self.assertTrue(syn_chips, [(c.objectName(), c.text()) for c in chips])
        expected = f"{self.store.augment_name(aid)} · {self.store.augment_name(bid)} (+2)"
        self.assertIn(expected, [c.text() for c in syn_chips])
        for c in chips:
            self.assertRegex(c.text(), r"^.+ · .+ \((\+|-)\d\)$", c.text())
            for banned in self.BANNED_CHIP:
                self.assertNotIn(banned, c.text(), c.text())

        # red anti-synergy chip: `A · B (-1|-2)`
        if anti is not None:
            w.clear_picks()
            self._pump()
            aid2, bid2, gi = anti
            w.add_pick(aid2, notify=False)
            w.add_pick(bid2, notify=False)
            self._pump()
            chips2 = ing.synergy_row.findChildren(QLabel)
            anti_chips = [c for c in chips2 if c.objectName() == "antiChip"]
            self.assertTrue(anti_chips, [(c.objectName(), c.text()) for c in chips2])
            steps = "(-1)" if gi == 2 else "(-2)"
            self.assertIn(f"{self.store.augment_name(aid2)} · {self.store.augment_name(bid2)} {steps}",
                          [c.text() for c in anti_chips])
            for c in chips2:
                self.assertRegex(c.text(), r"^.+ · .+ \((\+|-)\d\)$", c.text())
                for banned in self.BANNED_CHIP:
                    self.assertNotIn(banned, c.text(), c.text())

        # the in-game view never spells out 시너지/역시너지 or arrows anywhere
        joined = "\n".join(l.text() + "\n" + l.toolTip() for l in ing.findChildren(QLabel))
        for banned in ("시너지", "역시너지", "↗", "↘", "↑", "↓", "▲", "▼"):
            self.assertNotIn(banned, joined, banned)

    # ------------------------------------- ⚙ 설정-only recognition status line
    def test_detect_status_line_lives_only_on_settings_page(self):
        w = self._window()
        self.assertTrue(hasattr(w, "detect_status_label"))
        ing = w.ingame_view
        settings = w.page_stack.widget(1).widget()
        self.assertIn(w.detect_status_label, settings.findChildren(QLabel))
        self.assertNotIn(w.detect_status_label, ing.findChildren(QLabel))
        w.on_detect_status("OCR · 마지막 감지: 3장")
        self._pump()
        self.assertEqual(w.detect_status_label.text(), "OCR · 마지막 감지: 3장")
        main_texts = [l.text() for l in ing.findChildren(QLabel)]
        self.assertNotIn("OCR · 마지막 감지: 3장", main_texts)
        w.on_detect_status("")
        self.assertEqual(w.detect_status_label.text(), "OCR · 마지막 감지: 3장")

    def test_capture_worker_records_status_and_rotated_detect_log(self):
        w = self._window()
        worker = overlay.CaptureWorker(self.store)
        worker._engine_short = "OCR"
        got = []
        worker.detect_status.connect(lambda t: got.append(t))
        pool = [int(x) for x in self.store.pool_for_rarity(2)[:3]]
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "overlay_detect.log"
            with mock.patch.object(overlay, "_detect_log_path", lambda: log_path):
                # success frame → status line + one log line
                ok_diag = {"stage": "ok", "count": 3, "method": "win_ocr+icon",
                           "scores": [0.95, 0.91, 0.88], "ids": pool,
                           "ocr_texts": [self.store.augment_name(pool[0]), "", ""]}
                worker._record_diag(ok_diag)
                self.assertEqual(got[-1], "OCR · 마지막 감지: 3장")
                # same outcome again → no duplicate status/log signal
                n_lines = len(log_path.read_text(encoding="utf-8").splitlines())
                worker._record_diag(dict(ok_diag))
                self.assertEqual(len(log_path.read_text(encoding="utf-8").splitlines()), n_lines)
                # miss reasons update the same 1-line status + log
                worker._record_diag({"stage": "anvil", "anvil_kind": "text", "scores": [0.9, 0.9, 0.9]})
                self.assertEqual(got[-1], "OCR · 미감지: 모루/능력치 화면")
                worker._record_diag({"stage": "icon_low", "weak": [1], "scores": [0.93, 0.31, 0.9]})
                self.assertEqual(got[-1], "OCR · 미감지: 아이콘 점수 미달 (2/3장 0.31)")
                worker._record_diag({"stage": "no_row"})
                self.assertEqual(got[-1], "OCR · 미감지: 카드 줄 없음")
                worker._record_diag({"stage": "error", "error": "boom"})
                self.assertEqual(got[-1], "OCR · 미감지: 인식 오류")
                text = log_path.read_text(encoding="utf-8")
                self.assertIn("감지 3장", text)
                self.assertIn("anvil=text", text)
                self.assertIn("weak=[1]", text)
                self.assertIn("no_row", text)
                self.assertIn("error=boom", text)
                self.assertLessEqual(len(text.splitlines()), 10)
                # rotation keeps only the most recent ~200 lines
                for i in range(260):
                    overlay._detect_log(f"line-{i:03d} " + "x" * 180)
                lines = log_path.read_text(encoding="utf-8").splitlines()
                self.assertLessEqual(len(lines), 200)
                self.assertIn("line-259", lines[-1])
            # no mock target → CaptureWorker still never raises on a bad path
            with mock.patch.object(overlay, "_detect_log_path", lambda: Path(td) / "no" / "dir" / "x.log"):
                worker._record_diag({"stage": "no_row"})
        # settings label reacts to the signal through the ControlWindow slot
        w.on_detect_status(got[-1])
        self.assertEqual(w.detect_status_label.text(), got[-1])

    def test_unresolved_minus_one_card_still_shows_card_overlay_fallback(self):
        from tests.test_overlay_smoke import _fake_detection
        w = self._window()
        w.choose_champion("Garen")
        self._pump()
        pool = [int(x) for x in self.store.pool_for_rarity(2)]
        picked = pool[0]
        w.add_pick(picked, notify=False)
        det = _fake_detection(pool[1:4], store=self.store)
        # card 0 unresolved: only candidate is already picked → id -1
        det.cards[0].augment_id = None
        det.cards[0].candidates = [picked]
        ids, unresolved = w._resolve_detection(det)
        self.assertEqual(ids[0], -1)
        self.assertTrue(unresolved)
        w.on_detected(det)
        self._pump()
        # CardOverlayWindow fallback badges must still appear for every card
        self.assertEqual(len(w.card_overlay.entries), 3)
        self.assertEqual(len(w.card_overlay.layout_records), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
