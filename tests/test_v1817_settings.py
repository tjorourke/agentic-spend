"""1.8.17: a compact who-pays list, shared by Settings and the first-run setup.

Rows are grouped by tool or provider, nothing is pre-selected, Next in setup
is gated until every account has a choice (or you pick Decide later), and
All Personal / All Work can set a group or the whole list."""
import os
import re
import sys
import tempfile
import unittest
from unittest import mock
import shutil

sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("AGENTIC_SPEND_DATA_DIR", tempfile.mkdtemp(prefix="agentic-spend-test-"))

import account_usage  # noqa: E402
import data_dir  # noqa: E402
import notify  # noqa: E402
import payers  # noqa: E402
import server  # noqa: E402
from test_v180_features import NODE, run_js  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), os.pardir)


def dashboard():
    with open(os.path.join(ROOT, "dashboard.html")) as f:
        return f.read()


# 20 accounts across 5 groups: Claude, Grok, OpenAI, Gemini, OpenCode.
SAMPLE_DATA = {
    "accounts": [
        {"accountUuid": "claude-1", "label": "Home Claude"},
        {"accountUuid": "claude-2", "label": "Work Claude"},
        {"accountUuid": "claude-3", "label": "Unlabeled account (claude-3…)"},
        {"accountUuid": "claude-4", "label": "Research Claude"},
        {"accountUuid": "claude-5", "label": "Unlabeled account (claude-5…)"},
    ],
    "teamValue": [
        {"key": "claude-1", "accountUuid": "claude-1", "plan": {"planLabel": "Claude Pro"}},
        {"key": "claude-2", "accountUuid": "claude-2", "plan": {"planLabel": "Team Premium"}},
        {"key": "claude-3", "accountUuid": "claude-3", "plan": {"planLabel": "Claude Max"}},
    ],
    "grokBot": {"accounts": [
        {"accountId": "google-oauth2|user_aaa", "customLabel": "Grok Personal", "label": "Grok Personal", "plan": "Super", "isTeamSeat": False},
        {"accountId": "auth0|user_bbb", "customLabel": "", "label": "Pro (user_bbb)", "plan": "Pro", "isTeamSeat": False},
        {"accountId": "3f2a9c1e-5b7d-4e8a-9c3b-1a2b3c4d5e6f", "customLabel": "Work Grok", "label": "Work Grok", "plan": "Team", "isTeamSeat": True},
        {"accountId": "google-oauth2|user_ccc", "customLabel": "", "label": "Super (user_ccc)", "plan": "Super", "isTeamSeat": False},
    ]},
    "sources": [{"id": "codex", "tool": "codex", "label": "Codex", "plan": "Plus"}],
    "opencodeBackends": {"found": True, "providers": {
        "openai": {"provider": "openai", "label": "OpenAI API", "billing": "payg", "billingLabel": "pay as you go"},
        "azure": {"provider": "azure", "label": "Azure OpenAI", "billing": "cloud", "billingLabel": "cloud account billing"},
        "openai-work": {"provider": "openai-work", "label": "OpenAI (work)", "billing": "payg", "billingLabel": "pay as you go"},
        "google": {"provider": "google", "label": "Google AI Studio (Gemini API key)", "billing": "payg", "billingLabel": "pay as you go"},
        "google-vertex": {"provider": "google-vertex", "label": "Google Vertex AI", "billing": "cloud", "billingLabel": "cloud account billing"},
        "gemini-proxy": {"provider": "gemini-proxy", "label": "Gemini gateway", "billing": "company", "billingLabel": "paid by someone else (company key or gateway)"},
        "amazon-bedrock": {"provider": "amazon-bedrock", "label": "Amazon Bedrock", "billing": "cloud", "billingLabel": "cloud account billing"},
        "openrouter": {"provider": "openrouter", "label": "OpenRouter", "billing": "payg", "billingLabel": "pay as you go"},
        "mistral": {"provider": "mistral", "label": "Mistral API", "billing": "payg", "billingLabel": "pay as you go"},
        "togetherai": {"provider": "togetherai", "label": "Together AI", "billing": "payg", "billingLabel": "pay as you go"},
    }},
}


