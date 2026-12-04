"""Plan history that builds itself: recorded tier changes, plan_at, the
month split in team_value, and manual overrides that nothing depends on."""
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

import account_usage  # noqa: E402
import digest  # noqa: E402
import plan_history  # noqa: E402
import seat_prices  # noqa: E402

D = datetime.date
UTC = datetime.timezone.utc


def det(key, plan_id, label=None, provider="xai", **extra):
    out = {"key": key, "provider": provider, "label": key, "planId": plan_id,
           "planLabel": label or plan_id, "detected": bool(plan_id)}
    out.update(extra)
    return out


def row(plan_id, per_month, name=None, provider="xai", currency="USD"):
    return {"provider": provider, "planId": plan_id, "plan": name or plan_id, "billing": "monthly",
            "currency": currency, "perMonth": per_month}


TABLE = {"rows": [row("xai/ultra", 300, "X Subscription Ultra"), row("xai/super", 30, "X Subscription Super"),
                  row("claude/max", 100, "Claude Max", "claude"), row("claude/pro", 20, "Claude Pro", "claude")]}


def hist(*pairs, key="grok"):
    """History for one key from (planId, from) pairs."""
    return {"version": 1, "keys": {key: [{"planId": p, "planLabel": p, "from": f, "fromSource": "first-detected"}
                                           for p, f in pairs]}}


class RecordTests(unittest.TestCase):

    def test_first_run_seeds_from_current_detection_dated_today(self):
        h, changed = plan_history.record([det("grok", "xai/ultra", "Ultra")], plan_history.empty(), today=D(2026, 12, 4))
        self.assertTrue(changed)
        (e,) = h["keys"]["grok"]
        self.assertEqual((e["planId"], e["from"], e["seed"], e["fromSource"]),
                         ("xai/ultra", "2026-12-04", True, "first-detected"))

    def test_same_tier_writes_nothing(self):
        h, _ = plan_history.record([det("grok", "xai/ultra")], plan_history.empty(), today=D(2026, 12, 4))
        h, changed = plan_history.record([det("grok", "xai/ultra")], h, today=D(2026, 12, 5))
        self.assertFalse(changed)
        self.assertEqual(len(h["keys"]["grok"]), 1)

    def test_tier_change_is_recorded_automatically_with_first_detected_date(self):
        h, _ = plan_history.record([det("grok", "xai/ultra")], plan_history.empty(), today=D(2026, 12, 4))
        h, changed = plan_history.record([det("grok", "xai/super")], h, today=D(2026, 12, 21))
        self.assertTrue(changed)
        old, new = h["keys"]["grok"]
        self.assertEqual((new["planId"], new["from"], new["fromSource"], new["seed"]),
                         ("xai/super", "2026-12-21", "first-detected", False))
        self.assertEqual(old["planId"], "xai/ultra")

    def test_billing_period_date_is_used_when_the_provider_reports_one(self):
        h, _ = plan_history.record([det("grok", "xai/ultra")], plan_history.empty(), today=D(2026, 12, 4))
        h, _ = plan_history.record([det("grok", "xai/super", periodStart="2026-12-20")], h, today=D(2026, 12, 23))
        self.assertEqual(h["keys"]["grok"][-1]["from"], "2026-12-20")
        self.assertEqual(h["keys"]["grok"][-1]["fromSource"], "billing-period")

    def test_billing_period_date_that_cannot_be_right_falls_back_to_first_detected(self):
        base, _ = plan_history.record([det("grok", "xai/ultra")], plan_history.empty(), today=D(2026, 12, 4))
        for bad in ("2026-12-30", "2026-11-01", "garbage"):   # future, before the previous entry, not a date
            h, _ = plan_history.record([det("grok", "xai/super", periodStart=bad)], json.loads(json.dumps(base)),
                                       today=D(2026, 12, 21))
            self.assertEqual(h["keys"]["grok"][-1]["from"], "2026-12-21", bad)
            self.assertEqual(h["keys"]["grok"][-1]["fromSource"], "first-detected", bad)

    def test_seed_never_uses_a_billing_period_date(self):
        h, _ = plan_history.record([det("grok", "xai/ultra", periodStart="2026-12-01")], plan_history.empty(),
                                   today=D(2026, 12, 4))
        self.assertEqual(h["keys"]["grok"][0]["from"], "2026-12-04")

    def test_unknown_plan_is_not_a_change(self):
        h, _ = plan_history.record([det("grok", "xai/ultra")], plan_history.empty(), today=D(2026, 12, 4))
        h, changed = plan_history.record([det("grok", None, "unknown plan")], h, today=D(2026, 12, 5))
        self.assertFalse(changed)
        self.assertEqual(len(h["keys"]["grok"]), 1)

    def test_accounts_and_tools_are_tracked_independently(self):
        dets = [det("acct-a", "claude/pro", provider="claude"), det("acct-b", "claude/max", provider="claude"),
                det("codex", "openai/plus", provider="openai")]
        h, _ = plan_history.record(dets, plan_history.empty(), today=D(2026, 12, 1))
        dets[0] = det("acct-a", "claude/max", provider="claude")
        h, _ = plan_history.record(dets, h, today=D(2026, 12, 10))
        self.assertEqual([e["planId"] for e in h["keys"]["acct-a"]], ["claude/pro", "claude/max"])
        self.assertEqual(len(h["keys"]["acct-b"]), 1)
        self.assertEqual(len(h["keys"]["codex"]), 1)

    def test_file_round_trip_writes_only_on_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "plan-history.json")
            plan_history.record_and_save([det("grok", "xai/ultra")], path=path, today=D(2026, 12, 4))
            first = os.stat(path).st_mtime_ns
            plan_history.record_and_save([det("grok", "xai/ultra")], path=path, today=D(2026, 12, 5))
            self.assertEqual(os.stat(path).st_mtime_ns, first)
            self.assertEqual(plan_history.load(path)["keys"]["grok"][0]["planId"], "xai/ultra")

    def test_unreadable_file_is_an_empty_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h.json")
            with open(path, "w") as f:
                f.write("{not json")
            self.assertEqual(plan_history.load(path)["keys"], {})


