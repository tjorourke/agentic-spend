import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir))
os.environ.setdefault("AGENTIC_SPEND_DATA_DIR", tempfile.mkdtemp(prefix="agentic-spend-test-"))

import account_usage  # noqa: E402
import data_dir  # noqa: E402
import notify  # noqa: E402
import payers  # noqa: E402
import server  # noqa: E402


class PayerTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.p = mock.patch.object(data_dir, "DATA_DIR", self.d)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        shutil.rmtree(self.d)

    def test_missing_or_bad_file_is_empty(self):
        self.assertEqual(payers.load(), {})
        with open(payers.path(), "w") as f:
            f.write("not json")
        self.assertEqual(payers.load(), {})
        with open(payers.path(), "w") as f:
            json.dump({"_readme": "x", "a": "me", "b": "boss", "c d": "me", "e": "company"}, f)
        self.assertEqual(payers.load(), {"a": "me", "e": "company"})

    def test_validate_and_merge(self):
        ch = payers.validate_body({"u1": "me", "opencode:gw": "company", "codex": "", "x": "unlabelled", "y": None})
        self.assertEqual(ch, {"u1": "me", "opencode:gw": "company", "codex": None, "x": None, "y": None})
        self.assertEqual(payers.merged({"codex": "me", "z": "company"}, ch),
                         {"u1": "me", "opencode:gw": "company", "z": "company"})
        for bad in ({"u1": "boss"}, {"../x": "me"}, {"": "me"}, ["u1"], {"a b": "me"}):
            with self.assertRaises(ValueError, msg=bad):
                payers.validate_body(bad)

    def test_resolve_most_specific_first(self):
        pm = {"u1": "company", "claude": "me", "grok": "me"}
        self.assertEqual(payers.resolve(pm, ["u1", "claude"]), "company")
        self.assertEqual(payers.resolve(pm, ["u2", "claude"]), "me")
        self.assertEqual(payers.resolve(pm, ["grok-cli", "grok-cli", "grok"]), "me")
        self.assertEqual(payers.resolve(pm, ["codex"]), "unlabelled")
        self.assertEqual(payers.resolve({}, []), "unlabelled")

    def test_example_file_is_valid(self):
        ex = os.path.join(os.path.dirname(__file__), os.pardir, "payers.json.example")
        loaded = payers.load(ex)
        self.assertTrue(loaded)
        self.assertTrue(all(v in payers.VALUES for v in loaded.values()))


class SettingsPayerTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        p = lambda n: os.path.join(self.d, n)
        self.patches = [
            mock.patch.object(data_dir, "DATA_DIR", self.d),
            mock.patch.object(account_usage, "LABELS_PATH", p("account-labels.json")),
            mock.patch.object(account_usage, "PLANS_PATH", p("plans.json")),
            mock.patch.object(notify, "SETTINGS_PATH", p("notifications.json")),
        ]
        for x in self.patches:
            x.start()

    def tearDown(self):
        for x in self.patches:
            x.stop()
        shutil.rmtree(self.d)

    def test_payers_section_saves(self):
        r = server.apply_settings({"payers": {"u-work": "company", "codex": "me"}}, cached={})
        self.assertTrue(r["ok"], r)
        self.assertIn("who pays", r["saved"])
        self.assertEqual(r["payers"], {"codex": "me", "u-work": "company"})
        r = server.apply_settings({"payers": {"codex": ""}}, cached={})
        self.assertEqual(payers.load(), {"u-work": "company"})
        r = server.apply_settings({"payers": {"u-work": "company"}}, cached={})
        self.assertNotIn("who pays", r["saved"])  # nothing changed, nothing written

    def test_bad_payer_writes_nothing(self):
        r = server.apply_settings({"labels": {"aaa-1": "New"}, "payers": {"u": "boss"}}, cached={})
        self.assertFalse(r["ok"])
        self.assertIn("Who pays", r["error"])
        self.assertFalse(os.path.exists(payers.path()))
        self.assertFalse(os.path.exists(os.path.join(self.d, "account-labels.json")))

    def test_payers_does_not_touch_plans(self):
        server.apply_settings({"payers": {"grok": "me"}}, cached={})
        self.assertFalse(os.path.exists(os.path.join(self.d, "plans.json")))


if __name__ == "__main__":
    unittest.main()
