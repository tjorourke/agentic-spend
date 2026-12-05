import datetime
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir))
os.environ.setdefault("AGENTIC_SPEND_DATA_DIR", tempfile.mkdtemp(prefix="agentic-spend-test-"))

import digest  # noqa: E402
import query  # noqa: E402

UTC = datetime.timezone.utc
D = datetime.date


def mb(model, cost, inp=100, out=50, cw=1000, cr=5000):
    return {"modelName": model, "cost": cost, "inputTokens": inp, "outputTokens": out,
            "cacheCreationTokens": cw, "cacheReadTokens": cr}


def day(period, agents):
    """agents: {agent: [modelBreakdowns]}"""
    subs = [{"agent": a, "totalCost": sum(m["cost"] for m in mbs), "modelBreakdowns": mbs} for a, mbs in agents.items()]
    all_mbs = [m for mbs in agents.values() for m in mbs]
    return {"period": period, "totalCost": sum(s["totalCost"] for s in subs), "modelBreakdowns": all_mbs, "agents": subs}


def payload():
    return {
        "daily": [
            day("2026-11-03", {"claude": [mb("opus", 20.0)]}),
            day("2026-11-17", {"claude": [mb("opus", 10.0), mb("sonnet", 2.0)], "codex": [mb("gpt-5", 3.0)]}),
            day("2026-11-18", {"opencode": [mb("m2", 6.0)], "grok": [mb("grok-4", 1.0)]}),
            day("2026-12-02", {"claude": [mb("opus", 4.0)]}),
        ],
        "accountSessions": [
            {"accountUuid": "u-work", "label": "Work", "agent": "claude", "period": "2026-11-03", "totalCost": 20.0,
             "project": "/code/a", "modelBreakdowns": [mb("opus", 20.0)]},
            {"accountUuid": "u-work", "label": "Work", "agent": "claude", "period": "2026-11-17", "totalCost": 9.0,
             "project": "/code/a", "modelBreakdowns": [mb("opus", 9.0)]},
            # Cost in the breakdowns differs from totalCost (a reconciled split): totalCost wins.
            {"accountUuid": "u-me", "label": "Personal", "agent": "claude", "period": "2026-11-17", "totalCost": 2.0,
             "project": "/code/b", "modelBreakdowns": [mb("sonnet", 1.0)]},
            {"accountUuid": "u-me", "label": "Personal", "agent": "claude", "period": "2026-12-02", "totalCost": 4.0,
             "project": "/code/b", "modelBreakdowns": [mb("opus", 4.0)]},
            {"accountUuid": "grok-x", "agent": "grok", "period": "2026-11-18", "totalCost": 1.0, "project": "/x"},
        ],
        "sources": [
            {"id": "u-work", "tool": "claude", "provider": "anthropic", "label": "Work", "kind": "official-live", "maxUsage": {"x": 1}},
            {"id": "u-me", "tool": "claude", "provider": "anthropic", "label": "Personal", "kind": "none"},
            {"id": "codex", "tool": "codex", "provider": "openai", "label": "Codex", "kind": "manual", "coveredByPlan": True},
            {"id": "opencode", "tool": "opencode", "label": "OpenCode", "kind": "backends",
             "opencodeBackends": None},
            {"id": "grok-cli", "tool": "grok-cli", "provider": "xai", "label": "Grok CLI", "kind": "local-live", "costKnown": True},
            {"id": "grok-bot", "tool": "grok-bot", "grokBot": True, "kind": "official-cached"},
        ],
        "opencodeBackends": {"found": True,
                             "providers": {"bedrock": {"label": "Amazon Bedrock", "realSpend": True},
                                           "gw": {"label": "Company gateway", "realSpend": False}},
                             "daily": {"2026-11-18": {"m2": {"bedrock": 0.5, "gw": 0.5}}}},
        "plans": {"grok": {"plan": "Super", "coveredByPlan": True}},
        "usageHistory": {"claude": [{"accountUuid": "u-work", "time": "2026-11-17T10:00:00+00:00", "sevenDayPercent": 40}],
                         "codex": []},
        "grokBot": {"accounts": []},
        "maxUsage": [],
        "planDetection": [], "planHistory": {"keys": {}},
    }


