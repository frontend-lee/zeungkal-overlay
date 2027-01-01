#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Polite one-time data sync for the ARAM: Mayhem local overlay.

Fetches the public pick-page data from https://onnj.gg/aram-mayhem/pick once
per patch (a single page request, one small script chunk for the augment
sprite order, and two small sprite images), parses it and stores a local
cache in `data/`:

    data/mayhem_data.json   champions / augments / synergy / item names
    data/augments.webp      augment icon sprite sheet (14 columns x 96px)
    data/skills.webp        champion ability sprite sheet
    data/meta.json          version, timestamp, counts

Policy (ONNJ Terms of Service, Section 5):
  * personal, non-commercial use only
  * no automated bulk requests -- this script makes at most 5 requests per run
  * once cached, the script does NOT touch the network again unless you pass
    `--force` (do that only when a new patch drops)

Usage:
    python sync_data.py            # sync once (skips if cache exists)
    python sync_data.py --force    # re-download for a new patch
    python sync_data.py --status   # show cached info without any request
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
import time
from pathlib import Path
from urllib.error import URLError, HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
DEFAULT_DATA_DIR = ROOT / "data"

BASE_URL = "https://onnj.gg"
PAGE_URL = BASE_URL + "/aram-mayhem/pick"
SPRITE_AUGMENTS_URL = BASE_URL + "/mayhem/augments.webp"
SPRITE_SKILLS_URL = BASE_URL + "/mayhem/skills.webp"

# Descriptive, honest User-Agent for a single personal local tool.
# (Never uses any assistant/product brand name.)
USER_AGENT = "ARAMMayhemOverlay/1.0 (personal local overlay; one-time data sync per patch)"

HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.7",
}

REQUEST_TIMEOUT = 60
# small pause between requests to be gentle with the server
PAUSE_SECONDS = 0.7


class SyncError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

_FLIGHT_PUSH_RE = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)')


