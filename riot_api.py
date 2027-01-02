# -*- coding: utf-8 -*-
"""Riot local APIs used by the ARAM: Mayhem overlay.

Two official, localhost-only endpoints are used — nothing external and never
any game-memory injection:

1. **Live Client Data API** (`https://127.0.0.1:2999/liveclientdata/allgamedata`)
   Gives the active champion, level, game time, game mode and the list of item
   IDs the player currently owns (so the mini item bar can check off bought
   items).

2. **LCU API** (League Client Update, discovered through the local `lockfile`
   or the running `LeagueClientUx.exe` command line)
   Used to read the current summoner and the champion-select champion, and to
   push ONE item set (`uid = aram-mayhem-overlay`, title starts with
   `[ARAM Mayhem]`) into the in-client shop's item sets. Other user item sets
   are never modified or removed.

The module only needs the Python standard library (`urllib`, `ssl`, `json`,
`subprocess`, `re`).
"""
from __future__ import annotations

import base64
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Optional

LIVE_CLIENT_HOST = "127.0.0.1"
LIVE_CLIENT_PORT = 2999
LIVE_CLIENT_URL = f"https://{LIVE_CLIENT_HOST}:{LIVE_CLIENT_PORT}/liveclientdata/allgamedata"
LIVE_CLIENT_PLAYER_ITEMS_URL = f"https://{LIVE_CLIENT_HOST}:{LIVE_CLIENT_PORT}/liveclientdata/playeritems"

# Our own item set markers (must match engine.ITEM_SET_UID / ITEM_SET_PREFIX).
LCU_ITEM_SET_UID = "aram-mayhem-overlay"
LCU_ITEM_SET_PREFIX = "[ARAM Mayhem]"

_LOOPBACK = ("127.0.0.1", "localhost", "::1")


def _unverified_ssl() -> ssl.SSLContext:
    """Self-signed cert context — ONLY ever used for 127.0.0.1 Riot endpoints."""
    return ssl._create_unverified_context()  # noqa: SLF001 (localhost only)


def _ssl_for(url: str) -> Optional[ssl.SSLContext]:
    if url.startswith("https://"):
        host = url.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0]
        if host not in _LOOPBACK:
            raise ValueError(f"riot_api only talks to localhost, got {host!r}")
        return _unverified_ssl()
    return None


# ---------------------------------------------------------------------------
# Live Client Data API (127.0.0.1:2999)
# ---------------------------------------------------------------------------


def fetch_live_game_raw(url: str = LIVE_CLIENT_URL, timeout: float = 0.8) -> dict[str, Any]:
    """GET the Live Client allgamedata JSON. Raises on connection failure."""
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_for(url)) as resp:
        body = resp.read().decode("utf-8", "ignore")
    return json.loads(body)


def _live_items(player: dict[str, Any]) -> list[int]:
    """Positive, count>0, de-duplicated item IDs held by one player entry."""
    owned: list[int] = []
    for it in player.get("items") or []:
        if not isinstance(it, dict):
            continue
        try:
            iid = int(it.get("itemID", 0) or 0)
            cnt_raw = it.get("count", 1)
            count = int(cnt_raw) if cnt_raw is not None else 1
        except (TypeError, ValueError):
            continue
        if iid > 0 and count > 0 and iid not in owned:
            owned.append(iid)
    return owned


