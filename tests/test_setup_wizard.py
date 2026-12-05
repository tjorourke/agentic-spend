import os
import re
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
import server  # noqa: E402
import setup_wizard  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), os.pardir)

# Every control the old Settings page had. The slim page moves them; none may go.
OLD_IDS = ["loginToggle", "loginStatus", "notifEnabled", "notifThresholds", "notifThresholdsHelp", "notifCredits",
           "notifDigest", "notifPace", "notifTest", "notifStatus", "payerWorkName", "planAgentSelect", "planAsOf",
           "planCovered", "planNote", "providerApiKey", "settingsSaveState"]
OLD_ATTRS = ["data-allowance-key", "data-digest-day", "data-digest-model", "data-label-uuid", "data-oc-provider",
             "data-payer-key", "data-payg-default", "data-plan-key", "data-seat-amount", "data-seat-currency"]
OLD_SELECTORS = ['name="pricingRegion"']


def read(name):
    with open(os.path.join(ROOT, name)) as f:
        return f.read()


class WizardFileTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.p = mock.patch.object(data_dir, "DATA_DIR", self.d)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        shutil.rmtree(self.d)

    def touch(self, name):
        with open(os.path.join(self.d, name), "w") as f:
            f.write("{}")

    def test_needed_only_on_an_untouched_machine(self):
        self.assertTrue(setup_wizard.needed())
        self.touch("account-labels.json")          # the app seeds this itself: still untouched
        self.assertTrue(setup_wizard.needed())
        self.touch("payers.json")
        self.assertFalse(setup_wizard.needed())

    def test_done_or_skipped_stops_it(self):
        setup_wizard.save({"skipped": True})
        self.assertFalse(setup_wizard.needed())
        self.assertEqual(setup_wizard.state(), {"done": False, "skipped": True, "needed": False})
        os.remove(os.path.join(self.d, "wizard.json"))
        setup_wizard.save({"done": True})
        self.assertEqual(setup_wizard.load(), {"done": True, "skipped": False})

    def test_bad_input_is_refused(self):
        for bad in ("yes", {"done": "yes"}, {"other": True}, [True]):
            with self.assertRaises(ValueError):
                setup_wizard.validate_body(bad)

    def test_unreadable_file_means_not_done(self):
        with open(os.path.join(self.d, "wizard.json"), "w") as f:
            f.write("not json")
        self.assertEqual(setup_wizard.load(), {"done": False, "skipped": False})


class WizardApiTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        p = lambda n: os.path.join(self.d, n)
        self.patches = [
            mock.patch.object(data_dir, "DATA_DIR", self.d),
            mock.patch.object(account_usage, "LABELS_PATH", p("account-labels.json")),
            mock.patch.object(account_usage, "PLANS_PATH", p("plans.json")),
            mock.patch.object(notify, "SETTINGS_PATH", p("notifications.json")),
            mock.patch.dict(server._cache, {"ts": 0.0, "data": {"planDetection": [], "opencodeBackends": {"providers": {}}}}),
        ]
        for x in self.patches:
            x.start()

    def tearDown(self):
        for x in self.patches:
            x.stop()
        shutil.rmtree(self.d)

    def test_finish_flag_is_additive_and_shapes_are_unchanged(self):
        self.assertTrue(server.payers_payload()["wizard"]["needed"])
        r = server.apply_settings({"wizard": {"done": True}}, cached={})
        self.assertTrue(r["ok"], r)
        self.assertIn("setup", r["saved"])
        self.assertTrue(r["wizardDone"])
        for key in ("ok", "saved", "notifications", "payers", "opencodeProviders"):
            self.assertIn(key, r)
        self.assertEqual(r["payers"]["wizard"], {"done": True, "skipped": False, "needed": False})

    def test_skip_then_nothing_changed_the_second_time(self):
        server.apply_settings({"wizard": {"skipped": True}}, cached={})
        r = server.apply_settings({"wizard": {"skipped": True}}, cached={})
        self.assertNotIn("setup", r["saved"])
        self.assertFalse(r["wizardDone"])
        self.assertFalse(server.payers_payload()["wizard"]["needed"])

    def test_bad_wizard_section_is_refused(self):
        r = server.apply_settings({"wizard": {"done": "maybe"}}, cached={})
        self.assertFalse(r["ok"])

    def test_finishing_with_choices_saves_through_the_same_sections(self):
        r = server.apply_settings({"wizard": {"done": True}, "payers": {"payAsYouGo": "work", "workName": "Acme"},
                                   "opencodeProviders": {"gw": "company"}, "notifications": {"enabled": True}}, cached={})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["payers"]["payAsYouGo"], "work")
        self.assertTrue(r["notifications"]["enabled"])
        self.assertEqual(r["opencodeProviders"], {"gw": "company"})


