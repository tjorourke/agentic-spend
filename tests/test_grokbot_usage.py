import datetime
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir))
os.environ.setdefault("AGENTIC_SPEND_DATA_DIR", tempfile.mkdtemp(prefix="agentic-spend-test-"))
os.environ.setdefault("GROK_BOT_PERSISTENCE_DIR", tempfile.mkdtemp(prefix="grokbot-persist-test-"))

import grokbot_usage  # noqa: E402


# Clearly fake figures used only in tests — not a real account reading.
FAKE_PCT = 12.5
FAKE_RESET_MS = int(datetime.datetime(2026, 1, 5, 14, 30, tzinfo=datetime.timezone.utc).timestamp() * 1000)
FAKE_READ_MS = int(datetime.datetime(2026, 1, 3, 9, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)
FAKE_EXPIRE_MS = FAKE_READ_MS + 24 * 60 * 60 * 1000
FAKE_CENTS = 125  # $1.25
FAKE_ACCOUNT_A = "test-account-personal"
FAKE_ACCOUNT_B = "test-account-work"
FAKE_ACCOUNT_C = "test-account-lab"
FAKE_PLAN = "Pro"
FAKE_PLAN_LABEL = "Example Bot Plan"


def _cache_payload(percent=FAKE_PCT, cents=FAKE_CENTS, plan=FAKE_PLAN, label=FAKE_PLAN_LABEL, kind="present"):
    return {
        "schemaVersion": 1,
        "value": {
            "kind": kind,
            "selectedTeamId": None,
            "reading": {
                "usage": {
                    "percentUsed": percent,
                    "nextResetMs": FAKE_RESET_MS,
                    "isSandTrial": False,
                    "hasNonZeroIncludedLimit": True,
                    "isTeamSeat": False,
                    "onDemand": None,
                    "prepaidBalanceCents": cents,
                    "wouldRefuseSend": False,
                    "grokPlanLabel": label,
                    "unifiedPlanName": plan,
                    "readForTeamId": None,
                },
                "readAtMs": FAKE_READ_MS,
            },
            "expiresAtMs": FAKE_EXPIRE_MS,
        },
    }


def _write_blob(directory, key, obj):
    path = os.path.join(directory, grokbot_usage.encode_slice_key(key) + ".blob")
    with open(path, "w") as f:
        json.dump(obj, f)
    return path


class SliceKeyTests(unittest.TestCase):
    def test_round_trip(self):
        key = f"sand.client.slice.account.{FAKE_ACCOUNT_A}.weekly-usage.cache"
        encoded = grokbot_usage.encode_slice_key(key)
        self.assertEqual(encoded, encoded.lower())
        self.assertFalse(encoded.endswith("="))
        self.assertEqual(grokbot_usage.decode_slice_key(encoded + ".blob"), key)

    def test_rejects_garbage(self):
        self.assertIsNone(grokbot_usage.decode_slice_key("!!!!.blob"))


class ParseCacheTests(unittest.TestCase):
    def test_reads_known_field_names(self):
        snap = grokbot_usage.parse_cache_payload(_cache_payload())
        self.assertEqual(snap["weeklyPct"], FAKE_PCT)
        self.assertEqual(snap["plan"], FAKE_PLAN)
        self.assertEqual(snap["planLabel"], FAKE_PLAN_LABEL)
        self.assertEqual(snap["creditsUsd"], 1.25)
        self.assertEqual(snap["resetAt"], "2026-01-05T14:30:00+00:00")
        self.assertEqual(snap["updatedAt"], "2026-01-03T09:00:00+00:00")
        self.assertEqual(snap["expiresAt"], "2026-01-04T09:00:00+00:00")
        self.assertEqual(snap["source"], "local-cache")
        self.assertIn("weekly limit shared with other apps", snap["note"])

    def test_rejects_missing_percent(self):
        obj = _cache_payload()
        del obj["value"]["reading"]["usage"]["percentUsed"]
        self.assertIsNone(grokbot_usage.parse_cache_payload(obj))

    def test_rejects_negative_percent(self):
        self.assertIsNone(grokbot_usage.parse_cache_payload(_cache_payload(percent=-1)))


class DiscoverTests(unittest.TestCase):
    def test_reads_two_accounts_and_marks_the_current_slot(self):
        with tempfile.TemporaryDirectory() as directory:
            _write_blob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_A}.weekly-usage.cache",
                _cache_payload(percent=12.5),
            )
            _write_blob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_B}.weekly-usage.cache",
                _cache_payload(percent=44.0, plan="Team"),
            )
            _write_blob(
                directory,
                grokbot_usage.ACCOUNT_SLOT_KEY,
                {"schemaVersion": 1, "value": FAKE_ACCOUNT_B},
            )
            # Unrelated slices must be ignored (no transcripts, no secrets).
            _write_blob(directory, "sand.client.slice.ui-layout", {"schemaVersion": 1, "value": {}})
            found = grokbot_usage.discover(directory)
            self.assertEqual(len(found), 2)
            by_id = {a["accountId"]: a for a in found}
            self.assertTrue(by_id[FAKE_ACCOUNT_B]["current"])
            self.assertFalse(by_id[FAKE_ACCOUNT_A]["current"])
            self.assertEqual(by_id[FAKE_ACCOUNT_A]["weeklyPct"], 12.5)
            self.assertEqual(by_id[FAKE_ACCOUNT_B]["plan"], "Team")
            # current account is sorted first
            self.assertEqual(found[0]["accountId"], FAKE_ACCOUNT_B)

    def test_reads_three_accounts(self):
        with tempfile.TemporaryDirectory() as directory:
            _write_blob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_A}.weekly-usage.cache",
                _cache_payload(percent=12.5),
            )
            _write_blob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_B}.weekly-usage.cache",
                _cache_payload(percent=44.0, plan="Team"),
            )
            _write_blob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_C}.weekly-usage.cache",
                _cache_payload(percent=8.0, plan="Pro"),
            )
            _write_blob(
                directory,
                grokbot_usage.ACCOUNT_SLOT_KEY,
                {"schemaVersion": 1, "value": FAKE_ACCOUNT_C},
            )
            found = grokbot_usage.discover(directory)
            self.assertEqual(len(found), 3)
            by_id = {a["accountId"]: a for a in found}
            self.assertTrue(by_id[FAKE_ACCOUNT_C]["current"])
            self.assertFalse(by_id[FAKE_ACCOUNT_A]["current"])
            self.assertEqual(by_id[FAKE_ACCOUNT_B]["weeklyPct"], 44.0)
            self.assertEqual(found[0]["accountId"], FAKE_ACCOUNT_C)

    def test_missing_directory_is_empty_not_an_error(self):
        self.assertEqual(grokbot_usage.discover("/no/such/grok-bot-cache-dir"), [])

    def test_percent_encoded_pipe_in_the_filename_is_normalised(self):
        with tempfile.TemporaryDirectory() as directory:
            raw_id = "oauth-provider%7Cuser_TESTACCOUNT0001"
            _write_blob(
                directory,
                f"sand.client.slice.account.{raw_id}.weekly-usage.cache",
                _cache_payload(),
            )
            _write_blob(
                directory,
                grokbot_usage.ACCOUNT_SLOT_KEY,
                {"schemaVersion": 1, "value": "oauth-provider|user_TESTACCOUNT0001"},
            )
            found = grokbot_usage.discover(directory)
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["accountId"], "oauth-provider|user_TESTACCOUNT0001")
            self.assertTrue(found[0]["current"])


