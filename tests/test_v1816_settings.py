"""1.8.16: the simpler Settings page. Four plain sections, no row of anchor
links, a clear "Who pays for this account?" on every account, choices that
save as soon as they are made, and a reminder on the Overview until every
account has a payer."""
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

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
PIPE_KEY = "grok-bot:google-oauth2|user_0123456789abcdef"
OTHER_KEY = "grok-bot:3f2a9c1e-5b7d-4e8a-9c3b-1a2b3c4d5e6f"


def dashboard():
    with open(os.path.join(ROOT, "dashboard.html")) as f:
        return f.read()


class StaticTests(unittest.TestCase):
    def setUp(self):
        self.html = dashboard()

    def test_four_sections_in_order_and_accounts_open_first(self):
        titles = re.findall(r"settingsSectionHtml\('(\w+)', '([^']+)'", self.html)
        self.assertEqual([t for _, t in titles], ["Accounts and who pays", "Notifications and appearance",
                                                  "Prices and plans", "Advanced"])
        self.assertIn("const settingsOpen = { accounts: true, notif: false, prices: false };", self.html)

    def test_the_row_of_anchor_links_is_gone(self):
        for gone in ("settings-nav", "settingsNav", "buildSettingsNav", "settings-anchor", "data-settings-jump"):
            self.assertNotIn(gone, self.html)

    def test_no_save_bar_and_no_save_settings_button(self):
        for gone in ("Save settings", "settingsSaveBtn", "settingsSaveBar", "saveSettingsForm", "settings-save-bar"):
            self.assertNotIn(gone, self.html)
        # one quiet status line, and a listener that saves what was changed
        self.assertIn('id="settingsSaveState"', self.html)
        self.assertIn("Changes save as soon as you make them.", self.html)
        self.assertIn("document.addEventListener('change', e => { const spec = settingsAutosaveSpec(e.target)", self.html)

    def test_each_account_asks_who_pays(self):
        self.assertIn("Who pays for this account?", self.html)
        self.assertIn("payerCellHtml(a.accountUuid, shown, true)", self.html)
        self.assertIn("Not chosen yet.", self.html)
        self.assertIn(".payer-cell.unset", self.html)

    def test_overview_has_the_reminder_and_it_links_to_settings(self):
        self.assertIn('id="payerNudge"', self.html)
        self.assertIn("needs' : 's need'} a payer", self.html)
        self.assertRegex(self.html, r"function update\(\) \{\n  if \(!data\) return;\n  renderPayerNudge\(\);")

    def test_every_existing_setting_is_still_reachable(self):
        # builders for everything the old page had are still wired into the page
        a = self.html.index("function renderSettingsPage()")
        t = self.html[a:self.html.index("const adv = document.getElementById('settingsAdvanced')", a)]
        for fn in ("accountNamesSectionHtml()", "themeSectionHtml()", "seatPriceSectionHtml()", "settingsSourcesHtml(",
                   "opencodeBackendsSectionHtml()", "liveUsageSectionHtml(", "manualHtml", "openaiHtml", "grokHtml",
                   "grokBotHtml", "aboutSectionHtml()", 'id="settingsApp"', 'id="settingsNotifTop"'):
            self.assertIn(fn, t, fn)

    def test_plain_wording_no_marketing_words(self):
        a = self.html.index("function accountNamesSectionHtml()")
        block = self.html[a:a + 3500].lower()
        for word in ("seamless", "powerful", "supercharge", "effortless", "unlock"):
            self.assertNotIn(word, block)


@unittest.skipUnless(NODE, "node not installed")
class WhoPaysCellTests(unittest.TestCase):
    NAMES = ["payerWorkLabel", "saveFlagHtml", "payerCellInner", "payerNudgeCount"]

    def run_cells(self, body):
        return run_js(self.NAMES, body, consts=("saveFlags",))

    def test_unset_account_has_nothing_picked_and_says_so(self):
        out = self.run_cells("""
          const cell = { dataset: { value: '', auto: 'personal', autoRule: 'plan: individual', workName: '', strict: '1', payerKey: 'k1' }, hasAttribute: () => false };
          out.html = payerCellInner(cell);
        """)
        self.assertEqual(out["html"].count('aria-pressed="true"'), 0)
        self.assertIn("Not chosen yet.", out["html"])
        self.assertIn("this counts as Personal", out["html"])

    def test_chosen_account_shows_the_choice_and_a_way_to_clear_it(self):
        out = self.run_cells("""
          out.html = payerCellInner({ dataset: { value: 'work', auto: 'personal', workName: 'Acme', strict: '1', payerKey: 'k1' }, hasAttribute: () => false });
        """)
        self.assertEqual(out["html"].count('aria-pressed="true"'), 1)
        self.assertRegex(out["html"], r'data-pv="work" class="active" aria-pressed="true">Work \(Acme\)')
        self.assertIn("clear my choice", out["html"])
        self.assertNotIn("Not chosen yet", out["html"])

    def test_first_run_setup_keeps_its_older_view(self):
        out = self.run_cells("""
          out.html = payerCellInner({ dataset: { value: '', auto: 'work', workName: '' }, hasAttribute: () => false });
        """)
        self.assertEqual(out["html"].count('aria-pressed="true"'), 1)   # the automatic guess shows as picked
        self.assertNotIn("Not chosen yet", out["html"])

    def test_flag_text_is_escaped(self):
        out = self.run_cells("""
          saveFlags['k1'] = { text: 'Not saved: <b>x</b>', error: true };
          out.html = saveFlagHtml('k1');
        """)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", out["html"])
        self.assertIn('class="save-flag error"', out["html"])

    def test_nudge_counts_only_accounts_without_a_saved_payer(self):
        out = self.run_cells("""
          var data = {};
          let ps = { accounts: { a: 'work', b: 'personal' } };
          function payerSettings() { return ps; }
          function nameableAccounts() { return [{ accountUuid: 'a' }, { accountUuid: 'b' }, { accountUuid: 'c' }, { accountUuid: 'd' }]; }
          out.two = payerNudgeCount();
          ps = { accounts: { a: 'work', b: 'personal', c: 'work', d: 'work' } };
          out.none = payerNudgeCount();
          ps = null;
          out.notLoaded = payerNudgeCount();
        """)
        self.assertEqual(out, {"two": 2, "none": 0, "notLoaded": 0})


