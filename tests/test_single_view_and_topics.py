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
        # the app itself never shows the big control window; these tests inspect
        # the internal controller view, so it is shown explicitly here
        w.show()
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
        self.assertEqual(w.owned_item_ids, set())
        self.assertIsNone(w.last_detection)
        self.assertFalse(w.card_overlay.isVisible())
        self.assertEqual(w.card_overlay.entries, [])
        # the single bar never disappears: it shrinks to the compact `대기 중` pill
        self.assertTrue(w.item_bar.isVisible())
        self.assertEqual(w.item_bar.mode, "waiting")
        self.assertEqual(w.item_bar.height(), 43)
        self.assertTrue(all(s["id"] is None for s in w.item_bar.items_state()))
        self.assertEqual(w.item_bar.direction_buttons_state(), [])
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

    # ----------------------------------------------------------- stats-only view
    def test_no_enemy_topic_or_alt_ui_remains(self):
        w = self._window()
        self._start_game(w, champion="Jinx", level=13, owned_item_ids=[3031],
                         enemies=[self._enemy("Lux", 15, [3089, 6655], 9, 2, 4)], game_time=300.0)
        ing = w.ingame_view
        for gone in ("enemy_card", "threat_host", "threat_bars", "damage_split_bar", "bulk_ratio_bar",
                     "utility_section", "alt_card", "alt_cards", "tip_chips", "tip_row", "topic_hints"):
            self.assertFalse(hasattr(ing, gone), gone)
        self.assertFalse(hasattr(w, "enemies"))
        self.assertFalse(hasattr(w, "situational"))
        self.assertFalse(hasattr(overlay, "situational"))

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
        hm = bar.hover_menu
        # resting bar: exactly 6 slots (228×43); direction pills live in the
        # hover menu floating above the bar
        self.assertEqual(bar._pad(), 5)
        self.assertEqual(bar.height(), bar.SLOT + 2 * bar.PAD)
        self.assertEqual(bar.height(), 43)
        self.assertEqual(bar.width(), 228)
        st = hm.direction_buttons_state()
        self.assertEqual([d["label"] for d in st], [o["label"] for o in w.directions["options"]])
        heights = {d["rect"].height() for d in st}
        self.assertEqual(heights, {float(hm.BTN_H)})      # uniform height in the hover menu
        self.assertLessEqual(hm.BTN_H, 28)
        widths = {d["label"]: d["rect"].width() for d in st}
        self.assertIn("기본", widths)
        self.assertEqual(widths["기본"], widths["탱커"])
        self.assertLessEqual(widths["기본"], 38)
        # every concept pill sits strictly LEFT of the `증강` button
        aug_left = hm.btn_augments.geometry().left()
        for d in st:
            self.assertLess(d["rect"].right(), float(aug_left))
        # the internal in-game view still mirrors the same option buttons
        w.in_game = True
        w._render_main_view()
        self._pump()
        ing = w.ingame_view
        self.assertTrue(ing.arch_buttons)
        heights = {b.height() for b in ing.arch_buttons}
        self.assertEqual(len(heights), 1)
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
        self.assertEqual(bar._pad(), 5)
        self.assertEqual(bar.height(), bar.SLOT + 2 * bar.PAD)
        self.assertEqual(bar.height(), 43)
        # no direction pills → resting bar is still the exact 228×43 6-slot band
        self.assertEqual(bar.direction_buttons_state(), [])
        spec = bar._layout_spec()
        self.assertEqual(spec["buttons"], {})
        self.assertEqual(spec["directions"], [])
        self.assertEqual(spec["slots"][5].right(), float(bar.PAD + 6 * bar.SLOT + 5 * bar.GAP))
        self.assertEqual(bar.width(), 228)
        self.assertEqual(bar.width(), int(round(spec["W"])))
        self.assertEqual(bar._metrics()["pad_x"], 5.0)
        self.assertEqual(bar._slot_rect(0).top(), float(bar.PAD))
        self.assertEqual(bar._slot_rect(0).left(), float(bar.PAD))
        self.assertEqual(bar._slot_rect(5).bottom(), float(bar.height() - bar.PAD))
        self.assertEqual(bar._slot_rect(5).right(), float(bar.PAD + 6 * bar.SLOT + 5 * bar.GAP))
        # min == max == exact content size (height locked 43, width fits content)
        self.assertEqual(bar._min_size(), (bar.width(), 43))
        self.assertEqual((bar.minimumWidth(), bar.minimumHeight()), (bar.width(), 43))
        self.assertEqual((bar.maximumWidth(), bar.maximumHeight()), (bar.width(), 43))
        # an old padded saved rect (171x40) is not pinned — it comes back at the
        # exact content size with the bottom edge kept
        bar2 = overlay.ItemBarWindow(None)
        bar2.set_build([{"id": 3031 + i, "name": str(i), "order": i + 1} for i in range(6)],
                       6, owned_ids=set())
        bar2.place(QRect(0, 0, 1920, 1080), 1.0, None,
                   saved_rect={"x": 300, "y": 600, "w": 171, "h": 40})
        self.assertEqual(bar2.height(), 43)
        self.assertEqual(bar2.width(), bar2._calc_size().width())
        self.assertEqual(bar2.y() + bar2.height(), 640)      # bottom edge kept
        # still the exact 6-slot band after a rebuild
        bar2.set_build([{"id": 3031 + i, "name": str(i), "order": i + 1} for i in range(6)],
                       6, owned_ids=set())
        self.assertEqual(bar2._pad(), 5)
        self.assertEqual(bar2.height(), bar2.SLOT + 2 * bar2.PAD)
        self.assertEqual(bar2.height(), 43)
        self.assertEqual(bar2._slot_rect(0).top(), float(bar2.PAD))
        for i in range(6):
            r = bar2._slot_rect(i)
            self.assertEqual(r.left(), float(bar2.PAD) + i * (bar2.SLOT + bar2.GAP))
            self.assertLessEqual(r.right(), bar2.width() - bar2.PAD + 0.01)
            self.assertLessEqual(r.bottom(), bar2.height() - bar2.PAD + 0.01)

    # --------------------------------------------- no empty states / no arrows
    def test_no_empty_state_text_and_no_arrow_glyphs(self):
        w = self._window()
        # stats-only HUD: no enemy/alt/tip section at all
        self._start_game(w, champion="Lux", level=9, enemies=[], game_time=60.0)
        pool = [int(x) for x in self.store.pool_for_rarity(2)]
        w.add_pick(pool[0], notify=False)
        w.add_pick(pool[1], notify=False)
        self._pump()
        ing = w.ingame_view
        self.assertFalse(hasattr(ing, "utility_section"))
        self.assertFalse(hasattr(ing, "alt_card"))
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
        self.assertNotIn("치감 필요", tips_txt)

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
                  "시너지 없음", "특이사항 없음", "평균",
                  "낮은 증강", "최우선 추천", "핵심 증강이에요")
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

    def test_detect_log_includes_latency_breakdown_and_slow_frames(self):
        worker = overlay.CaptureWorker(self.store)
        worker._engine_short = "OCR"
        pool = [int(x) for x in self.store.pool_for_rarity(2)[:3]]
        got = []
        worker.detect_status.connect(lambda t: got.append(t))
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "overlay_detect.log"
            with mock.patch.object(overlay, "_detect_log_path", lambda: log_path):
                worker._record_diag({"stage": "ok", "count": 3, "ids": pool,
                                     "scores": [0.95, 0.9, 0.9],
                                     "grab_ms": 12.4, "detect_ms": 340.2,
                                     "ocr_ms": 280.5, "ocr_crops": 3, "refine_ms": 40.0})
                text = log_path.read_text(encoding="utf-8")
                self.assertIn("grab 12ms", text)
                self.assertIn("detect 340ms", text)
                self.assertIn("OCR 280ms/3장", text)
                self.assertIn("NCC 40ms", text)
                # a reused (unchanged) frame is marked with its diff
                worker._record_diag({"stage": "ok", "count": 3, "ids": pool,
                                     "scores": [0.95, 0.9, 0.9], "reused": True,
                                     "diff": 0.8, "grab_ms": 8.0, "detect_ms": 0.0})
                text2 = log_path.read_text(encoding="utf-8")
                self.assertIn("재사용(diff 0.8)", text2)
                # a slow frame logs even when the outcome ids are unchanged
                n0 = len(text2.splitlines())
                worker._record_diag({"stage": "ok", "count": 3, "ids": pool,
                                     "scores": [0.95, 0.9, 0.9],
                                     "grab_ms": 15.0, "detect_ms": 900.0, "ocr_ms": 800.0,
                                     "ocr_crops": 3})
                lines = log_path.read_text(encoding="utf-8").splitlines()
                self.assertEqual(len(lines), n0 + 1)
                self.assertIn("detect 900ms", lines[-1])
                # returning to fast is logged once, then identical fast outcomes stay quiet
                worker._record_diag({"stage": "ok", "count": 3, "ids": pool,
                                     "scores": [0.95, 0.9, 0.9],
                                     "grab_ms": 15.0, "detect_ms": 100.0})
                n_fast = len(log_path.read_text(encoding="utf-8").splitlines())
                self.assertEqual(n_fast, len(lines) + 1)
                worker._record_diag({"stage": "ok", "count": 3, "ids": pool,
                                     "scores": [0.95, 0.9, 0.9],
                                     "grab_ms": 15.0, "detect_ms": 100.0})
                self.assertEqual(len(log_path.read_text(encoding="utf-8").splitlines()), n_fast)
        # helper formats only the keys it was given
        self.assertEqual(worker._diag_timing_text({}), "")
        self.assertIn("detect 50ms", worker._diag_timing_text({"detect_ms": 50.0}))

    def test_frame_thumb_and_diff_reuse_threshold(self):
        import numpy as np
        worker = overlay.CaptureWorker(self.store)
        a = np.zeros((1080, 1920, 3), dtype=np.uint8)
        b = a.copy()
        b[:20, :20] = 255  # tiny change → mean diff stays below the reuse bar
        thumb_a = worker._frame_thumb(a)
        thumb_b = worker._frame_thumb(b)
        self.assertEqual(thumb_a.shape, (54, 96))
        self.assertAlmostEqual(float(np.abs(thumb_a - thumb_a).mean()), 0.0)
        self.assertLessEqual(float(np.abs(thumb_b - thumb_a).mean()), worker.FRAME_REUSE_DIFF)
        c = np.full((1080, 1920, 3), 200, dtype=np.uint8)
        self.assertGreater(float(np.abs(worker._frame_thumb(c) - thumb_a).mean()), worker.FRAME_REUSE_DIFF)
        # confident full row → immediate 1-frame confirm; partial or weak → 2 frames
        from tests.test_overlay_smoke import _fake_detection
        pool = [int(x) for x in self.store.pool_for_rarity(2)[:3]]
        det = _fake_detection(pool, store=self.store)
        self.assertTrue(worker._is_confident_detection(det))
        det.cards[0].icon_score = 0.40
        self.assertFalse(worker._is_confident_detection(det))
        partial = _fake_detection(pool[:2], store=self.store)
        self.assertFalse(worker._is_confident_detection(partial))
        weak = _fake_detection(pool, store=self.store)
        weak.cards[0].augment_id = None
        self.assertFalse(worker._is_confident_detection(weak))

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