class HistoryTests(unittest.TestCase):
    def test_dedupes_the_same_value_within_30_minutes(self):
        now = datetime.datetime(2026, 1, 3, 10, 0, tzinfo=datetime.timezone.utc)
        first = grokbot_usage.append_history([], 12.5, "2026-01-03T10:00:00+00:00", now=now)
        again = grokbot_usage.append_history(first, 12.5, "2026-01-03T10:20:00+00:00", now=now)
        self.assertEqual(len(again), 1)
        later = grokbot_usage.append_history(again, 12.5, "2026-01-03T10:31:00+00:00", now=now)
        self.assertEqual(len(later), 2)

    def test_keeps_a_change_even_within_30_minutes(self):
        now = datetime.datetime(2026, 1, 3, 10, 0, tzinfo=datetime.timezone.utc)
        first = grokbot_usage.append_history([], 12.5, "2026-01-03T10:00:00+00:00", now=now)
        changed = grokbot_usage.append_history(first, 13.0, "2026-01-03T10:05:00+00:00", now=now)
        self.assertEqual([p["weeklyPct"] for p in changed], [12.5, 13.0])

    def test_drops_points_older_than_400_days(self):
        now = datetime.datetime(2026, 3, 10, tzinfo=datetime.timezone.utc)
        history = [
            {"at": "2024-12-01T00:00:00+00:00", "weeklyPct": 1.0},
            {"at": "2025-06-01T00:00:00+00:00", "weeklyPct": 2.0},
        ]
        out = grokbot_usage.append_history(history, 3.0, "2026-03-10T00:00:00+00:00", now=now)
        self.assertEqual([p["weeklyPct"] for p in out], [2.0, 3.0])


