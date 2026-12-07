import json
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir))
os.environ.setdefault("AGENTIC_SPEND_DATA_DIR", tempfile.mkdtemp(prefix="agentic-spend-test-"))

import app_version  # noqa: E402
import data_dir  # noqa: E402

CELLAR_188 = "/opt/homebrew/Cellar/agentic-spend/1.8.8/libexec/server.py"
CELLAR_189 = "/opt/homebrew/Cellar/agentic-spend/1.8.9/libexec/server.py"
CLONE = "/Users/someone/code/agentic-spend/server.py"
REL_189 = {
    "tag": "1.8.9",
    "publishedAt": "2026-11-30T10:57:00Z",
    "htmlUrl": "https://github.com/tjorourke/agentic-spend/releases/tag/v1.8.9",
    "name": "Agentic Spend 1.8.9",
}
REL_188 = {
    "tag": "1.8.8",
    "publishedAt": "2026-11-30T10:40:00Z",
    "htmlUrl": "https://github.com/tjorourke/agentic-spend/releases/tag/v1.8.8",
    "name": "Agentic Spend 1.8.8",
}
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def brew_present(_name=None):
    return "/opt/homebrew/bin/brew"


def brew_missing(_name=None):
    return None


class ParseVersionTests(unittest.TestCase):
    def test_strips_v_and_compares(self):
        self.assertEqual(app_version.parse_version("v1.8.9"), (1, 8, 9))
        self.assertEqual(app_version.parse_version("1.8.8"), (1, 8, 8))
        self.assertTrue(app_version.is_newer("1.8.9", "1.8.8"))
        self.assertFalse(app_version.is_newer("1.8.8", "1.8.8"))
        self.assertFalse(app_version.is_newer("1.8.7", "1.8.8"))


class InstalledTests(unittest.TestCase):
    def test_cellar_path_is_homebrew_and_upgradeable(self):
        info = app_version.installed(script_path=CELLAR_188, which=brew_present)
        self.assertEqual(info["version"], "1.8.8")
        self.assertEqual(info["source"], "homebrew")
        self.assertTrue(info["upgradeable"])
        self.assertIsNone(info["upgradeDisabledReason"])

    def test_cellar_without_brew_is_not_upgradeable(self):
        info = app_version.installed(script_path=CELLAR_188, which=brew_missing)
        self.assertEqual(info["source"], "homebrew")
        self.assertFalse(info["upgradeable"])
        self.assertIn("Homebrew isn't installed", info["upgradeDisabledReason"])

    def test_clone_is_not_upgradeable(self):
        info = app_version.installed(script_path=CLONE, which=brew_present)
        self.assertEqual(info["version"], "1.8.18")
        self.assertEqual(info["source"], "clone")
        self.assertFalse(info["upgradeable"])
        self.assertIn("isn't from Homebrew", info["upgradeDisabledReason"])


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="agentic-spend-update-")
        self.cache = os.path.join(self.folder, "update-check.json")

    def test_newer_release(self):
        out = app_version.check(
            now=NOW,
            fetch=lambda: [REL_189, REL_188],
            cache_path=self.cache,
            script_path=CELLAR_188,
            which=brew_present,
        )
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["installed"], "1.8.8")
        self.assertEqual(out["installedPublishedAt"], REL_188["publishedAt"])
        self.assertEqual(out["latest"], "1.8.9")
        self.assertTrue(out["newer"])
        self.assertTrue(out["upgradeable"])
        self.assertIsNone(out.get("error"))
        self.assertTrue(os.path.exists(self.cache))

    def test_same_release_is_up_to_date(self):
        out = app_version.check(
            now=NOW,
            fetch=lambda: [REL_188],
            cache_path=self.cache,
            script_path=CELLAR_188,
            which=brew_present,
        )
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["latest"], "1.8.8")
        self.assertFalse(out["newer"])
        self.assertNotIn("error", out)

    def test_offline_with_no_cache_is_couldnt_check(self):
        def fail():
            raise urllib.error.URLError("offline")

        out = app_version.check(
            now=NOW,
            fetch=fail,
            cache_path=self.cache,
            script_path=CELLAR_188,
            which=brew_present,
        )
        self.assertEqual(out["status"], "couldn't check")
        self.assertEqual(out["installed"], "1.8.8")
        self.assertFalse(out["newer"])
        self.assertIsNone(out["latest"])
        self.assertNotIn("error", out)

    def test_uses_fresh_cache_and_does_not_fetch(self):
        app_version._write_cache(
            {"checkedAt": "2026-11-30T11:30:00Z", "releases": [REL_189, REL_188]},
            self.cache,
        )
        calls = []

        def fetch():
            calls.append(1)
            raise AssertionError("should not fetch")

        out = app_version.check(
            now=NOW,
            fetch=fetch,
            cache_path=self.cache,
            script_path=CELLAR_188,
            which=brew_present,
        )
        self.assertEqual(calls, [])
        self.assertEqual(out["status"], "ok")
        self.assertTrue(out["newer"])

    def test_expired_cache_is_not_used_when_offline(self):
        app_version._write_cache(
            {"checkedAt": "2026-11-28T11:30:00Z", "releases": [REL_189, REL_188]},
            self.cache,
        )

        def fail():
            raise urllib.error.URLError("offline")

        out = app_version.check(
            now=NOW,
            fetch=fail,
            cache_path=self.cache,
            script_path=CELLAR_188,
            which=brew_present,
        )
        self.assertEqual(out["status"], "couldn't check")
        self.assertFalse(out["newer"])
        self.assertIsNone(out["latest"])


class UpgradeTests(unittest.TestCase):
    def test_clone_is_refused_without_running_brew(self):
        calls = []

        def run(args, **kw):
            calls.append(args)
            raise AssertionError("brew should not run")

        out = app_version.upgrade(run=run, which=brew_present, script_path=CLONE)
        self.assertFalse(out["ok"])
        self.assertFalse(out["restart"])
        self.assertIn("isn't from Homebrew", out["reason"])
        self.assertEqual(calls, [])

    def test_brew_failure_keeps_the_old_server(self):
        def run(args, **kw):
            class R:
                returncode = 1
                stdout = ""
                stderr = "Error: failed to upgrade\nmore brew noise\n"
            return R()

        out = app_version.upgrade(run=run, which=brew_present, script_path=CELLAR_188, sys_name="macos")
        self.assertFalse(out["ok"])
        self.assertFalse(out["restart"])
        self.assertEqual(out["reason"], "Upgrade didn't finish.")
        self.assertIn("failed to upgrade", out["outputTail"])
        self.assertEqual(out["installed"], "1.8.8")

    def test_successful_formula_upgrade_asks_for_restart(self):
        def run(args, **kw):
            class R:
                returncode = 0
                stdout = "Upgrading agentic-spend\n"
                stderr = ""
            if args[1] == "--prefix":
                R.stdout = "/opt/homebrew/opt/agentic-spend\n"
            return R()

        out = app_version.upgrade(run=run, which=brew_present, script_path=CELLAR_188, sys_name="linux")
        self.assertTrue(out["ok"])
        self.assertTrue(out["restart"])


if __name__ == "__main__":
    unittest.main()
