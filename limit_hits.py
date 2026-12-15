#!/usr/bin/env python3
"""Limit rejections Claude Code wrote into its own transcripts.

When Claude Code is refused by a plan limit it records the API error in the
session transcript (~/.claude/projects/<project>/<session>.jsonl):

    {"type": "assistant", "isApiErrorMessage": true, "error": "rate_limit",
     "quotaLimits": {"status": "rejected", "rateLimitType": "five_hour",
                     "resetsAt": <epoch>, "overageStatus": "rejected",
                     "overageDisabledReason": "org_spend_cap_reached", ...}}

The status-line reading only gives percentages, so this is the one local
record of a limit actually being hit, and of the spend cap that stopped
extra usage. Only transcripts changed in the last day are read, and only
files that contain the marker are parsed. The session's account comes from
its "session-owner" record. Stdlib only.
"""
import glob
import json
import os
import time

import claude_dirs

LOOKBACK_SECONDS = 24 * 3600
MARKER = '"isApiErrorMessage"'


def _transcripts(env=None):
    paths = []
    for root in claude_dirs.projects_dirs(env):
        paths.extend(glob.glob(os.path.join(root, "*", "*.jsonl")))
        paths.extend(glob.glob(os.path.join(root, "*", "*", "subagents", "*.jsonl")))
    return paths


def _session_id(path):
    parts = path.split(os.sep)
    if "subagents" in parts:
        return parts[parts.index("subagents") - 1]
    return os.path.splitext(parts[-1])[0]


def _owner(path):
    """The account that owns the session, from its session-owner record."""
    try:
        with open(path, "r", errors="ignore") as f:
            for i, line in enumerate(f):
                if i > 50:
                    break
                if '"session-owner"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("type") == "session-owner":
                    return rec.get("accountUuid")
    except OSError:
        return None
    return None


def _iso(epoch):
    if not isinstance(epoch, (int, float)) or isinstance(epoch, bool):
        return None
    import datetime
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def scan(env=None, now=None, paths=None):
    """The newest limit rejection per account:
    {accountUuid: {"at", "window", "resetsAt", "spendCap", "spendCapReason", "message"}}.
    ``window`` is the rateLimitType Claude Code recorded (five_hour, seven_day)."""
    now = time.time() if now is None else now
    hits = {}
    owners = {}
    for path in (paths if paths is not None else _transcripts(env)):
        try:
            if now - os.path.getmtime(path) > LOOKBACK_SECONDS:
                continue
            with open(path, "r", errors="ignore") as f:
                lines = [l for l in f if MARKER in l]
        except OSError:
            continue
        for line in lines:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict) or not rec.get("isApiErrorMessage") or rec.get("error") != "rate_limit":
                continue
            q = rec.get("quotaLimits") or (rec.get("apiErrorParams") or {}).get("rate_limit_info") or {}
            if not isinstance(q, dict) or q.get("status") not in (None, "rejected"):
                continue
            at = rec.get("timestamp")
            if not at:
                continue
            sid = _session_id(path)
            if sid not in owners:
                owners[sid] = _owner(path) if "subagents" not in path else _owner_for_subagent(path)
            account = owners[sid]
            if not account:
                continue
            content = (rec.get("message") or {}).get("content")
            text = " ".join(c.get("text", "") for c in content if isinstance(c, dict)) if isinstance(content, list) else ""
            hit = {
                "at": at,
                "window": q.get("rateLimitType"),
                "resetsAt": _iso(q.get("resetsAt")),
                "spendCap": q.get("overageStatus") == "rejected" and bool(q.get("overageDisabledReason")),
                "spendCapReason": q.get("overageDisabledReason"),
                "message": text[:300],
            }
            if account not in hits or at > hits[account]["at"]:
                hits[account] = hit
    return hits


def _owner_for_subagent(path):
    parts = path.split(os.sep)
    i = parts.index("subagents")
    parent = os.sep.join(parts[:i]) + ".jsonl"
    return _owner(parent)