class AutoSaveRoundTripTests(unittest.TestCase):
    """The bodies the page now sends on each click or blur (one account, one
    name) save and read back without disturbing anything else."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        p = lambda n: os.path.join(self.d, n)
        self.patches = [
            mock.patch.object(data_dir, "DATA_DIR", self.d),
            mock.patch.object(account_usage, "LABELS_PATH", p("account-labels.json")),
            mock.patch.object(account_usage, "PLANS_PATH", p("plans.json")),
            mock.patch.object(notify, "SETTINGS_PATH", p("notifications.json")),
            mock.patch.dict(server._cache, {"ts": 0.0, "data": {"grokBot": {"accounts": [
                {"accountId": "google-oauth2|user_0123456789abcdef"},
                {"accountId": "3f2a9c1e-5b7d-4e8a-9c3b-1a2b3c4d5e6f"}]}}}),
        ]
        for x in self.patches:
            x.start()

    def tearDown(self):
        for x in self.patches:
            x.stop()
        shutil.rmtree(self.d)

    def test_one_click_saves_one_account_and_reads_back(self):
        r = server.apply_settings({"payers": {"accounts": {PIPE_KEY: "work"}}}, cached={})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["saved"], ["who pays"])
        self.assertEqual(payers.load()["accounts"], {PIPE_KEY: "work"})
        self.assertEqual(server.payers_payload()["accounts"], {PIPE_KEY: "work"})
        self.assertEqual(r["payers"]["resolved"][PIPE_KEY]["payer"], "work")

    def test_a_second_click_on_another_account_keeps_the_first(self):
        server.apply_settings({"payers": {"accounts": {PIPE_KEY: "work"}}}, cached={})
        server.apply_settings({"payers": {"accounts": {OTHER_KEY: "personal"}}}, cached={})
        self.assertEqual(payers.load()["accounts"], {PIPE_KEY: "work", OTHER_KEY: "personal"})

    def test_clear_my_choice_puts_the_account_back_to_unset(self):
        server.apply_settings({"payers": {"accounts": {PIPE_KEY: "work", OTHER_KEY: "personal"}}}, cached={})
        r = server.apply_settings({"payers": {"accounts": {PIPE_KEY: "auto"}}}, cached={})
        self.assertTrue(r["ok"], r)
        self.assertEqual(payers.load()["accounts"], {OTHER_KEY: "personal"})

    def test_work_name_and_pay_as_you_go_save_on_their_own(self):
        server.apply_settings({"payers": {"accounts": {PIPE_KEY: "work"}}}, cached={})
        server.apply_settings({"payers": {"workName": "Acme"}}, cached={})
        server.apply_settings({"payers": {"payAsYouGo": "work"}}, cached={})
        now = payers.load()
        self.assertEqual((now["workName"], now["payAsYouGo"], now["accounts"]), ("Acme", "work", {PIPE_KEY: "work"}))

    def test_a_name_saves_on_its_own_and_reads_back(self):
        r = server.apply_settings({"labels": {PIPE_KEY: "Home Grok"}}, cached={})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["saved"], ["account names"])
        with open(os.path.join(self.d, "account-labels.json")) as f:
            self.assertEqual(json.load(f)[PIPE_KEY]["label"], "Home Grok")

    def test_a_refused_save_changes_nothing(self):
        server.apply_settings({"payers": {"accounts": {OTHER_KEY: "work"}}}, cached={})
        r = server.apply_settings({"payers": {"accounts": {PIPE_KEY: "boss"}}}, cached={})
        self.assertFalse(r["ok"])
        self.assertEqual(payers.load()["accounts"], {OTHER_KEY: "work"})


if __name__ == "__main__":
    unittest.main()
