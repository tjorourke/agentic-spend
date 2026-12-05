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
        empty = {"payAsYouGo": None, "workName": None, "accounts": {}}
        self.assertEqual(payers.load(), empty)
        with open(payers.path(), "w") as f:
            f.write("not json")
        self.assertEqual(payers.load(), empty)
        with open(payers.path(), "w") as f:
            json.dump({"payAsYouGo": "boss", "accounts": {"_x": "personal", "a": "personal", "b": "boss", "c d": "personal", "e": "work"}}, f)
        self.assertEqual(payers.load(), {"payAsYouGo": None, "workName": None, "accounts": {"a": "personal", "e": "work"}})

    def test_older_me_and_company_names_still_read(self):
        with open(payers.path(), "w") as f:
            json.dump({"payAsYouGo": "company", "accounts": {"a": "me", "e": "company"}}, f)
        self.assertEqual(payers.load(), {"payAsYouGo": "work", "workName": None, "accounts": {"a": "personal", "e": "work"}})
        self.assertEqual(payers.validate_body({"accounts": {"a": "me"}, "payAsYouGo": "company"}),
                         {"accounts": {"a": "personal"}, "payAsYouGo": "work"})

    def test_work_name_is_stored_as_typed(self):
        ch = payers.validate_body({"workName": "  Acme Corp \n"})
        self.assertEqual(ch, {"workName": "Acme Corp"})
        self.assertEqual(payers.validate_body({"workName": ""}), {"workName": None})
        self.assertEqual(len(payers.validate_body({"workName": "x" * 100})["workName"]), payers.MAX_WORK_NAME)
        with self.assertRaises(ValueError):
            payers.validate_body({"workName": 5})
        payers.save(payers.merged({}, ch))
        self.assertEqual(payers.load()["workName"], "Acme Corp")
        self.assertEqual(payers.rules(payers.load(), {}).work_name, "Acme Corp")
        payers.save(payers.merged(payers.load(), {"workName": None}))
        self.assertIsNone(payers.load()["workName"])

    def test_flat_file_is_read_as_accounts(self):
        with open(payers.path(), "w") as f:
            json.dump({"_readme": "x", "a": "personal", "b": "boss", "e": "work"}, f)
        self.assertEqual(payers.load(), {"payAsYouGo": None, "workName": None, "accounts": {"a": "personal", "e": "work"}})

    def test_validate_merge_save_roundtrip(self):
        ch = payers.validate_body({"payAsYouGo": "work",
                                   "accounts": {"u1": "personal", "opencode:gw": "work", "codex": "auto", "x": "", "y": None}})
        self.assertEqual(ch, {"payAsYouGo": "work",
                              "accounts": {"u1": "personal", "opencode:gw": "work", "codex": None, "x": None, "y": None}})
        cur = {"payAsYouGo": "personal", "accounts": {"codex": "personal", "z": "work"}}
        new = payers.merged(cur, ch)
        self.assertEqual(new, {"payAsYouGo": "work", "workName": None, "accounts": {"u1": "personal", "opencode:gw": "work", "z": "work"}})
        self.assertEqual(payers.merged(new, {"payAsYouGo": None})["payAsYouGo"], None)
        payers.save(new)
        self.assertEqual(payers.load(), new)
        for bad in ({"accounts": {"u1": "boss"}}, {"accounts": {"../x": "personal"}}, {"accounts": {"": "personal"}},
                    {"accounts": ["u1"]}, {"accounts": {"a b": "personal"}}, {"payAsYouGo": "boss"}, {"nope": 1}, ["u1"]):
            with self.assertRaises(ValueError, msg=bad):
                payers.validate_body(bad)

    def test_pipe_in_account_key_round_trips(self):
        # Grok Bot Google sign-in uses an Auth0-style subject with '|'.
        key = "grok-bot:google-oauth2|user_01KHHG4A8KXQ7M4XYFSPREVH6R"
        ch = payers.validate_body({"accounts": {key: "personal"}})
        self.assertEqual(ch, {"accounts": {key: "personal"}})
        payers.save(payers.merged({}, ch))
        loaded = payers.load()
        self.assertEqual(loaded["accounts"][key], "personal")
        self.assertEqual(payers.normalise(loaded)["accounts"][key], "personal")
        self.assertEqual(payers.normalise({"accounts": {key: "work"}})["accounts"][key], "work")
        # The '..' guard and other rejected keys still fail.
        with self.assertRaises(ValueError):
            payers.validate_body({"accounts": {"grok-bot:../x": "personal"}})

    def test_example_file_is_valid(self):
        loaded = payers.load(os.path.join(ROOT, "payers.json.example"))
        self.assertTrue(loaded["accounts"])
        self.assertIn(loaded["payAsYouGo"], payers.VALUES)


