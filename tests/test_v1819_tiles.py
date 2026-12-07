"""1.8.19: plan window tiles (own reset and pace target per window), the
badge placement, y-axis decimals, narrow-screen topbar and MCP tool labels."""
import json
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import client_names
import mcp_server
import query
from test_v180_features import html, run_js

TILE_FUNCS = ["fmtClock", "fmtResetDay", "fmtResetIn", "windowTitle", "sessionPaceModel", "windowPaceModel",
              "paceRisk", "paceTargetText", "windowCompareSummary", "planWindowModels", "planTileHtml",
              "planTilesHtml", "planSecondaryHtml"]
TILE_CONSTS = ("DAY_MS", "RISK_WORDS")

# Local-time helpers so the assertions hold in any time zone. "Now" is Monday
# 7 December 2026, 15:38.
PRELUDE = """
  const now = new Date(2026, 11, 7, 15, 38).getTime();
  const at = (d, h, m) => new Date(2026, 11, d, h, m).toISOString();
"""


def js(body, names=TILE_FUNCS):
    return run_js(names, PRELUDE + body, TILE_CONSTS)


class ResetFormattingTests(unittest.TestCase):
    def test_day_words_and_countdown(self):
        out = js("""
          out.today = fmtResetDay(at(7, 18, 30), now);
          out.tomorrow = fmtResetDay(at(8, 9, 5), now);
          out.week = fmtResetDay(at(11, 15, 0), now);
          out.far = fmtResetDay(at(20, 15, 0), now);
          out.in1 = fmtResetIn(at(7, 18, 30), now);
          out.in2 = fmtResetIn(at(11, 15, 0), now);
          out.in3 = fmtResetIn(at(7, 15, 43), now);
          out.in4 = fmtResetIn(at(7, 15, 30), now);
          out.bad = fmtResetDay('nonsense', now);
        """, ["fmtClock", "fmtResetDay", "fmtResetIn"])
        self.assertEqual(out["today"], "today 18:30")
        self.assertEqual(out["tomorrow"], "tomorrow 09:05")
        self.assertEqual(out["week"], "Fri 15:00")
        self.assertEqual(out["far"], "Sun 20 Dec 15:00")
        self.assertEqual(out["in1"], "2h 52m")
        self.assertEqual(out["in2"], "3d 23h")
        self.assertEqual(out["in3"], "5m")
        self.assertEqual(out["in4"], "now")
        self.assertEqual(out["bad"], "")

    def test_window_titles(self):
        out = js("out.t = [5 * 3600, 7 * 86400, 30 * 86400, 3 * 3600, 90 * 60, null].map(windowTitle);", ["windowTitle"])
        self.assertEqual(out["t"], ["Session (5-hour)", "Weekly (7-day)", "30-day window", "3-hour window", "90-minute window", "Usage window"])


CLAUDE_INSIGHT = """
  const insight = {
    key: 'claude:u', pct: 3, resetAt: at(11, 15, 0), windowSeconds: 7 * 86400,
    forecast: { currentPct: 3, projectedPct: 9, resetAt: at(11, 15, 0), hitsLimitAt: null, basis: 'window', confidence: 'normal', ratePerDay: 1.2 },
    compare: { previousPeakPct: 2, currentPeakPct: 3, deltaPct: 1 },
    sessionPace: { currentPct: 3, projectedPct: 7, ratePerHour: 1.2, resetAt: at(7, 18, 30), hitsLimitAt: null, warn: false, thin: true, idle: false, basis: 'readings' },
  };
  const fb = { session: { percent: 3, resetsAt: at(7, 18, 30) }, week: { percent: 3, resetsAt: at(11, 15, 0) } };
"""


