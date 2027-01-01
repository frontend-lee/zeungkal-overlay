# -*- coding: utf-8 -*-
"""Single main view · waiting screen · game-lifecycle reset · topic enemies.

Covers the final structure: no 초기 세팅/인게임 뷰 tabs, ⚙ 설정 holds 조우자 +
모니터 + onnj.gg sync, 대기 중 screen when not in a game, automatic round reset
on game start/end (and F10), and the 4 grouped enemy-composition topics.
"""
from __future__ import annotations

import os
import sys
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
        # ⚙ 설정 has 조우자 (2 columns), 모니터 설정, onnj.gg 최신 데이터 가져오기
        settings = w.page_stack.widget(1).widget()
        self.assertEqual(w.current_page, 0)
        self.assertIsInstance(w.enc_grid, QGridLayout)
        self.assertEqual(w.enc_grid.columnCount(), 2)
        self.assertEqual(len(w.enc_buttons), len(overlay.engine.encounter_list()))
        buttons = settings.findChildren(QPushButton)
        for b in w.enc_buttons.values():
            self.assertIn(b, buttons)
        self.assertIn(w.btn_sync, buttons)
        self.assertEqual(w.btn_sync.text(), "onnj.gg 최신 데이터 가져오기")
        self.assertIn(w.monitor_combo, settings.findChildren(type(w.monitor_combo)))
        labels = [l.text() for l in settings.findChildren(QLabel)]
        self.assertIn("조우자", labels)
        self.assertIn("모니터 설정", labels)
        # ⚙ toggles 설정 and back to the single main view
        w.btn_settings.click()
        self._pump()
        self.assertEqual(w.current_page, 1)
        self.assertTrue(w.enc_buttons["none"].isVisible())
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
        w.choose_encounter("none")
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
        self.assertEqual(ing.damage_share_label.text(), f"AP {bar.ap_pct()}% / AD {bar.ad_pct()}%")
        self.assertIn("징크스", [t.text() for t in ing.crit_tag_labels])
        # ② 맷집: 체력/방어/마저 rows with % share + tags
        self.assertEqual([r["key"] for r in ing.bulk_rows], ["hp_tank", "armor_tank", "mr_stack"])
        self.assertIn("말파이트", {c for r in ing.bulk_rows for c in r["champs"]})
        # ③ 변수: 치유/보호막 (present)
        util_keys = [r["key"] for r in ing.utility_rows]
        self.assertIn("heal_threat", util_keys)
        self.assertIn("shield_threat", util_keys)
        # ④ 우선 제압: TOP 3, #1 = 100%, K/D/A + relative bar
        pri = ing.priority_rows
        self.assertEqual(len(pri), 3)
        self.assertEqual(pri[0]["value"], 100)
        vals = [r["value"] for r in pri]
        self.assertEqual(vals, sorted(vals, reverse=True))
        for r in pri:
            self.assertEqual(r["kda_label"].text(), f"{r['kills']}/{r['deaths']}/{r['assists']}"
                             if "kills" in r else r["kda"])
            self.assertIn("/", r["kda_label"].text())
        # 100% basis hints are shown in short strings + tooltips
        hint_text = " ".join(h.text() for h in ing.topic_hints)
        self.assertIn("AP+AD 합계 100%", hint_text)
        self.assertIn("적 전체 위협 대비 %", hint_text)
        self.assertIn("1위 = 100%", hint_text)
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
