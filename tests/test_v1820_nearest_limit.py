"""1.8.20: "Nearest its limit" compares the 5-hour session, the weekly window
and a limit rejection Claude Code recorded, and says "At limit" at 100%."""
import datetime
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import limit_hits
from test_v180_features import html, run_js

FUNCS = ["limitWindowLive", "limitCandidates", "nearestLimit", "limitResetText", "fmtClock", "fmtResetDay",
         "windowTitle"]
CONSTS = ("DAY_MS",)

PRELUDE = """
  const now = new Date(2026, 11, 15, 13, 44).getTime();
  const at = (d, h, m) => new Date(2026, 11, d, h, m).toISOString();
  const work = (session, week, hit) => ({
    key: 'claude:w', tool: 'claude', label: 'Work Claude', pct: week, resetAt: at(18, 15, 0), windowSeconds: 7 * 86400,
    session: { percent: session, resetsAt: at(15, 14, 0), state: 'current' },
    week: { percent: week, resetsAt: at(18, 15, 0), state: 'current' },
    limitHit: hit || null,
  });
  const pick = (list) => { const n = nearestLimit(list, now); return n && { label: n.plan.label, kind: n.kind, window: n.window, pct: n.pct, hit: !!n.hit, reset: limitResetText(n.resetAt, now) }; };
"""


def js(body):
    return run_js(FUNCS, PRELUDE + body, CONSTS)


class NearestLimitTests(unittest.TestCase):
    def test_session_beats_weekly_when_the_session_is_higher(self):
        out = js("out.n = pick([work(80, 32)]);")
        self.assertEqual(out["n"]["kind"], "session")
        self.assertEqual(out["n"]["pct"], 80)
        self.assertEqual(out["n"]["window"], "Session (5-hour)")
        self.assertEqual(out["n"]["reset"], "14:00")

    def test_weekly_wins_when_it_is_the_higher_window(self):
        out = js("out.n = pick([work(10, 64)]);")
        self.assertEqual((out["n"]["kind"], out["n"]["pct"], out["n"]["window"]), ("week", 64, "Weekly (7-day)"))
        self.assertEqual(out["n"]["reset"], "Fri 15:00")

    def test_session_at_100_is_at_limit_even_though_weekly_is_low(self):
        out = js("out.n = pick([work(100, 32)]); out.c = limitCandidates([work(100, 32)], now).length;")
        self.assertEqual((out["n"]["kind"], out["n"]["pct"]), ("session", 100))
        self.assertEqual(out["c"], 2)

    def test_weekly_at_100_is_at_limit(self):
        out = js("out.n = pick([work(20, 100)]);")
        self.assertEqual((out["n"]["kind"], out["n"]["pct"]), ("week", 100))

    def test_recorded_spend_limit_hit_counts_as_the_session_being_at_limit(self):
        out = js("""
          const hit = { window: 'five_hour', resetsAt: at(15, 14, 0), spendCap: true, spendCapReason: 'org_spend_cap_reached', at: at(15, 13, 37), message: 'hit' };
          out.n = pick([work(96, 32, hit)]);
          out.cap = nearestLimit([work(96, 32, hit)], now).hit.spendCap;
        """)
        self.assertEqual((out["n"]["kind"], out["n"]["pct"], out["n"]["hit"]), ("session", 100, True))
        self.assertTrue(out["cap"])

    def test_a_hit_whose_reset_has_passed_is_ignored(self):
        out = js("""
          const hit = { window: 'five_hour', resetsAt: at(15, 13, 0), spendCap: true };
          out.n = pick([work(20, 32, hit)]);
        """)
        self.assertFalse(out["n"]["hit"])
        self.assertEqual(out["n"]["pct"], 32)

    def test_a_window_that_has_reset_is_not_counted(self):
        out = js("""
          const p = work(100, 32);
          p.session = { percent: 100, resetsAt: at(15, 9, 0), state: 'reset' };
          out.n = pick([p]);
        """)
        self.assertEqual((out["n"]["kind"], out["n"]["pct"]), ("week", 32))

    def test_other_plans_compete_and_the_highest_wins(self):
        out = js("""
          const grok = { key: 'grok-bot:g', tool: 'grok-bot', label: 'Personal Grok', pct: 90, resetAt: at(20, 9, 6), windowSeconds: 7 * 86400 };
          const codex = { key: 'codex:primary', tool: 'codex', label: 'Codex', pct: 5, resetAt: at(15, 16, 7), windowSeconds: 5 * 3600 };
          out.a = pick([work(40, 32), grok, codex]);
          out.b = pick([work(100, 32), grok, codex]);
          out.c = pick([codex]);
          out.none = nearestLimit([], now);
        """)
        self.assertEqual((out["a"]["label"], out["a"]["pct"]), ("Personal Grok", 90))
        self.assertEqual((out["b"]["label"], out["b"]["kind"]), ("Work Claude", "session"))
        self.assertEqual(out["c"]["window"], "Session (5-hour)")
        self.assertIsNone(out["none"])

    def test_headline_markup_names_the_window_and_has_an_at_limit_state(self):
        src = html()
        self.assertIn("nearestLimit(planInsightsForFilter(data.planInsights, agent))", src)
        self.assertIn(">At limit <span", src)
        self.assertIn("Spend limit reached", src)


