# -*- coding: utf-8 -*-
"""Offline tests for auto_update.py (zero real network calls).

HTTP is mocked by patching auto_update.urllib.request.urlopen; zip archives are
built in memory. No test touches the network or the real project folder.
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import auto_update  # noqa: E402

REPO = "frontend-lee/zeungkal-overlay"
BRANCH = "main"
TOP = "zeungkal-overlay-main"
OLD_SHA = "1" * 40
NEW_SHA = "2" * 40


def make_zip(files: dict, top: str = TOP) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            if isinstance(content, bytes):
                zf.writestr(f"{top}/{name}", content)
            else:
                zf.writestr(f"{top}/{name}", content.encode("utf-8"))
    return buf.getvalue()


def make_raw_zip(entries: list[tuple[str, str]]) -> bytes:
    """entries = [(raw member name, text)] — no prefix rewriting, for evil paths."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in entries:
            zf.writestr(name, text.encode("utf-8"))
    return buf.getvalue()


class FakeResponse:
    def __init__(self, body: bytes):
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeGitHub:
    def __init__(self, sha=NEW_SHA, zip_bytes=b"", api_error=None, zip_error=None):
        self.sha = sha
        self.zip_bytes = zip_bytes
        self.api_error = api_error
        self.zip_error = zip_error
        self.urls: list[str] = []
        self.requests: list = []

    def __call__(self, req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        self.urls.append(url)
        self.requests.append(req)
        if "api.github.com" in url:
            if self.api_error is not None:
                raise self.api_error
            body = json.dumps({"sha": self.sha, "commit": {"message": "test"}}).encode("utf-8")
            return FakeResponse(body)
        if "codeload.github.com" in url:
            if self.zip_error is not None:
                raise self.zip_error
            return FakeResponse(self.zip_bytes)
        raise AssertionError("unexpected url: " + url)


class AutoUpdateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "app"
        self.root.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    # helpers ---------------------------------------------------------------
    def write(self, rel: str, text: str, root: Path | None = None) -> Path:
        p = (root or self.root) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def read(self, rel: str, root: Path | None = None) -> str:
        return ((root or self.root) / rel).read_text(encoding="utf-8")

    def run_update(self, gh: FakeGitHub, **kwargs):
        msgs: list[str] = []
        with mock.patch("auto_update.urllib.request.urlopen", new=gh):
            rc = auto_update.run(root=self.root, out=msgs.append, timeout=1.0, **kwargs)
        return rc, msgs

    # tests -----------------------------------------------------------------
    def test_up_to_date_sha_skips_download(self):
        self.write("engine.py", "old engine")
        self.write(".last_update_sha", NEW_SHA + "\n")
        gh = FakeGitHub(sha=NEW_SHA)
        rc, msgs = self.run_update(gh)
        self.assertEqual(rc, 0)
        self.assertEqual(len(gh.urls), 1, "only the commit API should be called")
        self.assertIn("api.github.com", gh.urls[0])
        self.assertNotIn("codeload", " ".join(gh.urls))
        self.assertEqual(self.read("engine.py"), "old engine")
        self.assertTrue(any("최신" in m for m in msgs))

    def test_new_sha_updates_code_and_sha_file(self):
        self.write("engine.py", "old engine")
        self.write("run.bat", "old bat")
        self.write(".last_update_sha", OLD_SHA + "\n")
        zip_bytes = make_zip({"engine.py": "new engine", "new_mod.py": "print('hi')\n"})
        gh = FakeGitHub(sha=NEW_SHA, zip_bytes=zip_bytes)
        rc, msgs = self.run_update(gh)
        self.assertEqual(rc, 0)
        self.assertEqual(self.read("engine.py"), "new engine")
        self.assertEqual(self.read("new_mod.py"), "print('hi')\n")
        self.assertEqual(self.read("run.bat"), "old bat")
        self.assertEqual(self.read(".last_update_sha").strip(), NEW_SHA)
        self.assertEqual(len(gh.urls), 2)
        self.assertIn(f"/repos/{REPO}/commits/{BRANCH}", gh.urls[0])
        self.assertIn(f"codeload.github.com/{REPO}/zip/refs/heads/{BRANCH}", gh.urls[1])
        # honest User-Agent on every request
        for req in gh.requests:
            self.assertEqual(req.get_header("User-agent"), "ARAMMayhemOverlay-Updater/1.0")
        self.assertTrue(any("갱신 완료" in m for m in msgs))

    def test_protected_paths_never_overwritten_or_created(self):
        protected = {
            "data/mayhem_data.json": "LOCAL DATA",
            "data/settings.json": "DATA SETTINGS",
            ".venv/foo.txt": "VENV",
            ".git/config": "GIT CONFIG",
            "settings.json": "SETTINGS",
            "app.log": "LOG",
            "downloads/file.txt": "DL",
            "dist/app.exe": "DIST",
            "build/obj.txt": "BUILD",
        }
        for rel, text in protected.items():
            self.write(rel, text)
        self.write(".last_update_sha", OLD_SHA + "\n")
        zip_files = dict(protected)
        zip_files.update(
            {
                ".venv/new_evil.py": "x",
                "data/new_file.json": "x",
                "new_dir/app.log": "x",
                ".last_update_sha": "deadbeef" * 5,
                "engine.py": "new engine",
            }
        )
        gh = FakeGitHub(sha=NEW_SHA, zip_bytes=make_zip(zip_files))
        rc, msgs = self.run_update(gh)
        self.assertEqual(rc, 0)
        for rel, text in protected.items():
            self.assertEqual(self.read(rel), text, f"{rel} must not be overwritten")
        self.assertFalse((self.root / ".venv/new_evil.py").exists())
        self.assertFalse((self.root / "data/new_file.json").exists())
        self.assertFalse((self.root / "new_dir/app.log").exists())
        self.assertEqual(self.read("engine.py"), "new engine")
        # .last_update_sha from archive ignored; real remote sha written
        self.assertEqual(self.read(".last_update_sha").strip(), NEW_SHA)
        self.assertTrue(any("보호 경로" in m for m in msgs))

    def test_requirements_change_returns_exit_code_2(self):
        self.write("engine.py", "old")
        self.write("requirements.txt", "PySide6-Essentials>=6.6\n")
        self.write(".last_update_sha", OLD_SHA + "\n")
        zip_bytes = make_zip(
            {
                "engine.py": "new",
                "requirements.txt": "PySide6-Essentials>=6.6\nmss>=9.0\n",
            }
        )
        gh = FakeGitHub(sha=NEW_SHA, zip_bytes=zip_bytes)
        rc, msgs = self.run_update(gh)
        self.assertEqual(rc, 2)
        self.assertIn("mss", self.read("requirements.txt"))
        self.assertEqual(self.read(".last_update_sha").strip(), NEW_SHA)
        self.assertTrue(any("requirements.txt" in m for m in msgs))

    def test_requirements_unchanged_returns_exit_code_0(self):
        self.write("requirements.txt", "PySide6-Essentials>=6.6\n")
        self.write(".last_update_sha", OLD_SHA + "\n")
        zip_bytes = make_zip(
            {
                "engine.py": "new",
                "requirements.txt": "PySide6-Essentials>=6.6\n",
            }
        )
        gh = FakeGitHub(sha=NEW_SHA, zip_bytes=zip_bytes)
        rc, msgs = self.run_update(gh)
        self.assertEqual(rc, 0)
        self.assertEqual(self.read("engine.py"), "new")
        self.assertFalse(any("requirements.txt가 바뀌" in m for m in msgs))

    def test_offline_api_error_returns_0_without_modifying_files(self):
        self.write("engine.py", "old")
        gh = FakeGitHub(api_error=urllib.error.URLError("offline"))
        rc, msgs = self.run_update(gh)
        self.assertEqual(rc, 0)
        self.assertEqual(self.read("engine.py"), "old")
        self.assertFalse((self.root / ".last_update_sha").exists())
        self.assertEqual(len(gh.urls), 1)
        self.assertTrue(any("오프라인" in m for m in msgs))

    def test_http_rate_limit_error_returns_0(self):
        self.write("engine.py", "old")
        self.write(".last_update_sha", OLD_SHA + "\n")
        err = urllib.error.HTTPError(
            "https://api.github.com/x", 403, "rate limit exceeded", {}, io.BytesIO(b"{}")
        )
        gh = FakeGitHub(api_error=err)
        rc, msgs = self.run_update(gh)
        self.assertEqual(rc, 0)
        self.assertEqual(self.read("engine.py"), "old")
        self.assertEqual(self.read(".last_update_sha").strip(), OLD_SHA)

    def test_zip_download_failure_returns_0(self):
        self.write("engine.py", "old")
        self.write(".last_update_sha", OLD_SHA + "\n")
        gh = FakeGitHub(sha=NEW_SHA, zip_error=urllib.error.URLError("timeout"))
        rc, msgs = self.run_update(gh)
        self.assertEqual(rc, 0)
        self.assertEqual(self.read("engine.py"), "old")
        self.assertEqual(self.read(".last_update_sha").strip(), OLD_SHA)

    def test_path_traversal_entries_are_rejected(self):
        # root is nested one level under tmp so "../evil" would land in tmp
        self.write("engine.py", "old")
        evil_zip = make_raw_zip(
            [
                (f"{TOP}/engine.py", "new engine"),
                ("../evil.txt", "pwned"),
                (f"{TOP}/../../evil2.txt", "pwned"),
                ("/abs_evil.txt", "pwned"),
                (f"{TOP}/sub/../../../evil3.txt", "pwned"),
                ("C:/evil4.txt", "pwned"),
                (f"{TOP}\\..\\evil5.txt", "pwned"),
            ]
        )
        gh = FakeGitHub(sha=NEW_SHA, zip_bytes=evil_zip)
        rc, msgs = self.run_update(gh)
        self.assertEqual(rc, 0)
        self.assertEqual(self.read("engine.py"), "new engine")
        for spot in (self.tmp, self.root, Path("/")):
            for name in ("evil.txt", "evil2.txt", "evil3.txt", "evil4.txt", "evil5.txt", "abs_evil.txt"):
                self.assertFalse((spot / name).exists(), f"{spot / name} should not exist")
        self.assertTrue(any("안전하지 않은 항목" in m for m in msgs))

    def test_force_reapplies_same_sha(self):
        self.write("engine.py", "stale local edit")
        self.write(".last_update_sha", NEW_SHA + "\n")
        zip_bytes = make_zip({"engine.py": "new engine"})
        gh = FakeGitHub(sha=NEW_SHA, zip_bytes=zip_bytes)
        rc, _ = self.run_update(gh)
        self.assertEqual(rc, 0)
        self.assertEqual(self.read("engine.py"), "stale local edit")  # skipped, up-to-date

        gh2 = FakeGitHub(sha=NEW_SHA, zip_bytes=zip_bytes)
        rc, msgs = self.run_update(gh2, force=True)
        self.assertEqual(rc, 0)
        self.assertEqual(self.read("engine.py"), "new engine")
        self.assertEqual(len(gh2.urls), 2)

    def test_check_only_never_modifies_files(self):
        self.write("engine.py", "old")
        self.write(".last_update_sha", OLD_SHA + "\n")
        gh = FakeGitHub(sha=NEW_SHA, zip_bytes=make_zip({"engine.py": "new"}))
        rc, msgs = self.run_update(gh, check_only=True)
        self.assertEqual(rc, 0)
        self.assertEqual(self.read("engine.py"), "old")
        self.assertEqual(self.read(".last_update_sha").strip(), OLD_SHA)
        self.assertEqual(len(gh.urls), 1)
        self.assertTrue(any("새 버전" in m for m in msgs))

    def test_corrupt_zip_returns_0_without_changes(self):
        self.write("engine.py", "old")
        self.write(".last_update_sha", OLD_SHA + "\n")
        gh = FakeGitHub(sha=NEW_SHA, zip_bytes=b"this is not a zip file")
        rc, msgs = self.run_update(gh)
        self.assertEqual(rc, 0)
        self.assertEqual(self.read("engine.py"), "old")
        self.assertEqual(self.read(".last_update_sha").strip(), OLD_SHA)

    def test_bad_repo_name_returns_0_without_network(self):
        self.write("engine.py", "old")
        gh = FakeGitHub(sha=NEW_SHA)
        rc, msgs = self.run_update(gh, repo="bad repo/../x")
        self.assertEqual(rc, 0)
        self.assertEqual(gh.urls, [])
        self.assertEqual(self.read("engine.py"), "old")

    def test_run_bat_updated_with_note(self):
        self.write("run.bat", "old bat\r\n")
        self.write(".last_update_sha", OLD_SHA + "\n")
        zip_bytes = make_zip({"run.bat": "new bat\r\n", "engine.py": "new"})
        gh = FakeGitHub(sha=NEW_SHA, zip_bytes=zip_bytes)
        rc, msgs = self.run_update(gh)
        self.assertEqual(rc, 0)
        self.assertEqual((self.root / "run.bat").read_bytes(), b"new bat\r\n")
        self.assertTrue(any("run.bat도 갱신" in m for m in msgs))

    def test_run_bat_locked_falls_back_to_run_bat_new(self):
        self.write("run.bat", "old bat\r\n")
        self.write("engine.py", "old")
        self.write(".last_update_sha", OLD_SHA + "\n")
        zip_bytes = make_zip({"run.bat": "new bat\r\n", "engine.py": "new"})
        gh = FakeGitHub(sha=NEW_SHA, zip_bytes=zip_bytes)
        real_write = auto_update._atomic_write

        def fake_write(target, data):
            if Path(target).name.lower() == "run.bat":
                raise PermissionError("running batch file is locked")
            return real_write(target, data)

        msgs: list[str] = []
        with mock.patch("auto_update.urllib.request.urlopen", new=gh), mock.patch.object(
            auto_update, "_atomic_write", side_effect=fake_write
        ):
            rc = auto_update.run(root=self.root, out=msgs.append, timeout=1.0)
        self.assertEqual(rc, 0)
        self.assertEqual((self.root / "run.bat").read_bytes(), b"old bat\r\n")
        self.assertEqual((self.root / "run.bat.new").read_bytes(), b"new bat\r\n")
        self.assertEqual(self.read("engine.py"), "new")
        self.assertEqual(self.read(".last_update_sha").strip(), NEW_SHA)
        self.assertTrue(any("run.bat.new" in m for m in msgs))

    def test_apply_zip_reports_unchanged_and_skipped(self):
        self.write("engine.py", "same")
        self.write("data/keep.json", "keep")
        zip_bytes = make_zip(
            {
                "engine.py": "same",
                "data/keep.json": "changed",
                "fresh.py": "fresh",
            }
        )
        res = auto_update.apply_zip(zip_bytes, self.root, repo=REPO, branch=BRANCH)
        self.assertEqual(res.errors, [])
        self.assertEqual(res.updated, ["fresh.py"])
        self.assertEqual(res.unchanged, 1)
        self.assertEqual(res.skipped_protected, ["data/keep.json"])
        self.assertEqual(res.rejected, [])


if __name__ == "__main__":
    unittest.main()
