#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ARAM Mayhem Overlay - 무의존(zero-dependency) 자동 업데이터.

GitHub 공개 저장소(frontend-lee/zeungkal-overlay, main)의 최신 커밋을 확인하고
코드 파일만 안전하게 내려받아 갱신합니다. 표준 라이브러리만 사용하므로
git이나 가상환경(.venv)이 없어도 시스템 Python만 있으면 바로 동작합니다.

- 절대 건드리지 않는 경로(보호): data/, .venv/, .git/, downloads/, dist/, build/,
  settings.json, *.log, *.part, *.new, *.tmp, .last_update_sha
- 지우는 동작은 하지 않습니다. (갱신되는 파일만 원자적으로 교체)
- 오프라인/레이트리밋/HTTP 오류는 경고 한 줄만 남기고 조용히 건너뜁니다.

종료 코드:
    0 = 최신 버전 / 갱신 완료 / 오프라인으로 깔끔히 건너뜀
    2 = 갱신 완료 + requirements.txt가 바뀜 (run.bat이 pip install 재실행)

사용 예:
    python auto_update.py              # 최신이면 그냥 넘어가고, 새 버전이면 코드만 갱신
    python auto_update.py --check      # 업데이트가 있는지만 확인 (파일 수정 안 함)
    python auto_update.py --force      # 같은 커밋이어도 코드 파일을 다시 받아 덮어씀
    python auto_update.py --repo owner/repo --branch main
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_REPO = "frontend-lee/zeungkal-overlay"
DEFAULT_BRANCH = "main"
USER_AGENT = "ARAMMayhemOverlay-Updater/1.0"
TIMEOUT = 8.0

SHA_FILE = ".last_update_sha"
REQUIREMENTS_FILE = "requirements.txt"

ENV_REPO = "ARAM_OVERLAY_REPO"
ENV_BRANCH = "ARAM_OVERLAY_BRANCH"

# 절대 덮어쓰거나 지우지 않는 경로 (소문자 비교)
PROTECTED_TOP_DIRS = frozenset({"data", ".venv", ".git", "downloads", "dist", "build"})
PROTECTED_NAMES = frozenset({"settings.json", ".last_update_sha"})
PROTECTED_SUFFIXES = (".log", ".part", ".new", ".tmp")

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9_./-]+$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_BAT_NAME = "run.bat"


class UpdateError(Exception):
    """업데이트를 계속할 수 없는 상황 (설정 오류, 응답 이상, 압축 손상 등)."""


@dataclass
class UpdateResult:
    updated: list[str] = field(default_factory=list)
    unchanged: int = 0
    skipped_protected: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    requirements_changed: bool = False
    run_bat_updated: bool = False
    run_bat_deferred: bool = False


# ---------------------------------------------------------------------------
# HTTP (표준 라이브러리 urllib만 사용)
# ---------------------------------------------------------------------------
def _http_get(url: str, timeout: float = TIMEOUT) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _validate_repo(repo: str) -> str:
    if not isinstance(repo, str) or not _REPO_RE.match(repo):
        raise UpdateError(f"저장소 이름이 올바르지 않습니다: {repo!r}")
    return repo


def _validate_branch(branch: str) -> str:
    if (
        not isinstance(branch, str)
        or not branch
        or not _BRANCH_RE.match(branch)
        or ".." in branch
        or branch.startswith(("/", "."))
        or branch.endswith("/")
    ):
        raise UpdateError(f"브랜치 이름이 올바르지 않습니다: {branch!r}")
    return branch


def fetch_remote_sha(repo: str = DEFAULT_REPO, branch: str = DEFAULT_BRANCH, timeout: float = TIMEOUT) -> str:
    """GitHub API로 브랜치 최신 커밋 SHA를 읽어옵니다 (로그인 불필요, 공개 저장소)."""
    branch_q = urllib.parse.quote(branch, safe="")
    url = f"https://api.github.com/repos/{repo}/commits/{branch_q}"
    raw = _http_get(url, timeout)
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise UpdateError(f"GitHub 응답을 해석할 수 없습니다: {exc}") from exc
    sha = obj.get("sha") if isinstance(obj, dict) else None
    if not isinstance(sha, str) or not _SHA_RE.match(sha):
        raise UpdateError("GitHub 응답에 커밋 SHA가 없습니다.")
    return sha.lower()


