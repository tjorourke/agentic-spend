#!/usr/bin/env python3
"""A dated history of each subscription's tier, built automatically.

Plan detection (plan_detection) only ever says what the plan is right now. So
that a mid-month change is priced for the days each tier was actually in
force, every detection run is recorded here: one list of dated entries per
tool or account (the detection key: a Claude account uuid, "codex", "grok",
and so on). A new entry is written only when the detected tier changes.
Nothing here is specific to one provider.

Where an entry's date comes from, best source first:
  1. "billing-period": the detection reports the start of the current billing
     period (a `periodStart` date) and that date is not in the future and not
     before the previous entry. No provider's local data exposes this today
     (Grok Bot's cache only has a weekly limit reset, Claude's file has the
     subscription's creation date, not a renewal date); the hook is here for
     detectors that do.
  2. "first-detected": the day this app first saw the new tier.
The first entry for a key is a seed from whatever detection says on the first
run, dated that day. No earlier date is invented: days before the first
entry are priced at the earliest known tier, which is what a single detected
plan has always meant.

A manual entry in plans.json is an optional override and nothing depends on
it. It may use the dated form
    {"history": [{"plan": "Ultra", "from": "2026-11-01"},
                 {"plan": "Super", "from": "2026-12-20"}]}
(a future "from" announces a change that has not happened yet) or the older
single value {"plan": "Super", "asOf": "2026-11-24"}, which is read as
effective from asOf and never changes how days are priced.

The file lives in the data directory (plan-history.json), never in the repo.
"""
import datetime
import json
import re

import data_dir

PATH = data_dir.path("plan-history.json")
VERSION = 1


def _day(value):
    """A date from a date, datetime or ISO string (date part only), else None."""
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if isinstance(value, str) and len(value) >= 10:
        try:
            return datetime.date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def empty():
    return {"version": VERSION, "keys": {}}


def load(path=None):
    try:
        with open(path or PATH) as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return empty()
    keys = raw.get("keys") if isinstance(raw, dict) else None
    if not isinstance(keys, dict):
        return empty()
    clean = {}
    for key, entries in keys.items():
        good = [e for e in entries if isinstance(e, dict) and e.get("planId") and _day(e.get("from"))] \
            if isinstance(entries, list) else []
        if good:
            clean[str(key)] = sorted(good, key=lambda e: e["from"])
    return {"version": VERSION, "keys": clean}


def save(history, path=None):
    data_dir.atomic_write_json(path or PATH, history)


def record(detections, history, today=None, now=None):
    """Add a dated entry for every detection whose tier differs from the last
    one recorded for it. Returns (history, changed). A detection with no
    known plan is skipped: an unreadable cache is not a tier change."""
    today = today or datetime.date.today()
    now = now or datetime.datetime.now(datetime.timezone.utc)
    history = history if isinstance(history, dict) and isinstance(history.get("keys"), dict) else empty()
    changed = False
    for d in detections or []:
        key, plan_id = d.get("key"), d.get("planId")
        if not key or not plan_id:
            continue
        entries = history["keys"].setdefault(str(key), [])
        last = entries[-1] if entries else None
        if last and last.get("planId") == plan_id:
            continue
        start, source = today, "first-detected"
        period = _day(d.get("periodStart"))
        if last and period and period <= today and period >= _day(last["from"]):
            start, source = period, "billing-period"
        entries.append({
            "planId": plan_id,
            "planLabel": d.get("planLabel"),
            "from": start.isoformat(),
            "fromSource": "first-detected" if not last else source,
            "firstSeenAt": now.replace(microsecond=0).isoformat(),
            "seed": last is None,
        })
        entries.sort(key=lambda e: e["from"])
        changed = True
    return history, changed


def record_and_save(detections, path=None, today=None, now=None):
    """Load, record, write only when something changed. Never raises: a
    history that can't be written must not break the dashboard."""
    try:
        history, changed = record(detections, load(path), today=today, now=now)
        if changed:
            save(history, path)
        return history
    except Exception:
        return empty()


# --- manual overrides --------------------------------------------------------

def manual_entries(override):
    """The dated manual entries of a plans.json entry as [{"plan","planId",
    "from"}] sorted by date, or [] when it has none. The older single value is
    returned as one entry dated asOf, flagged undated=True."""
    if not isinstance(override, dict):
        return []
    out = []
    hist = override.get("history")
    if isinstance(hist, list):
        for e in hist:
            if not isinstance(e, dict) or not (e.get("plan") or e.get("planId")):
                continue
            start = _day(e.get("from"))
            if start:
                out.append({"plan": e.get("plan"), "planId": e.get("planId"), "from": start.isoformat()})
        out.sort(key=lambda e: e["from"])
    elif override.get("plan"):
        start = _day(override.get("asOf"))
        out.append({"plan": override["plan"], "planId": override.get("planId"),
                    "from": start.isoformat() if start else None, "undated": True})
    return out


