# -*- coding: utf-8 -*-
"""ARAM: Mayhem pick recommendation engine.

This module is a faithful Python port of the recommendation logic that runs in
the browser on https://onnj.gg/aram-mayhem/pick (client chunk
`2-ldmgyo5zfl0.js`, functions `D`, verdict, risky-pick and build builder).
It has zero GUI / network dependencies so it can be unit-tested on its own.

All game data (champions, augments, synergy, item names) comes from
`data/mayhem_data.json`, produced by `sync_data.py`.
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Iterable, Optional

# ---------------------------------------------------------------------------
# Constants (ported 1:1 from the site's client chunk)
# ---------------------------------------------------------------------------

TIER_LETTERS = ["S", "A", "B", "C", "D"]
# R in the original code: index = index of the first synergy group of the new
# augment that contains the already-picked augment.
SYNERGY_DELTA = [-2, -1, 1, 2]

RARITY_LABELS = {1: "실버", 2: "골드", 3: "프리즘"}
RARITY_NAMES_EN = {1: "Silver", 2: "Gold", 3: "Prismatic"}

BUILD_TYPE_LABELS = {
    "ap": "AP",
    "ad": "AD",
    "crit": "치명타",
    "speed": "공속",
    "lethality": "방관",
    "tank": "탱커",
}

# L: mutually exclusive item groups (you cannot own two items of the same group).
# Validated against the current LoL item-group table (wiki.leagueoflegends.com/en-us/Item_group)
# and only using item IDs that exist in data/mayhem_data.json `itemNames`.
# Group names are noted for maintainability; one item (3302 Terminus) belongs to two groups.
EXCLUSIVE_GROUPS: list[list[int]] = [
    [3102, 3814],                    # Annul — 무효화 주문 방어막 (밴시의 장막, 밤의 끝자락)
    [3135, 3137, 3302, 8010],        # Blight — 마법 관통 (공허의 지팡이, 무덤꽃, 경계, 핏빛 저주)
    [3033, 3036, 3071, 3302, 6694],  # Fatality — 방어구 관통 (필멸자, 도미닉, 칠흑, 경계, 세릴다)
    [3074, 3748, 6631, 6698],        # Hydra — 쪼개기 (굶주린/거대한/불경한 히드라, 발걸음 분쇄기)
    [3068, 6664],                    # Immolate — 불사르기 (태양불꽃 방패, 공허한 광휘)
    [3003, 3053, 3156, 6673],        # Lifeline — 생명선 (대천사, 스테락, 맬모셔스, 불멸의 철갑궁)
    [3003, 3004, 3119, 2526],        # Manaflow — 여신의 눈물 (대천사, 마나무네, 혹한의 손길, 속삭이는 머리띠)
    [2510, 3078, 3100, 3508, 6662],  # Spellblade — 주문 검 (황혼과 새벽, 삼위일체, 리치베인, 정수 약탈자, 얼어붙은 건틀릿)
]
# Note: Energized items (고연포/스태틱 등) are NOT a purchase-restricted item group in LoL,
# so they are intentionally not listed here. itemNames has no Boots items either.
EXCLUSIVE_GROUP_NAMES: list[str] = [
    "Annul", "Blight", "Fatality", "Hydra", "Immolate", "Lifeline", "Manaflow", "Spellblade",
]

# Auto mode is the only mode: the screen itself is the source of truth.
# Standard rules — offers of up to 3 cards, 4 augment rounds — while detected
# rows of 3 or 4 cards are accepted as-is and the round count follows the picks.
STANDARD_OFFERS = 3
ROUND_COUNT = 4


def rarity_label(rarity: int) -> str:
    return RARITY_LABELS.get(int(rarity), "?")


# ---------------------------------------------------------------------------
# Korean search (substring + 초성)
# ---------------------------------------------------------------------------

_CHOSEONG = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"

# Two-beolsik (두벌식) English keyboard → Hangul jamo. Shifted keys give the
# tense consonants / compound vowels.
_TWO_BEOLSIK: dict[str, str] = {
    "q": "ㅂ", "w": "ㅈ", "e": "ㄷ", "r": "ㄱ", "t": "ㅅ",
    "y": "ㅛ", "u": "ㅕ", "i": "ㅑ", "o": "ㅐ", "p": "ㅔ",
    "a": "ㅁ", "s": "ㄴ", "d": "ㅇ", "f": "ㄹ", "g": "ㅎ",
    "h": "ㅗ", "j": "ㅓ", "k": "ㅏ", "l": "ㅣ",
    "z": "ㅋ", "x": "ㅌ", "c": "ㅊ", "v": "ㅍ", "b": "ㅠ", "n": "ㅜ", "m": "ㅡ",
    "Q": "ㅃ", "W": "ㅉ", "E": "ㄸ", "R": "ㄲ", "T": "ㅆ", "O": "ㅒ", "P": "ㅖ",
}

# Composite jamo (겹자음/겹받침) → their plain consonant parts so a query like
# `ㅄ` or `qt` matches names whose 초성 is `ㅂㅅ` (반사, 복수, …).
_DOUBLE_JAMO: dict[str, str] = {
    "ㄳ": "ㄱㅅ", "ㄵ": "ㄴㅈ", "ㄶ": "ㄴㅎ", "ㄺ": "ㄹㄱ", "ㄻ": "ㄹㅁ",
    "ㄼ": "ㄹㅂ", "ㄽ": "ㄹㅅ", "ㄾ": "ㄹㅌ", "ㄿ": "ㄹㅍ", "ㅀ": "ㄹㅎ",
    "ㅄ": "ㅂㅅ",
}


def to_choseong(text: str) -> str:
    out = []
    for ch in text:
        code = ord(ch)
        if 0xAC00 <= code <= 0xD7A3:
            out.append(_CHOSEONG[(code - 0xAC00) // 588])
        else:
            out.append(ch)
    return "".join(out)


def beolsik_to_jamo(text: str) -> str:
    """Map two-beolsik English keystrokes to Hangul jamo (`qt` → `ㅂㅅ`)."""
    return "".join(_TWO_BEOLSIK.get(ch, ch) for ch in str(text or ""))


def decompose_double_jamo(text: str) -> str:
    """Split composite jamo (`ㅄ` → `ㅂㅅ`, `ㄺ` → `ㄹㄱ`)."""
    return "".join(_DOUBLE_JAMO.get(ch, ch) for ch in str(text or ""))


def choseong_queries(query: str) -> list[str]:
    """초성 matching candidates for a query (raw, 두벌식 변환, 겹자음 분해)."""
    raw = str(query or "").strip().replace(" ", "")
    if not raw:
        return []
    out: list[str] = []
    for base in (raw, beolsik_to_jamo(raw)):
        for variant in (base, decompose_double_jamo(base)):
            v = variant.lower()
            if v and v not in out:
                out.append(v)
    return out


def match_query(text: str, query: str) -> bool:
    """Match like the site's search box: plain substring or Korean 초성.

    Also accepts two-beolsik English keystrokes (`qt` → `ㅂㅅ`) and splits
    composite jamo (`ㅄ` → `ㅂㅅ`) so both match names whose 초성 is `ㅂㅅ`.
    Both sides are NFC-normalised first, so a decomposed (NFD) Korean query
    from another IME/platform still matches the NFC names in the data.
    """
    raw = unicodedata.normalize("NFC", str(query or "")).strip().replace(" ", "")
    if not raw:
        return True
    t = unicodedata.normalize("NFC", text or "").lower()
    if raw.lower() in t.replace(" ", ""):
        return True
    # strip spaces so a multi-word 초성 query like `ㅊㅅㄱㅈㅈㄱ` matches across words
    choseong_text = to_choseong(t).replace(" ", "")
    words = t.split()
    for q in choseong_queries(query):
        if q in choseong_text:
            return True
        # word-start initials (e.g. "ㅇㅅㅈ" for "운명의 무기")
        for word in words:
            if to_choseong(word).startswith(q):
                return True
    return False


# ---------------------------------------------------------------------------
# Data store
# ---------------------------------------------------------------------------


def _resource_dir() -> Path:
    """Directory that holds bundled read-only resources (PyInstaller aware)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return Path(__file__).resolve().parent