class TileTests(unittest.TestCase):
    def tiles(self, extra=""):
        out = js(CLAUDE_INSIGHT + extra + """
          out.models = planWindowModels(insight, fb, now);
          out.html = planTilesHtml(insight, fb, now);
          out.parts = out.html.split('<div class="plan-tile ').slice(1);
        """)
        return out

    def test_two_tiles_each_with_its_own_reset_and_pace(self):
        out = self.tiles()
        self.assertEqual([m["kind"] for m in out["models"]], ["session", "week"])
        session, week = out["parts"]
        self.assertIn("Session (5-hour)", session)
        self.assertIn("Resets today 18:30 (in 2h 52m)", session)
        self.assertIn("On track for 7% by reset (early estimate)", session)
        self.assertNotIn("Fri", session)
        self.assertIn("Weekly (7-day)", week)
        self.assertIn("Resets Fri 15:00 (in 3d 23h)", week)
        self.assertIn("On track for 9% by reset", week)
        self.assertNotIn("today", week)
        self.assertIn("+1 pts vs last week", week)
        self.assertNotIn("vs last week", session)

    def test_tile_has_big_percent_and_full_width_bar(self):
        out = self.tiles()
        for part in out["parts"]:
            self.assertRegex(part, r'<span class="pt-pct tnum">3%</span>')
            self.assertIn('class="pt-bar" role="progressbar"', part)
            self.assertIn('aria-valuenow="3"', part)
            self.assertIn("risk-ok", part)

    def test_risk_colours(self):
        out = js("""
          const mk = o => Object.assign({ projectedPct: 20, hitsLimitAt: null, warn: false, early: false, idle: false, atLimit: false }, o);
          out.ok = paceRisk(mk({}), 10);
          out.warnProjected = paceRisk(mk({ projectedPct: 85 }), 10);
          out.warnCurrent = paceRisk(mk({}), 82);
          out.badProjected = paceRisk(mk({ projectedPct: 130 }), 50);
          out.badHits = paceRisk(mk({ hitsLimitAt: at(8, 1, 0), warn: true }), 50);
          out.earlyHits = paceRisk(mk({ hitsLimitAt: at(8, 1, 0), warn: true, early: true }), 50);
          out.atLimit = paceRisk(mk({ atLimit: true }), 100);
          out.idle = paceRisk(mk({ idle: true }), 10);
          out.none = paceRisk(null, 10);
        """, ["paceRisk"])
        self.assertEqual((out["ok"], out["warnProjected"], out["warnCurrent"], out["badProjected"]),
                         ("ok", "warn", "warn", "bad"))
        self.assertEqual((out["badHits"], out["earlyHits"], out["atLimit"], out["idle"], out["none"]),
                         ("bad", "warn", "bad", "idle", None))

    def test_session_that_will_hit_the_limit_is_red_and_says_when(self):
        out = js(CLAUDE_INSIGHT + """
          insight.sessionPace = { currentPct: 60, projectedPct: 140, ratePerHour: 30, resetAt: at(7, 18, 30), hitsLimitAt: at(7, 17, 5), warn: true, thin: false, idle: false, basis: 'readings' };
          fb.session.percent = 60;
          out.html = planTilesHtml(insight, fb, now);
        """)
        self.assertRegex(out["html"], r'pt-pace risk-bad">Would hit 100% around today 17:05, before it resets')
        self.assertIn("plan-tile risk-bad", out["html"])

    def test_window_that_has_reset_reads_as_reset_not_as_old_usage(self):
        out = js("""
          const w = { kind: 'session', title: 'Session (5-hour)', pct: 80, resetsAt: at(7, 9, 0), state: 'reset', note: '', pace: null, compare: null };
          out.html = planTileHtml(w, now);
        """)
        self.assertIn("Reset today 09:00", out["html"])
        self.assertIn(">0%<", out["html"])
        self.assertIn("No reading since the reset", out["html"])
        self.assertNotIn("risk-", out["html"])

    def test_single_window_plans_get_one_tile_named_for_their_window(self):
        out = js("""
          const codex = { key: 'codex:primary', pct: 12, resetAt: at(10, 15, 40), windowSeconds: 30 * 86400,
            forecast: { currentPct: 12, projectedPct: 30, resetAt: at(10, 15, 40), hitsLimitAt: null, basis: 'window', confidence: 'low', ratePerDay: 0.4, coverageHours: 3 },
            compare: null };
          out.codex = planTilesHtml(codex, { pct: 12, resetsAt: at(10, 15, 40), windowSeconds: 30 * 86400 }, now);
          out.grok = planTilesHtml(null, { pct: 40, resetsAt: at(9, 8, 0), windowSeconds: 7 * 86400, title: 'Weekly limit' }, now);
          out.empty = planTilesHtml(null, {}, now);
        """)
        self.assertIn("30-day window", out["codex"])
        self.assertIn("Resets Thu 15:40", out["codex"])
        self.assertIn("On track for 30% by reset (early estimate)", out["codex"])
        self.assertEqual(out["codex"].count("plan-tile "), 1)
        self.assertIn("Weekly limit", out["grok"])
        self.assertIn("Resets Wed 08:00", out["grok"])
        self.assertEqual(out["empty"], "")

    def test_dollars_move_to_a_secondary_line(self):
        out = js("out.s = planSecondaryHtml(['<span class=\"src-amount\">$0.00 USD credits</span>', '', '$55.89 API-equivalent']); out.e = planSecondaryHtml([null, '']);",
                 ["planSecondaryHtml"])
        self.assertTrue(out["s"].startswith('<div class="plan-secondary">'))
        self.assertIn("$0.00 USD credits</span> · $55.89 API-equivalent", out["s"])
        self.assertEqual(out["e"], "")