class CollectTests(unittest.TestCase):
    def test_collect_writes_history_and_returns_accounts(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as data:
            _write_blob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_A}.weekly-usage.cache",
                _cache_payload(),
            )
            store = os.path.join(data, "grokbot-usage.json")
            report = grokbot_usage.collect(directory=directory, store_path=store)
            self.assertTrue(report["found"])
            self.assertEqual(report["source"], "local-cache")
            self.assertEqual(len(report["accounts"]), 1)
            self.assertEqual(report["accounts"][0]["weeklyPct"], FAKE_PCT)
            self.assertEqual(len(report["accounts"][0]["history"]), 1)
            # second collect with the same reading does not duplicate within 30 min
            # (updatedAt is the cache's readAt, identical)
            again = grokbot_usage.collect(directory=directory, store_path=store)
            self.assertEqual(len(again["accounts"][0]["history"]), 1)


    def test_collect_returns_one_two_and_three_accounts(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as data:
            store = os.path.join(data, "grokbot-usage.json")
            _write_blob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_A}.weekly-usage.cache",
                _cache_payload(percent=12.5),
            )
            one = grokbot_usage.collect(directory=directory, store_path=store)
            self.assertEqual(len(one["accounts"]), 1)
            self.assertTrue(one["accounts"][0]["inCache"])
            self.assertEqual(one["accounts"][0]["label"], "Pro (personal)")

            _write_blob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_B}.weekly-usage.cache",
                _cache_payload(percent=44.0, plan="Team"),
            )
            two = grokbot_usage.collect(directory=directory, store_path=store)
            self.assertEqual(len(two["accounts"]), 2)
            self.assertEqual({a["accountId"] for a in two["accounts"]}, {FAKE_ACCOUNT_A, FAKE_ACCOUNT_B})

            _write_blob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_C}.weekly-usage.cache",
                _cache_payload(percent=8.0),
            )
            three = grokbot_usage.collect(directory=directory, store_path=store)
            self.assertEqual(len(three["accounts"]), 3)
            self.assertTrue(all(a["inCache"] for a in three["accounts"]))

    def test_collect_keeps_a_stored_account_when_its_cache_file_is_gone(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as data:
            store = os.path.join(data, "grokbot-usage.json")
            path_a = _write_blob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_A}.weekly-usage.cache",
                _cache_payload(percent=12.5),
            )
            _write_blob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_B}.weekly-usage.cache",
                _cache_payload(percent=44.0, plan="Team"),
            )
            first = grokbot_usage.collect(directory=directory, store_path=store)
            self.assertEqual(len(first["accounts"]), 2)
            os.remove(os.path.join(
                directory,
                grokbot_usage.encode_slice_key(
                    f"sand.client.slice.account.{FAKE_ACCOUNT_B}.weekly-usage.cache"
                ) + ".blob",
            ))
            again = grokbot_usage.collect(directory=directory, store_path=store)
            by_id = {a["accountId"]: a for a in again["accounts"]}
            self.assertEqual(set(by_id), {FAKE_ACCOUNT_A, FAKE_ACCOUNT_B})
            self.assertTrue(by_id[FAKE_ACCOUNT_A]["inCache"])
            self.assertFalse(by_id[FAKE_ACCOUNT_B]["inCache"])
            self.assertEqual(by_id[FAKE_ACCOUNT_B]["weeklyPct"], 44.0)
            self.assertIsNotNone(by_id[FAKE_ACCOUNT_B]["updatedAt"])
            self.assertEqual(again["source"], "local-cache+store")

    def test_collect_applies_user_labels_and_falls_back_to_plan_and_short_id(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as data:
            store = os.path.join(data, "grokbot-usage.json")
            _write_blob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_A}.weekly-usage.cache",
                _cache_payload(percent=12.5),
            )
            _write_blob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_B}.weekly-usage.cache",
                _cache_payload(percent=44.0, plan="Team"),
            )
            labels = {"grok-bot:" + FAKE_ACCOUNT_A: {"label": "Desk"}}
            report = grokbot_usage.collect(directory=directory, store_path=store, labels=labels)
            by_id = {a["accountId"]: a for a in report["accounts"]}
            self.assertEqual(by_id[FAKE_ACCOUNT_A]["customLabel"], "Desk")
            self.assertEqual(by_id[FAKE_ACCOUNT_A]["label"], "Desk")
            self.assertIsNone(by_id[FAKE_ACCOUNT_B]["customLabel"])
            self.assertEqual(by_id[FAKE_ACCOUNT_B]["label"], "Team (work)")