class PlanAtTests(unittest.TestCase):
    H = hist(("xai/ultra", "2026-12-04"), ("xai/super", "2026-12-21"))

    def at(self, day, detection=None, override=None, history=None, today=D(2026, 12, 25)):
        return plan_history.plan_at("grok", day, detection=detection, history=history or self.H,
                                    override=override, today=today, table=TABLE)

    def test_live_detection_wins_for_today(self):
        r = self.at(D(2026, 12, 25), detection=det("grok", "xai/ultra"))
        self.assertEqual((r["planId"], r["source"]), ("xai/ultra", "detected"))

    def test_past_days_use_the_recorded_history(self):
        self.assertEqual(self.at(D(2026, 12, 10))["planId"], "xai/ultra")
        self.assertEqual(self.at(D(2026, 12, 21))["planId"], "xai/super")
        self.assertEqual(self.at(D(2026, 12, 21))["source"], "history")

    def test_day_before_anything_was_recorded_assumes_the_earliest_tier(self):
        r = self.at(D(2026, 12, 1))
        self.assertEqual((r["planId"], r["source"]), ("xai/ultra", "assumed-earliest"))

    def test_no_history_falls_back_to_detection_and_no_detection_to_none(self):
        d = det("grok", "xai/ultra")
        self.assertEqual(self.at(D(2026, 12, 1), detection=d, history=plan_history.empty())["planId"], "xai/ultra")
        self.assertIsNone(self.at(D(2026, 12, 1), history=plan_history.empty()))

    def test_future_dated_manual_entry_announces_a_change(self):
        over = {"history": [{"plan": "Super", "from": "2027-01-10"}]}
        h = hist(("xai/ultra", "2026-12-04"))
        d = det("grok", "xai/ultra")
        self.assertEqual(self.at(D(2027, 1, 9), d, over, h, today=D(2026, 12, 25))["planId"], "xai/ultra")
        r = self.at(D(2027, 1, 10), d, over, h, today=D(2026, 12, 25))
        self.assertEqual((r["planId"], r["source"]), ("xai/super", "manual"))   # name resolved from the price table
        self.assertEqual(self.at(D(2026, 12, 25), d, over, h, today=D(2026, 12, 25))["planId"], "xai/ultra")

    def test_manual_override_beats_history_on_the_same_date_but_not_a_later_recorded_change(self):
        over = {"history": [{"plan": "Ultra", "from": "2026-12-21"}]}
        self.assertEqual(self.at(D(2026, 12, 22), override=over)["planId"], "xai/ultra")   # same from: manual wins
        over = {"history": [{"plan": "Ultra", "from": "2026-12-05"}]}
        self.assertEqual(self.at(D(2026, 12, 22), override=over)["planId"], "xai/super")   # newer recorded change wins

    def test_old_single_value_form_never_changes_pricing(self):
        over = {"plan": "Super", "asOf": "2026-11-24", "coveredByPlan": True}
        self.assertEqual(self.at(D(2026, 12, 10), override=over)["planId"], "xai/ultra")

    def test_works_for_any_provider_and_account(self):
        h = {"version": 1, "keys": {"acct-1": [{"planId": "claude/pro", "from": "2026-12-01"},
                                               {"planId": "claude/max", "from": "2026-12-15"}],
                                    "acct-2": [{"planId": "claude/pro", "from": "2026-12-01"}]}}
        self.assertEqual(plan_history.plan_at("acct-1", D(2026, 12, 16), history=h, today=D(2026, 12, 30))["planId"], "claude/max")
        self.assertEqual(plan_history.plan_at("acct-2", D(2026, 12, 16), history=h, today=D(2026, 12, 30))["planId"], "claude/pro")