class DeriveTests(unittest.TestCase):
    def test_from_plan_data_never_from_names(self):
        d, why, payg = payers.derive(PAYLOAD)
        self.assertEqual(d["u-work"], "work")
        self.assertEqual(d["u-teamodd"], "work")  # seat tier unknown, org type still says team
        self.assertEqual(d["u-home"], "personal")
        self.assertNotIn("u-api", d)  # unknown plan type: undecided, not guessed
        self.assertEqual(d["codex"], "personal")
        self.assertEqual(d["grok-bot:g1"], "personal")
        self.assertEqual(d["grok"], "personal")
        self.assertEqual(d["opencode:gw"], "work")
        self.assertIn("claude_team", why["u-work"])
        # per-token API billing is what the pay-as-you-go choice covers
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
        self.assertEqual(d["grok-bot:g2"], "work")
        self.assertNotIn("grok", d)

    def test_empty_payload(self):
        self.assertEqual(payers.derive({}), ({}, {}, set()))
        self.assertEqual(payers.rules({}, None).resolve(["x"]), "unlabelled")


class PrecedenceTests(unittest.TestCase):
    """account setting > pay-as-you-go choice > plan data > unlabelled"""

    def test_four_steps(self):
        r = payers.rules({"payAsYouGo": "work", "accounts": {"opencode:openai": "personal", "u-home": "work"}}, PAYLOAD)
        # 1. the account's own setting wins, even over the default and over plan data
        self.assertEqual(r.explain(["opencode:openai"]), ("personal", "setting: opencode:openai"))
        self.assertEqual(r.explain(["u-home", "claude"]), ("work", "setting: u-home"))
        # 2. the pay-as-you-go choice covers per-token backends with no setting of their own
        self.assertEqual(r.explain(["opencode:openai-work"]), ("work", "pay-as-you-go choice"))
        self.assertEqual(r.explain(["opencode:amazon-bedrock"]), ("work", "pay-as-you-go choice"))
        # 3. plan data for subscription seats; the default does not touch them
        self.assertEqual(r.explain(["u-work"]), ("work", "plan: organizationType=claude_team"))
        self.assertEqual(r.explain(["codex"]), ("personal", "plan: plan chatgpt/free"))
        self.assertEqual(r.explain(["opencode:gw"]), ("work", "plan: OpenCode backend billing = paid by someone else"))
        # 4. nothing decides: unlabelled, never guessed
        self.assertEqual(r.explain(["opencode:sub"]), ("unlabelled", None))
        self.assertEqual(r.explain(["u-api", "claude"]), ("unlabelled", None))

    def test_default_unset_leaves_payg_to_plan_data_then_unlabelled(self):
        r = payers.rules({}, PAYLOAD)
        self.assertEqual(r.explain(["opencode:openai"]), ("unlabelled", None))

    def test_default_me(self):
        r = payers.rules({"payAsYouGo": "personal"}, PAYLOAD)
        self.assertEqual(r.resolve(["opencode:openai"]), "personal")
        self.assertEqual(r.resolve(["u-work"]), "work")

    def test_two_keys_for_one_provider_need_two_provider_entries(self):
        # OpenCode records the provider id, not the key: "openai" and a second
        # named provider entry "openai-work" are separate accounts.
        r = payers.rules({"payAsYouGo": "personal", "accounts": {"opencode:openai-work": "work"}}, PAYLOAD)
        self.assertEqual(r.resolve(["opencode:openai"]), "personal")
        self.assertEqual(r.resolve(["opencode:openai-work"]), "work")

    def test_most_specific_key_first(self):
        r = payers.rules({"accounts": {"u1": "work", "claude": "personal", "grok": "personal"}}, {})
        self.assertEqual(r.resolve(["u1", "claude"]), "work")
        self.assertEqual(r.resolve(["u2", "claude"]), "personal")
        self.assertEqual(r.resolve(["grok-cli", "grok"]), "personal")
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
        r = server.apply_settings({"payers": {"payAsYouGo": "work", "accounts": {"u-home": "work", "opencode:openai": "personal"}}}, cached={})
        self.assertTrue(r["ok"], r)
        self.assertIn("who pays", r["saved"])
        p = r["payers"]
        self.assertEqual(p["payAsYouGo"], "work")
        self.assertEqual(p["accounts"], {"opencode:openai": "personal", "u-home": "work"})
        self.assertEqual(p["resolved"]["opencode:openai"]["rule"], "setting: opencode:openai")
        self.assertEqual(p["resolved"]["opencode:openai-work"], {"payer": "work", "rule": "pay-as-you-go choice", "auto": "work", "autoRule": "pay-as-you-go choice", "payAsYouGo": True})
        self.assertEqual(p["resolved"]["u-work"]["rule"], "plan: organizationType=claude_team")
        self.assertEqual(p["resolved"]["opencode:sub"]["payer"], "unlabelled")
        # auto clears an account's own setting; unlabelled clears the default
        r = server.apply_settings({"payers": {"payAsYouGo": "unlabelled", "accounts": {"u-home": "auto"}}}, cached={})
        self.assertEqual(payers.load(), {"payAsYouGo": None, "workName": None, "accounts": {"opencode:openai": "personal"}})
        self.assertEqual(r["payers"]["resolved"]["u-home"]["payer"], "personal")
        # while a setting is in force the payload still says what auto would give
        r = server.apply_settings({"payers": {"accounts": {"u-home": "work"}, "workName": "Acme"}}, cached={})
        u = r["payers"]["resolved"]["u-home"]
        self.assertEqual((u["payer"], u["auto"], u["rule"]), ("work", "personal", "setting: u-home"))
        self.assertEqual(u["autoRule"], "plan: organizationType=claude_max")
        self.assertEqual(r["payers"]["workName"], "Acme")
        server.apply_settings({"payers": {"accounts": {"u-home": "auto"}}}, cached={})
        r = server.apply_settings({"payers": {"accounts": {"opencode:openai": "personal"}}}, cached={})
        self.assertNotIn("who pays", r["saved"])  # nothing changed, nothing written

    def test_bad_payer_writes_nothing(self):
        r = server.apply_settings({"labels": {"aaa-1": "New"}, "payers": {"accounts": {"u": "boss"}}}, cached={})
        self.assertFalse(r["ok"])
        self.assertIn("Who pays", r["error"])
        self.assertFalse(os.path.exists(payers.path()))
        self.assertFalse(os.path.exists(os.path.join(self.d, "account-labels.json")))

    def test_payers_does_not_touch_plans(self):
        server.apply_settings({"payers": {"payAsYouGo": "personal"}}, cached={})
        self.assertFalse(os.path.exists(os.path.join(self.d, "plans.json")))

    def test_get_payload(self):
        payers.save({"payAsYouGo": "personal", "accounts": {}})
        p = server.payers_payload()
        self.assertTrue(p["ok"])
        self.assertEqual(p["payAsYouGo"], "personal")
        self.assertIn("opencode:openai-work", p["resolved"])