def extract_flight(html: str) -> str:
    """Join all Next.js RSC flight text chunks embedded in the HTML page."""
    parts = []
    for m in _FLIGHT_PUSH_RE.finditer(html):
        raw = m.group(1)
        try:
            parts.append(json.loads('"' + raw + '"'))
        except json.JSONDecodeError:
            # Some chunks may contain JS-only escapes; decode the common ones.
            parts.append(raw.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\"))
    return "".join(parts)


def parse_pick_payload(html: str) -> dict:
    """Extract {champions, augments, synergy, itemNames, version, ...} from the page."""
    flight = extract_flight(html)
    if not flight:
        raise SyncError("RSC flight payload를 찾지 못했어요 (페이지 구조가 바뀌었을 수 있어요).")
    idx = flight.find('{"champions":[')
    if idx < 0:
        raise SyncError("증강 데이터(champions)를 페이지에서 찾지 못했어요.")
    try:
        obj, _end = json.JSONDecoder().raw_decode(flight, idx)
    except json.JSONDecodeError as e:
        raise SyncError(f"데이터 JSON 파싱 실패: {e}")
    for key in ("champions", "augments", "synergy", "itemNames", "version"):
        if key not in obj:
            raise SyncError(f"데이터에 '{key}' 항목이 없어요.")
    if len(obj["champions"]) < 50:
        raise SyncError(f"챔피언 수가 비정상적으로 적어요: {len(obj['champions'])}")
    if len(obj["augments"]) < 50:
        raise SyncError(f"증강 수가 비정상적으로 적어요: {len(obj['augments'])}")
    for key in ("champions", "augments", "synergy", "itemNames"):
        _normalize_rsc(obj[key])
    return obj


def _normalize_rsc(obj):
    """React flight encodes negative zero as the string "$-0" -- turn it back into a number."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if v == "$-0":
                obj[k] = -0.0
            else:
                _normalize_rsc(v)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            if v == "$-0":
                obj[i] = -0.0
            else:
                _normalize_rsc(v)
    return obj


_SCRIPT_SRC_RE = re.compile(r'"src":"(/_next/static/immutable/chunks/[A-Za-z0-9_.\-]+\.js)"')
_ANY_CHUNK_RE = re.compile(r'"(/_next/static/immutable/chunks/[A-Za-z0-9_.\-]+\.js)"')
_SPRITE_ICONS_RE = re.compile(r"90774,\(e,[a-z],a\)=>\{[a-z]\.exports=(\[[^\]]*\])")


def extract_page_scripts(flight: str, html: str) -> list[str]:
    """Chunk URLs loaded by the page (script-0..2 in the flight payload)."""
    urls = []
    for m in _SCRIPT_SRC_RE.finditer(flight):
        if m.group(1) not in urls:
            urls.append(m.group(1))
    if not urls:
        for m in _ANY_CHUNK_RE.finditer(html):
            if m.group(1) not in urls:
                urls.append(m.group(1))
    return urls


def extract_sprite_icons(js_text: str) -> list[str] | None:
    """Augment icon file names in sprite-sheet cell order (module 90774)."""
    m = _SPRITE_ICONS_RE.search(js_text)
    if not m:
        return None
    try:
        arr = json.loads(m.group(1))
    except json.JSONDecodeError:
        return None
    if not isinstance(arr, list) or not all(isinstance(x, str) for x in arr):
        return None
    return arr


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


def http_get(url: str, timeout: int = REQUEST_TIMEOUT) -> bytes:
    req = Request(url, headers=HEADERS)
    try:
        with urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status != 200:
                raise SyncError(f"HTTP {status}: {url}")
            return resp.read()
    except HTTPError as e:
        raise SyncError(f"HTTP {e.code}: {url}")
    except URLError as e:
        raise SyncError(f"네트워크 연결 실패: {e.reason}")
    except TimeoutError:
        raise SyncError(f"요청 시간 초과: {url}")


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------


def _read_meta(data_dir: Path) -> dict:
    meta_path = data_dir / "meta.json"
    if meta_path.exists():
        try:
            return json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _cached_ok(data_dir: Path) -> bool:
    return (data_dir / "mayhem_data.json").exists() and (data_dir / "augments.webp").exists()


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)


def _write_json_atomic(path: Path, obj: dict) -> None:
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    _write_atomic(path, text.encode("utf-8"))


def sync(data_dir: Path, force: bool = False, timeout: int = REQUEST_TIMEOUT, log=print) -> int:
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    data_file = data_dir / "mayhem_data.json"
    meta_file = data_dir / "meta.json"
    aug_sprite_file = data_dir / "augments.webp"
    skill_sprite_file = data_dir / "skills.webp"

    if not force and _cached_ok(data_dir):
        meta = _read_meta(data_dir)
        log(
            "[sync] 이미 저장된 데이터를 사용합니다 "
            f"(패치 {meta.get('version', '?')}, 동기화 {meta.get('synced_at', '?')}, "
            f"챔피언 {meta.get('champion_count', '?')}, 증강 {meta.get('augment_count', '?')})."
        )
        log("[sync] 새 패치가 나왔을 때만 `python sync_data.py --force` 로 다시 받으세요. (요청 없음)")
        return 0

    log(f"[sync] 페이지 요청: {PAGE_URL}")
    html_bytes = http_get(PAGE_URL, timeout)
    html = html_bytes.decode("utf-8", errors="replace")
    log(f"[sync] 페이지 수신: {len(html_bytes) / 1024:.0f} KB")

    payload = parse_pick_payload(html)
    flight = extract_flight(html)
    log(
        f"[sync] 데이터 파싱 완료: 버전 {payload['version']}, "
        f"챔피언 {len(payload['champions'])}, 증강 {len(payload['augments'])}, "
        f"시너지 {len(payload['synergy'])}, 아이템 이름 {len(payload['itemNames'])}"
    )

    # --- sprite icon order (needed to map sprite cells -> augment ids) ------
    old_raw = {}
    if data_file.exists():
        try:
            old_raw = json.loads(data_file.read_text(encoding="utf-8"))
        except Exception:
            old_raw = {}
    sprite_icons = old_raw.get("sprite_icons") if isinstance(old_raw, dict) else None

    scripts = extract_page_scripts(flight, html)
    log(f"[sync] 페이지 스크립트 {len(scripts)}개 중 아이콘 목록을 찾습니다…")
    for rel in scripts[:3]:
        time.sleep(PAUSE_SECONDS)
        url = BASE_URL + rel
        log(f"[sync] 요청: {url}")
        try:
            js = http_get(url, timeout).decode("utf-8", errors="replace")
        except SyncError as e:
            log(f"[sync] 건너뜀: {e}")
            continue
        found = extract_sprite_icons(js)
        if found:
            sprite_icons = found
            log(f"[sync] 스프라이트 아이콘 순서 {len(sprite_icons)}개 확보")
            break
    if not sprite_icons:
        log("[sync] 경고: 스프라이트 아이콘 순서를 새로 얻지 못해 기존 값을 유지합니다 (없으면 아이콘 인식만 제한).")

    # --- sprite images ------------------------------------------------------
    time.sleep(PAUSE_SECONDS)
    log(f"[sync] 요청: {SPRITE_AUGMENTS_URL}")
    aug_bytes = http_get(SPRITE_AUGMENTS_URL, timeout)
    if len(aug_bytes) < 1000 or b"WEBP" not in aug_bytes[:16]:
        raise SyncError("augments.webp 응답이 올바른 WEBP 이미지가 아니에요.")
    time.sleep(PAUSE_SECONDS)
    log(f"[sync] 요청: {SPRITE_SKILLS_URL}")
    try:
        skill_bytes = http_get(SPRITE_SKILLS_URL, timeout)
        if len(skill_bytes) < 1000:
            skill_bytes = None
    except SyncError as e:
        log(f"[sync] skills.webp 건너뜀: {e}")
        skill_bytes = None

    # --- save ---------------------------------------------------------------
    now = _dt.datetime.now(_dt.timezone.utc).astimezone().isoformat(timespec="seconds")
    data = {
        "source": PAGE_URL,
        "version": str(payload["version"]),
        "synced_at": now,
        "champions": payload["champions"],
        "augments": payload["augments"],
        "synergy": payload["synergy"],
        "itemNames": payload["itemNames"],
        "sprite_icons": sprite_icons or [],
    }
    _write_json_atomic(data_file, data)
    _write_atomic(aug_sprite_file, aug_bytes)
    if skill_bytes:
        _write_atomic(skill_sprite_file, skill_bytes)

    listed = [a for a in payload["augments"] if not a.get("unlisted")]
    meta = {
        "version": data["version"],
        "synced_at": now,
        "source": PAGE_URL,
        "champion_count": len(payload["champions"]),
        "augment_count": len(payload["augments"]),
        "listed_augment_count": len(listed),
        "synergy_count": len(payload["synergy"]),
        "item_count": len(payload["itemNames"]),
        "sprite_icon_count": len(data["sprite_icons"]),
        "files": {
            "mayhem_data.json": data_file.stat().st_size,
            "augments.webp": aug_sprite_file.stat().st_size,
            "skills.webp": skill_sprite_file.stat().st_size if skill_sprite_file.exists() else 0,
        },
    }
    _write_atomic(meta_file, json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))

    log("[sync] 저장 완료:")
    log(f"       {data_file} ({meta['files']['mayhem_data.json'] / 1024:.0f} KB)")
    log(f"       {aug_sprite_file} ({meta['files']['augments.webp'] / 1024:.0f} KB)")
    if skill_sprite_file.exists():
        log(f"       {skill_sprite_file} ({meta['files']['skills.webp'] / 1024:.0f} KB)")
    log(f"       {meta_file}")
    return 0


def status(data_dir: Path, log=print) -> int:
    data_dir = Path(data_dir)
    meta = _read_meta(data_dir)
    if not _cached_ok(data_dir) or not meta:
        log("[sync] 캐시된 데이터가 없습니다. `python sync_data.py` 로 한 번 받아 주세요.")
        return 1
    log(f"패치      : {meta.get('version')}")
    log(f"동기화    : {meta.get('synced_at')}")
    log(f"챔피언    : {meta.get('champion_count')}")
    log(f"증강      : {meta.get('augment_count')} (공개 {meta.get('listed_augment_count')})")
    log(f"시너지    : {meta.get('synergy_count')}")
    log(f"아이템    : {meta.get('item_count')}")
    log(f"아이콘 셀 : {meta.get('sprite_icon_count')}")
    log(f"폴더      : {data_dir}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="ARAM: Mayhem overlay 데이터 1회 동기화")
    p.add_argument("--force", action="store_true", help="캐시가 있어도 새로 받기 (새 패치 때만)")
    p.add_argument("--status", action="store_true", help="캐시 상태만 출력 (네트워크 요청 없음)")
    p.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR), help="데이터 저장 폴더")
    p.add_argument("--timeout", type=int, default=REQUEST_TIMEOUT, help="요청 제한 시간(초)")
    args = p.parse_args(argv)

    data_dir = Path(args.data_dir)
    try:
        if args.status:
            return status(data_dir)
        return sync(data_dir, force=args.force, timeout=args.timeout)
    except SyncError as e:
        print(f"[sync] 실패: {e}", file=sys.stderr)
        if _cached_ok(data_dir):
            print("[sync] 기존 캐시는 그대로 유지됩니다.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
