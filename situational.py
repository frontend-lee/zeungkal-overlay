# -*- coding: utf-8 -*-
"""Situational item recommendations from the LIVE enemy composition.

Everything here is 100 % local: it uses the Riot Live Client Data API payload
(`127.0.0.1:2999/liveclientdata/allgamedata`, parsed by `riot_api.parse_live_game`
into `enemies`) plus the existing `data/mayhem_data.json` item names/builds.
No crawling, no external requests.

Overview
--------
* `classify_role(store, champion)` — guesses MY role (marksman / ad_fighter /
  ap_mage / tank / enchanter) from the champion's onnj.gg builds, build types
  and item tags. `ROLE_OVERRIDES` can pin any champion.
* `analyze_enemies(store, enemies)` — weights every enemy by how fed they are
  (K/D/A + level + number of owned core items = `threat`) and aggregates the
  threat axes: AP / AD / crit / high-HP tank / high-armor tank / MR stack /
  heal / shield.
* `recommend_situational(...)` — role-specific situational items (max 2–3)
  with one-line reasons and a compact hint line for the mini item bar:
  `적 위협: AP 우세 · 치유↑  →  케이닉 루컨 · 가시갑옷`.

Only item IDs that actually exist in `store.item_names` are ever recommended,
items already owned are excluded, and any item sharing an EXCLUSIVE_GROUPS
group with an owned (or already recommended) item is excluded as well.
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

import engine
import riot_api

ROLE_LABELS: dict[str, str] = {
    "marksman": "원딜",
    "ad_fighter": "AD 브루저/암살자",
    "ap_mage": "AP 메이지",
    "tank": "탱커",
    "enchanter": "유틸/서포터",
}

# Optional manual pins: champion id (e.g. "Garen") -> role key.
# Example: {"Garen": "tank"}
ROLE_OVERRIDES: dict[str, str] = {}

# ---------------------------------------------------------------------------
# Item tags (IDs all exist in data/mayhem_data.json itemNames)
# ---------------------------------------------------------------------------

AP_ITEMS: set[int] = {
    3089, 6655, 4645, 4646, 3118, 3135, 3137, 6653, 3157, 3100, 3116, 3152,
    4633, 4628, 4629, 3115, 2503, 2522, 123430, 8010, 3165, 3102, 6657, 124011,
}
AD_ITEMS: set[int] = {
    3031, 3033, 3036, 3046, 3072, 3071, 3153, 6333, 6692, 6694, 6695, 6696,
    6698, 6699, 6676, 6672, 6675, 3095, 3073, 3078, 3508, 3814, 3142, 3161,
    126697, 2517, 2501, 2512, 2523, 6610, 3748, 3074, 6631, 3053, 3156, 6673,
}
CRIT_ITEMS: set[int] = {
    3031, 3033, 3036, 3046, 3085, 3087, 3094, 3032, 6672, 6675, 6676, 6673,
    3508, 2512, 2523, 123430,
}
HP_TANK_ITEMS: set[int] = {
    3084, 3083, 3068, 6664, 2502, 3742, 6665, 2504, 2501, 3053, 3119,
}
ARMOR_TANK_ITEMS: set[int] = {
    3075, 3110, 3143, 3742, 2502, 3068, 6662, 3190, 2524,
}
MR_ITEMS: set[int] = {
    3065, 2504, 6664, 4401, 8020, 3102, 3156,
}
HEAL_ITEMS: set[int] = {
    3072, 3074, 3153, 3146, 4633, 2517, 3156, 6333, 6620, 6617,
}
SHIELD_ITEMS: set[int] = {
    3102, 3814, 3156, 3053, 6673, 3190,
}
ENCHANTER_ITEMS: set[int] = {
    6617, 6621, 3504, 6616, 6620, 3107, 3222, 2065, 3190, 4005, 124011, 3050,
}
AD_FIGHTER_ITEMS: set[int] = {
    3071, 6333, 2517, 2501, 6631, 6610, 6692, 6696, 6695, 3142, 3161, 126697,
    3073, 3053, 3156, 3814, 6699, 6698, 3074, 3748, 3153, 3078, 3072, 6694,
    6676, 3153,
}
TANK_ITEMS: set[int] = {
    3084, 3083, 3075, 2502, 3065, 3742, 6665, 3143, 3110, 2504, 2524, 3068,
    6664, 3119, 8020, 4401, 3190, 3065,
}


def _roles_for(item_id: int) -> set[str]:
    out: set[str] = set()
    if item_id in CRIT_ITEMS:
        out.add("marksman")
    if item_id in AD_FIGHTER_ITEMS:
        out.add("ad_fighter")
    if item_id in AP_ITEMS and item_id not in ENCHANTER_ITEMS:
        out.add("ap_mage")
    if item_id in TANK_ITEMS:
        out.add("tank")
    if item_id in ENCHANTER_ITEMS:
        out.add("enchanter")
    return out


_BUILD_TYPE_ROLE = {
    "ap": "ap_mage",
    "ad": "ad_fighter",
    "crit": "marksman",
    "speed": "marksman",
    "lethality": "ad_fighter",
    "tank": "tank",
}
_BUILD_TYPE_WEIGHT = {"ap": 3.0, "ad": 2.0, "crit": 2.5, "speed": 1.5, "lethality": 2.0, "tank": 3.0}
_ROLE_TIE_PRIORITY = ["enchanter", "tank", "marksman", "ap_mage", "ad_fighter"]

# Champion ids (Data Dragon internal names) that are notorious healers / shielders.
HEAL_CHAMPIONS: set[str] = {
    "DrMundo", "Vladimir", "Soraka", "Yuumi", "Aatrox", "Warwick", "Olaf",
    "Fiora", "Kayn", "Briar", "Trundle", "Swain", "Mordekaiser", "Sylas",
    "Samira", "Senna", "Volibear", "Zac",
}
SHIELD_CHAMPIONS: set[str] = {
    "Janna", "Lulu", "Karma", "Orianna", "Seraphine", "Shen", "Camille",
    "Rakan", "Sona", "Lux", "Morgana", "TahmKench", "Ivern",
}

AXIS_KEYS = [
    "ap_threat", "ad_threat", "crit_threat", "hp_tank", "armor_tank",
    "mr_stack", "heal_threat", "shield_threat",
]


# ---------------------------------------------------------------------------
# My role
# ---------------------------------------------------------------------------


def classify_role(store: Optional[Any], champion: Optional[dict[str, Any]],
                  override: Optional[str] = None) -> str:
    """Estimate my role from onnj.gg builds / build types / item tags.

    `override` (or `ROLE_OVERRIDES[champion_id]`) wins when given.
    """
    if override and override in ROLE_LABELS:
        return override
    if not isinstance(champion, dict):
        return "ad_fighter"
    cid = str(champion.get("id") or "")
    if cid in ROLE_OVERRIDES and ROLE_OVERRIDES[cid] in ROLE_LABELS:
        return ROLE_OVERRIDES[cid]

    scores: dict[str, float] = {r: 0.0 for r in ROLE_LABELS}
    ench_frac = 0.0
    for b in champion.get("builds") or []:
        btype = str(b.get("type") or "")
        role = _BUILD_TYPE_ROLE.get(btype)
        if role:
            scores[role] += _BUILD_TYPE_WEIGHT.get(btype, 2.0)
        items = [int(x) for x in (b.get("items") or [])][:8]
        if items:
            per = 3.0 / len(items)
            for it in items:
                for r in _roles_for(it):
                    scores[r] += per
            ench_frac = max(ench_frac, sum(1 for it in items if it in ENCHANTER_ITEMS) / len(items))
    default_items = [int(x) for x in (champion.get("items") or [])][:8]
    if default_items:
        per = 2.0 / len(default_items)
        for it in default_items:
            for r in _roles_for(it):
                scores[r] += per
        ench_frac = max(ench_frac, sum(1 for it in default_items if it in ENCHANTER_ITEMS) / len(default_items))

    # A build/default list made mostly of support/enchanter items (Moonstone,
    # Dawncore, Ardent, Staff, Helia, Redemption, Mikael, …) → enchanter.
    if ench_frac >= 0.5 and scores["enchanter"] >= 2.0:
        return "enchanter"

    best = max(
        ROLE_LABELS.keys(),
        key=lambda r: (round(scores[r], 3), -_ROLE_TIE_PRIORITY.index(r)),
    )
    if scores[best] <= 0.0:
        return "ad_fighter"
    return best


def _classify_from_items(store: Optional[Any], items: list[int]) -> str:
    scores: dict[str, float] = {r: 0.0 for r in ROLE_LABELS}
    for it in items:
        for r in _roles_for(int(it)):
            scores[r] += 1.0
    best = max(
        ROLE_LABELS.keys(),
        key=lambda r: (round(scores[r], 3), -_ROLE_TIE_PRIORITY.index(r)),
    )
    return best if scores[best] > 0 else "ad_fighter"


# ---------------------------------------------------------------------------
# Enemy threat analysis
# ---------------------------------------------------------------------------


def _to_int(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _to_float(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def growth_threat(level: int, items: list[int], kills: int, deaths: int, assists: int) -> float:
    """How fed one enemy is: K/D/A + level + owned core item count.

    A weak enemy (level 10, 1 item, 1/5/2) ≈ 2.7; a fed carry (level 15,
    5 items, 8/1/5) ≈ 8.9 — about 3.3× the weight for the same champion.
    """
    core = min(6, len([i for i in items if int(i) > 0]))
    kp = min(4.0, float(kills) + 0.5 * float(assists))
    kda_factor = 1.0 + 0.20 * kp / (1.0 + 0.30 * max(0, int(deaths)))
    lvl_factor = 1.0 + 0.08 * max(0, int(level))
    item_factor = 1.0 + 0.30 * core
    return max(0.5, lvl_factor * item_factor * kda_factor)


def _enemy_info(store: Optional[Any], enemy: dict[str, Any]) -> dict[str, Any]:
    key = str(enemy.get("champion_key") or "")
    champ: Optional[dict[str, Any]] = None
    if store is not None:
        if key:
            champ = store.champion(key)
        if champ is None:
            try:
                key = riot_api.resolve_champion_key(
                    store,
                    champion_name=str(enemy.get("champion_name") or ""),
                    raw_champion_name=str(enemy.get("raw_champion_name") or ""),
                ) or key
            except Exception:
                pass
            champ = store.champion(key) if key else None
    if not key and enemy.get("raw_champion_name"):
        key = str(enemy["raw_champion_name"]).split("_")[-1]
    if not key:
        key = str(enemy.get("champion_name") or "")
    cid = str(champ.get("id")) if champ else key
    display = str(champ.get("name")) if champ else (str(enemy.get("champion_name") or key or "?"))
    items = [int(x) for x in (enemy.get("items") or []) if _to_int(x) > 0]
    level = _to_int(enemy.get("level"))
    kills = _to_int(enemy.get("kills"))
    deaths = _to_int(enemy.get("deaths"))
    assists = _to_int(enemy.get("assists"))
    creep = _to_float(enemy.get("creep_score"))
    role = classify_role(store, champ) if champ else _classify_from_items(store, items)
    threat = growth_threat(level, items, kills, deaths, assists)

    ap_n = sum(1 for i in items if i in AP_ITEMS)
    ad_n = sum(1 for i in items if i in AD_ITEMS)
    crit_n = sum(1 for i in items if i in CRIT_ITEMS)
    hp_n = sum(1 for i in items if i in HP_TANK_ITEMS)
    armor_n = sum(1 for i in items if i in ARMOR_TANK_ITEMS)
    mr_n = sum(1 for i in items if i in MR_ITEMS)
    heal_n = sum(1 for i in items if i in HEAL_ITEMS)
    shield_n = sum(1 for i in items if i in SHIELD_ITEMS)

    ap_score = ap_n * 0.6 + (1.2 if role == "ap_mage" else 0.25 if role == "enchanter" else 0.0)
    ad_score = ad_n * 0.6 + (1.2 if role in ("marksman", "ad_fighter") else 0.25 if role == "tank" else 0.0)
    crit_score = crit_n * 0.8 + (1.0 if role == "marksman" else 0.0)
    hp_score = hp_n * 0.8 + (0.6 if role == "tank" else 0.0)
    armor_score = armor_n * 0.9 + (0.6 if role == "tank" else 0.0)
    mr_score = mr_n * 0.9
    heal_score = (1.5 if cid in HEAL_CHAMPIONS else 0.0) + heal_n * 0.5
    shield_score = (1.5 if cid in SHIELD_CHAMPIONS else 0.0) + shield_n * 0.6

    contrib = {
        "ap_threat": threat * ap_score,
        "ad_threat": threat * ad_score,
        "crit_threat": threat * crit_score,
        "hp_tank": threat * hp_score,
        "armor_tank": threat * armor_score,
        "mr_stack": threat * mr_score,
        "heal_threat": threat * heal_score,
        "shield_threat": threat * shield_score,
    }
    return {
        "key": key,
        "champion_id": cid,
        "name": display,
        "champion_name": str(enemy.get("champion_name") or ""),
        "role": role,
        "role_label": ROLE_LABELS.get(role, role),
        "level": level,
        "items": items,
        "kills": kills,
        "deaths": deaths,
        "assists": assists,
        "creep_score": creep,
        "threat": round(threat, 3),
        "contrib": {k: round(v, 3) for k, v in contrib.items()},
    }


def analyze_enemies(store: Optional[Any], enemies: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate weighted enemy threats across the axes listed in AXIS_KEYS."""
    infos: list[dict[str, Any]] = []
    for e in enemies or []:
        if isinstance(e, dict):
            infos.append(_enemy_info(store, e))
    total_threat = sum(i["threat"] for i in infos)
    axes = {k: 0.0 for k in AXIS_KEYS}
    for info in infos:
        for k in AXIS_KEYS:
            axes[k] += float(info["contrib"].get(k, 0.0))
    norm = {k: (axes[k] / total_threat if total_threat > 0 else 0.0) for k in AXIS_KEYS}
    axes_r = {k: round(v, 3) for k, v in axes.items()}
    norm_r = {k: round(v, 3) for k, v in norm.items()}

    ap = axes["ap_threat"]
    ad = axes["ad_threat"]
    dmg_total = ap + ad
    ap_share = (ap / dmg_total) if dmg_total > 0 else 0.0
    if dmg_total > 0 and norm["ap_threat"] >= 0.35 and ap_share >= 0.62:
        dmg_label = "AP 우세"
    elif dmg_total > 0 and norm["ad_threat"] >= 0.35 and ap_share <= 0.38:
        dmg_label = "AD 우세"
    elif dmg_total > 0 and norm["ap_threat"] >= 0.25 and norm["ad_threat"] >= 0.25:
        dmg_label = "혼합"
    elif dmg_total > 0 and ap >= ad:
        dmg_label = "AP 우세"
    elif dmg_total > 0:
        dmg_label = "AD 우세"
    else:
        dmg_label = ""

    labels: list[str] = []
    if dmg_label:
        labels.append(dmg_label)
    if norm["heal_threat"] >= 0.20:
        labels.append("치유↑")
    if norm["shield_threat"] >= 0.20:
        labels.append("보호막↑")
    if norm["crit_threat"] >= 0.35:
        labels.append("치명타↑")
    tank_parts: list[tuple[float, str]] = []
    if norm["hp_tank"] >= 0.35:
        tank_parts.append((norm["hp_tank"], "고체력"))
    if norm["armor_tank"] >= 0.35:
        tank_parts.append((norm["armor_tank"], "고방어"))
    if norm["mr_stack"] >= 0.35:
        tank_parts.append((norm["mr_stack"], "고마저"))
    for _, t in sorted(tank_parts, reverse=True):
        if t not in labels:
            labels.append(t)

    top = max(infos, key=lambda i: i["threat"]) if infos else None
    return {
        "count": len(infos),
        "total_threat": round(total_threat, 3),
        "axes": axes_r,
        "norm": norm_r,
        "dominant": {
            "damage": dmg_label,
            "tanks": [t for _, t in sorted(tank_parts, reverse=True)],
            "crit": norm["crit_threat"] >= 0.35,
            "heal": norm["heal_threat"] >= 0.20,
            "shield": norm["shield_threat"] >= 0.20,
        },
        "labels": labels,
        "top_enemy": top,
        "enemies": infos,
    }