class DashboardStaticTests(unittest.TestCase):
    """One place to label: the control lives on the existing account rows."""

    def setUp(self):
        with open(os.path.join(ROOT, "dashboard.html")) as f:
            self.html = f.read()

    def test_toggle_on_account_rows_and_one_pay_as_you_go_line(self):
        self.assertIn("Account names and who pays", self.html)
        self.assertIn("payerCellHtml(a.accountUuid", self.html)
        self.assertIn("payerCellHtml('opencode:' + p.provider", self.html)
        self.assertIn("payerSettingsLinesHtml()", self.html)
        self.assertEqual(self.html.count("Pay-as-you-go usage (API keys) counts as"), 1)
        for label in ("'Personal'", "'Not set'", "use auto", "Name for work (optional)"):
            self.assertIn(label, self.html)

    def test_no_company_or_person_names_in_the_new_ui(self):
        a = self.html.index("// Who pays: a Personal / Work toggle")
        b = self.html.index("// First-run setup.")
        block = self.html[a:b].lower()
        for word in ("solo", "company", "tom", "orourke"):
            self.assertNotIn(word, block.replace("custom", "").replace("tomorrow", ""))

    def test_no_company_name_in_code_or_docs_added_here(self):
        for name in ("payers.py", "payers.json.example", "query.py", "mcp_server.py", "mcp_agent.py"):
            with open(os.path.join(ROOT, name)) as f:
                self.assertNotIn("solo", f.read().lower(), name)
        with open(os.path.join(ROOT, "README.md")) as f:
            readme = f.read()
        part = readme[readme.index("### Who pays"):readme.index("## Version 1.8.12")]
        self.assertNotIn("solo", part.lower())

    def test_no_separate_who_pays_section(self):
        self.assertNotIn("payerSectionHtml", self.html)
        self.assertNotIn("function payerRows", self.html)
        self.assertNotIn(">Who pays <span", self.html)


if __name__ == "__main__":
    unittest.main()
