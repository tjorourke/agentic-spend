import json
import os
import shutil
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

ROOT = os.path.join(os.path.dirname(__file__), os.pardir)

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
    "opencodeBackends": {"providers": {
        "gw": {"billing": "company"}, "openai": {"billing": "payg"}, "openai-work": {"billing": "payg"},
        "amazon-bedrock": {"billing": "cloud"}, "sub": {"billing": "subscription"}}},
}


class FileTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.p = mock.patch.object(data_dir, "DATA_DIR", self.d)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        shutil.rmtree(self.d)

    def test_missing_or_bad_file_is_empty(self):
        empty = {"payAsYouGo": None, "accounts": {}}
        self.assertEqual(payers.load(), empty)
        with open(payers.path(), "w") as f:
            f.write("not json")
        self.assertEqual(payers.load(), empty)
        with open(payers.path(), "w") as f:
            json.dump({"payAsYouGo": "boss", "accounts": {"_x": "me", "a": "me", "b": "boss", "c d": "me", "e": "company"}}, f)
        self.assertEqual(payers.load(), {"payAsYouGo": None, "accounts": {"a": "me", "e": "company"}})

    def test_flat_file_is_read_as_accounts(self):
        with open(payers.path(), "w") as f:
            json.dump({"_readme": "x", "a": "me", "b": "boss", "e": "company"}, f)
        self.assertEqual(payers.load(), {"payAsYouGo": None, "accounts": {"a": "me", "e": "company"}})

    def test_validate_merge_save_roundtrip(self):
        ch = payers.validate_body({"payAsYouGo": "company",
                                   "accounts": {"u1": "me", "opencode:gw": "company", "codex": "auto", "x": "", "y": None}})
        self.assertEqual(ch, {"payAsYouGo": "company",
                              "accounts": {"u1": "me", "opencode:gw": "company", "codex": None, "x": None, "y": None}})
        cur = {"payAsYouGo": "me", "accounts": {"codex": "me", "z": "company"}}
        new = payers.merged(cur, ch)
        self.assertEqual(new, {"payAsYouGo": "company", "accounts": {"u1": "me", "opencode:gw": "company", "z": "company"}})
        self.assertEqual(payers.merged(new, {"payAsYouGo": None})["payAsYouGo"], None)
        payers.save(new)
        self.assertEqual(payers.load(), new)
        for bad in ({"accounts": {"u1": "boss"}}, {"accounts": {"../x": "me"}}, {"accounts": {"": "me"}},
                    {"accounts": ["u1"]}, {"accounts": {"a b": "me"}}, {"payAsYouGo": "boss"}, {"nope": 1}, ["u1"]):
            with self.assertRaises(ValueError, msg=bad):
                payers.validate_body(bad)

    def test_example_file_is_valid(self):
        loaded = payers.load(os.path.join(ROOT, "payers.json.example"))
        self.assertTrue(loaded["accounts"])
        self.assertIn(loaded["payAsYouGo"], payers.VALUES)


class DeriveTests(unittest.TestCase):
    def test_from_plan_data_never_from_names(self):
        d, why, payg = payers.derive(PAYLOAD)
        self.assertEqual(d["u-work"], "company")
        self.assertEqual(d["u-teamodd"], "company")  # seat tier unknown, org type still says team
        self.assertEqual(d["u-home"], "me")
        self.assertNotIn("u-api", d)  # unknown plan type: undecided, not guessed
        self.assertEqual(d["codex"], "me")
        self.assertEqual(d["grok-bot:g1"], "me")
        self.assertEqual(d["grok"], "me")
        self.assertEqual(d["opencode:gw"], "company")
        self.assertIn("claude_team", why["u-work"])
        # per-token API billing is what the pay-as-you-go default covers
        self.assertEqual(payg, {"opencode:openai", "opencode:openai-work", "opencode:amazon-bedrock"})

    def test_names_are_ignored(self):
        p = json.loads(json.dumps(PAYLOAD))
        p["planDetection"].append({"key": "u-x", "label": "Work Claude", "planId": None, "evidence": []})
        d, _, _ = payers.derive(p)
        self.assertNotIn("u-x", d)

    def test_mixed_grok_accounts_leave_tool_undecided(self):
        p = json.loads(json.dumps(PAYLOAD))
        p["grokBot"]["accounts"].append({"accountId": "g2", "isTeamSeat": True})
        d, _, _ = payers.derive(p)
        self.assertEqual(d["grok-bot:g2"], "company")
        self.assertNotIn("grok", d)

    def test_empty_payload(self):
        self.assertEqual(payers.derive({}), ({}, {}, set()))
        self.assertEqual(payers.rules({}, None).resolve(["x"]), "unlabelled")