class LabelHelperTests(unittest.TestCase):
    def test_short_id_uses_the_last_hyphen_segment_or_the_part_after_a_pipe(self):
        self.assertEqual(grokbot_usage.short_account_id("test-account-personal"), "personal")
        self.assertEqual(grokbot_usage.short_account_id("oauth-provider|user_TESTACCOUNT0001"), "TESTACCOUNT0")
        self.assertEqual(grokbot_usage.short_account_id("00000000-0000-4000-8000-0000000000ab"), "000000ab")

    def test_fallback_label_is_plan_and_short_id(self):
        self.assertEqual(
            grokbot_usage.fallback_label({"accountId": FAKE_ACCOUNT_A, "plan": "Pro"}),
            "Pro (personal)",
        )
        self.assertEqual(
            grokbot_usage.fallback_label({"accountId": FAKE_ACCOUNT_A}),
            "personal",
        )

    def test_resolved_label_prefers_the_user_set_name(self):
        account = {"accountId": FAKE_ACCOUNT_A, "plan": "Pro"}
        labels = {"grok-bot:" + FAKE_ACCOUNT_A: {"label": "Desk"}}
        self.assertEqual(grokbot_usage.resolved_label(account, labels), "Desk")
        self.assertEqual(grokbot_usage.resolved_label(account, {}), "Pro (personal)")