def _app_dir() -> Path:
    """Writable directory next to the exe (or the script when run from source)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def default_data_paths() -> list[Path]:
    """Candidate locations of mayhem_data.json (app dir first, bundled second)."""
    paths: list[Path] = []
    env = os.environ.get("ARAM_MAYHEM_DATA")
    if env:
        paths.append(Path(env))
    paths.append(_app_dir() / "data" / "mayhem_data.json")
    paths.append(_resource_dir() / "data" / "mayhem_data.json")
    # de-dup, keep order
    seen = set()
    out = []
    for p in paths:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _num(x, default: float = 0.0) -> float:
    """Coerce a data value to float (tolerates RSC's "$-0" negative zero)."""
    if isinstance(x, (int, float)):
        return float(x)
    if isinstance(x, str):
        t = x.strip()
        if t == "$-0":
            return -0.0
        try:
            return float(t)
        except ValueError:
            return default
    return default


def _to_int_keys(d: dict, int_values: bool = False) -> dict:
    if not d:
        return {}
    if int_values:
        return {int(k): [int(x) for x in v] for k, v in d.items()}
    return {int(k): v for k, v in d.items()}


class DataStore:
    """Holds the synced ONNJ data and offers convenient lookups."""

    def __init__(self, raw: dict[str, Any], sprite_path: Optional[Path] = None):
        self.raw = raw
        self.version: str = str(raw.get("version", ""))
        self.synced_at: str = str(raw.get("synced_at", "") or "")
        self.source: str = str(raw.get("source", "https://onnj.gg/aram-mayhem/pick"))

        self.champions: list[dict] = raw.get("champions", [])
        self.champion_by_id: dict[str, dict] = {c["id"]: c for c in self.champions}
        self.champion_by_key: dict[int, dict] = {int(c["key"]): c for c in self.champions if "key" in c}

        self.augments: list[dict] = raw.get("augments", [])
        self.augment_by_id: dict[int, dict] = {int(a["id"]): a for a in self.augments}
        self.listed_augments: list[dict] = [a for a in self.augments if not a.get("unlisted")]

        self.item_names: dict[int, str] = {}
        for k, v in (raw.get("itemNames") or raw.get("item_names") or {}).items():
            self.item_names[int(k)] = v

        self.sprite_icons: list[str] = list(raw.get("sprite_icons") or raw.get("spriteIcons") or [])
        self.sprite_index: dict[str, int] = {n: i for i, n in enumerate(self.sprite_icons)}

        # synergy is {augment_id(str): [[ids], [ids], [ids], [ids]]}
        self.synergy: dict[int, list[list[int]]] = {}
        for k, groups in (raw.get("synergy") or {}).items():
            self.synergy[int(k)] = [[int(x) for x in g] for g in groups]

        # cell index per augment id (-1 when the icon is not in the sprite sheet)
        self.sprite_cell: dict[int, int] = {}
        self.cell_augments: dict[int, list[int]] = {}
        for a in self.listed_augments:
            key = str(a.get("icon", "")).split("/")[-1]
            if key.endswith(".png"):
                key = key[:-4]
            cell = self.sprite_index.get(key, -1)
            self.sprite_cell[int(a["id"])] = cell
            if cell >= 0:
                self.cell_augments.setdefault(cell, []).append(int(a["id"]))

        if sprite_path is None:
            sprite_path = self.find_sprite()
        self.sprite_path: Optional[Path] = sprite_path
        self._global_stats: Optional[dict[int, dict[str, Any]]] = None

    # -- loading ----------------------------------------------------------
    @classmethod
    def load(cls, path: Optional[Path | str] = None) -> "DataStore":
        if path is not None:
            p = Path(path)
            if not p.exists():
                raise FileNotFoundError(str(p))
            raw = json.loads(p.read_text(encoding="utf-8"))
            return cls(raw, sprite_path=cls._sprite_beside(p))
        for cand in default_data_paths():
            if cand.exists():
                raw = json.loads(cand.read_text(encoding="utf-8"))
                return cls(raw, sprite_path=cls._sprite_beside(cand))
        raise FileNotFoundError(
            "mayhem_data.json not found. Run `python sync_data.py` once while online."
        )

    @staticmethod
    def _sprite_beside(data_path: Path) -> Optional[Path]:
        p = data_path.parent / "augments.webp"
        return p if p.exists() else None

    def find_sprite(self) -> Optional[Path]:
        for base in (self._writable_dir(), _resource_dir()):
            p = base / "data" / "augments.webp"
            if p.exists():
                return p
        return None

    def _writable_dir(self) -> Path:
        env = os.environ.get("ARAM_MAYHEM_DATA")
        if env:
            return Path(env).parent.parent
        return _app_dir()

    # -- lookups ------------------------------------------------------------
    def champion(self, cid: Optional[str]) -> Optional[dict]:
        if not cid:
            return None
        return self.champion_by_id.get(cid)

    def champion_name(self, cid: Optional[str]) -> str:
        c = self.champion(cid)
        return c["name"] if c else ""

    def augment(self, aid: int) -> Optional[dict]:
        return self.augment_by_id.get(int(aid))

    def augment_name(self, aid: Optional[int]) -> str:
        if aid is None:
            return ""
        a = self.augment(aid)
        return a["name"] if a else f"#{aid}"

    def item_name(self, iid: int) -> str:
        return self.item_names.get(int(iid), f"아이템 {iid}")

    def rarity_of(self, aid: int) -> int:
        a = self.augment(aid)
        return int(a.get("rarity", 0)) if a else 0

    def pool_for_rarity(self, rarity: int, exclude: Iterable[int] = ()) -> list[int]:
        ex = {int(x) for x in exclude}
        return [int(a["id"]) for a in self.listed_augments if int(a.get("rarity", 0)) == int(rarity) and int(a["id"]) not in ex]

    def tier_flat(self, champion: dict) -> list[int]:
        return [int(x) for row in champion.get("tiers", []) for x in row]

    def tier_set(self, champion: Optional[dict]) -> set[int]:
        if not champion:
            return set()
        return set(self.tier_flat(champion))

    def _build_global_stats(self) -> dict[int, dict[str, Any]]:
        """Whole-roster tier aggregate: aug_id -> {count, avg_index, avg_tier}.

        Scans every champion's `tiers` rows (index 0 = S … 4 = D) and counts
        each champion once per augment. The average tier is rounded to the
        nearest letter.
        """
        acc: dict[int, list[float]] = {}   # aug_id -> [champion count, sum of tier row indexes]
        for c in self.champions:
            seen: set[int] = set()
            for row_idx, row in enumerate(c.get("tiers") or []):
                for x in row or []:
                    try:
                        aid = int(x)
                    except (TypeError, ValueError):
                        continue
                    if aid in seen:
                        continue
                    seen.add(aid)
                    slot = acc.setdefault(aid, [0.0, 0.0])
                    slot[0] += 1.0
                    slot[1] += float(row_idx)
        out: dict[int, dict[str, Any]] = {}
        for aid, (cnt, total) in acc.items():
            count = int(cnt)
            avg_index = total / count
            idx = max(0, min(len(TIER_LETTERS) - 1, int(avg_index + 0.5)))
            out[aid] = {
                "id": aid,
                "count": count,
                "avg_index": avg_index,
                "avg_tier": TIER_LETTERS[idx],
            }
        return out

    def global_augment_stats(self, aid: int) -> Optional[dict[str, Any]]:
        """Global tier aggregate for one augment across all champions.

        Returns `{"id", "count", "avg_index", "avg_tier"}` built from every
        champion's `tiers` list, or None when no champion lists the augment.
        """
        stats = getattr(self, "_global_stats", None)
        if stats is None:
            stats = self._build_global_stats()
            self._global_stats = stats
        try:
            return stats.get(int(aid))
        except (TypeError, ValueError):
            return None

    def search_champions(self, query: str = "") -> list[dict]:
        out = []
        for c in self.champions:
            if match_query(c["name"], query) or match_query(c["id"], query):
                out.append(c)
        return out

    def search_augments(
        self,
        query: str = "",
        rarity: Optional[int] = None,
        exclude: Iterable[int] = (),
    ) -> list[dict]:
        ex = {int(x) for x in exclude}
        out = []
        for a in self.listed_augments:
            if rarity is not None and int(a.get("rarity", 0)) != int(rarity):
                continue
            if int(a["id"]) in ex:
                continue
            if match_query(a["name"], query):
                out.append(a)
        return out

    def search_augments_unified(
        self,
        query: str = "",
        exclude: Iterable[int] = (),
        limit: int = 10,
    ) -> list[dict]:
        """Rarity-agnostic instant search for the manual augment input UI.

        Silver / gold / prismatic augments are searched in ONE pass (no tier
        tabs, no clicking through hundreds of buttons). Results are ranked by
        match quality — exact name, prefix, substring, then Korean 초성 — and
        capped to `limit` rows (default 10).
        """
        q = unicodedata.normalize("NFC", str(query or "")).strip().lower().replace(" ", "")
        if not q:
            return []
        ex = {int(x) for x in exclude}

        def rank(a: dict) -> tuple[int, int, int]:
            name = unicodedata.normalize("NFC", str(a.get("name", ""))).lower()
            plain = name.replace(" ", "")
            if plain == q:
                tier = 0
            elif plain.startswith(q):
                tier = 1
            elif q in plain:
                tier = 2
            else:
                # anything left passed match_query via 초성 (incl. 두벌식/겹자음)
                tier = 3
            return (tier, len(plain), int(a["id"]))

        rows = [
            a for a in self.listed_augments
            if int(a["id"]) not in ex and match_query(a["name"], query)
        ]
        rows.sort(key=rank)
        return rows[: max(1, int(limit))]


# ---------------------------------------------------------------------------
# Tier scoring (function `D` on the site)
# ---------------------------------------------------------------------------


def score_cards(
    ids: Iterable[int],
    picked: Iterable[int],
    tiers: list[list[int]],
    synergy: dict[int, list[list[int]]],
) -> list[dict[str, Any]]:
    """Score offered augments and sort them exactly like the site does.

    Sort order: (score asc, raw asc, tier-list index asc).
    `score` is 0..4 (0=S .. 4=D); augments that are not in the champion's tier
    list get score 5, tier None and raw Infinity.
    """
    picks = [int(p) for p in picked]
    flat: list[int] = []
    for row in tiers:
        for x in row:
            flat.append(int(x))
    pos: dict[int, int] = {}
    for i, x in enumerate(flat):
        pos.setdefault(x, i)

    rows: list[dict[str, Any]] = []
    for cid in ids:
        cid = int(cid)
        groups = synergy.get(cid, [])
        deltas: list[int] = []
        for p in picks:
            idx = -1
            for gi, g in enumerate(groups):
                if p in g:
                    idx = gi
                    break
            deltas.append(SYNERGY_DELTA[idx] if 0 <= idx < len(SYNERGY_DELTA) else 0)

        row_idx = -1
        for i, row in enumerate(tiers):
            if cid in row:
                row_idx = i
                break

        if row_idx < 0:
            raw = math.inf
            score = len(TIER_LETTERS)  # 5
            base = None
            tier = None
        else:
            raw = row_idx + sum(deltas)
            score = min(len(TIER_LETTERS) - 1, max(0, raw))
            base = TIER_LETTERS[row_idx]
            tier = TIER_LETTERS[score]

        good = [p for p, d in zip(picks, deltas) if d < 0]
        bad = [p for p, d in zip(picks, deltas) if d > 0]
        rows.append(
            {
                "id": cid,
                "base": base,
                "tier": tier,
                "good": good,
                "bad": bad,
                "raw": raw,
                "score": score,
                # exact per-pick synergy delta from the SYNERGY_DELTA buckets
                # (negative = tier up, positive = tier down); used for the
                # human-readable reason lines shown under each card.
                "pick_deltas": list(zip(picks, deltas)),
            }
        )

    def _key(e: dict[str, Any]):
        return (
            e["score"],
            e["raw"],
            pos.get(e["id"], math.inf),
        )

    rows.sort(key=_key)
    return rows


# ---------------------------------------------------------------------------
# Reroll verdict
# ---------------------------------------------------------------------------


def verdict(
    slots: list[dict[str, Any]],
    picked: Iterable[int],
    tiers: list[list[int]],
    synergy: dict[int, list[list[int]]],
    pool: Iterable[int],
) -> dict[str, Any]:
    """Decide `take` (one augment id) or `reroll` (list of augment ids).

    `slots`: [{id, left, rarity}] – the offered cards.
    `pool` : augment ids that could show up after a reroll (listed, same rarity).
    """
    picks = [int(p) for p in picked]
    slots = [
        {
            "id": int(s["id"]),
            "left": int(s.get("left", 0)),
            "rarity": int(s.get("rarity", 0)),
        }
        for s in slots
    ]
    ranked = score_cards([s["id"] for s in slots], picks, tiers, synergy)

    taken = set(picks) | {s["id"] for s in slots}
    pool_scores = [
        e for e in score_cards([int(a) for a in pool if int(a) not in taken], picks, tiers, synergy) if e["tier"]
    ]

    top = ranked[0]
    better = sum(1 for e in pool_scores if e["score"] < top["score"])
    meta: dict[str, Any] = {"ranked": ranked, "better": better, "total": len(pool_scores)}

    left_map = {s["id"]: s["left"] for s in slots}
    rerollable = [e for e in ranked[1:] if left_map.get(e["id"], 0) > 0]

    if better == 0:
        return {**meta, "take": top["id"], "reroll": []}
    if rerollable:
        return {**meta, "take": None, "reroll": [e["id"] for e in rerollable]}

    second_score = ranked[1]["score"] if len(ranked) > 1 else len(TIER_LETTERS)
    if pool_scores:
        expected = sum(min(e["score"], second_score) for e in pool_scores) / len(pool_scores)
        # JS: NaN < score === false; with an empty pool we never reroll the top card.
        if left_map.get(top["id"], 0) > 0 and expected < top["score"]:
            return {**meta, "take": None, "reroll": [top["id"]]}
    return {**meta, "take": top["id"], "reroll": []}


# ---------------------------------------------------------------------------
# Risky high-roll pick warning
# ---------------------------------------------------------------------------


def risky_pick(
    entry: dict[str, Any],
    picked: Iterable[int],
    tiers: list[list[int]],
    synergy: dict[int, list[list[int]]],
    rounds_left: int,
) -> Optional[dict[str, Any]]:
    """C/D tier pick that could jump to S/A if synergy partners show up later."""
    if not entry.get("tier") or entry["score"] < 3 or rounds_left < 1:
        return None
    picks = [int(p) for p in picked]
    flat: list[int] = [int(x) for row in tiers for x in row]
    pos = {x: i for i, x in enumerate(flat)}
    groups = synergy.get(int(entry["id"]), [])
    first = groups[0] if groups else []
    partners = [int(x) for x in first if int(x) in pos and int(x) not in picks]
    partners.sort(key=lambda x: pos[x])
    reach = max(0, entry["score"] + SYNERGY_DELTA[0] * min(2, rounds_left))
    if len(partners) > 1 and reach <= 1:
        return {"tier": TIER_LETTERS[reach], "partners": partners}
    return None


# ---------------------------------------------------------------------------
# Item build recommendation
# ---------------------------------------------------------------------------


def append_exclusive(base: Iterable[int], extra: Iterable[int]) -> list[int]:
    """`W(base, extra)`: append items, skipping duplicates and exclusive clashes."""
    out: list[int] = []
    seen: set[int] = set()
    for x in base:
        x = int(x)
        if x not in seen:
            seen.add(x)
            out.append(x)
    for x in extra:
        x = int(x)
        if x in seen:
            continue
        clash = False
        for group in EXCLUSIVE_GROUPS:
            if x in group and any(y in group for y in out):
                clash = True
                break
        if clash:
            continue
        seen.add(x)
        out.append(x)
    return out


def exclusive_conflict(ids: Iterable[int], *, ignore_duplicates: bool = False) -> bool:
    """True when `ids` repeats an item or holds two items of one exclusive group.

    With `ignore_duplicates=True` a repeated item is fine (e.g. an order listing an
    item already granted by a fixed augment) and only *different* items from the
    same exclusive group count as a conflict.
    """
    seen: set[int] = set()
    for x in ids:
        x = int(x)
        if x in seen:
            if ignore_duplicates:
                continue
            return True
        for group in EXCLUSIVE_GROUPS:
            if x in group and any(y in group for y in seen):
                return True
        seen.add(x)
    return False


def filter_exclusive(owned: Iterable[int], candidates: Iterable[int]) -> list[int]:
    """Keep `candidates` that are not already in `owned`, not duplicated, and do not
    share an exclusive group with `owned` or with an earlier accepted candidate.

    Used for the LCU shop item set and any item list built outside
    `append_exclusive`.
    """
    out: list[int] = []
    seen: set[int] = set()
    for x in owned:
        x = int(x)
        if x not in seen:
            seen.add(x)
            out.append(x)
    accepted: list[int] = []
    for x in candidates:
        x = int(x)
        if x in seen:
            continue
        if any(x in g and any(y in g for y in out) for g in EXCLUSIVE_GROUPS):
            continue
        seen.add(x)
        out.append(x)
        accepted.append(x)
    return accepted


def aggregate_with_items(item_lists: list[list[int]]) -> list[int]:
    """`aggregatePicks`: items from the picked augments' `with` lists, most
    frequent first, then earliest position."""
    stats: dict[int, list[float]] = {}
    order: list[int] = []
    for arr in item_lists:
        for idx, item in enumerate(arr):
            item = int(item)
            if item not in stats:
                stats[item] = [0, 0.0]
                order.append(item)
            stats[item][0] += 1
            stats[item][1] += idx
    order.sort(key=lambda it: (-stats[it][0], stats[it][1] / stats[it][0]))
    return order


def weapon_hint(builds: list[dict[str, Any]], item_names: dict[int, str]) -> Optional[str]:
    """Korean '운명의 무기' recommendation line (same wording as the site)."""
    if not builds:
        return None
    weapon = builds[0].get("weapon")
    if not weapon:
        return None
    ids = [int(x) for x in weapon.get("items", [])][:2]
    names = [item_names.get(i, "") for i in ids]
    first = names[0] if names else ""
    second = names[1] if len(names) > 1 else ""
    if second:
        return f"운명의 무기 추천: {first} 또는 {second}. 승률 차이가 거의 없어요"
    if weapon.get("strong"):
        return f"운명의 무기 추천: {first}. 다른 아이템보다 확실히 잘 이겨요"
    return f"운명의 무기 추천: {first}"


def build_for_picks(
    champion: Optional[dict[str, Any]],
    picks: Iterable[int],
    build_type: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Recommended 6-slot item build(s) for the picked (or hypothetical) augments.

    Returns a list of entries `{camp, items, steps, weapon}`:
      * `camp`  : 'ap' / 'ad' when the champion has two camp builds, else None
      * `items` : up to 6 item ids (slot order)
      * `steps` : how many of the leading items are the core build order
                  (numbered 1..steps in the UI; the rest are follow-up picks)
      * `weapon`: Weapon of Destiny recommendation when augment 3081 is picked
    """
    if not champion:
        return []
    picks = [int(p) for p in picks]
    with_map: dict[str, list[int]] = champion.get("with") or {}
    with_lists = [[int(x) for x in with_map[str(p)]] for p in picks if str(p) in with_map]

    weapon = champion.get("weapon") if 3081 in picks else None
    weapon_item = []
    if weapon and weapon.get("items"):
        weapon_item = [int(weapon["items"][0])]
    # Only the onnj.gg Weapon of Destiny (3081) data adds a fixed item; there is
    # no hardcoded augment→item table any more.
    aug_items: list[int] = []
    seen_aug: set[int] = set()
    for it in weapon_item:
        if it not in seen_aug:
            seen_aug.add(it)
            aug_items.append(it)
    aug_items = filter_exclusive([], aug_items)

    build_entry = None
    if build_type:
        for b in champion.get("builds", []) or []:
            if b.get("type") == build_type:
                build_entry = b
                break

    entries: list[dict[str, Any]] = []
    if build_entry is not None:
        def count_with(it: int) -> int:
            return sum(1 for arr in with_lists if it in arr)

        merged = sorted([int(x) for x in build_entry.get("items", [])], key=lambda it: -count_with(it))
        merged += [int(x) for x in build_entry.get("fill", [])]
        entries.append({"camp": None, "items": append_exclusive(aug_items, merged)[:6]})
    else:
        if with_lists:
            agg = aggregate_with_items(with_lists)
        else:
            agg = [int(x) for x in champion.get("items", [])]
        camps = champion.get("camps")
        if camps:
            ap = [int(x) for x in camps.get("ap", [])]
            ad = [int(x) for x in camps.get("ad", [])]
            first_item = next((it for it in agg if it in ap or it in ad), 0)
            order = ["ap", "ad"] if first_item in ap else ["ad", "ap"]
            for c in order:
                camp_items = ap if c == "ap" else ad
                t = [it for it in agg if it in camp_items]
                base = (t + camp_items) if len(t) >= 3 else camp_items
                entries.append({"camp": c, "items": append_exclusive(aug_items, base)[:6]})
        else:
            entries.append({"camp": None, "items": append_exclusive(aug_items, agg)[:6]})

    gain: dict[int, float] = {}
    for p in picks:
        for k, v in ((champion.get("gain") or {}).get(str(p), {}) or {}).items():
            gain[int(k)] = gain.get(int(k), 0.0) + _num(v)

    out_items: set[int] = set()
    for p in picks:
        out_items.update(int(x) for x in ((champion.get("out") or {}).get(str(p), []) or []))

    orders = [
        {"ids": [int(x) for x in o["ids"]], "win": _num(o.get("win", 0))}
        for o in champion.get("orders", []) or []
        if not any(int(x) in out_items for x in o["ids"])
        and not exclusive_conflict(list(aug_items) + [int(x) for x in o["ids"]], ignore_duplicates=True)
    ]
    pool = [
        {"id": int(p["id"]), "pick": _num(p.get("pick", 0)), "value": _num(p.get("value", 0))}
        for p in champion.get("pool", []) or []
        if int(p["id"]) not in out_items
        and not exclusive_conflict(list(aug_items) + [int(p["id"])], ignore_duplicates=True)
    ]

    results: list[dict[str, Any]] = []
    for e in entries:
        if build_entry is not None:
            allowed: Optional[set[int]] = set(int(x) for x in build_entry.get("items", [])) | set(
                int(x) for x in build_entry.get("fill", [])
            )
        elif e["camp"]:
            allowed = set(int(x) for x in champion["camps"][e["camp"]])
        else:
            allowed = None

        def ok(it: int) -> bool:
            return allowed is None or it in allowed

        def g(it: int) -> float:
            return gain.get(it, 0.0)

        best: Optional[tuple[float, list[int]]] = None
        for o in orders:
            if all(ok(i) for i in o["ids"]):
                sc = o["win"] + sum(g(i) for i in o["ids"])
                if best is None or sc > best[0]:
                    best = (sc, o["ids"])

        res: dict[str, Any] = {
            "camp": e["camp"],
            "items": list(e["items"]),
            "steps": 0,
            "weapon": weapon,
        }
        if best is not None:
            extra = [
                p["id"]
                for p in sorted(pool, key=lambda p: -(p["value"] + g(p["id"])))
                if ok(p["id"]) and (p["pick"] >= 15 or g(p["id"]) > 0)
                and not exclusive_conflict(list(aug_items) + list(best[1]) + [p["id"]], ignore_duplicates=True)
            ]
            c = len(append_exclusive(aug_items, best[1]))
            res["items"] = append_exclusive(aug_items, list(best[1]) + extra)[:6]
            res["steps"] = min(c, 6)
        results.append(res)
    return results


# ---------------------------------------------------------------------------
# Build archetype (direction) options — 100 % onnj.gg statistical builds
# ---------------------------------------------------------------------------

# Every direction button label is <= 6 characters and contains no spaces.
MAX_DIRECTION_LABEL_LEN = 6

# Build archetype buttons come ONLY from the champion's onnj.gg statistical
# builds: `default` (the champion's default build with picked augments applied)
# plus each `builds[].type` the champion actually has (AP / AD / 치명타 / 공속 /
# 방관 / 탱커).
DIRECTION_LABELS: dict[str, str] = {
    "default": "기본",
    "ap": "AP",
    "ad": "AD",
    "crit": "치명타",
    "speed": "공속",
    "lethality": "방관",
    "tank": "탱커",
}

DIRECTION_TITLES: dict[str, str] = {
    "default": "챔피언 기본·증강 반영 통계 빌드",
    "ap": "onnj.gg AP 통계 빌드",
    "ad": "onnj.gg AD 통계 빌드",
    "crit": "onnj.gg 치명타 통계 빌드",
    "speed": "onnj.gg 공속 통계 빌드",
    "lethality": "onnj.gg 방관 통계 빌드",
    "tank": "onnj.gg 탱커 통계 빌드",
}


def direction_label(direction: str) -> str:
    return DIRECTION_LABELS.get(str(direction), DIRECTION_LABELS["default"])


def direction_title(direction: str) -> str:
    return DIRECTION_TITLES.get(str(direction), DIRECTION_TITLES["default"])


def _to_int(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def archetype_ids(champion: Optional[dict[str, Any]]) -> list[str]:
    """`기본` + every distinct `builds[].type` the champion has in onnj.gg data."""
    ids = ["default"]
    if isinstance(champion, dict):
        for b in champion.get("builds") or []:
            t = str(b.get("type") or "")
            if t and t not in ids and t in DIRECTION_LABELS:
                ids.append(t)
    return ids


def infer_build_type(champion: Optional[dict[str, Any]], owned_items: Iterable[int]) -> Optional[str]:
    """Choose the champion's onnj.gg build type that matches the items already bought.

    Purely data-driven: an owned item scores for a build type when it appears in
    that onnj.gg `builds[]` entry's `items` (2 points) or `fill` (1 point).
    Returns None when nothing owned matches any build.
    """
    if not isinstance(champion, dict):
        return None
    builds = [b for b in (champion.get("builds") or []) if b.get("type")]
    types = [str(b.get("type")) for b in builds]
    if not types:
        return None
    owned = [_to_int(x) for x in (owned_items or ()) if _to_int(x) > 0]
    scores: dict[str, float] = {t: 0.0 for t in types}
    for b in builds:
        t = str(b.get("type"))
        core = {_to_int(x) for x in (b.get("items") or []) if _to_int(x) > 0}
        fill = {_to_int(x) for x in (b.get("fill") or []) if _to_int(x) > 0}
        for i in owned:
            if i in core:
                scores[t] += 2.0
            elif i in fill:
                scores[t] += 1.0
    best = max(types, key=lambda t: (scores[t], -types.index(t)))
    return best if scores[best] > 0 else None


def build_direction_options(
    store: Any,
    *,
    champion: Optional[dict[str, Any]],
    picks: Iterable[int] = (),
    owned_items: Iterable[int] = (),
    build_type: Optional[str] = None,
    selected: Optional[str] = None,
    slot_count: int = 6,
    max_options: int = 5,
) -> dict[str, Any]:
    """onnj.gg build-archetype buttons + the dynamic 6-slot item plan.

    * The button row is 100 % onnj.gg statistics: `기본` (the champion's default
      / augment-reflected build) plus ONLY the `builds[].type` values the
      champion actually has (`AP`, `AD`, `치명타`, `공속`, `관통`, `탱커`).
      A champion with no builds simply shows the single `기본` button.
    * `auto` is the recommended archetype: the build type inferred from the
      items already bought (when it is one of the champion's archetypes),
      otherwise `기본`. The user's explicit `selected` archetype always wins
      and stays highlighted.
    * Already owned completed items are pinned at the FRONT of the 6 slots as
      보유 완료; they are never recommended again and any item sharing an
      `EXCLUSIVE_GROUPS` group with an owned item is excluded everywhere.
    """
    picks_l = [_to_int(p) for p in (picks or ()) if _to_int(p) > 0]
    owned_all = [_to_int(x) for x in (owned_items or ()) if _to_int(x) > 0]
    available = set(store.item_names.keys()) if store is not None else set()
    owned_known: list[int] = []
    for i in owned_all:
        if i in available and i not in owned_known:
            owned_known.append(i)

    option_ids = archetype_ids(champion)
    if len(option_ids) > int(max_options):
        option_ids = option_ids[: int(max_options)]
    # A champion with a single onnj.gg build (only `default`) has no direction
    # to choose — callers hide the whole button/label row.
    show_directions = len(option_ids) > 1
    inferred = infer_build_type(champion, owned_known)
    auto = inferred if (inferred and inferred in option_ids and inferred != "default") else "default"
    if selected in option_ids:
        sel = str(selected)
    elif build_type and build_type in option_ids and build_type != "default":
        sel = str(build_type)
    else:
        sel = auto

    fallback: list[int] = []
    if isinstance(champion, dict):
        for it in champion.get("items") or []:
            fallback.append(_to_int(it))
        for o in champion.get("orders") or []:
            for it in o.get("ids") or []:
                fallback.append(_to_int(it))
        for p in champion.get("pool") or []:
            fallback.append(_to_int(p.get("id", 0)))
        for b in champion.get("builds") or []:
            for it in b.get("items") or []:
                fallback.append(_to_int(it))
            for it in b.get("fill") or []:
                fallback.append(_to_int(it))

    def assemble(direction: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        slots: list[dict[str, Any]] = []
        seen: list[int] = []

        def push(iid: int, is_owned: bool) -> None:
            iid = _to_int(iid)
            if iid <= 0 or len(slots) >= int(slot_count):
                return
            if store is not None and iid not in available:
                return
            if iid in seen:
                return
            if not is_owned:
                for g in EXCLUSIVE_GROUPS:
                    if iid in g and any(y in g for y in seen):
                        return
            slots.append({"id": iid, "owned": bool(is_owned)})
            seen.append(iid)

        for iid in owned_known:
            push(iid, True)
        raw: list[dict[str, Any]] = []
        if isinstance(champion, dict):
            bt = None if direction == "default" else direction
            raw = build_for_picks(champion, picks_l, bt)
            base_ids = [_to_int(x) for x in (raw[0].get("items") or [])] if raw else []
            for iid in base_ids:
                push(iid, False)
        for iid in fallback:
            push(iid, False)

        order = 0
        chips: list[dict[str, Any]] = []
        for s in slots:
            if not s["owned"]:
                order += 1
            chips.append({
                "id": s["id"],
                "name": store.item_name(s["id"]) if store is not None else str(s["id"]),
                "owned": bool(s["owned"]),
                "bought": bool(s["owned"]),
                "order": None if s["owned"] else order,
                "dim": False,
            })
        return chips, raw

    all_options: list[dict[str, Any]] = []
    selected_chips: list[dict[str, Any]] = []
    selected_raw: list[dict[str, Any]] = []
    for did in option_ids:
        chips, raw = assemble(did)
        rem = [c["id"] for c in chips if not c["owned"]]
        if did == sel:
            selected_chips = chips
            selected_raw = raw
        all_options.append({
            "id": did,
            "label": DIRECTION_LABELS.get(did, did),
            "title": DIRECTION_TITLES.get(did, did),
            "auto": did == auto,
            "items": rem,
            "slots": [c["id"] for c in chips],
            "steps": sum(1 for c in chips if not c["owned"]),
            "reason": DIRECTION_TITLES.get(did, did),
            "build_type": None if did == "default" else did,
        })
    options = all_options if show_directions else []

    remaining = [c["id"] for c in selected_chips if not c["owned"]]
    steps = len(remaining)
    weapon = selected_raw[0].get("weapon") if selected_raw else None
    whint = weapon_hint(selected_raw, store.item_names) if (store is not None and selected_raw) else None
    return {
        "build_type": None if sel == "default" else sel,
        "auto": auto,
        "selected": sel,
        "show_directions": show_directions,
        "options": options,
        "slots": selected_chips,
        "remaining": remaining,
        "owned": owned_known,
        "steps": steps,
        "weapon": weapon,
        "weapon_hint": whint,
    }


# ---------------------------------------------------------------------------
# UI state & view model (pure, so it can be tested without Qt)
# ---------------------------------------------------------------------------


def empty_state(**kw: Any) -> dict[str, Any]:
    s: dict[str, Any] = {
        "champion": None,
        "build": None,
        "picks": [],
        "rarity": 0,
        "slots": [],          # [{id, left}]
        "rerolled_slots": [], # [bool] per slot: this slot was already rerolled
        "replacing": None,    # slot index being rerolled
        "rerolls": 0,
        "having": False,      # "이미 고른 증강 넣기" mode
        "golden": False,      # "금빛 리롤" toggle in the reroll picker
    }
    s.update(kw)
    return s


def state_rarity(store: DataStore, state: dict[str, Any]) -> int:
    """Rarity of the current offer round (0 = unknown).

    There is no separate `등급` step any more: `state['rarity']` is set from the
    first augment picked (or by a screen detection), and when it is missing we
    derive it from the offered slots (most common rarity, ties → higher).
    """
    r = int(state.get("rarity", 0) or 0)
    if r:
        return r
    counts: dict[int, int] = {}
    for s in state.get("slots", []) or []:
        try:
            rr = store.rarity_of(int(s["id"]))
        except Exception:
            rr = 0
        if rr:
            counts[rr] = counts.get(rr, 0) + 1
    if not counts:
        return 0
    return sorted(counts.items(), key=lambda kv: (kv[1], kv[0]))[-1][0]


def slot_reroll_flags(state: dict[str, Any]) -> list[bool]:
    """Per-slot `already rerolled` flags aligned with `state['slots']`.

    Older states without `rerolled_slots` fall back to `left <= 0` (a slot with
    no reroll left was already rerolled).
    """
    slots = state.get("slots", []) or []
    raw = state.get("rerolled_slots") or []
    out: list[bool] = []
    for i, s in enumerate(slots):
        if i < len(raw):
            out.append(bool(raw[i]))
        else:
            out.append(int(s.get("left", 0)) <= 0)
    return out


def current_step(store: DataStore, state: dict[str, Any]) -> str:
    """Auto mode: the screen is the source of truth.

    Any non-empty detected row (3 or 4 cards) is judged as-is and picks never
    lock the round counter — keep recommending past the 4th round.
    """
    ch = store.champion(state.get("champion"))
    if not ch:
        return "champion"
    if state.get("having"):
        return "have"
    if state.get("replacing") is not None or not (state.get("slots") or []):
        return "offers"
    return "verdict"


def build_type_note(champion: Optional[dict], build_type: Optional[str], aug_id: int) -> int:
    """`U(id)`: <0 fits the selected build type better, >0 worse, 0 neutral."""
    if not champion or not build_type:
        return 0
    entry = None
    for b in champion.get("builds", []) or []:
        if b.get("type") == build_type:
            entry = b
            break
    if entry is None:
        return 0
    moved = entry.get("moved") or {}
    if str(aug_id) not in moved:
        return 0
    base_idx = -1
    for i, row in enumerate(champion.get("tiers", [])):
        if aug_id in row:
            base_idx = i
            break
    if base_idx < 0:
        return 0
    return int(moved[str(aug_id)]) - base_idx


def _item_chips(store: DataStore, items: list[int], steps: int) -> list[dict[str, Any]]:
    out = []
    for i, it in enumerate(items):
        out.append(
            {
                "id": it,
                "name": store.item_name(it),
                "order": (i + 1) if i < steps else None,
                "dim": bool(steps and i >= steps),
            }
        )
    return out


def _build_view(store: DataStore, builds: list[dict[str, Any]]) -> dict[str, Any]:
    cards = []
    for b in builds:
        cards.append(
            {
                "camp": b.get("camp"),
                "steps": b.get("steps", 0),
                "items": _item_chips(store, b.get("items", []), b.get("steps", 0)),
                "weapon": b.get("weapon"),
            }
        )
    return {"builds": cards, "weapon_hint": weapon_hint(builds, store.item_names)}


# ---------------------------------------------------------------------------
# Human-readable reason lines (shown below each augment card)
# ---------------------------------------------------------------------------

REASON_SYNERGY = "synergy"        # 이미 고른 'A' 증강 (+2) — 초록 배지가 시너지를 뜻함
REASON_ANTI = "anti"              # 이미 고른 'B' 증강 (-1) — 빨강 배지가 역시너지를 뜻함
REASON_FIT = "fit"                # 빌드에 잘 맞아요
REASON_FIT_BAD = "fit_bad"        # 빌드와 안 맞아요
REASON_ITEM = "item"              # 운명의 무기(3081) 증강의 onnj.gg 고정템
REASON_RISKY = "risky"            # 고점: 'A', 'B' 뜨면 S티어
REASON_TIER = "tier"              # 일반 한 줄 요약 (핵심/무난/우선순위 낮음)
REASON_NO_DATA = "nodata"         # 표본 부족 · 추천 데이터 없음


def _quoted(names: list[str]) -> str:
    return ", ".join(f"'{n}'" for n in names)


def _augment_text_summary(text: Any, limit: int = 44) -> str:
    """One clean line from an augment description for the no-tier fallback.

    Strips HTML-ish tags, collapses whitespace and keeps the first sentence
    when it fits, otherwise cuts at a word boundary with an ellipsis.
    """
    raw = re.sub(r"<\s*br\s*/?\s*>", " ", str(text or ""), flags=re.IGNORECASE)
    raw = re.sub(r"</?[^>]+>", "", raw)
    raw = raw.replace("&nbsp;", " ").replace("\u00a0", " ")
    raw = re.sub(r"\s+", " ", raw).strip()
    if not raw:
        return ""
    m = re.search(r"^(.+?[.!?。])(?:\s|$)", raw)
    if m and len(m.group(1)) <= limit:
        return m.group(1)
    if len(raw) <= limit:
        return raw if raw[-1] in ".!?。" else raw + "."
    cut = raw[: limit - 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" .,;:") + "…"


def card_reasons(
    store: DataStore,
    *,
    aug_id: int,
    tier: Optional[str],
    pick_deltas: Iterable[tuple[int, int]] = (),
    build_type: Optional[str] = None,
    build_fit: int = 0,
    champion: Optional[dict[str, Any]] = None,
    risky: Optional[dict[str, Any]] = None,
    must: bool = False,
) -> list[dict[str, str]]:
    """Short Korean reason lines for one offered augment card.

    One concise sentence per reason, with no tier-shift arithmetic tails:
    * positive synergy: `이미 고른 'A', 'B' 증강 (+2)` (green badge = synergy)
    * negative synergy: `이미 고른 'C' 증강 (-1)` (red badge = anti-synergy)
    * selected build type: `선택한 탱커 빌드에 잘 맞아요.` / `...와 안 맞아요.`
    * Weapon of Destiny (3081) onnj.gg item: `이 증강을 고르면 아이템명 아이템을 함께 올려요.`
    * risky high-roll pick: `다음 증강에서 'A', 'B' 같은 짝이 뜨면 최대 S티어예요.`
    * no champion tier: global average tier (`전체 기준 평균 A티어예요.`) → augment description
      summary → no reason line at all when neither exists.
    * plain mid-tier A/B/C augments with no special reason get **no** line at all —
      the badge already says what to do.  Only `must`, extreme S / D tiers keep a
      short line.
    """
    reasons: list[dict[str, str]] = []
    if tier is None:
        # ① global tier aggregate for this augment across all champions
        stats_fn = getattr(store, "global_augment_stats", None)
        stats = stats_fn(aug_id) if callable(stats_fn) else None
        if stats and int(stats.get("count", 0)) > 0 and stats.get("avg_tier"):
            reasons.append({
                "kind": REASON_TIER,
                "text": f"전체 기준 평균 {stats['avg_tier']}티어예요.",
            })
            return reasons
        # ② no aggregate, but the augment has a description → short clean summary
        aug_fn = getattr(store, "augment", None)
        aug = aug_fn(aug_id) if callable(aug_fn) else None
        summary = _augment_text_summary((aug or {}).get("text", ""))
        if summary:
            reasons.append({"kind": REASON_TIER, "text": summary})
            return reasons
        # ③ neither tier stats nor a description → leave the card clean (no reason line)
        return reasons

    deltas = [(int(p), int(d)) for p, d in pick_deltas]
    good = [(p, d) for p, d in deltas if d < 0]
    bad = [(p, d) for p, d in deltas if d > 0]
    if good:
        names = [store.augment_name(p) for p, _ in good]
        shift = sum(-d for _, d in good)
        reasons.append({
            "kind": REASON_SYNERGY,
            "text": f"이미 고른 {_quoted(names)} 증강 (+{shift})",
        })
    if bad:
        names = [store.augment_name(p) for p, _ in bad]
        shift = sum(d for _, d in bad)
        reasons.append({
            "kind": REASON_ANTI,
            "text": f"이미 고른 {_quoted(names)} 증강 (-{shift})",
        })

    if build_type and build_fit:
        label = BUILD_TYPE_LABELS.get(build_type, str(build_type).upper())
        if build_fit < 0:
            reasons.append({
                "kind": REASON_FIT,
                "text": f"선택한 {label} 빌드에 잘 맞아요.",
            })
        else:
            reasons.append({
                "kind": REASON_FIT_BAD,
                "text": f"선택한 {label} 빌드와 안 맞아요.",
            })

    fixed: list[int] = []
    if int(aug_id) == 3081 and champion:
        w = champion.get("weapon") or {}
        fixed = [int(x) for x in (w.get("items") or [])][:1]
    if fixed:
        item_names = ", ".join(store.item_name(i) for i in fixed)
        reasons.append({
            "kind": REASON_ITEM,
            "text": f"이 증강을 고르면 {item_names} 아이템을 함께 올려요.",
        })

    if risky:
        names = list(risky.get("partners") or [])[:3]
        if names:
            reasons.append({
                "kind": REASON_RISKY,
                "text": f"다음 증강에서 {_quoted(names)} 같은 짝이 뜨면 최대 {risky.get('tier', 'S')}티어예요.",
            })

    if not reasons:
        # Only genuinely notable cases explain themselves — plain A/B/C augments
        # stay clean (no "무난해요" / "남기기 좋아요" filler lines).
        if must:
            text = "현재 챔피언 핵심 증강이에요."
        elif tier == "S":
            text = "S티어 — 최우선 추천이에요."
        elif tier in ("D", "E"):
            text = "D티어 — 우선순위가 낮은 증강이에요."
        else:
            return reasons
        reasons.append({"kind": REASON_TIER, "text": text})
    return reasons


def augment_synergy_summary(store: DataStore, picks: Iterable[int]) -> list[dict[str, Any]]:
    """Short chip labels for synergies between the already picked augments.

    A pair is a `synergy` (green chip) when the second augment sits in one of
    the first's tier-up groups (group index 0 or 1 of `store.synergy`) and an
    `anti` (red chip) when it sits in a tier-down group (index 2 or 3). The
    chip text carries only the pair and the compact step badge — the colour
    already says synergy/anti: `A · B (+2)` / `A · B (-1)`. Each pair is
    reported once, ordered by discovery order of the picks.
    """
    ids: list[int] = []
    for p in picks or ():
        try:
            n = int(p)
        except (TypeError, ValueError):
            continue
        if n not in ids:
            ids.append(n)
    out: list[dict[str, Any]] = []
    for i, a in enumerate(ids):
        groups = store.synergy.get(a, []) or []
        for b in ids[i + 1:]:
            idx = -1
            for gi, g in enumerate(groups):
                if b in g:
                    idx = gi
                    break
            if idx == 0:
                kind, steps = "synergy", "(+2)"
            elif idx == 1:
                kind, steps = "synergy", "(+1)"
            elif idx == 2:
                kind, steps = "anti", "(-1)"
            elif idx == 3:
                kind, steps = "anti", "(-2)"
            else:
                continue
            text = f"{store.augment_name(a)} · {store.augment_name(b)} {steps}"
            out.append({"a": a, "b": b, "kind": kind, "text": text})
    return out


# ---------------------------------------------------------------------------
# League of Legends Item Set (for the LCU shop "아이템 세트" tab)
# ---------------------------------------------------------------------------

ITEM_SET_UID = "aram-mayhem-overlay"     # fixed id of OUR item set (never touch others)
ITEM_SET_PREFIX = "[ARAM Mayhem]"
ITEM_SET_BLOCK_CORE = "추천 코어 순서"
ITEM_SET_BLOCK_NEXT = "이후 후보"
ITEM_SET_BLOCK_WEAPON = "운명의 무기"


def build_shop_item_set(
    view: Optional[dict[str, Any]],
    champion_key: Any,
    champion_name: str,
    title: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Build a valid League of Legends Item Set JSON object for the LCU shop.

    Blocks: 추천 코어 순서 (numbered core order) / 이후 후보 (follow-up picks) /
    운명의 무기 (Weapon of Destiny). The set is tagged with the fixed `uid`
    `aram-mayhem-overlay` and the title prefix `[ARAM Mayhem]` so the LCU
    push only ever replaces this set and leaves every user item set untouched.
    Returns None when there is no recommended item to build.
    """
    view = view or {}
    rec = view.get("recommended") or view.get("main_build") or {}
    builds = rec.get("builds") or []
    b = builds[0] if builds else {}
    chips = b.get("items") or []
    # Final guard: even if a view was built elsewhere, never put two items of one
    # exclusive group (or a duplicate) into the LCU shop item set.
    ids = filter_exclusive([], [int(c["id"]) for c in chips])
    if not ids:
        return None
    steps = int(b.get("steps") or 0)
    if steps > 0:
        core = ids[:steps]
        rest = ids[steps:]
    else:
        core = []
        rest = ids

    blocks: list[dict[str, Any]] = []
    if core:
        blocks.append({
            "type": ITEM_SET_BLOCK_CORE,
            "items": [{"id": str(i), "count": 1} for i in core],
        })
    if rest:
        blocks.append({
            "type": ITEM_SET_BLOCK_NEXT if core else "추천 아이템",
            "items": [{"id": str(i), "count": 1} for i in rest],
        })
    weapon = b.get("weapon") or {}
    w_items: list[int] = filter_exclusive(ids, [int(x) for x in (weapon.get("items") or [])])
    if w_items:
        blocks.append({
            "type": ITEM_SET_BLOCK_WEAPON,
            "items": [{"id": str(i), "count": 1} for i in w_items[:2]],
        })
    if not blocks:
        return None

    name = (champion_name or "").strip()
    t = (title or "").strip()
    if not t:
        t = f"{ITEM_SET_PREFIX} {name}".strip()
    elif not t.startswith(ITEM_SET_PREFIX):
        t = f"{ITEM_SET_PREFIX} {t}"
    out: dict[str, Any] = {
        "title": t,
        "type": "custom",
        "map": "any",
        "mode": "any",
        "priority": False,
        "sortrank": 0,
        "blocks": blocks,
        "uid": ITEM_SET_UID,
    }
    try:
        if champion_key not in (None, ""):
            out["associatedChampions"] = [int(champion_key)]
    except (TypeError, ValueError):
        pass
    return out


def compute_view(store: DataStore, state: dict[str, Any]) -> dict[str, Any]:
    """Everything the overlay needs to draw the current screen."""
    X = STANDARD_OFFERS
    Z = ROUND_COUNT
    step = current_step(store, state)
    ch = store.champion(state.get("champion"))
    picks = [int(p) for p in state.get("picks", [])]
    slots = state.get("slots", []) or []
    rarity = state_rarity(store, state)
    build_type = state.get("build")

    view: dict[str, Any] = {
        "step": step,
        "offers": X,
        "rounds": Z,
        "champion": {"id": ch["id"], "name": ch["name"]} if ch else None,
        "build_type": build_type,
        "build_options": [],
        "rarity": rarity,
        "rarity_label": rarity_label(rarity),
        "picks": [
            {
                "id": p,
                "name": store.augment_name(p),
                "rarity": store.rarity_of(p),
                "cell": store.sprite_cell.get(p, -1),
            }
            for p in picks
        ],
        "round_text": f"{len(picks) + 1}번째 증강" if step in ("offers", "verdict") else "",
        "headline": "",
        "subline": None,
        "cards": [],
        "main_build": None,
        "verdict": None,
        "slot_chips": [],
        "show_have_button": False,
    }

    if ch:
        view["build_options"] = [
            {"type": b.get("type"), "label": BUILD_TYPE_LABELS.get(b.get("type"), str(b.get("type")).upper())}
            for b in ch.get("builds", []) or []
        ]
        # Always available recommended build (for the mini item bar + LCU shop
        # item set), even before the verdict step.
        rec_builds = build_for_picks(ch, picks, build_type)
        rec_view = _build_view(store, rec_builds)
        view["recommended"] = {
            "title": "추천 아이템",
            "builds": rec_view["builds"],
            "weapon_hint": rec_view["weapon_hint"],
        }

    if step == "champion":
        view["subline"] = "내 챔피언은?"
        return view
    if step == "have":
        view["headline"] = "이미 고른 증강은?"
        return view

    # ---- offers / verdict / done all need the champion ----
    if not ch:
        return view

    tiers = ch.get("tiers", [])
    synergy = store.synergy

    # slots chips (also shown in offers picker)
    view["slot_chips"] = [
        {
            "index": i,
            "id": int(s["id"]),
            "name": store.augment_name(int(s["id"])),
            "rarity": store.rarity_of(int(s["id"])) or rarity,
            "cell": store.sprite_cell.get(int(s["id"]), -1),
            "left": int(s.get("left", 0)),
        }
        for i, s in enumerate(slots)
    ]

    if step == "offers":
        replacing = state.get("replacing")
        eff = rarity + 1 if (replacing is not None and state.get("golden")) else rarity
        if replacing is None:
            view["headline"] = f"나온 증강 {X}개를 눌러 주세요"
        else:
            view["headline"] = "리롤해서 뭐가 나왔나요?"
        view["subline"] = f"{view['round_text']} · {rarity_label(rarity)}" if rarity else view["round_text"]
        view["offers_rarity"] = eff
        view["offers_rarity_label"] = rarity_label(eff)
        view["show_have_button"] = len(picks) < Z - 1
        return view

    # ---- verdict ----
    slot_objs = [
        {
            "id": int(s["id"]),
            "left": int(s.get("left", 0)),
            "rarity": store.rarity_of(int(s["id"])) or rarity,
        }
        for s in slots
    ]
    pool_rarity = rarity
    pool = store.pool_for_rarity(pool_rarity)
    v = verdict(slot_objs, picks, tiers, synergy, pool)
    reroll_flags = slot_reroll_flags(state)
    no_rerolls_left = not any(s["left"] > 0 for s in slot_objs)
    view["offers_rarity"] = pool_rarity
    view["offers_rarity_label"] = rarity_label(pool_rarity)
    view["verdict"] = {
        "take": v["take"],
        "reroll": v["reroll"],
        "better": v["better"],
        "total": v["total"],
        "ranked": v["ranked"],
    }

    ranked_by_id = {e["id"]: e for e in v["ranked"]}
    top_id = v["ranked"][0]["id"]
    take = v["take"]
    reroll = v["reroll"]
    names = lambda ids: " · ".join(store.augment_name(i) for i in ids)  # noqa: E731
    eff_label = rarity_label(rarity)
    if take is not None:
        view["headline"] = f"{names([take])} 고르세요!"
    elif len(reroll) == 1 and reroll[0] == top_id:
        view["headline"] = "이것도 리롤해 보세요"
    else:
        view["headline"] = f"{names([top_id])} 남기고 리롤!"
    if take is None:
        view["subline"] = f"티어가 더 높은 {eff_label} 증강: {v['total']}개 중 {v['better']}개"
    elif no_rerolls_left:
        view["subline"] = "더 이상 리롤할 수 없어요"
    else:
        view["subline"] = None

    rounds_left = max(0, Z - len(picks) - 1)
    cards = []
    for idx, s in enumerate(slot_objs):
        sid = s["id"]
        aug = store.augment(sid)
        entry = ranked_by_id.get(sid)
        if not aug or not entry:
            continue
        rerolled_used = bool((idx < len(reroll_flags) and reroll_flags[idx]) or s["left"] <= 0)
        if no_rerolls_left:
            # every slot used its reroll (or has none left) → only the top card shows 고르세요
            action = "pick" if sid == top_id else None
        elif sid == take:
            action = "take"
        elif sid in reroll:
            action = "reroll"
        elif sid == top_id and not rerolled_used:
            action = "keep"
        else:
            # already rerolled / no rerolls left → never show a 유지/keep badge
            action = None
        if action == "pick":
            action_label = "★ 고르세요"
        elif action == "keep" and rerolled_used:
            action = None
            action_label = None
        else:
            action_label = {"take": "★ 선택", "reroll": "↻ 리롤", "keep": "남기기"}.get(action)

        risky = risky_pick(entry, picks, tiers, synergy, rounds_left)
        risky_view = None
        if risky:
            partners = " · ".join(store.augment_name(p) for p in risky["partners"][:3])
            if action == "reroll":
                tail = "리롤이 안전합니다. 그래도 고점을 노려 보시겠습니까?"
            else:
                tail = "고점을 노려 보시겠습니까?"
            risky_view = {
                "tier": risky["tier"],
                "partners": [store.augment_name(p) for p in risky["partners"]],
                "text": f"승리를 보장하지 않습니다. 하지만 {partners} 같은 짝이 뜨면 최대 {risky['tier']}티어. {tail}",
            }

        fit = build_type_note(ch, build_type, sid)
        fit_view = None
        if build_type and fit < 0:
            fit_view = {"good": True, "text": f"{BUILD_TYPE_LABELS.get(build_type, build_type)} 빌드에 잘 맞음"}
        elif build_type and fit > 0:
            fit_view = {"good": False, "text": f"{BUILD_TYPE_LABELS.get(build_type, build_type)} 빌드에 안 맞음"}

        # no champion-specific tier → carry the whole-roster average tier for the badge
        global_tier = None
        if entry["tier"] is None:
            stats_fn = getattr(store, "global_augment_stats", None)
            gstats = stats_fn(sid) if callable(stats_fn) else None
            if gstats and int(gstats.get("count", 0)) > 0:
                global_tier = gstats.get("avg_tier")

        builds = build_for_picks(ch, [sid] + picks, build_type)
        if build_type:
            b_label = f"{BUILD_TYPE_LABELS.get(build_type, build_type)} 추천 빌드"
        elif str(sid) in (ch.get("with") or {}):
            b_label = "추천 빌드"
        elif any(str(p) in (ch.get("with") or {}) for p in picks):
            b_label = "고른 증강 기준 빌드"
        else:
            b_label = "챔피언 기본 빌드"
        b_view = _build_view(store, builds)

        reasons = card_reasons(
            store,
            aug_id=sid,
            tier=entry["tier"],
            pick_deltas=entry.get("pick_deltas", []),
            build_type=build_type,
            build_fit=fit,
            champion=ch,
            risky=risky_view,
            must=bool(sid in (ch.get("must") or [])),
        )

        cards.append(
            {
                "index": idx,
                "id": sid,
                "name": aug["name"],
                "text": aug.get("text", ""),
                "rarity": s["rarity"],
                "rarity_label": rarity_label(s["rarity"]),
                "cell": store.sprite_cell.get(sid, -1),
                "base": entry["base"],
                "tier": entry["tier"],
                "global_tier": global_tier,
                "tier_changed": entry["base"] != entry["tier"],
                "must": sid in (ch.get("must") or []),
                "good": [store.augment_name(p) for p in entry["good"]],
                "bad": [store.augment_name(p) for p in entry["bad"]],
                "pick_deltas": [[int(p), int(d)] for p, d in entry.get("pick_deltas", [])],
                "reasons": reasons,
                "reasons_text": [r["text"] for r in reasons],
                "fit": fit_view,
                "risky": risky_view,
                "action": action,
                "action_label": action_label,
                "rerolled": bool((idx < len(reroll_flags) and reroll_flags[idx]) or s["left"] <= 0),
                "left": s["left"],
                "build_label": b_label,
                "build": b_view["builds"],
                "weapon_hint": b_view["weapon_hint"],
            }
        )
    view["cards"] = cards

    # main build shown under the verdict is the build for already-picked augments
    if picks:
        mb_builds = build_for_picks(ch, picks, build_type)
        mb = _build_view(store, mb_builds)
        if build_type:
            label = f"{BUILD_TYPE_LABELS.get(build_type, build_type)} 추천 코어 아이템"
        elif any(str(p) in (ch.get("with") or {}) for p in picks):
            label = "고른 증강에 맞는 추천 코어 아이템"
        else:
            label = "챔피언 기본 빌드"
        view["main_build"] = {"title": label, **mb}
    return view


# ---------------------------------------------------------------------------
# State transitions (shared by the GUI and tests)
# ---------------------------------------------------------------------------


def new_game_state(state: dict[str, Any]) -> dict[str, Any]:
    """`새 판 시작`: keep nothing but the defaults."""
    return empty_state()


def default_slot_left(picks: list[int]) -> int:
    """Augment 1402 grants an extra reroll on each slot of the next offer."""
    return 2 if picks and int(picks[-1]) == 1402 else 1


def pick_offer_augment(store: DataStore, state: dict[str, Any], aug_id: int) -> dict[str, Any]:
    """User selected an augment in the offer/reroll picker."""
    st = {
        **state,
        "picks": list(state.get("picks", [])),
        "slots": [dict(s) for s in state.get("slots", [])],
        "rerolled_slots": slot_reroll_flags(state),
    }
    aug_id = int(aug_id)
    if st.get("replacing") is None:
        if len(st["slots"]) >= STANDARD_OFFERS:
            return st
        st["slots"].append({"id": aug_id, "left": default_slot_left(st["picks"])})
        st["rerolled_slots"].append(False)
    else:
        idx = int(st["replacing"])
        if 0 <= idx < len(st["slots"]):
            old = st["slots"][idx]
            st["slots"][idx] = {"id": aug_id, "left": max(0, int(old.get("left", 0)) - 1)}
            if idx < len(st["rerolled_slots"]):
                st["rerolled_slots"][idx] = True
        st["replacing"] = None
        st["rerolls"] = int(st.get("rerolls", 0)) + 1
    st["golden"] = False
    return st


def take_card(store: DataStore, state: dict[str, Any], aug_id: int) -> dict[str, Any]:
    """`이걸로 골랐어요`: add the card to picks and reset the offer."""
    if aug_id not in [int(s["id"]) for s in state.get("slots", [])]:
        return state
    return {
        **empty_state(),
        "champion": state.get("champion"),
        "build": state.get("build"),
        "picks": list(state.get("picks", [])) + [int(aug_id)],
        "rerolls": int(state.get("rerolls", 0)),
    }


def start_reroll(state: dict[str, Any], slot_index: int) -> dict[str, Any]:
    slots = state.get("slots", [])
    if not (0 <= slot_index < len(slots)) or int(slots[slot_index].get("left", 0)) <= 0:
        return state
    return {**state, "replacing": slot_index, "golden": False}


def apply_detected_cards(store: DataStore, state: dict[str, Any], ids: list[int]) -> Optional[dict[str, Any]]:
    """Apply a screen-read set of 3-4 augment ids (ONNJ live-read behaviour).

    The screen is the source of truth: whatever row is on screen is accepted
    whole — 3 cards or 4 cards, and any round count (picks past round 4).

    Also detects per-slot rerolls from the screen diff:
    * same set re-read/reordered → keep every slot's state (idempotent)
    * some slots changed, at least one card kept → those changed slots were
      rerolled in place: `rerolled_slots[k] = True` and `left` drops by 1
    * all cards are new (no overlap) → new offer round: flags and left reset

    Returns the new state or None when the detection does not fit the current
    state (e.g. containing an augment that was already picked).
    """
    ch = store.champion(state.get("champion"))
    if not ch:
        return None
    ids = [int(i) for i in ids]
    picks = [int(p) for p in state.get("picks", [])]
    if any(i in picks for i in ids):
        return None
    if len(ids) < STANDARD_OFFERS and all(any(i == int(s["id"]) for s in state.get("slots", [])) for i in ids):
        return None
    old_slots = state.get("slots", []) or []
    old_ids = [int(s["id"]) for s in old_slots]
    old_by_id = {int(s["id"]): s for s in old_slots}
    old_flags = slot_reroll_flags(state)
    flag_by_id = {old_ids[k]: old_flags[k] for k in range(len(old_ids))}
    rarity = min((store.rarity_of(i) or 3) for i in ids)
    # same offer round when slot count matches and at least one card overlaps
    partial = bool(old_slots) and len(old_ids) == len(ids) and any(i in old_by_id for i in ids)
    same_set = partial and set(old_ids) == set(ids) and len(set(old_ids)) == len(old_ids)

    new_slots: list[dict[str, Any]] = []
    new_flags: list[bool] = []
    for k, i in enumerate(ids):
        prev = old_by_id.get(i)
        if prev is not None:
            new_slots.append({
                "id": i,
                "left": int(prev.get("left", 0)),
            })
            new_flags.append(bool(flag_by_id.get(i, False)))
            continue
        if partial:
            base = old_slots[k] if k < len(old_slots) else None
            if base is not None and int(base["id"]) in ids:
                # the old card at this position just moved: no reroll consumed
                left = int(base.get("left", 0))
                flag = bool(old_flags[k]) if k < len(old_flags) else False
            else:
                prev_left = int(base.get("left", 0)) if base is not None else default_slot_left(picks)
                left = max(0, prev_left - 1)
                flag = True
            new_slots.append({"id": i, "left": left})
            new_flags.append(flag)
        else:
            # first offer of this round (or a completely new round)
            new_slots.append({"id": i, "left": default_slot_left(picks)})
            new_flags.append(False)

    reroll_event = partial and not same_set and any(o != n for o, n in zip(old_ids, ids))
    new_state = {
        **state,
        "picks": picks,
        "rarity": rarity,
        "slots": new_slots,
        "rerolled_slots": new_flags,
        "replacing": None,
        "having": False,
        "rerolls": int(state.get("rerolls", 0)) + (1 if reroll_event else 0),
        "golden": False,
    }
    return new_state


def random_draw(store: DataStore, state: dict[str, Any], rng=None) -> dict[str, Any]:
    """`랜덤으로 뽑기` button: fill the remaining slots with random augments.
    Prefers augments that appear in the champion's tier list."""
    import random

    rng = rng or random
    X = STANDARD_OFFERS
    ch = store.champion(state.get("champion"))
    if not ch:
        return state
    rarity = int(state.get("rarity", 0))
    rerolls = int(state.get("rerolls", 0))
    replacing = state.get("replacing")
    eff = rarity + 1 if (replacing is not None and state.get("golden")) else rarity
    taken = set(int(p) for p in state.get("picks", [])) | {int(s["id"]) for s in state.get("slots", [])}
    pool = [int(a["id"]) for a in store.listed_augments if int(a.get("rarity", 0)) == eff and int(a["id"]) not in taken]
    tier = store.tier_set(ch)
    in_tier = [i for i in pool if i in tier]
    other = [i for i in pool if i not in tier]
    need = (X - len(state.get("slots", []))) if replacing is None else 1
    need = min(need, len(in_tier) + len(other))
    picked: list[int] = []
    lists = [list(in_tier), list(other)]
    for _ in range(need):
        src = lists[0] if lists[0] else lists[1]
        if not src:
            break
        idx = int(rng.random() * len(src))
        picked.append(src.pop(idx))
    st = state
    for i in picked:
        st = pick_offer_augment(store, st, i)
    return st


# ---------------------------------------------------------------------------
# CLI smoke test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    store = DataStore.load()
    print(f"data version {store.version}, champions {len(store.champions)}, augments {len(store.augments)} (listed {len(store.listed_augments)})")
    garen = store.champion("Garen")
    state = empty_state(champion="Garen", rarity=2)
    slots = [940, 2100]  # placeholder ids replaced below
    pool = store.pool_for_rarity(2)
    slots = [{"id": pool[0], "left": 1}, {"id": pool[1], "left": 1}, {"id": pool[2], "left": 1}]
    st = {**state, "slots": slots}
    view = compute_view(store, st)
    print("headline:", view["headline"])
    for c in view["cards"]:
        print(" -", c["name"], c["base"], "->", c["tier"], c["action_label"], "| build:", [i["name"] for i in c["build"][0]["items"]])