def parse_live_game(data: Any, store: Any = None) -> Optional[dict[str, Any]]:
    """Extract the active player's champion / level / items from allgamedata.

    Also returns raw `enemies` data: every player on the opposing team with
    champion names, level, items and K/D/A + creep score (`scores`). The
    overlay only uses the player's own champion, owned items and game
    start/end detection; enemies are kept as raw Live Client data only (no
    rule-based counter recommendation). When the payload has no team
    information enemies stays empty. If `store` is given, each enemy's
    `champion_key` is resolved against the data store as well.

    Returns None when the payload does not look like a live game.
    """
    if not isinstance(data, dict):
        return None
    ap = data.get("activePlayer") if isinstance(data.get("activePlayer"), dict) else {}
    players = data.get("allPlayers") if isinstance(data.get("allPlayers"), list) else []
    me: Optional[dict[str, Any]] = None

    summoner_name = str(ap.get("summonerName") or "")
    riot_id = str(ap.get("riotId") or "")
    game_name = str(ap.get("riotIdGameName") or (riot_id.split("#")[0] if riot_id else ""))
    if summoner_name:
        for p in players:
            if isinstance(p, dict) and str(p.get("summonerName") or "") == summoner_name:
                me = p
                break
    if me is None and (riot_id or game_name):
        for p in players:
            if not isinstance(p, dict):
                continue
            pid = str(p.get("riotId") or "")
            pgame = str(p.get("riotIdGameName") or "")
            psum = str(p.get("summonerName") or "")
            if (riot_id and pid == riot_id) or (game_name and (pgame == game_name or psum == game_name)):
                me = p
                break
    if me is None:
        for p in players:
            if isinstance(p, dict):
                me = p
                break
    if me is None:
        return None

    champion = str(me.get("championName") or "")
    raw_champion = str(me.get("rawChampionName") or "")
    if not champion and raw_champion:
        champion = raw_champion.split("_")[-1]

    owned = _live_items(me)

    gd = data.get("gameData") if isinstance(data.get("gameData"), dict) else {}
    try:
        game_time = float(gd.get("gameTime") or 0.0)
    except (TypeError, ValueError):
        game_time = 0.0
    try:
        level = int(ap.get("level") or me.get("level") or 0)
    except (TypeError, ValueError):
        level = 0

    my_team = str(gd.get("playerTeam") or me.get("team") or "")
    enemies: list[dict[str, Any]] = []
    if my_team:
        for p in players:
            if not isinstance(p, dict) or p is me:
                continue
            p_team = str(p.get("team") or "")
            if not p_team or p_team == my_team:
                continue
            ecn = str(p.get("championName") or "")
            eraw = str(p.get("rawChampionName") or "")
            if not ecn and eraw:
                ecn = eraw.split("_")[-1]
            ekey = ""
            if store is not None:
                try:
                    ekey = resolve_champion_key(
                        store, champion_name=ecn, raw_champion_name=eraw
                    ) or ""
                except Exception:
                    ekey = ""
            if not ekey:
                ekey = eraw.split("_")[-1] if eraw else ecn
            sc = p.get("scores") if isinstance(p.get("scores"), dict) else {}
            try:
                e_lvl = int(p.get("level") or 0)
            except (TypeError, ValueError):
                e_lvl = 0
            try:
                kills = int(sc.get("kills") or 0)
            except (TypeError, ValueError):
                kills = 0
            try:
                deaths = int(sc.get("deaths") or 0)
            except (TypeError, ValueError):
                deaths = 0
            try:
                assists = int(sc.get("assists") or 0)
            except (TypeError, ValueError):
                assists = 0
            try:
                creep = float(sc.get("creepScore") or 0.0)
            except (TypeError, ValueError):
                creep = 0.0
            enemies.append({
                "champion_name": ecn,
                "raw_champion_name": eraw,
                "champion_key": ekey,
                "level": e_lvl,
                "items": _live_items(p),
                "kills": kills,
                "deaths": deaths,
                "assists": assists,
                "creep_score": creep,
                "team": p_team,
            })

    return {
        "in_game": True,
        "champion_name": champion,
        "raw_champion_name": raw_champion,
        "summoner_name": str(me.get("summonerName") or summoner_name),
        "level": level,
        "game_time": game_time,
        "game_mode": str(gd.get("gameMode") or ""),
        "map_number": gd.get("mapNumber"),
        "team": my_team,
        "owned_item_ids": owned,
        "enemies": enemies,
    }