class BadgeTests(unittest.TestCase):
    def test_badge_goes_after_the_whole_label_not_inside_the_plan_span(self):
        out = run_js(["insertAfterSrcLabel"], """
          const row = '<span class="src-label">Work Claude <span class="muted">(Claude Team, Premium seat)</span></span><span class="src-extra"></span>';
          out.nested = insertAfterSrcLabel(row, '<B>');
          out.flat = insertAfterSrcLabel('<span class="src-label">Codex</span><i></i>', '<B>');
          out.none = insertAfterSrcLabel('<i></i>', '<B>');
        """)
        self.assertEqual(out["nested"], '<span class="src-label">Work Claude <span class="muted">(Claude Team, Premium seat)</span></span><B><span class="src-extra"></span>')
        self.assertEqual(out["flat"], '<span class="src-label">Codex</span><B><i></i>')
        self.assertEqual(out["none"], "<i></i>")

    def test_header_shows_the_badge_as_its_own_pill(self):
        src = html()
        self.assertIn("plan-row-badge", src)
        self.assertRegex(src, r"\.tier-badge\.plan-row-badge \{[^}]*padding")


class AxisTests(unittest.TestCase):
    def test_small_spend_gets_decimals_and_large_spend_stays_whole(self):
        out = run_js(["axisUsd"], """
          const ticks = (max, d) => [0, 1, 2, 3].slice(0, d + 1).map(i => axisUsd((i / d) * max * 1.15, max * 1.15, d));
          out.tiny = ticks(0.01, 3);
          out.small = ticks(2, 3);
          out.mid = ticks(60, 3);
          out.two = ticks(0.01, 2);
        """)
        self.assertEqual(out["tiny"], ["$0.000", "$0.004", "$0.008", "$0.011"])
        self.assertEqual(out["small"], ["$0.00", "$0.77", "$1.53", "$2.30"])
        self.assertEqual(out["mid"], ["$0", "$23", "$46", "$69"])
        self.assertEqual(len(set(out["two"])), 3)

    def test_no_chart_still_rounds_money_labels_to_whole_dollars(self):
        self.assertNotRegex(html(), r"'\$' \+ Math\.round\(\(i / [23]\) \* niceMax\)")


class NarrowScreenTests(unittest.TestCase):
    def test_topbar_actions_wrap_instead_of_clipping_refresh(self):
        src = html()
        m = re.search(r"@media \(max-width: 760px\) \{([\s\S]*?)\n  \}", src)
        self.assertIsNotNone(m)
        self.assertRegex(m.group(1), r"\.topbar-actions \{[^}]*flex-wrap: wrap")

    def test_tiles_collapse_to_one_column_on_a_narrow_card(self):
        self.assertRegex(html(), r"\.plan-tiles \{[^}]*minmax\(min\(100%, 16rem\), 1fr\)")


class ToolLabelTests(unittest.TestCase):
    def test_every_known_tool_has_a_display_name(self):
        for tool, name in client_names.NAMES.items():
            self.assertIn(query.tool_label(tool), (name, query.TOOL_LABELS.get(tool)), tool)
            self.assertNotEqual(query.tool_label(tool), tool, tool)
        self.assertEqual(query.tool_label("gemini"), "Gemini CLI")
        self.assertEqual(query.tool_label("antigravity"), "Antigravity")
        self.assertEqual(query.tool_label("something-new"), "something-new")

    def test_plan_limits_carry_label_and_both_windows(self):
        p = {"key": "claude:u", "tool": "claude", "label": "Work Claude", "pct": 3, "resetAt": "2026-12-11T15:00:00Z",
             "windowSeconds": 604800, "forecast": {"projectedPct": 9},
             "session": {"percent": 3, "resetsAt": "2026-12-07T18:30:00Z"}, "week": {"percent": 3, "resetsAt": "2026-12-11T15:00:00Z"},
             "sessionPace": {"projectedPct": 7, "resetAt": "2026-12-07T18:30:00Z", "windowSeconds": 18000}, "windowStart": "x"}
        out = mcp_server.Tools._plan_limit(p)
        self.assertEqual(out["toolLabel"], "Claude Code")
        self.assertEqual(out["session"]["resetsAt"], "2026-12-07T18:30:00Z")
        self.assertEqual(out["week"]["resetsAt"], "2026-12-11T15:00:00Z")
        self.assertEqual(out["sessionPace"]["windowSeconds"], 18000)
        self.assertNotIn("windowStart", out)
        gem = mcp_server.Tools._plan_limit({"key": "g", "tool": "gemini"})
        self.assertEqual(gem["toolLabel"], "Gemini CLI")
        self.assertNotIn("session", gem)


if __name__ == "__main__":
    unittest.main()
