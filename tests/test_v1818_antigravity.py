"""Antigravity CLI (agy): how it is billed, who pays, labels, and, when a
ccusage binary is available, the model ids `agy models` lists priced against
Google's Gemini Developer API page (https://ai.google.dev/gemini-api/docs/pricing,
read 7 Dec 2026). All data here is synthetic: see tests/agy_fixture.py."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
os.environ.setdefault("AGENTIC_SPEND_DATA_DIR", tempfile.mkdtemp(prefix="agentic-spend-test-"))

import agy_fixture  # noqa: E402
import antigravity_backend  # noqa: E402
import ccusage_bin  # noqa: E402
import ccusage_sources  # noqa: E402
import payers  # noqa: E402
import provider_usage  # noqa: E402
import query  # noqa: E402
import server  # noqa: E402
from test_v180_features import NODE, run_js  # noqa: E402

SENTINEL_KEY = "not-a-real-key-0000"


def write_settings(home, text):
    folder = os.path.join(home, ".gemini", "antigravity-cli")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "settings.json"), "w") as f:
        f.write(text)


class DetectTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home)

    def test_gemini_api_key_is_pay_as_you_go(self):
        write_settings(self.home, '{"modelProvider": "gemini", "trustedWorkspaces": ["/x"]}')
        out = antigravity_backend.detect(self.home)
        self.assertEqual((out["found"], out["auth"], out["billing"]), (True, "api-key", "payg"))
        self.assertIn("per token", out["note"])

    def test_no_model_provider_is_a_google_account_and_not_guessed(self):
        write_settings(self.home, '{"trustedWorkspaces": []}')
        out = antigravity_backend.detect(self.home)
        self.assertEqual((out["found"], out["auth"], out["billing"]), (True, "account", "unknown"))
        self.assertIn("Google account", out["note"])

    def test_unrecognised_value_unreadable_and_missing_settings_stay_unknown(self):
        for text in ('{"modelProvider": "vertex"}', "not json", "[1, 2]", '{"modelProvider": 3}'):
            write_settings(self.home, text)
            out = antigravity_backend.detect(self.home)
            self.assertEqual((out["auth"], out["billing"]), ("unknown", "unknown"), text)
        empty = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, empty)
        self.assertEqual(antigravity_backend.detect(empty),
                         {"found": False, "auth": "unknown", "billing": "unknown", "note": None})

    def test_conversations_folder_alone_counts_as_found(self):
        os.makedirs(os.path.join(self.home, ".gemini", "antigravity-cli", "conversations"))
        self.assertTrue(antigravity_backend.detect(self.home)["found"])

    def test_never_reads_keys(self):
        write_settings(self.home, json.dumps({"modelProvider": "gemini", "apiKey": SENTINEL_KEY}))
        old = os.environ.get("GEMINI_API_KEY")
        os.environ["GEMINI_API_KEY"] = SENTINEL_KEY
        self.addCleanup(lambda: os.environ.pop("GEMINI_API_KEY", None) if old is None else os.environ.update(GEMINI_API_KEY=old))
        self.assertNotIn(SENTINEL_KEY, json.dumps(antigravity_backend.detect(self.home)))


class PayerAndLabelTests(unittest.TestCase):
    PAYG = {"antigravity": {"found": True, "auth": "api-key", "billing": "payg"}}
    ACCOUNT = {"antigravity": {"found": True, "auth": "account", "billing": "unknown"}}

    def test_api_key_follows_the_pay_as_you_go_choice(self):
        rules = payers.rules({"payAsYouGo": "work"}, self.PAYG)
        self.assertIn("antigravity", rules.payg)
        self.assertEqual(rules.explain(["antigravity", "antigravity"]), ("work", "pay-as-you-go choice"))

    def test_the_tools_own_setting_wins(self):
        rules = payers.rules({"payAsYouGo": "work", "accounts": {"antigravity": "personal"}}, self.PAYG)
        self.assertEqual(rules.explain(["antigravity"]), ("personal", "setting: antigravity"))

    def test_nothing_is_assumed_without_a_choice_or_on_a_google_account(self):
        self.assertEqual(payers.rules({}, self.PAYG).explain(["antigravity"]), ("unlabelled", None))
        self.assertEqual(payers.rules({"payAsYouGo": "work"}, self.ACCOUNT).explain(["antigravity"]), ("unlabelled", None))
        self.assertNotIn("antigravity", payers.rules({}, {}).payg)

    def test_the_settings_key_is_accepted(self):
        self.assertEqual(payers.validate_body({"accounts": {"antigravity": "work"}}), {"accounts": {"antigravity": "work"}})

    def test_source_row_names_the_tool_provider_and_billing(self):
        info = antigravity_backend.detect(self._home('{"modelProvider": "gemini"}'))
        src = server.build_sources([], [], None, False, None, {}, {"agents": {"antigravity": 1.0}},
                                   provider_usage.AGENT_PROVIDER, antigravity=info)
        row = next(s for s in src if s["tool"] == "antigravity")
        self.assertEqual((row["label"], row["provider"], row["kind"]), ("Antigravity", "google", "none"))
        self.assertIn("Gemini API key", row["note"])

    def test_a_manual_plan_note_still_wins(self):
        src = server.build_sources([], [], None, False, None, {"antigravity": {"plan": "AI Pro", "note": "mine", "coveredByPlan": True}},
                                   {"agents": {"antigravity": 1.0}}, provider_usage.AGENT_PROVIDER,
                                   antigravity={"note": "from settings"})
        row = next(s for s in src if s["tool"] == "antigravity")
        self.assertEqual((row["note"], row["kind"], row["coveredByPlan"]), ("mine", "manual", True))

    def test_facts_carry_the_tool_label_provider_and_payer(self):
        payload = {
            "daily": [{"period": "2026-12-07", "agents": [{"agent": "antigravity", "totalCost": 0.011526, "modelBreakdowns": [
                {"modelName": "gemini-4-neon", "cost": 0.011526, "inputTokens": 3420, "outputTokens": 2,
                 "cacheCreationTokens": 0, "cacheReadTokens": 5840}]}]}],
            "sources": [{"id": "antigravity", "tool": "antigravity", "provider": "google", "label": "Antigravity", "kind": "none"}],
            "agentProvider": provider_usage.AGENT_PROVIDER,
            "antigravity": self.PAYG["antigravity"],
            "planDetection": [], "planHistory": {"keys": {}}, "maxUsage": [], "accountSessions": [],
            "usageHistory": {"claude": [], "codex": []}, "grokBot": {"accounts": []},
        }
        import datetime
        day = datetime.date(2026, 12, 7)
        facts = query.build_facts(payload, day, day, tz=datetime.timezone.utc, payer_map={"payAsYouGo": "work"})
        self.assertEqual(len(facts), 1)
        f = facts[0]
        self.assertEqual((f["tool"], f["accountLabel"], f["provider"], f["model"], f["payer"], f["status"]),
                         ("antigravity", "Antigravity", "google", "gemini-4-neon", "work", "real"))

    def _home(self, settings):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home)
        write_settings(home, settings)
        return home


@unittest.skipUnless(NODE, "node not installed")
class DashboardTests(unittest.TestCase):
    def rows(self, sources, antigravity):
        import json as j
        return run_js(
            ["whoPaysItems", "nameableAccounts", "isUnlabelledAccount", "formatPlanDetail", "planLabelForKey",
             "signInMethodLabel", "whoPaysGroupForOpenCode"],
            "const data = %s;\n"
            "function sourcePresent(t) { return (data.sources || []).some(s => s.tool === t); }\n"
            "function grokBotAccounts() { return []; }\n"
            "out.items = whoPaysItems().map(i => ({ key: i.key, group: i.group, title: i.title, detail: i.detail }));"
            % j.dumps({"sources": sources, "antigravity": antigravity, "accounts": []}))["items"]

    def test_who_pays_lists_antigravity_once_it_has_data(self):
        items = self.rows([{"id": "antigravity", "tool": "antigravity"}], {"auth": "api-key"})
        self.assertEqual(items, [{"key": "antigravity", "group": "gemini", "title": "Antigravity",
                                  "detail": "Gemini API key · pay as you go"}])
        self.assertEqual(self.rows([{"id": "antigravity", "tool": "antigravity"}], {"auth": "account"})[0]["detail"],
                         "signed in with a Google account")
        self.assertEqual(self.rows([], None), [])


# Prices per 1M tokens in USD from https://ai.google.dev/gemini-api/docs/pricing
# (read 7 Dec 2026): (input, output including thinking, cached input).
GOOGLE_PRICES = {
    "gemini-4-neon": (3.00, 15.00, 0.15),
    "gemini-4-hydrogen": (1.50, 7.50, 0.075),
    "gemini-3.8-flash": (0.75, 3.75, 0.075),   # to 31 Dec 2026; 1.50 / 7.50 / 0.15 from 1 Jan 2027
    "gemini-3.6-flash": (0.75, 3.75, 0.075),   # same schedule as 3.8 Flash
    "gemini-3.1-pro": (2.00, 12.00, 0.20),     # prompts up to 200k tokens
}
# Not asserted to the cent, only that they price at all: Google lists carbon at
# 4.00 / 20.00 / 0.20 and argon (deprecated, routed to carbon rates from 15 Dec
# 2026) the same, but ccusage 20.1.2's embedded snapshot, which `--offline` uses,
# still carries the earlier 2.00 / 10.00 / 0.10. Its online catalogue has 4 / 20.
PRICED_ONLY = ("gemini-4-carbon", "gemini-4-argon")
# gemini-3.7-flash is in `agy models` but not on Google's Gemini API page; ccusage
# prices it like 3.8 Flash from the Vertex page. UNVERIFIED against the API page.
UNVERIFIED = ("gemini-3.7-flash",)
EFFORTS = {
    "gemini-4-neon": ("low", "medium", "high", "xhigh"),
    "gemini-4-carbon": ("low", "medium", "high"),
    "gemini-4-hydrogen": ("low", "medium", "high", "xhigh"),
    "gemini-4-argon": ("low", "medium", "high"),
    "gemini-3.8-flash": ("low", "medium", "high"),
    "gemini-3.7-flash": ("low", "medium", "high"),
    "gemini-3.6-flash": ("low", "medium", "high"),
    "gemini-3.1-pro": ("low", "high"),
}
INPUT, OUTPUT, CACHED = 3420, 26, 5840  # the shape of a real headless call: 24 of the 26 output tokens were thinking


def ccusage_binary():
    found = ccusage_bin.resolve()
    if not found["argv"] or found["source"] == "npx":
        return None
    try:
        r = subprocess.run(found["argv"] + ["--version"], capture_output=True, text=True, timeout=30)
    except OSError:
        return None
    return found["argv"] if r.returncode == 0 and r.stdout.strip().startswith("ccusage 20.") else None


CCUSAGE = ccusage_binary()


@unittest.skipUnless(CCUSAGE, "no ccusage 20.x binary (set AGENTIC_SPEND_CCUSAGE)")
class CcusageEndToEndTests(unittest.TestCase):
    """Real ccusage on synthetic agy databases: the same binary and source the
    app reads. Run with --offline so the result does not depend on the network."""

    def run_ccusage(self, db_setup, *args):
        data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, data)
        os.makedirs(os.path.join(data, "conversations"))
        db_setup(os.path.join(data, "conversations"))
        env = dict(os.environ, ANTIGRAVITY_DATA_DIR=data, LOG_LEVEL="0")
        r = subprocess.run(CCUSAGE + list(args) + ["--json", "--offline"], capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_every_model_id_from_agy_models_is_read_and_priced(self):
        families = {}
        for family, efforts in EFFORTS.items():
            for effort in efforts:
                model = "%s-%s" % (family, effort)
                out = self.run_ccusage(lambda d, m=model: agy_fixture.build(
                    os.path.join(d, "s.db"), m, 1500, inp=INPUT, out=OUTPUT, cache=CACHED, reasoning=24), "antigravity", "session")
                self.assertEqual(len(out["sessions"]), 1, model)
                mb = out["sessions"][0]["modelBreakdowns"][0]
                self.assertTrue(mb["modelName"].startswith(family), (model, mb["modelName"]))
                self.assertFalse(mb.get("missingPricing"), model)
                self.assertGreater(mb["cost"], 0, model)
                self.assertEqual((mb["inputTokens"], mb["cacheReadTokens"]), (INPUT, CACHED), model)
                self.assertEqual(mb["outputTokens"], 2, model)  # visible only; thinking is 24 more, billed as output
                families.setdefault(family, set()).add(round(mb["cost"], 9))
        # a thinking-level suffix never changes the price
        for family, costs in families.items():
            self.assertEqual(len(costs), 1, (family, costs))
        for family, (inp, outp, cached) in GOOGLE_PRICES.items():
            expect = (INPUT * inp + OUTPUT * outp + CACHED * cached) / 1e6
            self.assertAlmostEqual(next(iter(families[family])), expect, places=6, msg=family)
        for family in PRICED_ONLY + UNVERIFIED:
            self.assertIn(family, families)

    def test_the_app_sees_agy_as_a_source_with_data(self):
        out = self.run_ccusage(lambda d: agy_fixture.build(os.path.join(d, "s.db"), "gemini-4-neon-high", 1467),
                               "--sections", "daily", "--by-agent")
        rows = out["daily"]
        self.assertEqual(ccusage_sources.agents_with_data(rows), {"antigravity"})
        present = ccusage_sources.present(rows, [], [])
        self.assertEqual([(p["id"], p["tier"], p["hasData"]) for p in present], [("antigravity", "first-class", True)])
        self.assertAlmostEqual(rows[0]["agents"][0]["totalCost"], 0.011526, places=6)  # 3.00 / 15.00 / 0.15 per 1M


if __name__ == "__main__":
    unittest.main()


# ---- client names, icons and the tab row ---------------------------------

ICON_DIR = os.path.join(ROOT, "icons")


@unittest.skipUnless(NODE, "node not installed")
class ClientNameAndIconTests(unittest.TestCase):
    NAMES = ["agentName", "clientIconHtml"]
    CONSTS = ("AGENT_NAMES", "CLIENT_ICONS", "CLIENT_ICON_FILE")

    def js(self, body):
        return run_js(self.NAMES, body, consts=self.CONSTS)

    def test_every_ccusage_client_has_a_proper_display_name(self):
        ids = [c[0] for c in ccusage_sources.CATALOG] + ["grok-cli", "grok-bot", "cursor"]
        out = self.js("const ids = %s; ids.forEach(i => { out[i] = agentName(i); });" % json.dumps(ids))
        for cid, name in out.items():
            self.assertNotEqual(name, cid if cid.islower() and cid not in ("pi",) else None, cid)
            self.assertTrue(name[0].isupper() or name == "pi-agent", (cid, name))
        self.assertEqual(out["antigravity"], "Antigravity")
        self.assertEqual(out["gemini"], "Gemini CLI")
        self.assertEqual(out["copilot"], "GitHub Copilot CLI")
        self.assertEqual(self.js("out.x = agentName('some-new-tool');")["x"], "some-new-tool")  # unknown: shown as is

    def test_icon_files_exist_are_safe_svg_and_unknown_falls_back(self):
        import re
        import xml.etree.ElementTree as ET
        files = sorted(f for f in os.listdir(ICON_DIR) if f.endswith(".svg"))
        self.assertIn("unknown.svg", files)
        for f in files:
            text = open(os.path.join(ICON_DIR, f), encoding="utf-8").read()
            root = ET.fromstring(text)  # well formed
            self.assertTrue(root.tag.endswith("svg"), f)
            self.assertTrue(root.get("viewBox"), f)
            for bad in ("<script", "href=", "onload", "<image", "<style"):
                self.assertNotIn(bad, text, f)
            self.assertIsNone(re.search(r"url\((?!#)", text), f)  # only in-file references, never a link out
            self.assertLess(len(text), 4000, f)
        out = self.js("out.known = [...CLIENT_ICONS]; out.grok = clientIconHtml('grok-cli'); out.odd = clientIconHtml('droid'); out.ag = clientIconHtml('antigravity');")
        for cid in out["known"]:
            self.assertIn(cid + ".svg", files, cid)
        self.assertIn("/icons/grok.svg", out["grok"])
        self.assertIn("/icons/unknown.svg", out["odd"])
        self.assertIn("/icons/antigravity.svg", out["ag"])
        for needed in ("claude", "codex", "grok", "antigravity", "opencode", "cursor", "gemini"):
            self.assertIn(needed, out["known"])

    def test_every_icon_is_credited_with_its_licence(self):
        notice = open(os.path.join(ICON_DIR, "NOTICE.md"), encoding="utf-8").read()
        self.assertTrue(os.path.isfile(os.path.join(ICON_DIR, "LOBE-ICONS-LICENSE.txt")))
        self.assertIn("MIT", notice)
        self.assertIn("trademark", notice.lower())
        for f in os.listdir(ICON_DIR):
            if f.endswith(".svg"):
                self.assertIn("`%s`" % f, notice, f)

    def test_tab_row_is_built_with_icons_and_keyboard_support(self):
        html = open(os.path.join(ROOT, "dashboard.html"), encoding="utf-8").read()
        self.assertIn('tabindex="${on ? 0 : -1}"', html)
        self.assertIn("ArrowRight", html)
        self.assertIn(".tool-tab:focus-visible", html)
        self.assertIn(".tool-tab[aria-selected=\"true\"]", html)
        self.assertIn("clientIconHtml(t.tool || t.value)", html)


class IconRouteTests(unittest.TestCase):
    def setUp(self):
        import http.client
        import threading
        self.httpd = server.http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        self.addCleanup(self.httpd.server_close)
        self.conn = lambda: http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)

    def get(self, path):
        c = self.conn()
        c.request("GET", path)
        r = c.getresponse()
        return r.status, r.getheader("Content-Type"), r.read()

    def test_serves_a_known_icon_as_svg(self):
        status, ctype, body = self.get("/icons/antigravity.svg")
        self.assertEqual((status, ctype), (200, "image/svg+xml"))
        self.assertTrue(body.startswith(b"<svg"))

    def test_unknown_name_and_traversal_are_404(self):
        for path in ("/icons/nope.svg", "/icons/../server.py", "/icons/..%2Fserver.py", "/icons/UPPER.svg", "/icons/notice.md"):
            self.assertEqual(self.get(path)[0], 404, path)


# ---- the menu bar app: summary clients, one name map ----------------------

import datetime  # noqa: E402

import client_names  # noqa: E402


class MenuBarSummaryTests(unittest.TestCase):
    USAGE = {
        "generatedAt": "2026-12-07T11:30:00",
        "daily": [{"period": "2026-12-07", "totalCost": 5.02, "modelBreakdowns": [], "agents": [
            {"agent": "claude", "totalCost": 5.0, "modelBreakdowns": [{"inputTokens": 10, "outputTokens": 5}]},
            {"agent": "antigravity", "totalCost": 0.011526, "modelBreakdowns": [
                {"modelName": "gemini-4-neon", "inputTokens": 3420, "outputTokens": 2}]},
            {"agent": "droid", "totalCost": 0.0, "modelBreakdowns": []},
        ]}],
        "planInsights": [{"key": "claude:x", "tool": "claude", "label": "Work Claude", "pct": 40},
                         {"key": "grok-bot:g", "tool": "grok-bot", "label": "Grok", "pct": 10}],
    }

    def summary(self):
        return server.build_summary(self.USAGE, datetime.date(2026, 12, 7))

    def test_a_client_without_a_plan_still_gets_a_line_with_name_icon_and_usage(self):
        clients = self.summary()["clients"]
        self.assertEqual([c["id"] for c in clients], ["claude", "antigravity"])  # biggest first, empty ones left out
        ag = clients[1]
        self.assertEqual((ag["name"], ag["icon"], ag["listUsd"], ag["tokens"]), ("Antigravity", "antigravity", 0.01, 3422))

    def test_plans_carry_their_icon(self):
        icons = {p["key"]: p["icon"] for p in self.summary()["plans"]}
        self.assertEqual(icons, {"claude:x": "claude", "grok-bot:g": "grok"})

    def test_no_usage_today_gives_an_empty_list(self):
        self.assertEqual(server.build_summary({"daily": [], "planInsights": []}, datetime.date(2026, 12, 7))["clients"], [])

    def test_unknown_tool_uses_its_id_and_the_neutral_icon(self):
        self.assertEqual((client_names.name_for("brand-new"), client_names.icon_for("brand-new")), ("brand-new", "unknown"))
        self.assertEqual(client_names.icon_for("grok-cli"), "grok")

    def test_every_icon_named_exists_on_disk(self):
        for stem in list(client_names.ICONS) + [client_names.FALLBACK_ICON]:
            self.assertTrue(os.path.isfile(os.path.join(client_names.icons_dir(), stem + ".svg")), stem)

    @unittest.skipUnless(NODE, "node not installed")
    def test_dashboard_and_server_use_the_same_names_and_icons(self):
        out = run_js([], "out.names = AGENT_NAMES; out.icons = [...CLIENT_ICONS]; out.file = CLIENT_ICON_FILE;",
                     consts=("AGENT_NAMES", "CLIENT_ICONS", "CLIENT_ICON_FILE"))
        self.assertEqual(out["names"], client_names.NAMES)
        self.assertEqual(sorted(out["icons"]), sorted(client_names.ICONS))
        self.assertEqual(out["file"], client_names.ICON_FILE)

    def test_the_swift_app_reads_the_new_fields_and_bundles_the_icons(self):
        def read(*parts):
            with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
                return f.read()
        models, menu, build = read("macos", "Sources", "Models.swift"), read("macos", "Sources", "AgenticSpendApp.swift"), read("macos", "build.sh")
        self.assertIn("let clients: [ClientToday]?", models)
        self.assertIn("let icon: String?", models)
        self.assertIn("ForEach(s.clients ?? [])", menu)
        self.assertIn("Contents/Resources/icons", build)