class PrecedenceTests(unittest.TestCase):
    """account setting > pay-as-you-go default > plan data > unlabelled"""

    def test_four_steps(self):
        r = payers.rules({"payAsYouGo": "company", "accounts": {"opencode:openai": "me", "u-home": "company"}}, PAYLOAD)
        # 1. the account's own setting wins, even over the default and over plan data
        self.assertEqual(r.explain(["opencode:openai"]), ("me", "setting: opencode:openai"))
        self.assertEqual(r.explain(["u-home", "claude"]), ("company", "setting: u-home"))
        # 2. the pay-as-you-go default covers per-token backends with no setting of their own
        self.assertEqual(r.explain(["opencode:openai-work"]), ("company", "pay-as-you-go default"))
        self.assertEqual(r.explain(["opencode:amazon-bedrock"]), ("company", "pay-as-you-go default"))
        # 3. plan data for subscription seats; the default does not touch them
        self.assertEqual(r.explain(["u-work"]), ("company", "plan: organizationType=claude_team"))
        self.assertEqual(r.explain(["codex"]), ("me", "plan: plan chatgpt/free"))
        self.assertEqual(r.explain(["opencode:gw"]), ("company", "plan: OpenCode backend billing = company"))
        # 4. nothing decides: unlabelled, never guessed
        self.assertEqual(r.explain(["opencode:sub"]), ("unlabelled", None))
        self.assertEqual(r.explain(["u-api", "claude"]), ("unlabelled", None))

    def test_default_unset_leaves_payg_to_plan_data_then_unlabelled(self):
        r = payers.rules({}, PAYLOAD)
        self.assertEqual(r.explain(["opencode:openai"]), ("unlabelled", None))

    def test_default_me(self):
        r = payers.rules({"payAsYouGo": "me"}, PAYLOAD)
        self.assertEqual(r.resolve(["opencode:openai"]), "me")
        self.assertEqual(r.resolve(["u-work"]), "company")

    def test_two_keys_for_one_provider_need_two_provider_entries(self):
        # OpenCode records the provider id, not the key: "openai" and a second
        # named provider entry "openai-work" are separate accounts.
        r = payers.rules({"payAsYouGo": "me", "accounts": {"opencode:openai-work": "company"}}, PAYLOAD)
        self.assertEqual(r.resolve(["opencode:openai"]), "me")
        self.assertEqual(r.resolve(["opencode:openai-work"]), "company")

    def test_most_specific_key_first(self):
        r = payers.rules({"accounts": {"u1": "company", "claude": "me", "grok": "me"}}, {})
        self.assertEqual(r.resolve(["u1", "claude"]), "company")
        self.assertEqual(r.resolve(["u2", "claude"]), "me")
        self.assertEqual(r.resolve(["grok-cli", "grok"]), "me")
        self.assertEqual(r.resolve(["codex"]), "unlabelled")


class SettingsApiTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        p = lambda n: os.path.join(self.d, n)
        self.patches = [
            mock.patch.object(data_dir, "DATA_DIR", self.d),
            mock.patch.object(account_usage, "LABELS_PATH", p("account-labels.json")),
            mock.patch.object(account_usage, "PLANS_PATH", p("plans.json")),
            mock.patch.object(notify, "SETTINGS_PATH", p("notifications.json")),
            mock.patch.dict(server._cache, {"ts": 0.0, "data": PAYLOAD}),
        ]
        for x in self.patches:
            x.start()

    def tearDown(self):
        for x in self.patches:
            x.stop()
        shutil.rmtree(self.d)

    def test_payers_section_saves_and_reports_the_deciding_rule(self):
        r = server.apply_settings({"payers": {"payAsYouGo": "company", "accounts": {"u-home": "company", "opencode:openai": "me"}}}, cached={})
        self.assertTrue(r["ok"], r)
        self.assertIn("who pays", r["saved"])
        p = r["payers"]
        self.assertEqual(p["payAsYouGo"], "company")
        self.assertEqual(p["accounts"], {"opencode:openai": "me", "u-home": "company"})
        self.assertEqual(p["resolved"]["opencode:openai"]["rule"], "setting: opencode:openai")
        self.assertEqual(p["resolved"]["opencode:openai-work"], {"payer": "company", "rule": "pay-as-you-go default", "payAsYouGo": True})
        self.assertEqual(p["resolved"]["u-work"]["rule"], "plan: organizationType=claude_team")
        self.assertEqual(p["resolved"]["opencode:sub"]["payer"], "unlabelled")
        # auto clears an account's own setting; unlabelled clears the default
        r = server.apply_settings({"payers": {"payAsYouGo": "unlabelled", "accounts": {"u-home": "auto"}}}, cached={})
        self.assertEqual(payers.load(), {"payAsYouGo": None, "accounts": {"opencode:openai": "me"}})
        self.assertEqual(r["payers"]["resolved"]["u-home"]["payer"], "me")
        r = server.apply_settings({"payers": {"accounts": {"opencode:openai": "me"}}}, cached={})
        self.assertNotIn("who pays", r["saved"])  # nothing changed, nothing written

    def test_bad_payer_writes_nothing(self):
        r = server.apply_settings({"labels": {"aaa-1": "New"}, "payers": {"accounts": {"u": "boss"}}}, cached={})
        self.assertFalse(r["ok"])
        self.assertIn("Who pays", r["error"])
        self.assertFalse(os.path.exists(payers.path()))
        self.assertFalse(os.path.exists(os.path.join(self.d, "account-labels.json")))

    def test_payers_does_not_touch_plans(self):
        server.apply_settings({"payers": {"payAsYouGo": "me"}}, cached={})
        self.assertFalse(os.path.exists(os.path.join(self.d, "plans.json")))

    def test_get_payload(self):
        payers.save({"payAsYouGo": "me", "accounts": {}})
        p = server.payers_payload()
        self.assertTrue(p["ok"])
        self.assertEqual(p["payAsYouGo"], "me")
        self.assertIn("opencode:openai-work", p["resolved"])


class DashboardStaticTests(unittest.TestCase):
    """One place to label: the control lives on the existing account rows."""

    def setUp(self):
        with open(os.path.join(ROOT, "dashboard.html")) as f:
            self.html = f.read()

    def test_control_on_account_rows_and_one_default(self):
        self.assertIn("Account names and who pays", self.html)
        self.assertIn("payerSelectHtml(a.accountUuid", self.html)
        self.assertIn("payerSelectHtml('opencode:' + p.provider", self.html)
        self.assertEqual(self.html.count("data-payg-default"), 2)  # the select and the collector
        for label in ("'Auto'", "'Me'", "'Company'"):
            self.assertIn(label, self.html)

    def test_no_separate_who_pays_section(self):
        self.assertNotIn("payerSectionHtml", self.html)
        self.assertNotIn("function payerRows", self.html)
        self.assertNotIn(">Who pays <span", self.html)


if __name__ == "__main__":
    unittest.main()
