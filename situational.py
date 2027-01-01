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