def fetch_live_game(timeout: float = 0.8, store: Any = None) -> Optional[dict[str, Any]]:
    """Quiet Live Client poll: None when no game is running (never raises)."""
    try:
        raw = fetch_live_game_raw(timeout=timeout)
    except Exception:
        return None
    try:
        return parse_live_game(raw, store=store)
    except Exception:
        return None


def parse_playeritems(data: Any) -> list[int]:
    """Parse the Live Client `/liveclientdata/playeritems` payload.

    The endpoint returns a list of owned item entries (or a dict with an
    `items` list); only positive `itemID`s with `count > 0` are kept and
    duplicates are removed in order.
    """
    if isinstance(data, dict):
        data = data.get("items") or data.get("playerItems") or []
    if not isinstance(data, list):
        return []
    return _live_items({"items": data})


def fetch_live_player_items(summoner_name: str = "", timeout: float = 0.8) -> list[int]:
    """Read the active player's owned item IDs from `/liveclientdata/playeritems`.

    Quiet fallback poll used when only the player's inventory is needed (the
    main path already receives `owned_item_ids` from `parse_live_game`).
    Returns [] when no game is running (never raises).
    """
    url = LIVE_CLIENT_PLAYER_ITEMS_URL
    if summoner_name:
        url += "?summonerName=" + urllib.parse.quote(str(summoner_name), safe="")
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_for(url)) as resp:
            body = resp.read().decode("utf-8", "ignore")
        return parse_playeritems(json.loads(body))
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Champion lookup (matches store.champions by id / key / Korean / English name)
# ---------------------------------------------------------------------------


def _norm_name(s: Any) -> str:
    return re.sub(r"[^0-9a-z\uac00-\ud7a3]", "", str(s or "").lower())


def resolve_champion_key(
    store: Any,
    *,
    champion_name: str = "",
    raw_champion_name: str = "",
    champion_id: Optional[int] = None,
) -> Optional[str]:
    """Map Live Client / champ-select champion info to `store.champions[*]['id']`."""
    champions = list(getattr(store, "champions", []) or [])

    if champion_id:
        try:
            cid = int(champion_id)
        except (TypeError, ValueError):
            cid = 0
        if cid > 0:
            by_key = getattr(store, "champion_by_key", {}) or {}
            c = by_key.get(cid)
            if c:
                return str(c["id"])
            for c in champions:
                try:
                    if int(c.get("key", -1)) == cid:
                        return str(c["id"])
                except (TypeError, ValueError):
                    continue

    candidates = [str(champion_name or "").strip()]
    if raw_champion_name:
        candidates.append(str(raw_champion_name).split("_")[-1].strip())
    for cand in candidates:
        if not cand:
            continue
        low = cand.lower()
        for c in champions:
            if str(c.get("id", "")).lower() == low:
                return str(c["id"])
        for c in champions:
            if str(c.get("name", "")).lower() == low:
                return str(c["id"])
        n = _norm_name(cand)
        for c in champions:
            if _norm_name(c.get("id")) == n or _norm_name(c.get("name")) == n:
                return str(c["id"])
        for c in champions:
            if str(c.get("key", "")) == low:
                return str(c["id"])
    return None


# ---------------------------------------------------------------------------
# LCU lockfile / LeagueClientUx.exe discovery
# ---------------------------------------------------------------------------

_PROCESS_TTL = 20.0
_process_cache: dict[str, Any] = {"t": 0.0, "lines": []}


def parse_lockfile(text: str) -> Optional[dict[str, Any]]:
    """Parse `name:pid:port:password:protocol` lockfile contents."""
    if not text:
        return None
    parts = str(text).strip().split(":", 4)
    if len(parts) < 5:
        return None
    name, pid_s, port_s, password, protocol = parts
    if not port_s.strip().isdigit() or not password:
        return None
    try:
        pid = int(pid_s) if pid_s.strip().isdigit() else 0
    except ValueError:
        pid = 0
    return {
        "name": name.strip() or "LeagueClientUx",
        "pid": pid,
        "port": int(port_s),
        "password": password,
        "protocol": (protocol.strip() or "https"),
    }