def payload_with_backends():
    p = payload()
    for s in p["sources"]:
        if s["id"] == "opencode":
            s["opencodeBackends"] = p["opencodeBackends"]
    return p


class RangeTests(unittest.TestCase):
    T = D(2026, 12, 5)  # a Saturday

    def test_presets(self):
        r = lambda p: query.resolve_range(p, today=self.T, payload=payload())
        self.assertEqual(r("today"), (self.T, self.T))
        self.assertEqual(r("this_week"), (D(2026, 11, 30), self.T))
        self.assertEqual(r("last_week"), (D(2026, 11, 23), D(2026, 11, 29)))
        self.assertEqual(r("this_month"), (D(2026, 12, 1), self.T))
        self.assertEqual(r("last_month"), (D(2026, 11, 1), D(2026, 11, 30)))
        self.assertEqual(r("last_7_days"), (D(2026, 11, 29), self.T))
        self.assertEqual(r("all"), (D(2026, 11, 3), self.T))
        self.assertEqual(r(None), (D(2026, 12, 1), self.T))
        self.assertRaises(ValueError, r, "fortnight")

    def test_explicit_range(self):
        self.assertEqual(query.resolve_range(start="2026-11-10", end="2026-11-12", today=self.T), (D(2026, 11, 10), D(2026, 11, 12)))
        self.assertEqual(query.resolve_range(start="2026-11-10", today=self.T), (D(2026, 11, 10), self.T))
        self.assertRaises(ValueError, query.resolve_range, start="2026-11-12", end="2026-11-10")
        self.assertRaises(ValueError, query.resolve_range, start="soon")

    def test_previous_range(self):
        pr = query.previous_range
        self.assertEqual(pr(D(2026, 12, 1), D(2026, 12, 5)), (D(2026, 11, 1), D(2026, 11, 5)))
        self.assertEqual(pr(D(2026, 12, 1), D(2026, 12, 5), "full_previous"), (D(2026, 11, 1), D(2026, 11, 30)))
        self.assertEqual(pr(D(2026, 3, 1), D(2026, 3, 31)), (D(2026, 2, 1), D(2026, 2, 28)))
        self.assertEqual(pr(D(2026, 3, 1), D(2026, 3, 30)), (D(2026, 2, 1), D(2026, 2, 28)))  # capped
        self.assertEqual(pr(D(2026, 10, 1), D(2026, 11, 30)), (D(2026, 8, 1), D(2026, 9, 30)))
        self.assertEqual(pr(D(2026, 11, 30), D(2026, 12, 6)), (D(2026, 11, 23), D(2026, 11, 29)))
        self.assertRaises(ValueError, pr, D(2026, 12, 1), D(2026, 12, 5), "sideways")

    def test_segments(self):
        self.assertEqual(query.week_segments(D(2026, 11, 28), D(2026, 12, 2)),
                         [(D(2026, 11, 28), D(2026, 11, 29)), (D(2026, 11, 30), D(2026, 12, 2))])
        self.assertEqual(query.month_segments(D(2026, 11, 28), D(2026, 12, 2)),
                         [(D(2026, 11, 28), D(2026, 11, 30)), (D(2026, 12, 1), D(2026, 12, 2))])