# ---------------------------------------------------------------------------
# Build directions (#2, #4) + dynamic build from owned items (#8)
# ---------------------------------------------------------------------------

# Every direction button label is <= 6 characters and contains no spaces.
MAX_DIRECTION_LABEL_LEN = 6

DIRECTION_LABELS: dict[str, str] = {
    "default": "기본추천",
    "tank": "탱커대응",
    "hp": "높은체력대응",
    "ap": "AP대응",
    "ad": "AD대응",
    "crit": "치명타대응",
    "nuker": "누커대응",
    "heal": "치감대응",
    "shield": "보호막대응",
    "mr": "고마저대응",
}

DIRECTION_TITLES: dict[str, str] = {
    "default": "기본 추천 빌드",
    "tank": "탱커·방어력/체력 대응",
    "hp": "높은 체력 대응",
    "ap": "적 AP 위협 대응 (마법 방어)",
    "ad": "적 AD 위협 대응 (방어·생존)",
    "crit": "치명타 대응",
    "nuker": "누커·암살자 대응 (생존)",
    "heal": "치유 감소 대응",
    "shield": "보호막 파괴 대응",
    "mr": "적 고마법저항 대응 (마법 관통)",
}

# Which enemy-threat axes each direction answers (used to rank the buttons).
DIRECTION_AXES: dict[str, tuple[str, ...]] = {
    "tank": ("armor_tank", "hp_tank"),
    "hp": ("hp_tank",),
    "ap": ("ap_threat",),
    "ad": ("ad_threat", "crit_threat"),
    "crit": ("crit_threat",),
    "nuker": ("ap_threat", "ad_threat"),
    "heal": ("heal_threat",),
    "shield": ("shield_threat",),
    "mr": ("mr_stack",),
}