def read_lockfile(path: Path | str) -> Optional[dict[str, Any]]:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return None
    info = parse_lockfile(text)
    if info is not None:
        info["path"] = str(path)
    return info


def parse_process_command_line(cmd: str) -> dict[str, Any]:
    """Extract port / password / install directory from LeagueClientUx.exe cmdline."""
    out: dict[str, Any] = {}
    if not cmd:
        return out
    m = re.search(r"--remoting-auth-token=([^\s\"]+)", cmd)
    if m:
        out["password"] = m.group(1)
    m = re.search(r"--app-port=(\d+)", cmd)
    if m:
        out["port"] = int(m.group(1))
    m = re.search(r'"--install-directory=([^"]+)"', cmd) or re.search(r'--install-directory="([^"]+)"', cmd)
    if m:
        out["install_directory"] = (m.group(1) or "").rstrip("\\/")
    else:
        m = re.search(r'--install-directory=([^\s"]+)', cmd)
        if m:
            out["install_directory"] = (m.group(1) or "").rstrip("\\/")
    return out


def _decode_output(data: Any) -> str:
    if isinstance(data, str):
        return data
    if not data:
        return ""
    for enc in ("utf-8", "cp949", "mbcs"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", errors="ignore")


def _run_powershell(command: str, timeout: float = 2.5) -> str:
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            timeout=timeout,
            creationflags=flags,
        )
        return _decode_output(res.stdout).strip()
    except Exception:
        return ""


def _process_command_lines(force: bool = False) -> list[str]:
    """Command line(s) of a running LeagueClientUx.exe (Windows only, cached)."""
    if sys.platform != "win32":
        return []
    now = time.time()
    if not force and now - float(_process_cache.get("t") or 0.0) < _PROCESS_TTL:
        return list(_process_cache.get("lines") or [])
    lines: list[str] = []
    ps = _run_powershell(
        "Get-CimInstance Win32_Process -Filter \"name='LeagueClientUx.exe'\" "
        "| Select-Object -ExpandProperty CommandLine"
    )
    if ps:
        lines = [ln.strip() for ln in ps.splitlines() if ln.strip()]
    if not lines:
        # wmic fallback (older Windows builds without PowerShell CIM)
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            res = subprocess.run(
                ["wmic", "process", "where", "name='LeagueClientUx.exe'", "get", "CommandLine"],
                capture_output=True, timeout=2.5, creationflags=flags,
            )
            out = _decode_output(res.stdout)
            lines = [ln.strip() for ln in out.splitlines() if "LeagueClientUx.exe" in ln]
        except Exception:
            lines = []
    _process_cache["t"] = now
    _process_cache["lines"] = lines
    return lines


def _process_lock_info() -> Optional[dict[str, Any]]:
    for cmd in _process_command_lines():
        parsed = parse_process_command_line(cmd)
        if parsed.get("port") and parsed.get("password"):
            return {
                "name": "LeagueClientUx",
                "pid": 0,
                "port": int(parsed["port"]),
                "password": str(parsed["password"]),
                "protocol": "https",
                "source": "process",
                **({"install_directory": parsed["install_directory"]} if parsed.get("install_directory") else {}),
            }
    return None


def default_install_dirs() -> list[Path]:
    dirs: list[Path] = []
    if sys.platform == "win32":
        drives = []
        for d in (os.environ.get("SystemDrive", "C:"), "C:", "D:", "E:", "F:", "G:"):
            if d and d not in drives:
                drives.append(d)
        for d in drives:
            dirs.append(Path(f"{d}\\Riot Games\\League of Legends"))
        pf = os.environ.get("ProgramFiles")
        if pf:
            dirs.append(Path(pf) / "Riot Games" / "League of Legends")
    return dirs