class MismatchTests(unittest.TestCase):
    DET = det("grok", "xai/ultra", "X Subscription Ultra")

    def mm(self, override, today=D(2026, 12, 4), detection=DET, history=None):
        return plan_history.override_mismatch("grok", override, detection, history, today=today)

    def test_announced_future_change_is_not_a_mismatch_yet(self):
        self.assertIsNone(self.mm({"history": [{"plan": "Ultra", "from": "2026-11-01"}, {"plan": "Super", "from": "2026-12-20"}]}))

    def test_flags_once_the_from_date_has_passed_and_detection_still_differs(self):
        over = {"history": [{"plan": "Ultra", "from": "2026-11-01"}, {"plan": "Super", "from": "2026-12-20"}]}
        r = self.mm(over, today=D(2026, 12, 21))
        self.assertEqual((r["manualPlan"], r["since"]), ("Super", "2026-12-20"))

    def test_no_flag_once_detection_agrees(self):
        over = {"history": [{"plan": "Super", "from": "2026-12-20"}]}
        self.assertIsNone(self.mm(over, today=D(2026, 12, 21), detection=det("grok", "xai/super", "X Subscription Super")))

    def test_single_value_form_is_checked_from_its_as_of_date(self):
        r = self.mm({"plan": "Super", "asOf": "2026-11-24"})
        self.assertEqual(r["manualPlan"], "Super")
        self.assertIsNone(self.mm({"plan": "Ultra", "asOf": "2026-11-24"}))

    def test_uses_recorded_history_when_there_is_no_live_detection(self):
        h = hist(("xai/ultra", "2026-12-04"))
        self.assertIsNotNone(self.mm({"plan": "Super", "asOf": "2026-11-24"}, detection=None, history=h))
        self.assertIsNone(self.mm({"plan": "Super", "asOf": "2026-11-24"}, detection=None, history=None))


class TeamValueSplitTests(unittest.TestCase):
    DAILY = [{"period": "2026-12-03", "agents": [{"agent": "grok", "totalCost": 30.0}]}]

    def run_tv(self, history=None, overrides=None, prices=None, detection=None, today=D(2026, 12, 5), **kw):
        return seat_prices.team_value([], [], prices or {}, today=today, detections=[detection or det("grok", "xai/super", "Super")],
                                      daily=self.DAILY, table=TABLE, region_currency="USD",
                                      plan_history_data=history, plan_overrides=overrides, **kw)[0]

    def test_without_history_or_override_nothing_changes(self):
        e = self.run_tv()
        self.assertEqual(e["seatForPeriod"], 30.0)
        self.assertNotIn("planSegments", e)

    def test_month_splits_at_the_recorded_change_date(self):
        # Ultra 1-20 Dec (20 days), Super from the 21st (11 days) of a 31-day month.
        h = hist(("xai/ultra", "2026-12-01"), ("xai/super", "2026-12-21"))
        e = self.run_tv(h, today=D(2026, 12, 25))
        self.assertEqual([(s["planId"], s["days"]) for s in e["planSegments"]], [("xai/ultra", 20), ("xai/super", 11)])
        self.assertEqual(e["seatForPeriod"], round((300 * 20 + 30 * 11) / 31, 2))
        self.assertEqual(e["multiple"], round(30.0 / ((300 * 20 + 30 * 11) / 31), 1))
        self.assertEqual(e["seat"]["amount"], 30.0)   # today's tier, as before

    def test_announced_future_change_splits_the_current_month(self):
        h = hist(("xai/ultra", "2026-12-01"))
        over = {"grok": {"history": [{"plan": "Super", "from": "2026-12-20"}]}}
        e = self.run_tv(h, over, detection=det("grok", "xai/ultra", "Ultra"), today=D(2026, 12, 5))
        self.assertEqual([(s["planId"], s["days"]) for s in e["planSegments"]], [("xai/ultra", 19), ("xai/super", 12)])
        self.assertEqual(e["seatForPeriod"], round((300 * 19 + 30 * 12) / 31, 2))

    def test_a_price_you_entered_is_one_amount_and_is_not_split(self):
        h = hist(("xai/ultra", "2026-12-01"), ("xai/super", "2026-12-21"))
        e = self.run_tv(h, prices={"grok": {"amount": 100, "currency": "USD", "period": "month"}}, today=D(2026, 12, 25))
        self.assertNotIn("planSegments", e)
        self.assertEqual(e["seatForPeriod"], 100.0)

    def test_old_single_value_override_changes_nothing(self):
        e = self.run_tv(None, {"grok": {"plan": "Ultra", "asOf": "2026-11-24", "coveredByPlan": True}})
        self.assertNotIn("planSegments", e)
        self.assertEqual(e["seatForPeriod"], 30.0)

    def test_weekly_period_splits_by_days_over_the_start_months_length(self):
        h = hist(("xai/ultra", "2026-11-01"), ("xai/super", "2026-12-03"))
        e = self.run_tv(h, today=D(2026, 12, 6), start=D(2026, 11, 30), end=D(2026, 12, 6))
        # 30 Nov-2 Dec on Ultra (3 days), 3-6 Dec on Super (4 days); 30-day November.
        self.assertEqual([(s["planId"], s["days"]) for s in e["planSegments"]], [("xai/ultra", 3), ("xai/super", 4)])
        self.assertEqual(e["seatForPeriod"], round((300 * 3 + 30 * 4) / 30, 2))

    def test_each_account_is_split_on_its_own_history(self):
        h = {"version": 1, "keys": {"a": [{"planId": "claude/pro", "from": "2026-12-01"}, {"planId": "claude/max", "from": "2026-12-16"}],
                                    "b": [{"planId": "claude/pro", "from": "2026-12-01"}]}}
        dets = [det("a", "claude/max", provider="claude"), det("b", "claude/pro", provider="claude")]
        mu = [{"accountUuid": "a", "label": "A"}, {"accountUuid": "b", "label": "B"}]
        out = {e["key"]: e for e in seat_prices.team_value(mu, [], {}, today=D(2026, 12, 20), detections=dets, table=TABLE,
                                                           region_currency="USD", plan_history_data=h)}
        self.assertEqual(out["a"]["seatForPeriod"], round((20 * 15 + 100 * 16) / 31, 2))
        self.assertNotIn("planSegments", out["b"])
        self.assertEqual(out["b"]["seatForPeriod"], 20.0)