def sample_js():
    return (
        "const data = " + __import__("json").dumps(SAMPLE_DATA) + ";\n"
        "let wiz = null;\n"
        "function sourcePresent(t) { return (data.sources || []).some(s => s.tool === t); }\n"
        "function grokBotAccounts() { return (data.grokBot && data.grokBot.accounts) || []; }\n"
        "function payerSettings() { return { accounts: {}, workName: '', payAsYouGo: null }; }\n"
    )


HELPERS = [
    "isUnlabelledAccount", "nameableAccounts", "signInMethodLabel", "formatPlanDetail",
    "planLabelForKey", "whoPaysGroupForOpenCode", "whoPaysItems", "whoPaysGroups",
    "whoItemChosenValue", "whoBulkHtml",
]


@unittest.skipUnless(NODE, "node not installed")
class HelperTests(unittest.TestCase):
    def run_h(self, body):
        return run_js(HELPERS, sample_js() + body, consts=("WHO_GROUP_ORDER",))

    def test_sign_in_method_only_when_known(self):
        out = self.run_h("""
          out.google = signInMethodLabel('grok-bot:google-oauth2|user_aaa');
          out.plain = signInMethodLabel('grok-bot:3f2a9c1e-5b7d-4e8a-9c3b-1a2b3c4d5e6f');
          out.auth0 = signInMethodLabel('grok-bot:auth0|user_bbb');
          out.apple = signInMethodLabel('apple|user_x');
        """)
        self.assertEqual(out["google"], "signed in with Google")
        self.assertEqual(out["plain"], "")
        self.assertEqual(out["auth0"], "")  # not guessed
        self.assertEqual(out["apple"], "signed in with Apple")

    def test_plan_detail_skips_unknown_and_adds_plan_when_needed(self):
        out = self.run_h("""
          out.super = formatPlanDetail('Super');
          out.already = formatPlanDetail('Claude Pro plan');
          out.unknown = formatPlanDetail('unknown plan');
          out.empty = formatPlanDetail('');
        """)
        self.assertEqual(out, {"super": "Super plan", "already": "Claude Pro plan", "unknown": "", "empty": ""})

    def test_opencode_backends_group_by_provider(self):
        out = self.run_h("""
          out.o = whoPaysGroupForOpenCode('openai');
          out.g = whoPaysGroupForOpenCode('google-vertex');
          out.x = whoPaysGroupForOpenCode('xai');
          out.m = whoPaysGroupForOpenCode('mistral');
        """)
        self.assertEqual(out["o"], {"id": "openai", "label": "OpenAI"})
        self.assertEqual(out["g"], {"id": "gemini", "label": "Gemini"})
        self.assertEqual(out["x"], {"id": "grok", "label": "Grok"})
        self.assertEqual(out["m"], {"id": "opencode", "label": "OpenCode"})

    def test_twenty_accounts_across_five_groups(self):
        out = self.run_h("""
          const items = whoPaysItems();
          out.n = items.length;
          out.groups = whoPaysGroups(items).map(g => ({ id: g.id, label: g.label, n: g.items.length }));
          const grok = items.filter(i => i.group === 'grok');
          out.googleDetail = grok.find(i => i.key.includes('user_aaa')).detail;
          out.unnamedClaude = items.find(i => i.key === 'claude-3').title;
        """)
        self.assertEqual(out["n"], 20)
        self.assertEqual([g["label"] for g in out["groups"]], ["Claude", "Grok", "OpenAI", "Gemini", "OpenCode"])
        self.assertEqual([g["n"] for g in out["groups"]], [5, 4, 4, 3, 4])
        self.assertIn("signed in with Google", out["googleDetail"])
        self.assertIn("Super plan", out["googleDetail"])
        self.assertEqual(out["unnamedClaude"], "Claude Max plan")  # unnamed uses the plan as the title