class ValidateAndParseTests(unittest.TestCase):
    def test_validate_accepts_a_well_formed_snapshot(self):
        snap = grokbot_usage.validate_snapshot({
            "accountId": "work",
            "plan": "Pro",
            "weeklyPct": 12.5,
            "resetAt": "2026-01-05T14:30:00+00:00",
            "creditsUsd": 1.25,
        })
        self.assertEqual(snap["accountId"], "work")
        self.assertEqual(snap["weeklyPct"], 12.5)
        self.assertEqual(snap["creditsUsd"], 1.25)
        self.assertEqual(snap["source"], "push")

    def test_validate_rejects_a_bad_percent_and_a_path_like_id(self):
        with self.assertRaises(ValueError):
            grokbot_usage.validate_snapshot({"weeklyPct": "lots"})
        with self.assertRaises(ValueError):
            grokbot_usage.validate_snapshot({"accountId": "../etc/passwd", "weeklyPct": 1})
        with self.assertRaises(ValueError):
            grokbot_usage.validate_snapshot({"weeklyPct": -4})
        with self.assertRaises(ValueError):
            grokbot_usage.validate_snapshot({"weeklyPct": 10, "resetAt": "next Monday"})
        with self.assertRaises(ValueError):
            grokbot_usage.validate_snapshot({"weeklyPct": 10, "creditsUsd": "none"})

    def test_parse_report_text_accepts_a_fake_usage_report(self):
        text = (
            "Plan: Pro\n"
            "12.5% used of the weekly limit, shared with other apps on the plan.\n"
            "Resets Monday, Jan 5 at 14:30\n"
            "$1.25 of additional credits left.\n"
        )
        now = datetime.datetime(2026, 1, 3, tzinfo=datetime.timezone.utc)
        parsed = grokbot_usage.parse_report_text(text, now=now)
        self.assertEqual(parsed["weeklyPct"], 12.5)
        self.assertEqual(parsed["plan"], "Pro")
        self.assertEqual(parsed["creditsUsd"], 1.25)
        self.assertEqual(parsed["resetAt"], "2026-01-05T14:30:00+00:00")

    def test_parse_report_text_requires_a_percentage(self):
        with self.assertRaises(ValueError):
            grokbot_usage.parse_report_text("Plan: Pro\nno figure here")

    def test_validate_can_fill_fields_from_raw_text(self):
        snap = grokbot_usage.validate_snapshot({
            "accountId": "personal",
            "rawText": "Plan: Pro\n12.5% used\nResets Jan 5 at 14:30\n$1.25 credits left",
        })
        self.assertEqual(snap["weeklyPct"], 12.5)
        self.assertEqual(snap["plan"], "Pro")
        self.assertEqual(snap["accountId"], "personal")


if __name__ == "__main__":
    unittest.main()


def _write_kblob(directory, key, obj, name=None):
    # Newer Grok Bot builds: the slice key is a leading JSON string, then the payload.
    import hashlib
    fname = name or hashlib.sha1(key.encode()).hexdigest()
    path = os.path.join(directory, fname + ".kblob")
    with open(path, "w") as f:
        f.write(json.dumps(key) + " " + json.dumps(obj))
    return path


def _kblob_payload(percent=FAKE_PCT, read_ms=FAKE_READ_MS, reset_ms=FAKE_RESET_MS):
    obj = _cache_payload(percent=percent)
    obj["schemaVersion"] = 3
    obj["value"]["reading"]["readAtMs"] = read_ms
    obj["value"]["reading"]["usage"]["nextResetMs"] = reset_ms
    return obj