# Direction-specific core items per role (all IDs exist in data/mayhem_data.json
# itemNames).  These are listed FIRST after the owned items / fixed augment
# items, then the champion's default core build fills the remaining slots.
DIRECTION_ITEM_POOLS: dict[str, dict[str, list[int]]] = {
    "marksman": {
        "tank": [3036, 3033, 3153, 6672],
        "hp": [3153, 3036, 3033, 6672],
        "ap": [3156, 3139, 6673],
        "ad": [6673, 3072, 3031],
        "crit": [6673, 3072, 3031],
        "nuker": [6673, 3156, 3139],
        "heal": [3033, 3165, 3075],
        "shield": [6695, 3036],
        "mr": [3156, 3139],
    },
    "ad_fighter": {
        "tank": [3071, 6694, 3036, 6333],
        "hp": [3153, 6692, 3071, 6333],
        "ap": [3156, 3053, 3814],
        "ad": [6333, 3053, 3814],
        "crit": [6333, 3053, 6673],
        "nuker": [3814, 3053, 3156],
        "heal": [3033, 3165],
        "shield": [6695, 6694],
        "mr": [3156, 3053, 8020],
    },
    "ap_mage": {
        "tank": [6653, 3135, 3137],
        "hp": [6653, 3135, 3089],
        "ap": [3102, 3157, 3116],
        "ad": [3157, 3102, 6657],
        "crit": [3157, 3102],
        "nuker": [3157, 3102, 6657],
        "heal": [3165, 123430],
        "shield": [3165, 3135],
        "mr": [3135, 3137, 3089],
    },
    "tank": {
        "tank": [6665, 3068, 3084],
        "hp": [6665, 3084, 3083],
        "ap": [2504, 4401, 3065, 8020],
        "ad": [3143, 3110, 3075, 3742],
        "crit": [3143, 3110, 3075],
        "nuker": [2504, 6665, 3110],
        "heal": [3075, 3068],
        "shield": [2504, 3110],
        "mr": [2504, 4401, 3065, 8020],
    },
    "enchanter": {
        "tank": [3165, 3107, 3222],
        "hp": [3165, 3107],
        "ap": [3222, 3190, 3102, 2065],
        "ad": [3190, 3107, 3222],
        "crit": [3190, 3107],
        "nuker": [3222, 3190, 3102],
        "heal": [3165, 3190],
        "shield": [3190, 3222],
        "mr": [3190, 3222, 3065],
    },
}