def find_lockfile() -> Optional[Path]:
    """Locate the League client `lockfile` (env override → process → common paths)."""
    env = os.environ.get("ARAM_MAYHEM_LOCKFILE")
    if env:
        p = Path(env)
        if p.is_file():
            return p
    # running client command line: --install-directory=...
    proc = _process_lock_info()
    if proc and proc.get("install_directory"):
        p = Path(str(proc["install_directory"])) / "lockfile"
        if p.is_file():
            return p
    for d in default_install_dirs():
        p = d / "lockfile"
        if p.is_file():
            return p
    return None


def lockfile_info() -> Optional[dict[str, Any]]:
    """Return `{port, password, protocol, ...}` from the lockfile or the process cmdline."""
    path = find_lockfile()
    if path is not None:
        info = read_lockfile(path)
        if info is not None:
            info.setdefault("source", "lockfile")
            return info
    return _process_lock_info()


# ---------------------------------------------------------------------------
# LCU client
# ---------------------------------------------------------------------------


class LCUClient:
    """Minimal LCU REST client (localhost only, Basic `riot:{password}` auth)."""

    def __init__(self, info: dict[str, Any], timeout: float = 2.0):
        self.info = dict(info)
        self.port = int(info["port"])
        self.password = str(info["password"])
        protocol = str(info.get("protocol") or "https")
        self.base_url = f"{protocol}://127.0.0.1:{self.port}"
        self.timeout = float(timeout)
        token = base64.b64encode(f"riot:{self.password}".encode("utf-8")).decode("ascii")
        self.auth_header = f"Basic {token}"

    # -- low level ---------------------------------------------------------
    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        timeout: Optional[float] = None,
    ) -> tuple[int, Any, str]:
        url = self.base_url + path
        headers = {"Authorization": self.auth_header, "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        status = 0
        raw = b""
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout, context=_ssl_for(url)) as resp:
                status = int(getattr(resp, "status", 200) or 200)
                raw = resp.read() or b""
        except urllib.error.HTTPError as e:  # 4xx/5xx still carries a body
            status = int(e.code)
            try:
                raw = e.read() or b""
            except Exception:
                raw = b""
        except Exception:
            return 0, None, ""
        text = raw.decode("utf-8", "ignore") if raw else ""
        parsed: Any = None
        if text:
            try:
                parsed = json.loads(text)
            except Exception:
                parsed = None
        return status, parsed, text

    # -- endpoints ---------------------------------------------------------
    def get_current_summoner(self) -> Optional[dict[str, Any]]:
        status, data, _ = self.request("GET", "/lol-summoner/v1/current-summoner")
        if status == 200 and isinstance(data, dict):
            return data
        return None

    def get_current_summoner_id(self) -> Optional[Any]:
        s = self.get_current_summoner()
        if not s:
            return None
        sid = s.get("summonerId")
        if sid is None:
            sid = s.get("puuid")
        return sid

    def get_champ_select_champion_id(self) -> Optional[int]:
        status, data, _ = self.request("GET", "/lol-champ-select/v1/session")
        if status != 200 or not isinstance(data, dict):
            return None
        cell = data.get("localPlayerCellId")
        for p in data.get("myTeam") or []:
            if isinstance(p, dict) and p.get("cellId") == cell:
                try:
                    cid = int(p.get("championId") or 0)
                except (TypeError, ValueError):
                    cid = 0
                if cid > 0:
                    return cid
        try:
            cid = int(data.get("championId") or 0)
        except (TypeError, ValueError):
            cid = 0
        return cid or None

    def get_item_sets(self, summoner_id: Any) -> Optional[list[dict[str, Any]]]:
        status, data, _ = self.request("GET", f"/lol-item-sets/v1/item-sets/{summoner_id}/sets")
        if status == 200 and isinstance(data, dict):
            return [s for s in (data.get("itemSets") or []) if isinstance(s, dict)]
        return None

    def push_item_set(self, summoner_id: Any, item_set: dict[str, Any]) -> tuple[bool, str]:
        """Replace ONLY our own item set and PUT the full sets payload back."""
        if not isinstance(item_set, dict) or not item_set.get("blocks"):
            return False, "반영할 아이템 세트가 없습니다"
        path = f"/lol-item-sets/v1/item-sets/{summoner_id}/sets"
        status, data, _ = self.request("GET", path)
        if status != 200 or not isinstance(data, dict):
            return False, f"상점 세트를 읽지 못했습니다 (HTTP {status or '연결 실패'})"
        existing = [s for s in (data.get("itemSets") or []) if isinstance(s, dict)]
        merged = merge_item_sets(existing, item_set)
        body = dict(data)
        body["itemSets"] = merged
        status2, _, _ = self.request("PUT", path, body=body)
        if status2 in (200, 201, 204):
            return True, "LCU 상점 세트 반영됨"
        return False, f"상점 세트 쓰기 실패 (HTTP {status2 or '연결 실패'})"