class KblobDiscoverTests(unittest.TestCase):
    def test_reads_a_kblob_weekly_usage_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            _write_kblob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_A}.weekly-usage.cache",
                _kblob_payload(percent=88.7),
            )
            _write_kblob(directory, "sand.client.slice.account.other.automations.last-listed", {"schemaVersion": 1, "value": {}})
            found = grokbot_usage.discover(directory)
            self.assertEqual([a["accountId"] for a in found], [FAKE_ACCOUNT_A])
            self.assertAlmostEqual(found[0]["weeklyPct"], 88.7)

    def test_reads_mixed_blob_and_kblob_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            _write_blob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_B}.weekly-usage.cache",
                _cache_payload(percent=44.0),
            )
            _write_kblob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_A}.weekly-usage.cache",
                _kblob_payload(percent=88.7),
            )
            found = {a["accountId"]: a for a in grokbot_usage.discover(directory)}
            self.assertEqual(set(found), {FAKE_ACCOUNT_A, FAKE_ACCOUNT_B})
            self.assertAlmostEqual(found[FAKE_ACCOUNT_A]["weeklyPct"], 88.7)
            self.assertAlmostEqual(found[FAKE_ACCOUNT_B]["weeklyPct"], 44.0)

    def test_same_account_in_blob_and_kblob_keeps_the_newer_reading(self):
        with tempfile.TemporaryDirectory() as directory:
            older = _cache_payload(percent=10.0)
            _write_blob(directory, f"sand.client.slice.account.{FAKE_ACCOUNT_A}.weekly-usage.cache", older)
            _write_kblob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_A}.weekly-usage.cache",
                _kblob_payload(percent=55.0, read_ms=FAKE_READ_MS + 60 * 60 * 1000),
            )
            found = grokbot_usage.discover(directory)
            self.assertEqual(len(found), 1)
            self.assertAlmostEqual(found[0]["weeklyPct"], 55.0)

    def test_unreadable_kblob_is_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, "broken.kblob"), "w") as f:
                f.write("not json")
            self.assertEqual(grokbot_usage.discover(directory), [])

    def test_collect_marks_kblob_account_in_cache(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as data:
            store = os.path.join(data, "grokbot-usage.json")
            _write_kblob(
                directory,
                f"sand.client.slice.account.{FAKE_ACCOUNT_A}.weekly-usage.cache",
                _kblob_payload(percent=88.7),
            )
            report = grokbot_usage.collect(directory=directory, store_path=store)
            self.assertEqual(report["source"], "local-cache")
            self.assertTrue(report["accounts"][0]["inCache"])


class NoReadingSinceResetTests(unittest.TestCase):
    def _collect_with_missing_work_cache(self, directory, store, work_reset_ms):
        _write_kblob(
            directory,
            f"sand.client.slice.account.{FAKE_ACCOUNT_A}.weekly-usage.cache",
            _kblob_payload(percent=88.7),
        )
        work = _write_blob(
            directory,
            f"sand.client.slice.account.{FAKE_ACCOUNT_B}.weekly-usage.cache",
            _cache_payload(percent=100.0),
        )
        if work_reset_ms != FAKE_RESET_MS:
            obj = _cache_payload(percent=100.0)
            obj["value"]["reading"]["usage"]["nextResetMs"] = work_reset_ms
            with open(work, "w") as f:
                json.dump(obj, f)
        grokbot_usage.collect(directory=directory, store_path=store)
        os.remove(work)
        return grokbot_usage.collect(directory=directory, store_path=store)

    def test_saved_account_with_past_reset_is_flagged(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as data:
            store = os.path.join(data, "grokbot-usage.json")
            # FAKE_RESET_MS is 5 Jan 2026; collect "now" is the real clock, well after it.
            report = self._collect_with_missing_work_cache(directory, store, FAKE_RESET_MS)
            by_id = {a["accountId"]: a for a in report["accounts"]}
            self.assertFalse(by_id[FAKE_ACCOUNT_B]["inCache"])
            self.assertTrue(by_id[FAKE_ACCOUNT_B]["noReadingSinceReset"])
            self.assertEqual(by_id[FAKE_ACCOUNT_B]["weeklyPct"], 100.0)
            self.assertFalse(by_id[FAKE_ACCOUNT_A]["noReadingSinceReset"])

    def test_saved_account_with_future_reset_is_not_flagged(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as data:
            store = os.path.join(data, "grokbot-usage.json")
            future = int((datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=3)).timestamp() * 1000)
            report = self._collect_with_missing_work_cache(directory, store, future)
            by_id = {a["accountId"]: a for a in report["accounts"]}
            self.assertFalse(by_id[FAKE_ACCOUNT_B]["inCache"])
            self.assertFalse(by_id[FAKE_ACCOUNT_B]["noReadingSinceReset"])

    def test_plan_insight_hides_expired_saved_percentage(self):
        import insights
        now = datetime.datetime(2026, 12, 25, tzinfo=datetime.timezone.utc)
        grokbot = {"accounts": [
            {"accountId": FAKE_ACCOUNT_B, "label": "Work", "weeklyPct": 100.0,
             "resetAt": "2026-12-15T22:34:27+00:00", "inCache": False, "noReadingSinceReset": True, "history": []},
            {"accountId": FAKE_ACCOUNT_A, "label": "Personal", "weeklyPct": 88.7,
             "resetAt": "2026-12-27T09:06:55+00:00", "inCache": True, "noReadingSinceReset": False, "history": []},
        ]}
        rows = {r["key"]: r for r in insights.build_plan_insights(grokbot, None, None, None, [], now=now)}
        work = rows["grok-bot:" + FAKE_ACCOUNT_B]
        self.assertIsNone(work["pct"])
        self.assertEqual(work["note"], "No reading since the reset")
        self.assertIsNone(work["forecast"])
        self.assertEqual(rows["grok-bot:" + FAKE_ACCOUNT_A]["pct"], 88.7)