# Directions always offered (in this order) when there is no enemy data yet.
ROLE_DEFAULT_DIRECTIONS: dict[str, list[str]] = {
    "marksman": ["tank", "hp", "nuker"],
    "ad_fighter": ["tank", "hp", "ap"],
    "ap_mage": ["mr", "hp", "tank"],
    "tank": ["ap", "ad", "heal"],
    "enchanter": ["ap", "heal", "shield"],
}


def direction_label(direction: str) -> str:
    return DIRECTION_LABELS.get(str(direction), "기본추천")


def direction_score(direction: str, an: dict[str, Any]) -> float:
    """How strongly the enemy composition calls for one build direction."""
    norm = (an or {}).get("norm") or {}
    if direction == "nuker":
        top = (an or {}).get("top_enemy")
        total = float((an or {}).get("total_threat") or 0.0)
        if top and total > 0 and str(top.get("role")) in ("ap_mage", "ad_fighter", "marksman"):
            return round(float(top.get("threat", 0.0)) / total, 3)
        return 0.0
    axes = DIRECTION_AXES.get(direction, ())
    if not axes:
        return 0.0
    vals = [float(norm.get(k, 0.0) or 0.0) for k in axes]
    if direction in ("ad", "tank"):
        return round(max(vals), 3)
    return round((sum(vals) / len(vals)) + 0.5 * max(vals), 3)