def manual_plan_name(override, today=None):
    """The manual plan name in force today (latest dated entry already started,
    else the first), for readers that only know the single-value form."""
    today = today or datetime.date.today()
    entries = [e for e in manual_entries(override) if e.get("plan")]
    if not entries:
        return None
    started = [e for e in entries if e["from"] and _day(e["from"]) <= today]
    return (started[-1] if started else entries[0])["plan"]


def has_manual_plan(override):
    return bool(manual_entries(override))


def _words(text):
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def resolve_plan_id(name, provider, table):
    """A shipped planId for a plan name the user typed, or None. Matches the
    id's last part ("xai/super" -> "super") or the plan name as whole words,
    within the provider; ambiguous names resolve to nothing."""
    want = _words(name)
    if not want or not table:
        return None
    hits = set()
    for r in table.get("rows", []):
        pid = r.get("planId") or ""
        if provider and not pid.startswith(str(provider) + "/") and r.get("provider") != provider:
            continue
        if _words(pid.split("/")[-1]) == want or _words(r.get("plan"))[-len(want):] == want:
            hits.add(pid)
    return hits.pop() if len(hits) == 1 else None


def same_plan(name, detection):
    """Does a plan name (manual, or an id/label) describe the detected plan?"""
    if not name or not detection:
        return False
    want = _words(name)
    if not want:
        return False
    for text in (detection.get("planId"), detection.get("planLabel")):
        have = _words(text)
        if have == want or (have and have[-len(want):] == want):
            return True
    return False


# --- plan_at -----------------------------------------------------------------

def plan_at(key, day, detection=None, history=None, override=None, today=None, table=None):
    """The plan in force for `key` on `day`, or None when nothing is known.

    {"planId", "planLabel", "source", "from"}; source is "detected" (live
    detection), "history" (the recorded history), "manual" (an override) or
    "assumed-earliest" (the day is before anything was recorded).

    Live detection wins for today. Otherwise the latest dated entry that has
    started by `day` wins, whether recorded or manual; on the same date a
    manual entry wins. A manual "from" after today therefore announces a
    change that has not happened yet."""
    today = today or datetime.date.today()
    day = _day(day) or today
    detection = detection if isinstance(detection, dict) else None
    if day == today and detection and detection.get("planId"):
        return {"planId": detection["planId"], "planLabel": detection.get("planLabel"),
                "source": "detected", "from": None}
    provider = (detection or {}).get("provider") or (str(key).split("/")[0] if "/" in str(key) else None)
    cands = []
    for e in ((history or {}).get("keys") or {}).get(str(key), []):
        cands.append((e["from"], 0, {"planId": e["planId"], "planLabel": e.get("planLabel"),
                                      "source": "history", "from": e["from"]}))
    for e in manual_entries(override):
        if e.get("undated") or not e.get("from"):
            continue
        pid = e.get("planId") or resolve_plan_id(e.get("plan"), provider, table)
        cands.append((e["from"], 1, {"planId": pid, "planLabel": e.get("plan"),
                                      "source": "manual", "from": e["from"]}))
    if cands:
        cands.sort(key=lambda c: (c[0], c[1]))
        started = [c for c in cands if _day(c[0]) <= day]
        if started:
            return dict(started[-1][2])
        return dict(cands[0][2], source="assumed-earliest")
    if detection and detection.get("planId"):
        return {"planId": detection["planId"], "planLabel": detection.get("planLabel"),
                "source": "detected", "from": None}
    return None


def plan_known(key, detection=None, history=None, override=None):
    """Is any plan known for this tool (detected, recorded or declared)?"""
    if detection and (detection.get("planId") or detection.get("detected")):
        return True
    if ((history or {}).get("keys") or {}).get(str(key)):
        return True
    return has_manual_plan(override)


def override_mismatch(key, override, detection=None, history=None, today=None):
    """None, or {"manualPlan", "detectedPlan", "since"} when a manual entry
    that has already started (its "from", or "asOf" for the single value, is
    today or earlier) names a different plan than detection reports. A change
    announced for a later date is not a mismatch yet. With no live detection
    the latest recorded tier is used."""
    today = today or datetime.date.today()
    started = [e for e in manual_entries(override)
               if e.get("plan") and e.get("from") and _day(e["from"]) <= today]
    if not started:
        return None
    manual = started[-1]
    detected = detection if detection and detection.get("planId") else None
    if not detected:
        entries = ((history or {}).get("keys") or {}).get(str(key)) or []
        detected = entries[-1] if entries else None
    if not detected:
        return None
    if manual.get("planId") and manual["planId"] == detected.get("planId"):
        return None
    if same_plan(manual["plan"], detected):
        return None
    return {"manualPlan": manual["plan"], "detectedPlan": detected.get("planLabel") or detected.get("planId"),
            "since": manual["from"]}
