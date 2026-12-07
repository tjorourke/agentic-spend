"""1.8.12: a Claude seat is detected from the local account record and its
usage counts as covered with no setup. Profiles come from ~/.claude.json, its
backups and plan-profiles.json; the dashboard shows the plan on the row, the
tab and the 'Nearest its limit' note."""
import datetime
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ.setdefault("AGENTIC_SPEND_DATA_DIR", tempfile.mkdtemp(prefix="agentic-spend-test-"))

import digest  # noqa: E402
import plan_detection  # noqa: E402
from test_v180_features import run_js  # noqa: E402

TEAM_SOURCE = {"id": "t", "tool": "claude", "label": "seat@example.com", "kind": "none", "note": "n",
               "claudePlan": {"planLabel": "Claude Team, Standard seat", "detected": True, "coverage": "covered",
                              "caveat": None, "evidence": ["organizationType=claude_team", "seatTier=team_standard"]}}


class DetectionTests(unittest.TestCase):
    def test_coverage_by_organisation_type(self):
        cov = lambda org: plan_detection.claude_coverage({"organizationType": org})[0]  # noqa: E731
        for org in ("claude_pro", "claude_max", "claude_team", "claude_enterprise"):
            self.assertEqual(cov(org), "covered", org)
        for org in (None, "", "claude_free", "something_new"):
            self.assertEqual(cov(org), "unknown", org)
        self.assertEqual(plan_detection.claude_coverage(None)[0], "unknown")

    def test_detect_all_covers_each_account_once(self):
        profiles = {"a": {"organizationType": "claude_team", "seatTier": "team_tier_1"}}
        out = plan_detection.detect_all([("a", "A"), ("a", "A again"), ("b", "B")], profiles=profiles)
        keys = [e["key"] for e in out]
        self.assertEqual(keys, ["a", "b"])
        self.assertEqual(out[0]["coverage"], "covered")
        self.assertEqual(out[0]["planId"], "claude/team-premium")
        self.assertEqual(out[1]["coverage"], "unknown")

    def test_plan_comes_from_backup_and_saved_profiles_when_not_logged_in(self):
        with tempfile.TemporaryDirectory() as d:
            def write(name, oauth, mtime):
                path = os.path.join(d, name)
                with open(path, "w") as f:
                    json.dump({"oauthAccount": oauth, "primaryApiKey": "sk-should-not-copy"}, f)
                os.utime(path, (mtime, mtime))
                return path
            cur = write("cfg", {"accountUuid": "now", "organizationType": "claude_pro"}, 3000)
            bak = write("bak", {"accountUuid": "was", "organizationType": "claude_team", "seatTier": "team_standard"}, 2000)
            store = os.path.join(d, "plan-profiles.json")
            profiles = plan_detection.scan_claude_profiles(config=cur, backups=[bak], profiles_path=store)
            out = {e["key"]: e for e in plan_detection.detect_all([("now", "Now"), ("was", "Was")], profiles=profiles)}
            self.assertEqual(out["was"]["coverage"], "covered")
            self.assertEqual(out["was"]["planLabel"], "Claude Team, Standard seat")
            # backups rotated away: plan-profiles.json still knows the account
            again = plan_detection.scan_claude_profiles(config=cur, backups=[], profiles_path=store)
            self.assertEqual(plan_detection.detect_all([("was", "Was")], profiles=again)[0]["coverage"], "covered")
            self.assertNotIn("sk-", open(store).read())

    def test_unrecognised_type_is_named_and_not_covered(self):
        out = plan_detection.detect_all([("a", "A")], profiles={"a": {"organizationType": "claude_new_thing"}})[0]
        self.assertEqual(out["coverage"], "unknown")
        self.assertFalse(out["recognised"])
        self.assertIn("claude_new_thing", out["planLabel"])


class DigestTests(unittest.TestCase):
    def payload(self, source):
        return {"daily": [], "sources": [source], "accountSessions": [
            {"accountUuid": "t", "period": "2026-12-02", "totalCost": 10.0, "totalTokens": 1, "modelBreakdowns": []}]}

    def week(self, source):
        return digest.week_spend(self.payload(source), datetime.date(2026, 11, 30), datetime.date(2026, 12, 6), {})

    def test_team_seat_without_readings_counts_as_covered_in_the_digest(self):
        out = self.week(dict(TEAM_SOURCE))
        self.assertEqual((out["real"], out["covered"], out["unknown"]), (0, 10.0, 0))
        self.assertEqual(out["notes"][0]["status"], "covered")

    def test_account_with_no_plan_info_is_still_real_in_the_digest(self):
        out = self.week({"id": "t", "tool": "claude", "label": "x", "kind": "none"})
        self.assertEqual((out["real"], out["covered"]), (10.0, 0))


