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
  `적 위협: AP 우세 · 치유 많음  →  케이닉 루컨 · 가시갑옷`.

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
    # tank components / boots-replacements / ARAM starters (early-mid game)
    1011, 1028, 1054, 1120, 2051, 3066, 3067, 3801, 6660,
}
ARMOR_TANK_ITEMS: set[int] = {
    3075, 3110, 3143, 3742, 2502, 3068, 6662, 3190, 2524,
    # components + completed armor items that were missing
    1029, 1031, 1120, 3001, 3002, 3050, 3076, 3082, 3105, 3109, 3193, 4012, 6667,
}
MR_ITEMS: set[int] = {
    3065, 2504, 6664, 4401, 8020, 3102, 3156,
    # components + completed MR items that were missing
    1033, 1057, 3001, 3050, 3091, 3105, 3139, 3140, 3155, 3193, 3211, 4012, 6667,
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
    # components / starters (same additions as the enemy tank item sets)
    1011, 1028, 1029, 1031, 1033, 1057, 1120, 3001, 3002, 3050, 3066, 3067,
    3076, 3082, 3105, 3109, 3193, 3211, 3801, 4012, 6660, 6667,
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


def _item_ids(raw_items: Any) -> list[int]:
    """Positive, de-duplicated item ids from ints, strings or item dicts."""
    out: list[int] = []
    for x in raw_items or ():
        if isinstance(x, dict):
            x = x.get("itemID", x.get("itemId", x.get("id", 0)))
        i = _to_int(x)
        if i > 0 and i not in out:
            out.append(i)
    return out


def _is_tank_champion(champ: Optional[dict[str, Any]], role: str, items: list[int]) -> bool:
    """Whether an enemy actually builds tanky (role, onnj.gg tank build or tank items)."""
    if role == "tank":
        return True
    if isinstance(champ, dict):
        for b in champ.get("builds") or []:
            if str(b.get("type") or "") == "tank":
                return True
        base_items = _item_ids(champ.get("items"))
        tank_base = sum(1 for i in base_items if i in TANK_ITEMS)
        if tank_base >= 3 and tank_base * 2 >= len(base_items):
            return True
    tank_n = sum(1 for i in items if i in TANK_ITEMS)
    # one stray Ruby Crystal on a carry is not a tank — need 2+ tank items
    return tank_n >= 2 and tank_n * 2 >= len(items)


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
    items = _item_ids(enemy.get("items"))
    level = _to_int(enemy.get("level"))
    kills = _to_int(enemy.get("kills"))
    deaths = _to_int(enemy.get("deaths"))
    assists = _to_int(enemy.get("assists"))
    creep = _to_float(enemy.get("creep_score"))
    role = classify_role(store, champ) if champ else _classify_from_items(store, items)
    tank = _is_tank_champion(champ, role, items)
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
    hp_score = hp_n * 0.8 + (0.6 if tank else 0.0)
    armor_score = armor_n * 0.9 + (0.6 if tank else 0.0)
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
        "tank": bool(tank),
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
        labels.append("치유 많음")
    if norm["shield_threat"] >= 0.20:
        labels.append("보호막 많음")
    if norm["crit_threat"] >= 0.35:
        labels.append("치명타 높음")
    tank_parts: list[tuple[float, str]] = []
    if norm["hp_tank"] >= 0.35:
        tank_parts.append((norm["hp_tank"], "체력 높음"))
    if norm["armor_tank"] >= 0.35:
        tank_parts.append((norm["armor_tank"], "방어 높음"))
    if norm["mr_stack"] >= 0.35:
        tank_parts.append((norm["mr_stack"], "마저 높음"))
    for _, t in sorted(tank_parts, reverse=True):
        if t not in labels:
            labels.append(t)

    # Per-axis top contributors: the enemy champion(s) that actually drive each
    # threat axis (weighted by their own threat * axis score).  Used by the
    # right-side `대안` labels as `이유 - 챔피언명` (e.g. 치감 - 피오라).
    contributors: dict[str, list[dict[str, Any]]] = {}
    top_champs: dict[str, list[str]] = {}
    for k in AXIS_KEYS:
        total_k = float(axes.get(k, 0.0))
        if total_k <= 0.0 or not infos:
            contributors[k] = []
            top_champs[k] = []
            continue
        ranked = sorted(
            (i for i in infos if float(i["contrib"].get(k, 0.0)) > 0.0),
            key=lambda i: (-float(i["contrib"].get(k, 0.0)), -float(i.get("threat", 0.0))),
        )
        rows: list[dict[str, Any]] = []
        if ranked:
            top_score = float(ranked[0]["contrib"].get(k, 0.0))
            for info in ranked[:2]:
                sc = float(info["contrib"].get(k, 0.0))
                if rows and sc < top_score * 0.25:
                    break          # ignore a footnote-level second contributor
                rows.append({
                    "id": str(info.get("champion_id") or info.get("key") or ""),
                    "name": str(info.get("name") or "?"),
                    "score": round(sc, 3),
                    "share": round(sc / total_k, 3) if total_k > 0 else 0.0,
                })
        contributors[k] = rows
        top_champs[k] = [r["name"] for r in rows]

    top = max(infos, key=lambda i: i["threat"]) if infos else None
    return {
        "count": len(infos),
        "total_threat": round(total_threat, 3),
        "axes": axes_r,
        "norm": norm_r,
        "contributors": contributors,
        "top_champs": top_champs,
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
# Build archetypes (#2, #4) + dynamic build from owned items (#8)
# ---------------------------------------------------------------------------

# Every direction button label is <= 6 characters and contains no spaces.
MAX_DIRECTION_LABEL_LEN = 6

# Build archetype buttons come ONLY from the champion's onnj.gg statistical
# builds: `default` (the champion's default build with picked augments applied)
# plus each `builds[].type` the champion actually has (AP / AD / 치명타 / 공속 /
# 방관 / 탱커).  The old rule-based `~대응` buttons are gone.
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
    """onnj.gg build-archetype buttons + the dynamic 6-slot item plan (#2/#4/#8).

    * The button row is 100% onnj.gg statistics: `기본` (the champion's default
      / augment-reflected build) plus ONLY the `builds[].type` values the
      champion actually has (`AP`, `AD`, `치명타`, `공속`, `방관`, `탱커`).
      No rule-based `~대응` buttons exist any more; a champion with no builds
      simply shows the single `기본` button.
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

    enemy_list = [e for e in (enemies or ()) if isinstance(e, dict)]
    has_enemy_data = bool(enemy_list)
    my_role = (
        classify_role(store, champion, override=role)
        if isinstance(champion, dict)
        else (role if role in ROLE_LABELS else "ad_fighter")
    )
    an = analyze_enemies(store, enemy_list)

    option_ids = archetype_ids(champion)
    if len(option_ids) > int(max_options):
        option_ids = option_ids[: int(max_options)]
    # A champion with a single onnj.gg build (79 champions: only `default`) has
    # no direction to choose — callers hide the whole button/label row and show
    # just the 6-slot tree.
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
                for g in engine.EXCLUSIVE_GROUPS:
                    if iid in g and any(y in g for y in seen):
                        return
            slots.append({"id": iid, "owned": bool(is_owned)})
            seen.append(iid)

        for iid in owned_known:
            push(iid, True)
        raw: list[dict[str, Any]] = []
        if isinstance(champion, dict):
            bt = None if direction == "default" else direction
            raw = engine.build_for_picks(champion, picks_l, bt)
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
    weapon_hint = engine.weapon_hint(selected_raw, store.item_names) if (store is not None and selected_raw) else None
    return {
        "role": my_role,
        "role_label": ROLE_LABELS.get(my_role, my_role),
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
        "weapon_hint": weapon_hint,
        "threats": an,
        "labels": an["labels"],
        "has_enemies": has_enemy_data,
    }

# ---------------------------------------------------------------------------
# In-game view helpers (#7 page 2): enemy summary + short tips
# ---------------------------------------------------------------------------


# Short Korean axis names + colors for the in-game threat bar graph.
AXIS_BAR_META: dict[str, dict[str, str]] = {
    "ap_threat": {"label": "AP", "color": "#a78bfa"},        # 보라/파랑
    "ad_threat": {"label": "AD", "color": "#fb923c"},        # 주황/빨강
    "crit_threat": {"label": "치명타 높음", "color": "#f2d13a"},   # 금색
    "hp_tank": {"label": "체력 높음", "color": "#34d399"},      # 초록
    "armor_tank": {"label": "방어 높음", "color": "#93c5fd"},     # 청회
    "mr_stack": {"label": "마저 높음", "color": "#7dd3fc"},      # 청회
    "heal_threat": {"label": "치유 많음", "color": "#10b981"},   # 에메랄드
    "shield_threat": {"label": "보호막 많음", "color": "#38bdf8"}, # 하늘
}


def enemy_threat_bars(an: Optional[dict[str, Any]], limit: int = 6) -> list[dict[str, Any]]:
    """Threat axes as compact bar-graph rows (strongest first, up to `limit`).

    * `value`: 0–100 relative intensity (the strongest axis fills the bar)
    * `share`: 0–100 % share among the positive axes
    * `champs`: 1–2 Korean champion names that drive the axis
    """
    an = an or {}
    if int(an.get("count") or 0) <= 0:
        return []
    axes = an.get("axes") or {}
    contrib = an.get("contributors") or {}
    top = an.get("top_champs") or {}
    positive = [(k, float(axes.get(k) or 0.0)) for k in AXIS_KEYS
                if float(axes.get(k) or 0.0) > 0.0]
    if not positive:
        return []
    positive.sort(key=lambda kv: (-kv[1], AXIS_KEYS.index(kv[0])))
    top_score = positive[0][1]
    total = sum(v for _, v in positive) or 1.0
    out: list[dict[str, Any]] = []
    for key, score in positive:
        if len(out) >= max(1, int(limit)):
            break
        if score < top_score * 0.02:
            continue                   # ignore noise-level axes
        meta = AXIS_BAR_META.get(key) or {"label": key, "color": "#94a3b8"}
        names = [str(n).strip() for n in (top.get(key) or []) if str(n).strip()][:2]
        if not names:
            names = [str(r.get("name", "")).strip() for r in (contrib.get(key) or [])
                     if str(r.get("name", "")).strip()][:2]
        out.append({
            "key": key,
            "label": meta["label"],
            "color": meta["color"],
            "score": round(score, 2),
            "value": int(max(1, min(100, round(100.0 * score / top_score)))) if top_score > 0 else 0,
            "share": round(100.0 * score / total, 1),
            "champs": names,
        })
    return out


def ingame_tip_chips(
    store: Any,
    *,
    direction: Optional[dict[str, Any]] = None,
    enemies_summary: Optional[dict[str, Any]] = None,
    picks: Iterable[int] = (),
    owned_items: Iterable[int] = (),
) -> list[dict[str, Any]]:
    """Short keyword chips for the in-game view (full sentence goes in tooltip)."""
    es = enemies_summary or {}
    d = direction or {}
    traits = list(es.get("traits") or [])
    chips: list[dict[str, Any]] = []

    def add(kind: str, label: str, text: str, **extra: Any) -> None:
        chips.append({"kind": kind, "label": label, "text": text, **extra})

    if any("치유" in t for t in traits):
        add("threat", "치감 필요", "적 치유가 강해요 — 오른쪽 대안 추천의 치감 아이템을 먼저 올리세요")
    if any("보호막" in t for t in traits):
        add("threat", "보호막 파괴", "적 보호막이 있어요 — 대안 추천의 보호막 파괴 아이템을 고려하세요")
    if any("치명타" in t for t in traits):
        add("threat", "방어 필요", "적 치명타가 커요 — 방어력 위주로 버티세요")
    elif float(es.get("ap_share") or 0.0) >= 0.62 and es.get("count"):
        add("threat", "마저 필요", "적 AP 비중이 높아요 — 마저템으로 버티세요")
    elif float(es.get("ad_share") or 0.0) >= 0.62 and es.get("count"):
        add("threat", "방어 필요", "적 AD 비중이 높아요 — 방어력 위주로 버티세요")
    if not chips and es.get("count"):
        add("info", str(es.get("damage") or "혼합"), "적 조합에 맞춘 대안 추천을 확인하세요")
    # No empty-state chips: when there is nothing notable the tip row stays
    # hidden (nothing is added for `no enemies` or `no augment picked`).
    if owned_items and not (d.get("remaining") or []):
        add("info", "코어 완성", "추천 아이템을 모두 갖췄어요 — 아키타입 버튼으로 나머지 칸을 채우세요")
    return chips[:4]


def _split_100(values: list[float]) -> list[int]:
    """Round `values` to integer percentages that always sum to 100 (or 0)."""
    safe = [max(0.0, float(v or 0.0)) for v in values]
    total = sum(safe)
    if total <= 0:
        return [0 for _ in safe]
    raw = [100.0 * v / total for v in safe]
    pcts = [int(round(x)) for x in raw]
    diff = 100 - sum(pcts)
    if diff > 0:
        # give the leftover points to the largest fractional remainders
        order = sorted(range(len(raw)), key=lambda i: (-(raw[i] - int(raw[i])), -safe[i]))
        for i in order[:diff]:
            pcts[i] += 1
    elif diff < 0:
        # take back from the largest rounded values (never below 0)
        for i in sorted(range(len(pcts)), key=lambda i: (-pcts[i], -raw[i])):
            if diff == 0:
                break
            take = min(pcts[i], -diff)
            pcts[i] -= take
            diff += take
    return [max(0, min(100, int(p))) for p in pcts]


def _group_pct(values: dict[str, float], keys: tuple[str, ...]) -> dict[str, int]:
    pcts = _split_100([values.get(k, 0.0) for k in keys])
    return {k: pcts[i] for i, k in enumerate(keys)}


def enemy_topic_groups(an: Optional[dict[str, Any]], limit: int = 3) -> dict[str, Any]:
    """Enemy composition backdata grouped into purpose topics (in-game view).

    * `damage`  — 피해 구성: AP+AD stacked split (always sums to 100%) plus the
      crit share (`crit_pct` = % of AP+AD+치명타) and contributor champions.
    * `bulk`    — 맷집: 체력 · 방어 · 마저 shares of the 맷집 group only
      (`체력+방어+마저 = 100%`) + contributor champions per row.  When no
      enemy has any tank stat (`has_bulk` False) the rows are all 0 and the
      UI hides the section instead of showing a broken 0%.
    * `utility` — 변수: 치유 · 보호막 shares of the 변수 group (`합계 100%`),
      only for axes that are actually present.

    The old `priority` (우선 제압 TOP 3) topic is intentionally gone — the
    view only shows judgement backdata (damage / bulk / utility).
    """
    an = an or {}
    hints = {
        "damage": "AP+AD 합계 100% · 치명타는 피해 위협 대비 %",
        "bulk": "체력+방어+마저 합계 100%",
        "utility": "치유+보호막 합계 100%",
    }
    count = int(an.get("count") or 0)
    if count <= 0:
        return {
            "has_data": False, "count": 0, "damage": None,
            "bulk": [], "has_bulk": False, "bulk_total": 0.0,
            "utility": [], "has_utility": False, "hints": hints,
        }
    axes = an.get("axes") or {}
    top = an.get("top_champs") or {}
    dom = an.get("dominant") or {}

    def score(k: str) -> float:
        return max(0.0, float(axes.get(k) or 0.0))

    def champs(k: str) -> list[str]:
        return [str(n).strip() for n in (top.get(k) or []) if str(n).strip()][:2]

    # ① 피해 구성 — AP+AD split normalised to exactly 100% + crit share
    ap, ad, crit = score("ap_threat"), score("ad_threat"), score("crit_threat")
    dmg_total = ap + ad
    if dmg_total > 0:
        ap_pct = int(max(0, min(100, round(100.0 * ap / dmg_total))))
        ad_pct = 100 - ap_pct
    else:
        ap_pct = ad_pct = 0
    crit_base = dmg_total + crit
    crit_pct = (int(max(1, min(100, round(100.0 * crit / crit_base))))
                if (crit > 0 and crit_base > 0) else 0)
    damage = {
        "ap_pct": ap_pct,
        "ad_pct": ad_pct,
        "label": str(dom.get("damage") or ""),
        "ap_champs": champs("ap_threat") if ap > 0 else [],
        "ad_champs": champs("ad_threat") if ad > 0 else [],
        "crit_pct": crit_pct,
        "crit_score": round(crit, 2),
        "crit_champs": champs("crit_threat") if crit > 0 else [],
        "crit_strong": bool(dom.get("crit")),
    }

    # ② 맷집 — 체력 + 방어 + 마저 = 100% (group share only, no 0% dilution)
    bulk_keys = ("hp_tank", "armor_tank", "mr_stack")
    bulk_vals = {k: score(k) for k in bulk_keys}
    bulk_total = sum(bulk_vals.values())
    bulk_pcts = _group_pct(bulk_vals, bulk_keys)

    def topic_row(k: str, pct: int) -> dict[str, Any]:
        meta = AXIS_BAR_META.get(k) or {"label": k, "color": "#94a3b8"}
        sc = bulk_vals.get(k, 0.0)
        return {
            "key": k,
            "label": meta["label"],
            "color": meta["color"],
            "pct": int(pct),
            "score": round(sc, 2),
            "champs": champs(k) if sc > 0 else [],
        }

    bulk = [topic_row(k, bulk_pcts.get(k, 0)) for k in bulk_keys]

    # ③ 변수 — 치유 + 보호막 = 100% (only axes that exist)
    util_keys = ("heal_threat", "shield_threat")
    util_vals = {k: score(k) for k in util_keys}
    util_present = tuple(k for k in util_keys if util_vals[k] > 0)
    util_pcts = _group_pct(util_vals, util_present) if util_present else {}
    utility: list[dict[str, Any]] = []
    for k in util_present:
        meta = AXIS_BAR_META.get(k) or {"label": k, "color": "#94a3b8"}
        utility.append({
            "key": k,
            "label": meta["label"],
            "color": meta["color"],
            "pct": int(util_pcts.get(k, 0)),
            "score": round(util_vals[k], 2),
            "champs": champs(k),
        })

    return {
        "has_data": True,
        "count": count,
        "damage": damage,
        "bulk": bulk,
        "has_bulk": bool(bulk_total > 0.0),
        "bulk_total": round(bulk_total, 3),
        "utility": utility,
        "has_utility": bool(utility),
        "hints": hints,
    }


def enemy_summary(an: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Compact enemy-composition summary for the in-game view page."""
    an = an or {}
    count = int(an.get("count") or 0)
    if count <= 0:
        return {
            "has_data": False, "count": 0, "damage": "", "ap_share": 0.0, "ad_share": 0.0,
            "traits": [], "threats": [], "top": None, "bars": [],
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
        "bars": enemy_threat_bars(an),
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
        enemy_tips.append("적 치유가 강해요 — 오른쪽 대안 추천의 치감 아이템을 먼저 올리세요")
    if any("보호막" in t for t in traits):
        enemy_tips.append("적 보호막이 있어요 — 오른쪽 대안 추천의 보호막 파괴 아이템을 고려하세요")
    if any("치명타" in t for t in traits):
        enemy_tips.append("적 치명타가 커요 — 방어력 위주로 버티세요")
    elif float(es.get("ap_share") or 0.0) >= 0.62 and es.get("count"):
        enemy_tips.append("적 AP 비중이 높아요 — 마저템으로 버티세요")
    elif float(es.get("ad_share") or 0.0) >= 0.62 and es.get("count"):
        enemy_tips.append("적 AD 비중이 높아요 — 방어력 위주로 버티세요")
    if not enemy_tips and es.get("count"):
        enemy_tips.append(f"적 조합: {es.get('damage') or '혼합'} — 오른쪽 대안 추천을 확인하세요")
    if not es.get("count"):
        enemy_tips.append("게임이 시작되면 적 조합에 맞춰 오른쪽 대안 추천이 표시돼요")
    other: list[str] = []
    remaining = list(d.get("remaining") or [])
    if remaining and store is not None:
        other.append(f"다음 추천 아이템: {store.item_name(remaining[0])}")
    elif owned_items:
        other.append("추천 아이템을 모두 갖췄어요 — 아키타입 버튼으로 나머지 칸을 채우세요")
    if not picks:
        other.append("증강을 고르면 시너지에 맞춰 템트리가 자동으로 바뀝니다")
    # 1 enemy-driven tip, then the actionable next-item tip, then the rest
    out = enemy_tips[:1] + other + enemy_tips[1:]
    return out[:3]


# ---------------------------------------------------------------------------
# Situational recommendations
# ---------------------------------------------------------------------------


# Concise threat reason shown before ` - 챔피언명` in the right-side 대안 area.
_SHORT_REASONS: dict[str, str] = {
    "heal_threat": "치감 필요",
    "armor_tank": "방어 높음",
    "hp_tank": "체력 높음",
    "ap_threat": "AP 높음",
    "ad_threat": "AD 높음",
    "crit_threat": "치명타 높음",
    "shield_threat": "보호막 많음",
    "mr_stack": "마저 높음",
    "mixed": "혼합",
    "base": "기본 방어·유틸",
}


def _rule(axis: str, score: float, items: list[int], reason: str, take: int = 1,
          short: Optional[str] = None, contrib_axis: Optional[str] = None) -> dict[str, Any]:
    return {"axis": axis, "score": float(score), "items": [int(i) for i in items],
            "reason": reason, "short": str(short or _SHORT_REASONS.get(axis, reason)),
            "contrib_axis": str(contrib_axis or axis),
            "take": int(take)}


def _axis_champs(an: dict[str, Any], axis: str, limit: int = 2) -> list[str]:
    """Korean display names of the 1–2 enemies that drive `axis` (may be empty)."""
    top = an.get("top_champs") or {}
    names = [str(n).strip() for n in (top.get(axis) or []) if str(n).strip()]
    if names:
        return names[:limit]
    if axis == "mixed":
        # rule-only axis: merge the damage contributor rows (AP / AD / crit)
        contrib = an.get("contributors") or {}
        rows: list[tuple[float, str, str]] = []
        for a in ("ap_threat", "ad_threat", "crit_threat"):
            for r in contrib.get(a) or []:
                rows.append((float(r.get("score", 0.0)), str(r.get("id", "")), str(r.get("name", ""))))
        rows.sort(key=lambda x: -x[0])
        out: list[str] = []
        seen: set[str] = set()
        for _s, cid, nm in rows:
            key = cid or nm
            if not nm or key in seen:
                continue
            seen.add(key)
            out.append(nm)
            if len(out) >= limit:
                break
        return out
    return []


def _with_champs(text: str, champs: Iterable[str]) -> str:
    """`이유 - 챔피언명` (never leaves a dangling ` - ` when there is no champion)."""
    base = str(text or "").strip()
    names = [str(c).strip() for c in (champs or ()) if str(c).strip()]
    if not names:
        return base
    return f"{base} - {', '.join(names)}"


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
            rules.append(_rule("heal_threat", heal, [3033], "적 치유가 강해요 — 고통스러운 상처", short="치감 필요"))
        if norm["armor_tank"] >= 0.35:
            rules.append(_rule("armor_tank", armor, [3036], "적 방어력이 높아요 — 방어구 관통", short="방어 높음"))
        if norm["hp_tank"] >= 0.35:
            rules.append(_rule("hp_tank", hp, [3153], "적 체력이 높아요 — 현재 체력 비례 피해", short="체력 높음"))
        if norm["ap_threat"] >= 0.35 and ap_share >= 0.55:
            rules.append(_rule("ap_threat", ap, [3156, 3139], "적 AP 위협이 커요 — 마법 방어", take=2, short="AP 높음"))
        if norm["ad_threat"] >= 0.45 or norm["crit_threat"] >= 0.35:
            crit_led = norm["crit_threat"] >= 0.35 and crit >= ad
            rules.append(_rule("ad_threat", max(ad, crit), [6673, 3072], "적 AD·암살 위협이 커요 — 생존", take=2,
                               short=("치명타 높음" if crit_led else "AD 높음"),
                               contrib_axis=("crit_threat" if crit_led else "ad_threat")))
    elif role == "ad_fighter":
        if norm["armor_tank"] >= 0.35:
            rules.append(_rule("armor_tank", armor, [3071, 6694], "적 방어력이 높아요 — 방어력 감소/관통", take=2, short="방어 높음"))
        if norm["hp_tank"] >= 0.35:
            rules.append(_rule("hp_tank", hp, [3153, 6692], "적 체력이 높아요 — 현재 체력 비례 피해", take=2, short="체력 높음"))
        if norm["heal_threat"] >= 0.20:
            rules.append(_rule("heal_threat", heal, [3033], "적 치유가 강해요 — 고통스러운 상처", short="치감 필요"))
        if norm["shield_threat"] >= 0.20:
            rules.append(_rule("shield_threat", shield, [6695], "적 보호막이 강해요 — 보호막 파괴", short="보호막 많음"))
        if norm["ap_threat"] >= 0.35 and ap_share >= 0.55:
            rules.append(_rule("ap_threat", ap, [3156, 3053], "적 AP 위협이 커요 — 마법 방어/생명선", take=2, short="AP 높음"))
        if norm["ad_threat"] >= 0.45 or norm["crit_threat"] >= 0.35:
            crit_led = norm["crit_threat"] >= 0.35 and crit >= ad
            rules.append(_rule("ad_threat", max(ad, crit), [6333], "적 AD 위협이 커요 — 피해 분산",
                               short=("치명타 높음" if crit_led else "AD 높음"),
                               contrib_axis=("crit_threat" if crit_led else "ad_threat")))
    elif role == "ap_mage":
        if norm["hp_tank"] >= 0.35:
            rules.append(_rule("hp_tank", hp, [6653], "적 체력이 높아요 — 최대 체력 비례 피해", short="체력 높음"))
        if norm["mr_stack"] >= 0.35:
            rules.append(_rule("mr_stack", mr, [3135, 3137], "적 마법 저항력이 높아요 — 마법 관통", take=2, short="마저 높음"))
        if norm["heal_threat"] >= 0.20:
            rules.append(_rule("heal_threat", heal, [3165], "적 치유가 강해요 — 치유 감소", short="치감 필요"))
        if norm["ap_threat"] >= 0.35 and ap_share >= 0.55:
            rules.append(_rule("ap_threat", ap, [3102], "적 AP·누커가 많아요 — 주문 방어막", short="AP 높음"))
        if norm["ad_threat"] >= 0.45 or norm["crit_threat"] >= 0.35:
            crit_led = norm["crit_threat"] >= 0.35 and crit >= ad
            rules.append(_rule("ad_threat", max(ad, crit), [3157], "적 AD·암살 위협이 커요 — 존야",
                               short=("치명타 높음" if crit_led else "AD 높음"),
                               contrib_axis=("crit_threat" if crit_led else "ad_threat")))
    elif role == "tank":
        if norm["ap_threat"] >= 0.30:
            rules.append(_rule("ap_threat", ap, [2504, 4401, 3065], "적 AP가 잘 컸어요 — 마법 저항", take=3, short="AP 높음"))
        if norm["ad_threat"] >= 0.30 or norm["crit_threat"] >= 0.35:
            crit_led = norm["crit_threat"] >= 0.35 and crit >= ad
            rules.append(_rule("ad_threat", max(ad, crit), [3143, 3110], "적 AD·치명타가 잘 컸어요 — 방어력", take=2,
                               short=("치명타 높음" if crit_led else "AD 높음"),
                               contrib_axis=("crit_threat" if crit_led else "ad_threat")))
        if norm["heal_threat"] >= 0.20 and (norm["ad_threat"] >= 0.20 or norm["crit_threat"] >= 0.20):
            rules.append(_rule("heal_threat", heal, [3075], "적 치유·AD가 강해요 — 가시 갑옷", short="치감 필요"))
        if norm["ap_threat"] >= 0.25 and norm["ad_threat"] >= 0.25:
            rules.append(_rule("mixed", min(ap, ad), [6665], "적 AP·AD가 섞여 있어요 — 혼합 방어", short="혼합"))
    elif role == "enchanter":
        if norm["heal_threat"] >= 0.20:
            rules.append(_rule("heal_threat", heal, [3165], "적 치유가 강해요 — 치유 감소", short="치감 필요"))
        if norm["ap_threat"] >= 0.35:
            rules.append(_rule("ap_threat", ap, [3222, 3190], "적 AP·군중제어 위협 — 아군 보호", take=2, short="AP 높음"))
        rules.append(_rule("base", 0.0, [3107], "기본 방어·유틸", short="기본 방어·유틸"))
    rules.sort(key=lambda r: -r["score"])
    return rules


def _rule_token(axis: str, an: dict[str, Any]) -> str:
    dmg = str((an.get("dominant") or {}).get("damage") or "")
    if axis == "ap_threat":
        return "AP 우세" if dmg in ("AP 우세", "혼합") else "AP 높음"
    if axis == "ad_threat":
        return "AD 우세" if dmg in ("AD 우세", "혼합") else "AD 높음"
    return {
        "crit_threat": "치명타 높음",
        "hp_tank": "체력 높음",
        "armor_tank": "방어 높음",
        "mr_stack": "마저 높음",
        "heal_threat": "치유 많음",
        "shield_threat": "보호막 많음",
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
            contrib_axis = str(rule.get("contrib_axis") or rule["axis"])
            champs = _axis_champs(an, contrib_axis)
            picked.append({
                "id": iid,
                "name": store.item_name(iid),
                "reason": _with_champs(rule["reason"], champs),
                "short": _with_champs(rule.get("short") or rule["reason"], champs),
                "axis": rule["axis"],
                "contributors": champs,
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
        # a crit-heavy AD threat also deserves the 치명타 높음 token next to AD 우세
        if "치명타 높음" not in tokens and an["dominant"].get("crit") and any(p["axis"] in _DMG_AXES for p in picked):
            tokens.append("치명타 높음")
        for lab in an["labels"]:
            if len(tokens) >= 3:
                break
            if lab not in tokens and (lab in ("치명타 높음", "치유 많음", "보호막 많음") or len(tokens) < 2):
                tokens.append(lab)
        if not tokens:
            tokens = an["labels"][:3] or ["적 조합"]
        names = [p["name"] for p in picked[:2]]
        hint = f"적 위협: {' · '.join(tokens[:3])}  →  {' · '.join(names)}"
        out["summary"] = hint
        out["hint_text"] = hint
    return out