def infer_build_type(champion: Optional[dict[str, Any]], owned_items: Iterable[int]) -> Optional[str]:
    """Choose the champion's build type that matches the items already bought (#8).

    Example: Garen with two completed tank items and no explicitly chosen build
    type resolves to his `tank` build so the remaining slots keep going tank.
    Returns None when nothing owned points to a build type.
    """
    if not isinstance(champion, dict):
        return None
    builds = champion.get("builds") or []
    types = [str(b.get("type")) for b in builds if b.get("type")]
    if not types:
        return None
    scores: dict[str, float] = {t: 0.0 for t in types}
    sets: dict[str, set[int]] = {
        str(b.get("type")): {_to_int(x) for x in (b.get("items") or []) if _to_int(x) > 0}
        for b in builds
    }
    for raw in owned_items or ():
        i = _to_int(raw)
        if i <= 0:
            continue
        for t in types:
            if i in sets.get(t, set()):
                scores[t] += 2.0
        if i in CRIT_ITEMS and "crit" in scores:
            scores["crit"] += 1.0
        if i in TANK_ITEMS and "tank" in scores:
            scores["tank"] += 1.0
        if i in AP_ITEMS and "ap" in scores:
            scores["ap"] += 1.0
        if i in AD_ITEMS and "ad" in scores:
            scores["ad"] += 0.5
        if i in AD_FIGHTER_ITEMS and "lethality" in scores:
            scores["lethality"] += 0.5
    best = max(types, key=lambda t: (scores[t], -types.index(t)))
    return best if scores[best] > 0 else None


def _direction_specific_items(role: str, direction: str, an: dict[str, Any], has_enemy_data: bool) -> list[int]:
    items = [int(x) for x in DIRECTION_ITEM_POOLS.get(role, {}).get(direction, ())]
    if has_enemy_data:
        axes = set(DIRECTION_AXES.get(direction, ()))
        if direction == "crit":
            axes.add("ad_threat")
        if direction == "tank":
            axes.add("mixed")
        for rule in _rules_for_role(role, an):
            if str(rule.get("axis")) in axes:
                for it in rule.get("items", []):
                    if int(it) not in items:
                        items.append(int(it))
    return items


def build_direction_options(
    store: Any,
    *,
    champion: Optional[dict[str, Any]],
    picks: Iterable[int] = (),
    owned_items: Iterable[int] = (),
    enemies: Iterable[dict[str, Any]] = (),
    role: Optional[str] = None,
    build_type: Optional[str] = None,
    selected: Optional[str] = None,
    slot_count: int = 6,
    max_options: int = 5,
) -> dict[str, Any]:
    """Multiple selectable build directions + the dynamic 6-slot item plan (#2/#4/#8).

    * Always offers `기본추천` plus 3-4 enemy/role-relevant direction buttons
      whose labels are <= 6 characters with no spaces (e.g. `탱커대응`,
      `높은체력대응`, `누커대응`, `AP대응`, `치감대응`).
    * `auto` is the auto-recommended direction (1순위) — the user's explicit
      `selected` direction always wins and stays highlighted.
    * Already owned completed items are pinned at the FRONT of the 6 slots as
      보유 완료; they are never recommended again and any item sharing an
      `EXCLUSIVE_GROUPS` group with an owned item is excluded everywhere.
    * The champion's build type is inferred from owned items when no explicit
      build type is set (e.g. tank items → tank build).
    """
    picks_l = [_to_int(p) for p in (picks or ()) if _to_int(p) > 0]
    owned_all = [_to_int(x) for x in (owned_items or ()) if _to_int(x) > 0]
    available = set(store.item_names.keys()) if store is not None else set()
    owned_known: list[int] = []
    for i in owned_all:
        if i in available and i not in owned_known:
            owned_known.append(i)

    enemy_list = [e for e in (enemies or ()) if isinstance(e, dict)]
    has_enemy_data = bool(enemy_list)
    my_role = (
        classify_role(store, champion, override=role)
        if isinstance(champion, dict)
        else (role if role in ROLE_LABELS else "ad_fighter")
    )
    an = analyze_enemies(store, enemy_list)
    eff_build_type = build_type or infer_build_type(champion, owned_known)

    base_ids: list[int] = []
    builds_raw: list[dict[str, Any]] = []
    weapon: Optional[dict[str, Any]] = None
    if isinstance(champion, dict):
        builds_raw = engine.build_for_picks(champion, picks_l, eff_build_type)
        if builds_raw:
            base_ids = [_to_int(x) for x in builds_raw[0].get("items", [])]
            weapon = builds_raw[0].get("weapon")

    fixed_ids: list[int] = []
    for p in picks_l:
        for it in engine.AUGMENT_ITEMS.get(p, []):
            if int(it) not in fixed_ids:
                fixed_ids.append(int(it))
    if 3081 in picks_l and isinstance(champion, dict):
        w = champion.get("weapon") or {}
        for it in (w.get("items") or [])[:1]:
            if _to_int(it) not in fixed_ids:
                fixed_ids.append(_to_int(it))
    fixed_ids = engine.filter_exclusive([], fixed_ids)

    # ---- rank direction buttons ----
    scores = {d: direction_score(d, an) for d in DIRECTION_AXES}
    role_defaults = list(ROLE_DEFAULT_DIRECTIONS.get(my_role, ["tank", "hp", "ap"]))
    if has_enemy_data:
        ranked = sorted(
            [d for d in DIRECTION_AXES if scores.get(d, 0.0) >= 0.20],
            key=lambda d: (-scores[d], list(DIRECTION_AXES).index(d)),
        )
        chosen = ranked[: max(0, int(max_options) - 2)]
        for d in role_defaults + list(DIRECTION_AXES):
            if len(chosen) >= max(0, int(max_options) - 2):
                break
            if d not in chosen:
                chosen.append(d)
    else:
        chosen = role_defaults[: max(0, int(max_options) - 2)]
    if not chosen:
        chosen = ["tank"]
    option_ids = ["default"] + chosen
    if selected and selected in DIRECTION_LABELS and selected not in option_ids:
        if len(option_ids) < int(max_options):
            option_ids.append(selected)
        else:
            option_ids[-1] = selected
    default_score = 0.45 if has_enemy_data else 1.0
    option_scores = {"default": default_score, **{d: float(scores.get(d, 0.0)) for d in option_ids if d != "default"}}
    auto = max(option_ids, key=lambda d: (option_scores.get(d, 0.0), -option_ids.index(d)))
    if selected in option_ids:
        sel = str(selected)
    elif not selected:
        # No explicit choice yet → show the auto-recommended 1순위 direction.
        sel = auto
    else:
        sel = "default"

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

    def assemble(direction: str) -> list[dict[str, Any]]:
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
                for g in engine.EXCLUSIVE_GROUPS:
                    if iid in g and any(y in g for y in seen):
                        return
            slots.append({"id": iid, "owned": bool(is_owned)})
            seen.append(iid)

        for iid in owned_known:
            push(iid, True)
        if direction == "default":
            sources = [fixed_ids, base_ids]
        else:
            sources = [fixed_ids, _direction_specific_items(my_role, direction, an, has_enemy_data), base_ids]
        sources.append(fallback)
        for src in sources:
            for iid in src:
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
        return chips

    options: list[dict[str, Any]] = []
    selected_chips: list[dict[str, Any]] = []
    for did in option_ids:
        chips = assemble(did)
        rem = [c["id"] for c in chips if not c["owned"]]
        if did == sel:
            selected_chips = chips
        options.append({
            "id": did,
            "label": DIRECTION_LABELS.get(did, did),
            "title": DIRECTION_TITLES.get(did, did),
            "score": round(float(option_scores.get(did, 0.0)), 3),
            "auto": did == auto,
            "items": rem,
            "slots": [c["id"] for c in chips],
            "steps": sum(1 for c in chips if not c["owned"]),
            "reason": DIRECTION_TITLES.get(did, did),
        })

    remaining = [c["id"] for c in selected_chips if not c["owned"]]
    steps = len(remaining)
    weapon_hint = engine.weapon_hint(builds_raw, store.item_names) if (store is not None and builds_raw) else None
    return {
        "role": my_role,
        "role_label": ROLE_LABELS.get(my_role, my_role),
        "build_type": eff_build_type,
        "auto": auto,
        "selected": sel,
        "options": options,
        "slots": selected_chips,
        "remaining": remaining,
        "owned": owned_known,
        "steps": steps,
        "weapon": weapon,
        "weapon_hint": weapon_hint,
        "threats": an,
        "labels": an["labels"],
        "has_enemies": has_enemy_data,
    }


