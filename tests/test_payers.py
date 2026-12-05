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

import data_dir  # noqa: E402
import payers  # noqa: E402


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


PAYLOAD = {
    "planDetection": [
        {"key": "u-work", "planId": "claude/team-premium", "evidence": ["organizationType=claude_team", "seatTier=x"]},
        {"key": "u-home", "planId": "claude/ultra", "evidence": ["organizationType=claude_max"]},
        {"key": "u-teamodd", "planId": None, "evidence": ["organizationType=claude_team"]},
        {"key": "u-api", "planId": None, "evidence": ["organizationType=something_new"]},
        {"key": "codex", "planId": "chatgpt/free", "evidence": ["Codex rate-limit reply: free"]},
        {"key": "grok", "planId": "xai/ultra", "evidence": ["Grok Bot usage cache: plan Ultra"]},
        {"key": "opencode", "planId": None, "evidence": ["auth.json credential types: anthropic=api"]},
    ],
    "grokBot": {"accounts": [{"accountId": "g1", "isTeamSeat": False, "customLabel": "Work Grok?"}]},
    "opencodeBackends": {"providers": {"gw": {"billing": "company"}, "anthropic": {"billing": "payg"}}},
}


class DeriveTests(unittest.TestCase):
    def test_from_plan_data_never_from_names(self):
        d, why = payers.derive(PAYLOAD)
        self.assertEqual(d["u-work"], "company")
        self.assertEqual(d["u-teamodd"], "company")  # seat tier unknown, org type still says team
        self.assertEqual(d["u-home"], "me")
        self.assertNotIn("u-api", d)  # unknown plan type: undecided, not guessed
        self.assertEqual(d["codex"], "me")
        self.assertEqual(d["grok-bot:g1"], "me")
        self.assertEqual(d["grok"], "me")
        self.assertEqual(d["opencode:gw"], "company")
        self.assertNotIn("opencode:anthropic", d)
        self.assertNotIn("opencode", d)
        self.assertIn("claude_team", why["u-work"])

    def test_names_are_ignored(self):
        p = json.loads(json.dumps(PAYLOAD))
        p["planDetection"].append({"key": "u-x", "label": "Work Claude", "planId": None, "evidence": []})
        d, _ = payers.derive(p)
        self.assertNotIn("u-x", d)

    def test_mixed_grok_accounts_leave_tool_undecided(self):
        p = json.loads(json.dumps(PAYLOAD))
        p["grokBot"]["accounts"].append({"accountId": "g2", "isTeamSeat": True})
        d, _ = payers.derive(p)
        self.assertEqual(d["grok-bot:g2"], "company")
        self.assertNotIn("grok", d)

    def test_override_wins_and_most_specific_first(self):
        r = payers.rules({"u-home": "company", "opencode": "me"}, PAYLOAD)
        self.assertEqual(r.resolve(["u-home", "claude"]), "company")
        self.assertEqual(r.source(["u-home"]), "payers.json")
        self.assertEqual(r.resolve(["u-work"]), "company")
        self.assertEqual(r.source(["u-work"]), "organizationType=claude_team")
        self.assertEqual(r.resolve(["opencode:gw", "opencode"]), "me")  # explicit tool-level beats derived
        self.assertEqual(r.resolve(["u-api", "claude"]), "unlabelled")
        self.assertIsNone(r.source(["u-api"]))

    def test_empty_payload(self):
        self.assertEqual(payers.derive({}), ({}, {}))
        self.assertEqual(payers.rules({}, None).resolve(["x"]), "unlabelled")


if __name__ == "__main__":
    unittest.main()