def _write(path, records):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")


class LimitHitScanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = os.path.join(self.tmp.name, "claude")
        self.env = {"CLAUDE_CONFIG_DIR": self.cfg}

    def tearDown(self):
        self.tmp.cleanup()

    def error(self, ts, window="five_hour", reset=None, reason="org_spend_cap_reached"):
        q = {"status": "rejected", "rateLimitType": window, "resetsAt": reset, "overageStatus": "rejected",
             "overageDisabledReason": reason}
        return {"type": "assistant", "timestamp": ts, "isApiErrorMessage": True, "error": "rate_limit",
                "quotaLimits": q, "message": {"content": [{"type": "text", "text": "You've hit your individual spend limit"}]}}

    def test_reads_the_newest_rejection_and_maps_it_to_the_session_owner(self):
        reset = int(datetime.datetime(2026, 12, 15, 14, 0, tzinfo=datetime.timezone.utc).timestamp())
        owner = {"type": "session-owner", "accountUuid": "acct-1"}
        _write(os.path.join(self.cfg, "projects", "p", "s1.jsonl"),
               [owner, self.error("2026-12-15T13:37:23Z", reset=reset)])
        _write(os.path.join(self.cfg, "projects", "p", "s2.jsonl"),
               [owner, self.error("2026-12-15T13:37:55Z", reset=reset)])
        _write(os.path.join(self.cfg, "projects", "p", "s3.jsonl"),
               [{"type": "session-owner", "accountUuid": "acct-2"}, {"type": "assistant", "timestamp": "2026-12-15T13:00:00Z"}])
        hits = limit_hits.scan(env=self.env)
        self.assertEqual(list(hits), ["acct-1"])
        h = hits["acct-1"]
        self.assertEqual(h["at"], "2026-12-15T13:37:55Z")
        self.assertEqual((h["window"], h["resetsAt"]), ("five_hour", "2026-12-15T14:00:00Z"))
        self.assertTrue(h["spendCap"])
        self.assertEqual(h["spendCapReason"], "org_spend_cap_reached")
        self.assertIn("individual spend limit", h["message"])

    def test_other_errors_and_old_files_are_ignored(self):
        _write(os.path.join(self.cfg, "projects", "p", "s1.jsonl"),
               [{"type": "session-owner", "accountUuid": "a"},
                {"type": "assistant", "timestamp": "2026-12-15T13:00:00Z", "isApiErrorMessage": True, "error": "server_error"}])
        old = os.path.join(self.cfg, "projects", "p", "s2.jsonl")
        _write(old, [{"type": "session-owner", "accountUuid": "b"}, self.error("2026-12-10T13:00:00Z")])
        stale = datetime.datetime.now().timestamp() - 3 * 86400
        os.utime(old, (stale, stale))
        self.assertEqual(limit_hits.scan(env=self.env), {})

    def test_missing_projects_folder_is_empty(self):
        self.assertEqual(limit_hits.scan(env=self.env), {})


if __name__ == "__main__":
    unittest.main()
