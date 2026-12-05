#!/usr/bin/env python3
"""Who pays for each account or tool: you ("me") or your employer ("company").

Nothing new to set up. The answer is read from what Agentic Spend already
knows about each account's plan:

  * Claude: the account's plan type. A Team or Enterprise seat is "company";
    a Pro or Max subscription is "me" (plan_detection / plan-profiles.json,
    from organizationType in Claude's own profile).
  * Codex: ChatGPT Free, Go, Plus is "me"; Enterprise or Edu is "company".
  * Grok (Grok Bot and Grok CLI): "company" when Grok Bot reports a team seat
    (isTeamSeat), "me" when every Grok Bot account is an individual plan.
  * OpenCode: a backend you marked "paid by someone else (company key or
    gateway)" in Settings > OpenCode backends is "company". Other kinds say
    nothing about who owns the key, so they stay unlabelled.

Account names ("Work Claude") are free text and are never read. Anything the
data does not decide shows as "unlabelled".

payers.json in the data directory is an optional, hand-edited override
(payers.json.example shows the shape); the app never writes it. Keys are the
ids the app already uses: a Claude account id, a tool name (codex, grok-cli,
opencode), grok-bot or grok-bot:<accountId>, opencode:<provider id>. A row is
looked up by its account first, then its tool; the override wins over what is
derived.

Stdlib only, Python 3.9 compatible.
"""
import json
import re

import data_dir

FILE = "payers.json"
VALUES = ("me", "company")
UNLABELLED = "unlabelled"
_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/+\-]{0,160}$")

# organizationType (Claude) and plan ids (plan_detection) -> payer
ORG_PAYER = {"claude_team": "company", "claude_enterprise": "company",
             "claude_pro": "me", "claude_max": "me"}
PLAN_PAYER = {"claude/team-standard": "company", "claude/team-premium": "company",
              "claude/enterprise": "company", "chatgpt/enterprise": "company",
              "claude/pro": "me", "claude/max": "me", "claude/ultra": "me",
              "chatgpt/free": "me", "chatgpt/go": "me", "chatgpt/plus": "me"}


def path():
    return data_dir.path(FILE)


def load(target=None):
    """{key: "me" | "company"}; {} when the file is missing or unreadable.
    Entries with a bad key or value are dropped, never guessed."""
    try:
        with open(target or path()) as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items()
            if isinstance(k, str) and not k.startswith("_") and _KEY_RE.match(k) and v in VALUES}


def _org_type(detection):
    for line in detection.get("evidence") or []:
        if isinstance(line, str) and line.startswith("organizationType="):
            return line.split("=", 1)[1].strip()
    return None


def derive(payload):
    """({key: payer}, {key: why}) from the plan and account data already in
    the /api/usage payload. Only keys the data decides are present."""
    out, why = {}, {}
    for det in (payload or {}).get("planDetection") or []:
        key = det.get("key")
        if not key or key == "grok":
            continue
        org = _org_type(det)
        payer = ORG_PAYER.get(org) or PLAN_PAYER.get(det.get("planId"))
        if payer:
            out[key] = payer
            why[key] = ("organizationType=%s" % org) if ORG_PAYER.get(org) else ("plan %s" % det.get("planId"))
    accts = ((payload or {}).get("grokBot") or {}).get("accounts") or []
    flags = []
    for a in accts:
        if a.get("accountId") is None or "isTeamSeat" not in a:
            continue
        payer = "company" if a.get("isTeamSeat") else "me"
        out["grok-bot:%s" % a["accountId"]] = payer
        why["grok-bot:%s" % a["accountId"]] = "Grok Bot isTeamSeat=%s" % bool(a.get("isTeamSeat"))
        flags.append(payer)
    if flags and len(set(flags)) == 1:
        out["grok"] = flags[0]
        why["grok"] = "every Grok Bot account is %s" % ("a team seat" if flags[0] == "company" else "an individual plan")
    for pid, info in (((payload or {}).get("opencodeBackends") or {}).get("providers") or {}).items():
        if info.get("billing") == "company":
            out["opencode:%s" % pid] = "company"
            why["opencode:%s" % pid] = "OpenCode backend billing = company"
    return out, why


class Rules:
    """explicit (payers.json) over derived (plans and accounts)."""

    def __init__(self, explicit=None, derived=None, why=None):
        self.explicit = explicit or {}
        self.derived = derived or {}
        self.why = why or {}

    def resolve(self, keys):
        keys = [k for k in (keys or []) if k]
        for k in keys:
            if k in self.explicit:
                return self.explicit[k]
        for k in keys:
            if k in self.derived:
                return self.derived[k]
        return UNLABELLED

    def source(self, keys):
        keys = [k for k in (keys or []) if k]
        for k in keys:
            if k in self.explicit:
                return "payers.json"
        for k in keys:
            if k in self.derived:
                return self.why.get(k) or "plan data"
        return None


def rules(payer_map, payload):
    """A Rules for this payload; payer_map is the payers.json override (a
    dict) or already a Rules."""
    if isinstance(payer_map, Rules):
        return payer_map
    derived, why = derive(payload)
    return Rules(payer_map, derived, why)


def resolve(payers, keys):
    """The payer for ``keys`` (most specific first): from a Rules, or from a
    plain override dict; "unlabelled" when nothing decides it."""
    if isinstance(payers, Rules):
        return payers.resolve(keys)
    return Rules(payers).resolve(keys)