# ---------------------------------------------------------------------------
# Item set merge (pure — unit-tested)
# ---------------------------------------------------------------------------


def is_our_item_set(
    item_set: Any,
    uid: str = LCU_ITEM_SET_UID,
    prefix: str = LCU_ITEM_SET_PREFIX,
) -> bool:
    if not isinstance(item_set, dict):
        return False
    if item_set.get("uid") == uid:
        return True
    return str(item_set.get("title") or "").startswith(prefix)


def merge_item_sets(
    existing: list[dict[str, Any]],
    new_set: dict[str, Any],
    uid: str = LCU_ITEM_SET_UID,
    prefix: str = LCU_ITEM_SET_PREFIX,
) -> list[dict[str, Any]]:
    """Replace only OUR item set (uid or title prefix); append if absent.

    Every other item set the user has is preserved untouched and in order.
    """
    ours = dict(new_set)
    ours.setdefault("uid", uid)
    out: list[dict[str, Any]] = []
    replaced = False
    for s in existing or []:
        if is_our_item_set(s, uid, prefix):
            if not replaced:
                out.append(ours)
                replaced = True
            # duplicate leftovers of our own set are dropped
        else:
            out.append(s)
    if not replaced:
        out.append(ours)
    return out


def push_item_set_via_lcu(
    item_set: Optional[dict[str, Any]],
    lockfile: Optional[Path | str] = None,
) -> tuple[bool, str]:
    """High-level: discover LCU → summoner id → merge & PUT our item set."""
    if not item_set:
        return False, "반영할 아이템 세트가 없습니다"
    info: Optional[dict[str, Any]] = None
    if lockfile is not None:
        info = read_lockfile(lockfile)
    if info is None:
        info = lockfile_info()
    if not info:
        return False, "LoL 클라이언트를 찾지 못했습니다"
    client = LCUClient(info)
    sid = client.get_current_summoner_id()
    if sid is None:
        return False, "LCU 소환사 정보를 가져오지 못했습니다"
    return client.push_item_set(sid, item_set)


_game_proc_cache: dict[str, Any] = {"t": 0.0, "running": False}
_GAME_PROC_TTL = 1.5


def is_game_process_running(force: bool = False) -> bool:
    """Return True if League of Legends.exe (in-game client) is running.

    On Windows, uses `tasklist /FI "IMAGENAME eq League of Legends.exe" /NH`
    with CREATE_NO_WINDOW and caches the result briefly. On non-Windows hosts
    returns False unless patched in tests.
    """
    if sys.platform != "win32":
        return False
    now = time.time()
    if not force and (now - float(_game_proc_cache.get("t") or 0.0)) < _GAME_PROC_TTL:
        return bool(_game_proc_cache.get("running"))
    running = False
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq League of Legends.exe", "/NH"],
            capture_output=True,
            timeout=2.0,
            creationflags=flags,
        )
        out = _decode_output(res.stdout).lower()
        running = "league of legends.exe" in out
    except Exception:
        running = False
    _game_proc_cache["t"] = now
    _game_proc_cache["running"] = running
    return running