def fetch_zip(repo: str = DEFAULT_REPO, branch: str = DEFAULT_BRANCH, timeout: float = TIMEOUT) -> bytes:
    """codeload에서 브랜치 소스 zip을 메모리로 내려받습니다 (git 없이, 로그인 없이)."""
    branch_q = urllib.parse.quote(branch, safe="/")
    url = f"https://codeload.github.com/{repo}/zip/refs/heads/{branch_q}"
    data = _http_get(url, timeout)
    if not data:
        raise UpdateError("빈 압축 파일을 받았습니다.")
    return data


# ---------------------------------------------------------------------------
# 로컬 파일 도우미
# ---------------------------------------------------------------------------
def _atomic_write(target: Path, data: bytes) -> None:
    """같은 폴더의 임시 파일에 쓴 뒤 os.replace로 원자적 교체."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        last_exc: OSError | None = None
        for attempt in range(3):
            try:
                os.replace(tmp_name, target)
                return
            except PermissionError as exc:  # Windows: 백신/다른 프로세스가 잠깐 잡고 있을 수 있음
                last_exc = exc
                if attempt < 2:
                    time.sleep(0.15 * (attempt + 1))
        raise last_exc if last_exc is not None else PermissionError(f"replace failed: {target}")
    finally:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            pass


def read_last_sha(root: Path) -> str | None:
    try:
        text = (Path(root) / SHA_FILE).read_text(encoding="utf-8").strip().lower()
    except (OSError, UnicodeDecodeError):
        return None
    return text or None


def write_last_sha(root: Path, sha: str) -> None:
    _atomic_write(Path(root) / SHA_FILE, (sha.strip().lower() + "\n").encode("utf-8"))


def _clean_member_name(raw: str) -> str | None:
    """zip 항목 이름을 안전한 상대 경로로 정리. 위험하면 None."""
    if not raw or "\x00" in raw or "\\" in raw:
        return None
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        return None
    parts = raw.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    return "/".join(parts)


def _is_protected(parts: list[str]) -> bool:
    low = [p.lower() for p in parts]
    if low[0] in PROTECTED_TOP_DIRS:
        return True
    name = low[-1]
    if name in PROTECTED_NAMES:
        return True
    if name.endswith(PROTECTED_SUFFIXES):
        return True
    return False


def _top_dirs(repo: str, branch: str) -> frozenset[str]:
    repo_name = repo.split("/", 1)[1]
    return frozenset({f"{repo_name}-{branch}", f"{repo_name}-{branch.replace('/', '-')}"})


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _has_symlink_ancestor(root: Path, target: Path) -> bool:
    try:
        rel = target.relative_to(root)
    except ValueError:
        return True
    cur = root
    for part in rel.parts[:-1]:
        cur = cur / part
        if cur.is_symlink():
            return True
    return target.is_symlink()


# ---------------------------------------------------------------------------
# 적용
# ---------------------------------------------------------------------------
def apply_zip(zip_bytes: bytes, root, repo: str = DEFAULT_REPO, branch: str = DEFAULT_BRANCH) -> UpdateResult:
    """zip(바이트)에서 저장소 최상위 폴더를 벗겨 코드 파일만 안전하게 덮어씁니다.

    - `../` 경로 탈출, 절대 경로, 드라이브 경로, 역슬래시, 심볼릭 링크 항목은 거부
    - 보호 경로(data/, .venv/, .git/, settings.json, *.log 등)는 건너뜀
    - 내용이 같은 파일은 다시 쓰지 않음
    """
    root = Path(root)
    res = UpdateResult()
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as exc:
        raise UpdateError(f"압축 파일이 손상되었습니다: {exc}") from exc

    with zf:
        tops = _top_dirs(repo, branch)
        matched = 0
        entries: list[tuple[str, list[str], zipfile.ZipInfo]] = []
        for info in zf.infolist():
            if info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode not in (0, 0o100000):  # 심볼릭 링크/장치 파일 등 거부
                res.rejected.append(info.filename)
                continue
            cleaned = _clean_member_name(info.filename)
            if cleaned is None:
                res.rejected.append(info.filename)
                continue
            first, _, rest = cleaned.partition("/")
            if first not in tops or not rest:
                res.rejected.append(info.filename)
                continue
            parts = rest.split("/")
            if any(p in ("", ".", "..") for p in parts):
                res.rejected.append(info.filename)
                continue
            matched += 1
            if _is_protected(parts):
                res.skipped_protected.append(rest)
                continue
            entries.append((rest, parts, info))

        if matched == 0:
            raise UpdateError("압축 파일 안에서 저장소 폴더를 찾지 못했습니다.")

        for rel, parts, info in entries:
            target = root.joinpath(*parts)
            if not _is_within(target, root) or _has_symlink_ancestor(root, target):
                res.rejected.append(info.filename)
                continue
            try:
                data = zf.read(info)
            except (zipfile.BadZipFile, OSError, RuntimeError, ValueError) as exc:
                res.errors.append(f"{rel}: {exc}")
                continue
            old: bytes | None = None
            if target.is_file():
                try:
                    old = target.read_bytes()
                except OSError:
                    old = None
            if old == data:
                res.unchanged += 1
                continue

            is_bat = rel.lower() == _BAT_NAME
            if rel.lower() == REQUIREMENTS_FILE.lower():
                # 여기까지 왔다는 건 내용이 달라졌다는 뜻(old == data는 위에서 continue)
                res.requirements_changed = True
            try:
                _atomic_write(target, data)
                res.updated.append(rel)
                if is_bat:
                    res.run_bat_updated = True
                    # 직접 교체에 성공했으면 남아 있던 대기 파일은 정리
                    pending = target.with_name(target.name + ".new")
                    try:
                        if pending.exists():
                            pending.unlink()
                    except OSError:
                        pass
            except OSError as exc:
                if is_bat:
                    # Windows에서 실행 중인 .bat은 교체가 막힐 수 있음 → 안전 사본(run.bat.new)
                    try:
                        _atomic_write(target.with_name(target.name + ".new"), data)
                        res.run_bat_deferred = True
                        continue
                    except OSError:
                        pass
                res.errors.append(f"{rel}: {exc}")
    return res


# ---------------------------------------------------------------------------
# 실행 흐름
# ---------------------------------------------------------------------------
def _short(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    return text if len(text) <= 110 else text[:107] + "..."


def run(
    root=None,
    repo: str | None = None,
    branch: str | None = None,
    force: bool = False,
    check_only: bool = False,
    timeout: float = TIMEOUT,
    out=print,
) -> int:
    root_path = Path(root) if root is not None else Path(__file__).resolve().parent
    repo = repo or os.environ.get(ENV_REPO) or DEFAULT_REPO
    branch = branch or os.environ.get(ENV_BRANCH) or DEFAULT_BRANCH
    try:
        _validate_repo(repo)
        _validate_branch(branch)
    except UpdateError as exc:
        out(f"[자동업데이트] 설정 오류로 건너뜁니다. [{exc}]")
        return 0

    local_sha = read_last_sha(root_path)
    try:
        remote_sha = fetch_remote_sha(repo, branch, timeout)
    except Exception as exc:  # 오프라인/타임아웃/레이트리밋/HTTP 오류
        out(f"[자동업데이트] GitHub 확인 실패 - 오프라인으로 보고 건너뜁니다. [{_short(exc)}]")
        return 0

    short_local = (local_sha or "없음")[:7]
    short_remote = remote_sha[:7]

    if check_only:
        if local_sha == remote_sha:
            out(f"[자동업데이트] 최신 버전입니다. [{short_remote}]")
        else:
            out(f"[자동업데이트] 새 버전이 있습니다: {short_local} -> {short_remote}")
        return 0

    if not force and local_sha == remote_sha:
        out(f"[자동업데이트] 최신 버전입니다. [{short_remote}]")
        return 0

    try:
        zip_bytes = fetch_zip(repo, branch, timeout)
    except Exception as exc:
        out(f"[자동업데이트] 새 버전 다운로드 실패 - 현재 버전으로 계속합니다. [{_short(exc)}]")
        return 0

    try:
        res = apply_zip(zip_bytes, root_path, repo=repo, branch=branch)
    except Exception as exc:
        out(f"[자동업데이트] 업데이트 적용 실패 - 현재 버전으로 계속합니다. [{_short(exc)}]")
        return 0

    if res.errors:
        out(f"[자동업데이트] 일부 파일을 갱신하지 못해 업데이트를 보류합니다. [{' / '.join(res.errors[:3])}]")
        return 0

    try:
        write_last_sha(root_path, remote_sha)
    except OSError as exc:
        out(f"[자동업데이트] .last_update_sha를 저장하지 못했습니다. [{_short(exc)}]")

    if res.updated:
        names = ", ".join(res.updated[:6])
        if len(res.updated) > 6:
            names += f" 외 {len(res.updated) - 6}개"
        out(f"[자동업데이트] 갱신 완료: {names} [{short_local} -> {short_remote}]")
    else:
        out(f"[자동업데이트] 최신 코드와 같습니다. [{short_remote}]")

    if res.run_bat_updated:
        out("[자동업데이트] run.bat도 갱신했습니다. 지금 창은 실행 중이라 다음 실행부터 새 run.bat이 적용됩니다.")
    if res.run_bat_deferred:
        out("[자동업데이트] 실행 중인 run.bat은 바로 바꿀 수 없어 run.bat.new로 저장했습니다. 다음 실행 때 자동 전환됩니다.")
    if res.skipped_protected:
        sample = ", ".join(res.skipped_protected[:3])
        out(f"[자동업데이트] 보호 경로 {len(res.skipped_protected)}개는 건드리지 않았습니다: {sample}")
    if res.rejected:
        out(f"[자동업데이트] 안전하지 않은 항목 {len(res.rejected)}개를 무시했습니다.")
    if res.requirements_changed:
        out("[자동업데이트] requirements.txt가 바뀌었습니다. 패키지를 다시 설치합니다.")
        return 2
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="ARAM Mayhem Overlay 무의존 자동 업데이터 (표준 라이브러리만 사용)",
    )
    parser.add_argument("--check", action="store_true", help="업데이트가 있는지만 확인하고 파일은 바꾸지 않습니다")
    parser.add_argument("--force", action="store_true", help="같은 커밋이어도 코드 파일을 다시 받아 덮어씁니다")
    parser.add_argument("--repo", default=None, help=f"GitHub owner/repo (기본 {DEFAULT_REPO}, 환경변수 {ENV_REPO})")
    parser.add_argument("--branch", default=None, help=f"브랜치 (기본 {DEFAULT_BRANCH}, 환경변수 {ENV_BRANCH})")
    parser.add_argument("--timeout", type=float, default=TIMEOUT, help=f"네트워크 타임아웃 초 (기본 {TIMEOUT})")
    parser.add_argument("--root", default=None, help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    args = build_parser().parse_args(argv)
    try:
        return run(
            root=args.root,
            repo=args.repo,
            branch=args.branch,
            force=args.force,
            check_only=args.check,
            timeout=args.timeout,
        )
    except KeyboardInterrupt:
        return 0
    except Exception as exc:  # 어떤 경우에도 실행을 막지 않는다
        print(f"[자동업데이트] 예상치 못한 오류 - 건너뜁니다. [{_short(exc)}]")
        return 0


if __name__ == "__main__":
    sys.exit(main())