class SlimSettingsStaticTests(unittest.TestCase):
    def setUp(self):
        self.html = read("dashboard.html")

    def test_every_old_control_id_still_exists(self):
        for i in OLD_IDS:
            self.assertRegex(self.html, r'id="%s"|\bid=%s\b' % (i, i), i)
            self.assertIn(i, self.html)
        for a in OLD_ATTRS:
            self.assertIn(a, self.html, a)
        for s in OLD_SELECTORS:
            self.assertIn(s, self.html, s)

    def test_old_controls_all_render_inside_the_settings_page(self):
        # the builders (and so their controls) are still wired into the settings page template
        a = self.html.index("function renderSettingsPage()")
        b = self.html.index("function ", a + 30)
        block = self.html[a:self.html.index("// 1.8.7", a) if "// 1.8.7" in self.html[a:] else b]
        for fn in ("settingsSourcesHtml", "accountNamesSectionHtml", "seatPriceSectionHtml", "opencodeBackendsSectionHtml",
                   "themeSectionHtml", "liveUsageSectionHtml", "manualHtml", "openaiHtml", "grokHtml", "grokBotHtml",
                   "aboutSectionHtml"):
            self.assertIn(fn, self.html[a:a + 12000], fn)

    def test_top_is_accounts_notifications_appearance_and_the_rest_is_under_collapsed_advanced(self):
        # 1.8.16: four plain sections, in this order: accounts, notifications and
        # appearance, prices and plans, advanced. Nothing is dropped.
        a = self.html.index("function renderSettingsPage()")
        t = self.html[a:self.html.index("const adv = document.getElementById('settingsAdvanced')", a)]
        order = [t.index(x) for x in ("accountNamesSectionHtml()", 'id="settingsNotifTop"', "themeSectionHtml()",
                                       "const advancedHtml", "settingsSectionHtml('accounts'", "settingsSectionHtml('notif'",
                                       "settingsSectionHtml('prices', 'Prices and plans', '', seatPriceSectionHtml()",
                                       "settingsSectionHtml('advanced'")]
        self.assertEqual(order, sorted(order))
        adv = t[order[3]:order[4]]
        for fn in ("settingsSourcesHtml(", "opencodeBackendsSectionHtml()", "manualHtml", "openaiHtml",
                   "grokHtml", "grokBotHtml", "aboutSectionHtml()"):
            self.assertIn(fn, adv, fn)
        self.assertIn('id="settingsApp"', t)
        # Advanced is collapsed unless the person opened it
        self.assertIn("advOpen, 'settingsAdvanced'", t)

    def test_wizard_is_skippable_and_can_be_run_again(self):
        self.assertIn('id="wizardOverlay"', self.html)
        self.assertIn("Skip setup", self.html)
        self.assertIn("Run setup again", self.html)
        self.assertIn("wizardSkip", self.html)
        self.assertIn("function wizardGaps", self.html)   # step 3 only appears when there is a gap
        self.assertRegex(self.html, r"if \(g\.seats\.length \|\| g\.backends\.length\) steps\.push\('gaps'\)")

    def test_wizard_saves_through_the_existing_endpoint_only(self):
        a = self.html.index("// First-run setup.")
        b = self.html.index("function accountNamesSectionHtml")
        block = self.html[a:b]
        self.assertEqual(re.findall(r"postJson\('([^']+)'", block), ["/api/settings"])
        self.assertNotIn("fetch(", block)

    def test_no_company_or_person_names_in_the_wizard(self):
        a = self.html.index("// First-run setup.")
        b = self.html.index("function accountNamesSectionHtml")
        self.assertIsNone(re.search(r"\b(solo|tom|orourke)\b", self.html[a:b].lower()))
        self.assertIsNone(re.search(r"\b(solo|orourke)\b", read("setup_wizard.py").lower()))

    def test_the_new_module_is_in_the_import_checks(self):
        self.assertIn("setup_wizard", read(".github/workflows/ci.yml"))
        self.assertIn("setup_wizard", read("Formula/agentic-spend.rb"))


if __name__ == "__main__":
    unittest.main()