class OverrideFileTests(unittest.TestCase):

    def with_plans(self, content):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "plans.json")
        with open(path, "w") as f:
            json.dump(content, f)
        old = account_usage.PLANS_PATH
        account_usage.PLANS_PATH = path
        self.addCleanup(setattr, account_usage, "PLANS_PATH", old)

    def test_dated_form_gets_a_plan_for_readers_of_the_single_value_form(self):
        self.with_plans({"grok": {"history": [{"plan": "Ultra", "from": "2026-11-01"}, {"plan": "Super", "from": "2999-01-01"}]}})
        self.assertEqual(account_usage.load_plans()["grok"]["plan"], "Ultra")

    def test_old_single_value_form_is_read_unchanged(self):
        old = {"plan": "Super", "coveredByPlan": True, "note": None, "asOf": "2026-11-24"}
        self.with_plans({"_readme": "x", "grok": old})
        self.assertEqual(account_usage.load_plans(), {"grok": old})

    def test_no_plans_file_is_fine_and_nothing_needs_one(self):
        self.with_plans({})
        self.assertEqual(account_usage.load_plans(), {})
        h = hist(("xai/ultra", "2026-12-04"))
        self.assertTrue(digest._grok_plan_known({"plans": {}, "planDetection": [], "planHistory": h}))
        self.assertTrue(digest._grok_plan_known({"plans": {}, "planDetection": [det("grok", "xai/ultra")]}))
        self.assertFalse(digest._grok_plan_known({"plans": {}}))

    def test_dated_override_alone_counts_as_a_known_plan(self):
        self.assertTrue(digest._grok_plan_known({"plans": {"grok": {"history": [{"plan": "Super", "from": "2026-12-20"}]}}}))


class DashboardKnownPlanTests(unittest.TestCase):
    def test_grok_plan_known_from_dated_override_detection_or_history(self):
        import shutil
        if not shutil.which("node"):
            self.skipTest("node not installed")
        from test_v180_features import run_js
        out = run_js(["grokPlanKnown"], """
          let data = {plans: {grok: {history: [{plan: 'Super', from: '2026-12-20'}]}}}; out.dated = grokPlanKnown();
          data = {plans: {}, planDetection: [{key: 'grok', planId: 'xai/ultra'}]}; out.detected = grokPlanKnown();
          data = {plans: {}, planHistory: {keys: {grok: [{planId: 'xai/ultra'}]}}}; out.recorded = grokPlanKnown();
          data = {plans: {}}; out.none = grokPlanKnown();
        """)
        self.assertEqual(out, {"dated": True, "detected": True, "recorded": True, "none": False})


if __name__ == "__main__":
    unittest.main()