class DashboardTests(unittest.TestCase):
    ROW_NAMES = ["srcChip", "sourceRow"]

    def row(self, source, estimate=258.57):
        out = run_js(self.ROW_NAMES, """
          const isUnlabelledAccount = () => false;
          const planInsight = () => null, planInsightHtml = () => '';
          out.row = sourceRow(%s, %s, '', null);
        """ % (json.dumps(source), estimate))
        return out["row"]

    def test_team_row_shows_plan_covered_and_why_there_is_no_limit(self):
        row = self.row(TEAM_SOURCE)
        self.assertEqual(row["cls"], "src-ok")
        self.assertIn("Claude Team, Standard seat", row["html"])
        self.assertIn(">covered<", row["html"])
        self.assertIn("not exposing limit readings", row["html"])
        self.assertIn("seatTier=team_standard", row["title"])
        self.assertIn("~/.claude.json", row["title"])

    def test_enterprise_row_carries_its_caveat(self):
        src = json.loads(json.dumps(TEAM_SOURCE))
        src["claudePlan"].update(planLabel="Claude Enterprise", caveat=plan_detection.ENTERPRISE_CAVEAT)
        row = self.row(src)
        self.assertEqual(row["cls"], "src-ok")
        self.assertIn("API rates", row["html"])

    def test_unknown_plan_row_stays_an_estimate(self):
        src = {"id": "u", "tool": "claude", "label": "x@example.com", "kind": "none", "note": "n",
               "claudePlan": {"planLabel": "Claude plan not recognised (claude_new_thing)", "detected": False,
                              "coverage": "unknown", "caveat": None, "evidence": []}}
        row = self.row(src)
        self.assertEqual(row["cls"], "")
        self.assertIn("ESTIMATE", row["html"])
        self.assertIn("$258.57 list", row["html"])
        self.assertIn("Not counted as covered", row["title"])

    def test_row_with_no_plan_info_is_unchanged(self):
        src = {"id": "p", "tool": "claude", "label": "x@example.com", "kind": "none", "note": "n"}
        row = self.row(src)
        self.assertEqual(row["cls"], "")
        self.assertIn("ESTIMATE", row["html"])
        self.assertNotIn("covered", row["html"])

    def test_row_with_readings_gets_the_plan_name_and_covered_amount(self):
        src = {"id": "r", "tool": "claude", "label": "x@example.com", "kind": "official-live", "note": "n",
               "claudePlan": TEAM_SOURCE["claudePlan"],
               "maxUsage": {"label": "x@example.com", "live": True, "session": {"percent": 5}, "week": {"percent": 9},
                            "usageCredits": {}}}
        out = run_js(["srcChip", "srcMiniBar", "sourceRow"], """
          const isUnlabelledAccount = () => false, planWindowLabel = () => '', liveAgeLabel = () => 'live';
          const allowanceSparkHtml = () => '', planInsight = () => null, planInsightHtml = () => '';
          const planValueHtml = () => '', paceText = () => '', fmtCredits = () => '', data = {teamValue: []};
          const planTilesHtml = () => '<div class="plan-tiles"></div>', planSecondaryHtml = parts => parts.filter(Boolean).join(' · ');
          out.row = sourceRow(%s, 10, '', null);
        """ % json.dumps(src))
        row = out["row"]
        self.assertEqual(row["cls"], "src-ok")
        self.assertIn("(Claude Team, Standard seat)", row["html"])
        self.assertIn(">covered<", row["html"])

    def test_no_readings_note_says_the_plan_was_detected(self):
        out = run_js(["noPlanReadingsNote"], """
          const S = [%s, {id: 'u', tool: 'claude', claudePlan: {detected: false, planLabel: 'unknown plan'}}];
          out.team = noPlanReadingsNote(S, 'account:t');
          out.claude = noPlanReadingsNote(S, 'claude');
          out.unknown = noPlanReadingsNote(S, 'account:u');
          out.all = noPlanReadingsNote(S, 'all');
          out.codex = noPlanReadingsNote(S, 'codex');
        """ % json.dumps(TEAM_SOURCE))
        self.assertEqual(out["team"], "Plan detected: Claude Team, Standard seat. Claude Code is not exposing limit readings for it.")
        self.assertEqual(out["claude"], out["team"])
        for k in ("unknown", "all", "codex"):
            self.assertEqual(out[k], "No plan limit readings for this view yet.", k)

    def test_tab_shows_the_detected_plan_without_changing_its_label(self):
        out = run_js(["agentName", "toolTabsFrom"], """
          out.tabs = toolTabsFrom(new Set(['claude']), [
            {id: 't', label: 'seat@example.com', claudePlan: {detected: true, planLabel: 'Claude Team, Standard seat'}},
            {id: 'u', label: 'other@example.com', claudePlan: {detected: false, planLabel: 'unknown plan'}},
            {id: 'n', label: 'plain@example.com'}]);
        """, consts=["AGENT_NAMES"])
        tabs = out["tabs"]
        self.assertEqual([t["label"] for t in tabs[1:]], ["seat@example.com", "other@example.com", "plain@example.com"])
        self.assertEqual([t.get("plan") for t in tabs[1:]], ["Team, Standard seat", None, None])


if __name__ == "__main__":
    unittest.main()