class StaticTests(unittest.TestCase):
    def setUp(self):
        self.html = dashboard()

    def test_shared_list_in_settings_and_wizard(self):
        self.assertIn("function whoPaysListHtml", self.html)
        a = self.html.index("function wizardStepHtml")
        who = self.html[a:a + 4000]
        self.assertIn("whoPaysListHtml", who)
        self.assertIn("Pick who pays for each account below. This decides whether its spend shows as personal or work.", who)
        self.assertIn("payAsYouGoPanelHtml", who)
        self.assertIn("function accountNamesSectionHtml", self.html)
        acc = self.html[self.html.index("function accountNamesSectionHtml"):self.html.index("function accountNamesSectionHtml") + 1500]
        self.assertIn("whoPaysListHtml", acc)
        self.assertIn("payAsYouGoPanelHtml", acc)

    def test_bulk_actions_progress_and_unchosen_toggle(self):
        self.assertIn(">All Personal<", self.html)
        self.assertIn(">All Work<", self.html)
        self.assertIn("Show only unchosen", self.html)
        self.assertIn(" of ", self.html)
        self.assertIn(" chosen", self.html)
        self.assertIn("who-group-head", self.html)
        self.assertIn("who-row", self.html)

    def test_payg_is_a_separate_panel(self):
        self.assertIn("API keys you pay per use", self.html)
        self.assertIn("These are not one of the accounts above.", self.html)
        self.assertIn("payg-panel", self.html)

    def test_wizard_next_is_gated_and_decide_later_is_present(self):
        self.assertIn('id="wizDecideLater"', self.html)
        self.assertIn("Decide later", self.html)
        self.assertIn("next.disabled = waiting", self.html)
        self.assertIn("later.hidden = !waiting", self.html)

    def test_nothing_preselected_in_strict_cells(self):
        # the shared list always uses the strict cell (no automatic guess shown as picked)
        self.assertIn("payerCellHtml(it.key, it.title, true)", self.html)
        self.assertNotIn("payerCellHtml(a.accountUuid, shown)</div>", self.html)

    def test_opencode_who_pays_moved_to_the_main_list(self):
        self.assertIn("Who pays for each backend is under Accounts and who pays.", self.html)
        self.assertNotIn("<th>Who pays</th>", self.html)


class WizardSaveTests(unittest.TestCase):
    """Decide later leaves accounts unset; finishing after a choice saves only
    what was picked, through the existing settings endpoint."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        p = lambda n: os.path.join(self.d, n)
        self.patches = [
            mock.patch.object(data_dir, "DATA_DIR", self.d),
            mock.patch.object(account_usage, "LABELS_PATH", p("account-labels.json")),
            mock.patch.object(account_usage, "PLANS_PATH", p("plans.json")),
            mock.patch.object(notify, "SETTINGS_PATH", p("notifications.json")),
            mock.patch.dict(server._cache, {"ts": 0.0, "data": {"grokBot": {"accounts": [
                {"accountId": "google-oauth2|user_aaa"}, {"accountId": "work-1"}]}}}),
        ]
        for x in self.patches:
            x.start()

    def tearDown(self):
        for x in self.patches:
            x.stop()
        shutil.rmtree(self.d)

    def test_finishing_setup_without_choices_leaves_accounts_unset(self):
        r = server.apply_settings({"wizard": {"done": True}}, cached={})
        self.assertTrue(r["ok"], r)
        self.assertEqual(payers.load()["accounts"], {})

    def test_finishing_setup_saves_only_the_chosen_accounts(self):
        key = "grok-bot:google-oauth2|user_aaa"
        r = server.apply_settings({
            "wizard": {"done": True},
            "payers": {"accounts": {key: "work"}, "workName": "Solo"},
        }, cached={})
        self.assertTrue(r["ok"], r)
        now = payers.load()
        self.assertEqual(now["accounts"], {key: "work"})
        self.assertEqual(now["workName"], "Solo")
        self.assertNotIn("grok-bot:work-1", now["accounts"])


if __name__ == "__main__":
    unittest.main()