class QueryTests(unittest.TestCase):
    T = D(2026, 12, 5)

    def q(self, p=None, **kw):
        kw.setdefault("today", self.T)
        kw.setdefault("tz", UTC)
        kw.setdefault("allowance", [])
        return query.run_query(p or payload_with_backends(), **kw)

    def test_totals_match_ccusage_daily(self):
        r = self.q(period="last_month")
        self.assertEqual(r["totals"]["cost"], 42.0)  # 20 + 15 + 7
        # Tokens: input + output only, never cache.
        self.assertEqual(r["totals"]["tokens"], (100 + 50) * 6)
        self.assertEqual(r["totals"]["cacheRead"], 5000 * 6)
        self.assertEqual(r["totals"]["input"], 600)

    def test_real_covered_match_weekly_report(self):
        p = payload_with_backends()
        start, end = D(2026, 11, 16), D(2026, 11, 22)
        peaks = {r["key"]: r["peakPct"] for r in digest.plan_peaks(p, start, end, UTC, [])}
        want = digest.week_spend(p, start, end, peaks)
        r = self.q(p, start="2026-11-16", end="2026-11-22")
        self.assertAlmostEqual(r["totals"]["real"], round(want["real"], 2))
        self.assertAlmostEqual(r["totals"]["covered"], round(want["covered"], 2))
        # Work was under its limit -> covered; Personal has no plan -> real; codex manual covered;
        # Grok CLI with a known plan covered; OpenCode split by backend.
        by = {x["account"]: x for x in self.q(p, start="2026-11-16", end="2026-11-22", group_by=["account"])["rows"]}
        self.assertEqual(by["u-work"]["covered"], 9.0)
        self.assertEqual(by["u-me"]["real"], 2.0)
        self.assertEqual(by["codex"]["covered"], 3.0)
        self.assertEqual(by["grok-cli"]["covered"], 1.0)
        self.assertEqual(by["opencode:bedrock"]["real"], 3.0)
        self.assertEqual(by["opencode:gw"]["covered"], 3.0)
        # ccusage's daily Claude figure beyond the session rows stays visible, as not known.
        self.assertEqual(by["unattributed"]["unknown"], 1.0)

    def test_no_readings_is_unknown(self):
        r = self.q(start="2026-11-02", end="2026-11-08", group_by=["status"])
        self.assertEqual({x["status"]: x["cost"] for x in r["rows"]}, {"unknown": 20.0})

    def test_group_by_dimensions(self):
        r = self.q(period="last_month", group_by=["tool"])
        self.assertEqual({x["tool"]: x["cost"] for x in r["rows"]},
                         {"claude": 32.0, "codex": 3.0, "opencode": 6.0, "grok-cli": 1.0})
        self.assertEqual(next(x for x in r["rows"] if x["tool"] == "grok-cli")["toolLabel"], "Grok CLI")
        r = self.q(period="last_month", group_by=["project"])
        projects = {x["project"]: x["cost"] for x in r["rows"]}
        self.assertEqual(projects["/code/a"], 29.0)
        self.assertEqual(projects[query.NO_PROJECT], 10.0)  # codex, opencode, grok
        r = self.q(period="last_month", group_by=["model"])
        models = {x["model"]: x["cost"] for x in r["rows"]}
        self.assertEqual(models["opus"], 29.0)
        self.assertEqual(models["unknown"], 1.0)  # the unattributed Claude remainder
        r = self.q(period="all", group_by=["month"], sort="key")
        self.assertEqual([(x["month"], x["cost"]) for x in r["rows"]], [("2026-11", 42.0), ("2026-12", 4.0)])
        r = self.q(period="last_month", group_by=["week"], sort="key")
        self.assertEqual([x["week"] for x in r["rows"]], ["2026-11-02", "2026-11-16"])
        r = self.q(period="last_month", group_by=["provider"])
        self.assertIn("anthropic", {x["provider"] for x in r["rows"]})
        self.assertRaises(ValueError, self.q, group_by=["colour"])

    def test_filters(self):
        r = self.q(period="last_month", filters={"tool": "claude"})
        self.assertEqual(r["totals"]["cost"], 32.0)
        r = self.q(period="last_month", filters={"account": ["Personal"]})  # by label
        self.assertEqual(r["totals"]["cost"], 2.0)
        self.assertRaises(ValueError, self.q, filters={"colour": "red"})

    def test_compare_with_delta(self):
        r = self.q(period="this_month", group_by=["tool"], compare=True)
        self.assertEqual(r["previous"]["range"], {"start": "2026-11-01", "end": "2026-11-05", "days": 5})
        self.assertEqual(r["previous"]["totals"]["cost"], 20.0)
        self.assertEqual(r["delta"]["cost"], {"change": -16.0, "pct": -80.0})
        r = self.q(period="this_month", compare=True, compare_mode="full_previous")
        self.assertEqual(r["previous"]["totals"]["cost"], 42.0)
        # A group only in the previous period still shows, with zero now.
        r = self.q(period="this_month", group_by=["tool"], compare=True, compare_mode="full_previous")
        codex = next(x for x in r["rows"] if x["tool"] == "codex")
        self.assertEqual((codex["cost"], codex["previous"]["cost"], codex["delta"]["cost"]["pct"]), (0.0, 3.0, -100.0))
        r = self.q(start="2026-12-01", end="2026-12-05", compare_start="2026-11-17", compare_end="2026-11-17")
        self.assertEqual(r["previous"]["totals"]["cost"], 15.0)

    def test_payer(self):
        pm = {"u-work": "company", "u-me": "me", "grok": "me", "opencode:gw": "company"}
        r = self.q(period="last_month", group_by=["payer"], payer_map=pm)
        by = {x["payer"]: x for x in r["rows"]}
        self.assertEqual(by["company"]["cost"], 29.0 + 3.0)   # work + the gateway backend
        self.assertEqual(by["me"]["cost"], 2.0 + 1.0)         # personal + grok cli via its alias
        self.assertEqual(by["unlabelled"]["cost"], 3.0 + 3.0 + 1.0)  # codex, bedrock, unattributed
        # Work's 3 Nov usage had no plan readings that week, so it is not known.
        self.assertEqual((by["company"]["covered"], by["company"]["unknown"]), (12.0, 20.0))

    def test_limit_and_notes(self):
        r = self.q(period="last_month", group_by=["model"], limit=1)
        self.assertTrue(r["truncated"])
        self.assertEqual(len(r["rows"]), 1)
        self.assertTrue(any("cache excluded" in n for n in r["notes"]))

    def test_read_only(self):
        p = payload_with_backends()
        import copy
        before = copy.deepcopy(p)
        self.q(p, period="all", group_by=["tool", "account"], compare=True, include_seats=True)
        self.assertEqual(p, before)