# ---------------------------------------------------------------------------
# In-game view helpers (#7 page 2): enemy summary + short tips
# ---------------------------------------------------------------------------


def enemy_summary(an: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Compact enemy-composition summary for the in-game view page."""
    an = an or {}
    count = int(an.get("count") or 0)
    if count <= 0:
        return {
            "has_data": False, "count": 0, "damage": "", "ap_share": 0.0, "ad_share": 0.0,
            "traits": [], "threats": [], "top": None,
            "lines": ["상대 팀 정보 대기 중 (게임 시작 시 자동 표시)"],
        }
    axes = an.get("axes") or {}
    ap = float(axes.get("ap_threat") or 0.0)
    ad = float(axes.get("ad_threat") or 0.0)
    total = ap + ad
    ap_share = (ap / total) if total > 0 else 0.0
    ad_share = (ad / total) if total > 0 else 0.0
    dom = an.get("dominant") or {}
    damage = str(dom.get("damage") or (an.get("labels") or [""])[0] or "")
    infos = sorted(
        [e for e in (an.get("enemies") or []) if isinstance(e, dict)],
        key=lambda e: -float(e.get("threat") or 0.0),
    )
    threat_rows = [
        {
            "name": str(e.get("name") or e.get("champion_id") or "?"),
            "level": int(e.get("level") or 0),
            "threat": float(e.get("threat") or 0.0),
            "role_label": str(e.get("role_label") or ""),
            "kda": f"{int(e.get('kills') or 0)}/{int(e.get('deaths') or 0)}/{int(e.get('assists') or 0)}",
        }
        for e in infos[:3]
    ]
    traits = [l for l in (an.get("labels") or []) if l]
    lines: list[str] = []
    if dom.get("damage"):
        lines.append(f"피해 비중: AP {round(ap_share * 100)}% · AD {round(ad_share * 100)}% ({dom.get('damage')})")
    if threat_rows:
        t = threat_rows[0]
        lines.append(f"잘 큰 위협: {t['name']} {t['level']}레벨 ({t['kda']}, 위협 {t['threat']:.1f})")
    tanks = list(dom.get("tanks") or [])
    trait_bits = [x for x in traits if x not in (dom.get("damage") or "")]
    if tanks or trait_bits:
        lines.append("적 특성: " + " · ".join((tanks + trait_bits)[:4]))
    return {
        "has_data": True,
        "count": count,
        "damage": damage,
        "ap_share": round(ap_share, 3),
        "ad_share": round(ad_share, 3),
        "traits": traits,
        "threats": threat_rows,
        "top": threat_rows[0] if threat_rows else None,
        "lines": lines,
    }


def ingame_tips(
    store: Any,
    *,
    direction: Optional[dict[str, Any]] = None,
    enemies_summary: Optional[dict[str, Any]] = None,
    picks: Iterable[int] = (),
    owned_items: Iterable[int] = (),
) -> list[str]:
    """Up to 3 short in-game tips for the always-on view page."""
    es = enemies_summary or {}
    d = direction or {}
    traits = list(es.get("traits") or [])
    enemy_tips: list[str] = []
    if any("치유" in t for t in traits):
        enemy_tips.append("적 치유가 강해요 — 치감대응 방향의 아이템을 먼저 올리세요")
    if any("보호막" in t for t in traits):
        enemy_tips.append("적 보호막이 있어요 — 보호막대응 방향을 고려하세요")
    if any("치명타" in t for t in traits):
        enemy_tips.append("적 치명타가 커요 — 방어력 위주로 버티세요")
    elif float(es.get("ap_share") or 0.0) >= 0.62 and es.get("count"):
        enemy_tips.append("적 AP 비중이 높아요 — 마저템으로 버티세요")
    elif float(es.get("ad_share") or 0.0) >= 0.62 and es.get("count"):
        enemy_tips.append("적 AD 비중이 높아요 — 방어력 위주로 버티세요")
    if not enemy_tips and es.get("count"):
        enemy_tips.append(f"적 조합: {es.get('damage') or '혼합'} — 방향 버튼으로 템트리를 바꿀 수 있어요")
    if not es.get("count"):
        enemy_tips.append("게임이 시작되면 적 조합에 맞춰 방향 버튼이 자동 정렬돼요")
    other: list[str] = []
    remaining = list(d.get("remaining") or [])
    if remaining and store is not None:
        other.append(f"다음 추천 아이템: {store.item_name(remaining[0])}")
    elif owned_items:
        other.append("추천 아이템을 모두 갖췄어요 — 방향을 바꿔 나머지 칸을 채우세요")
    if not picks:
        other.append("증강을 고르면 시너지에 맞춰 템트리가 자동으로 바뀝니다")
    # 1 enemy-driven tip, then the actionable next-item tip, then the rest
    out = enemy_tips[:1] + other + enemy_tips[1:]
    return out[:3]


# ---------------------------------------------------------------------------
# Situational recommendations
# ---------------------------------------------------------------------------


def _rule(axis: str, score: float, items: list[int], reason: str, take: int = 1) -> dict[str, Any]:
    return {"axis": axis, "score": float(score), "items": [int(i) for i in items],
            "reason": reason, "take": int(take)}


def _rules_for_role(role: str, an: dict[str, Any]) -> list[dict[str, Any]]:
    axes = an["axes"]
    norm = an["norm"]
    ap = axes["ap_threat"]
    ad = axes["ad_threat"]
    crit = axes["crit_threat"]
    hp = axes["hp_tank"]
    armor = axes["armor_tank"]
    mr = axes["mr_stack"]
    heal = axes["heal_threat"]
    shield = axes["shield_threat"]
    ap_share = ap / (ap + ad) if (ap + ad) > 0 else 0.0
    rules: list[dict[str, Any]] = []

    if role == "marksman":
        if norm["heal_threat"] >= 0.20:
            rules.append(_rule("heal_threat", heal, [3033], "적 치유가 강해요 — 고통스러운 상처"))
        if norm["armor_tank"] >= 0.35:
            rules.append(_rule("armor_tank", armor, [3036], "적 방어력이 높아요 — 방어구 관통"))
        if norm["hp_tank"] >= 0.35:
            rules.append(_rule("hp_tank", hp, [3153], "적 체력이 높아요 — 현재 체력 비례 피해"))
        if norm["ap_threat"] >= 0.35 and ap_share >= 0.55:
            rules.append(_rule("ap_threat", ap, [3156, 3139], "적 AP 위협이 커요 — 마법 방어", take=2))
        if norm["ad_threat"] >= 0.45 or norm["crit_threat"] >= 0.35:
            rules.append(_rule("ad_threat", max(ad, crit), [6673, 3072], "적 AD·암살 위협이 커요 — 생존", take=2))
    elif role == "ad_fighter":
        if norm["armor_tank"] >= 0.35:
            rules.append(_rule("armor_tank", armor, [3071, 6694], "적 방어력이 높아요 — 방어력 감소/관통", take=2))
        if norm["hp_tank"] >= 0.35:
            rules.append(_rule("hp_tank", hp, [3153, 6692], "적 체력이 높아요 — 현재 체력 비례 피해", take=2))
        if norm["heal_threat"] >= 0.20:
            rules.append(_rule("heal_threat", heal, [3033], "적 치유가 강해요 — 고통스러운 상처"))
        if norm["shield_threat"] >= 0.20:
            rules.append(_rule("shield_threat", shield, [6695], "적 보호막이 강해요 — 보호막 파괴"))
        if norm["ap_threat"] >= 0.35 and ap_share >= 0.55:
            rules.append(_rule("ap_threat", ap, [3156, 3053], "적 AP 위협이 커요 — 마법 방어/생명선", take=2))
        if norm["ad_threat"] >= 0.45 or norm["crit_threat"] >= 0.35:
            rules.append(_rule("ad_threat", max(ad, crit), [6333], "적 AD 위협이 커요 — 피해 분산"))
    elif role == "ap_mage":
        if norm["hp_tank"] >= 0.35:
            rules.append(_rule("hp_tank", hp, [6653], "적 체력이 높아요 — 최대 체력 비례 피해"))
        if norm["mr_stack"] >= 0.35:
            rules.append(_rule("mr_stack", mr, [3135, 3137], "적 마법 저항력이 높아요 — 마법 관통", take=2))
        if norm["heal_threat"] >= 0.20:
            rules.append(_rule("heal_threat", heal, [3165], "적 치유가 강해요 — 치유 감소"))
        if norm["ap_threat"] >= 0.35 and ap_share >= 0.55:
            rules.append(_rule("ap_threat", ap, [3102], "적 AP·누커가 많아요 — 주문 방어막"))
        if norm["ad_threat"] >= 0.45 or norm["crit_threat"] >= 0.35:
            rules.append(_rule("ad_threat", max(ad, crit), [3157], "적 AD·암살 위협이 커요 — 존야"))
    elif role == "tank":
        if norm["ap_threat"] >= 0.30:
            rules.append(_rule("ap_threat", ap, [2504, 4401, 3065], "적 AP가 잘 컸어요 — 마법 저항", take=3))
        if norm["ad_threat"] >= 0.30 or norm["crit_threat"] >= 0.35:
            rules.append(_rule("ad_threat", max(ad, crit), [3143, 3110], "적 AD·치명타가 잘 컸어요 — 방어력", take=2))
        if norm["heal_threat"] >= 0.20 and (norm["ad_threat"] >= 0.20 or norm["crit_threat"] >= 0.20):
            rules.append(_rule("heal_threat", heal, [3075], "적 치유·AD가 강해요 — 가시 갑옷"))
        if norm["ap_threat"] >= 0.25 and norm["ad_threat"] >= 0.25:
            rules.append(_rule("mixed", min(ap, ad), [6665], "적 AP·AD가 섞여 있어요 — 혼합 방어"))
    elif role == "enchanter":
        if norm["heal_threat"] >= 0.20:
            rules.append(_rule("heal_threat", heal, [3165], "적 치유가 강해요 — 치유 감소"))
        if norm["ap_threat"] >= 0.35:
            rules.append(_rule("ap_threat", ap, [3222, 3190], "적 AP·군중제어 위협 — 아군 보호", take=2))
        rules.append(_rule("base", 0.0, [3107], "기본 방어·유틸"))
    rules.sort(key=lambda r: -r["score"])
    return rules


def _rule_token(axis: str, an: dict[str, Any]) -> str:
    dmg = str((an.get("dominant") or {}).get("damage") or "")
    if axis == "ap_threat":
        return "AP 우세" if dmg in ("AP 우세", "혼합") else "AP 위협↑"
    if axis == "ad_threat":
        return "AD 우세" if dmg in ("AD 우세", "혼합") else "AD 위협↑"
    return {
        "crit_threat": "치명타↑",
        "hp_tank": "고체력",
        "armor_tank": "고방어",
        "mr_stack": "고마저",
        "heal_threat": "치유↑",
        "shield_threat": "보호막↑",
        "mixed": "혼합",
    }.get(axis, "")


_DMG_AXES = {"ap_threat", "ad_threat", "crit_threat"}


def _clashes(item_id: int, chosen: list[int]) -> bool:
    item_id = int(item_id)
    if item_id in chosen:
        return True
    for group in engine.EXCLUSIVE_GROUPS:
        if item_id in group and any(y in group for y in chosen):
            return True
    return False


def recommend_situational(
    store: Any,
    *,
    champion: Optional[dict[str, Any]],
    owned_items: Iterable[int] = (),
    enemies: Iterable[dict[str, Any]] = (),
    role: Optional[str] = None,
    max_items: int = 3,
) -> dict[str, Any]:
    """Enemy-aware situational items for one champion role.

    Returns a dict with `role`, `role_label`, `threats` (analyze_enemies),
    `items` [{id, name, reason, axis}], `labels`, `summary` / `hint_text`
    (``""`` when there is no enemy data or nothing to suggest).
    """
    owned = [int(x) for x in owned_items if _to_int(x) > 0]
    enemy_list = [e for e in (enemies or []) if isinstance(e, dict)]
    my_role = classify_role(store, champion, override=role) if champion else (role if role in ROLE_LABELS else "ad_fighter")
    an = analyze_enemies(store, enemy_list)
    available = set(store.item_names.keys()) if store is not None else set()
    out: dict[str, Any] = {
        "role": my_role,
        "role_label": ROLE_LABELS.get(my_role, my_role),
        "owned_items": owned,
        "threats": an,
        "items": [],
        "labels": an["labels"],
        "summary": "",
        "hint_text": "",
    }
    if not enemy_list or store is None:
        return out

    chosen: list[int] = list(owned)
    picked: list[dict[str, Any]] = []
    for rule in _rules_for_role(my_role, an):
        if len(picked) >= max_items:
            break
        take = max(1, int(rule.get("take", 1)))
        got = 0
        for iid in rule["items"]:
            if len(picked) >= max_items or got >= take:
                break
            if iid not in available:          # never suggest an item missing from mayhem_data.json
                continue
            if _clashes(iid, chosen):         # owned, duplicate, or same exclusive group
                continue
            chosen.append(iid)
            picked.append({
                "id": iid,
                "name": store.item_name(iid),
                "reason": rule["reason"],
                "axis": rule["axis"],
            })
            got += 1

    out["items"] = picked
    if picked:
        # Hint tokens follow the rules that actually produced the recommended items,
        # then fill with the remaining global threat labels (max 3 tokens).
        tokens: list[str] = []
        for p in picked:
            tok = _rule_token(str(p["axis"]), an)
            if tok and tok not in tokens:
                tokens.append(tok)
            if len(tokens) >= 3:
                break
        # a crit-heavy AD threat also deserves the 치명타↑ token next to AD 우세
        if "치명타↑" not in tokens and an["dominant"].get("crit") and any(p["axis"] in _DMG_AXES for p in picked):
            tokens.append("치명타↑")
        for lab in an["labels"]:
            if len(tokens) >= 3:
                break
            if lab not in tokens and (lab in ("치명타↑", "치유↑", "보호막↑") or len(tokens) < 2):
                tokens.append(lab)
        if not tokens:
            tokens = an["labels"][:3] or ["적 조합"]
        names = [p["name"] for p in picked[:2]]
        hint = f"적 위협: {' · '.join(tokens[:3])}  →  {' · '.join(names)}"
        out["summary"] = hint
        out["hint_text"] = hint
    return out