class SeatTests(unittest.TestCase):
    def test_seats_by_month_and_payer(self):
        p = payload()
        p["maxUsage"] = [{"accountUuid": "u-work", "label": "Work"}]
        p["seatPrices"] = {"u-work": {"amount": 30.0, "currency": "USD"}}
        s = query.seats(p, D(2026, 11, 1), D(2026, 12, 5), today=D(2026, 12, 5), payer_map={"u-work": "company"})
        row = next(r for r in s["rows"] if r["key"] == "u-work")
        self.assertEqual(len(row["months"]), 2)
        self.assertEqual(row["seatForPeriod"], 60.0)  # Nov whole month + Dec to date counts as the month
        self.assertEqual(s["byPayer"], {"company": {"USD": 60.0}})


class PlansTests(unittest.TestCase):
    def test_plan_on_a_date(self):
        p = payload()
        p["planDetection"] = [{"key": "grok", "provider": "xai", "planId": "xai/ultra", "planLabel": "Ultra"}]
        p["planHistory"] = {"keys": {"grok": [
            {"planId": "xai/ultra", "planLabel": "Ultra", "from": "2026-11-01"},
            {"planId": "xai/super", "planLabel": "Super", "from": "2026-12-03"}]}}
        rows = query.plans(p, day="2026-11-20", today=D(2026, 12, 5))
        grok = next(r for r in rows if r["key"] == "grok")
        self.assertEqual(grok["planOn"]["planLabel"], "Ultra")
        self.assertEqual(len(grok["history"]), 2)
        grok = next(r for r in query.plans(p, day="2026-12-04", today=D(2026, 12, 5)) if r["key"] == "grok")
        self.assertEqual(grok["planOn"]["planLabel"], "Super")
        self.assertEqual([r["key"] for r in query.plans(p, key="grok", today=D(2026, 12, 5))], ["grok"])


if __name__ == "__main__":
    unittest.main()
