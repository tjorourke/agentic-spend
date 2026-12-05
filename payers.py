#!/usr/bin/env python3
"""Who pays for each account or tool: you ("me") or your employer ("company").

Set in Settings (Account names: a me / company / auto choice on each account
row, plus one default for pay-as-you-go and API-key usage). Nothing is assumed.
The rule that decides each account, first match wins:

  1. the account's own setting (me or company; "auto" means no setting),
  2. the pay-as-you-go default, for usage billed per token to an API key
     (an OpenCode backend whose billing is pay as you go or cloud account),
  3. what Agentic Spend already knows about the account's plan:

  * Claude: the account's plan type. A Team or Enterprise seat is "company";
    a Pro or Max subscription is "me" (plan_detection / plan-profiles.json,
    from organizationType in Claude's own profile).
  * Codex: ChatGPT Free, Go, Plus is "me"; Enterprise or Edu is "company".
  * Grok (Grok Bot and Grok CLI): "company" when Grok Bot reports a team seat
    (isTeamSeat), "me" when every Grok Bot account is an individual plan.
  * OpenCode: a backend you marked "paid by someone else (company key or
    gateway)" in Settings > OpenCode backends is "company". Other kinds say
    nothing about who owns the key, so they stay unlabelled.

  4. otherwise "unlabelled".

Account names ("Work Claude") are free text and are never read.

Saved in payers.json in the data directory (payers.json.example shows the
shape), written only by Settings (POST /api/settings, section "payers"); the
MCP tools only read it. Keys are the ids the app already uses: a Claude
account id, a tool name (codex, grok-cli, opencode), grok-bot:<accountId>, or
opencode:<provider id>. A row is looked up by its account first, then its
tool. OpenCode records which provider id a request went to, not which key, so
two keys for one provider can only be told apart by giving the second its own
named provider entry in the opencode config (for example "openai-work").

Stdlib only, Python 3.9 compatible.
"""
import json
import re

import data_dir

FILE = "payers.json"
VALUES = ("me", "company")
PAYG_KINDS = ("payg", "cloud")  # OpenCode backend billing kinds that are per-token API billing
MAX_KEYS = 500
UNLABELLED = "unlabelled"
AUTO = "auto"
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


def _clean_accounts(raw):
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items()
            if isinstance(k, str) and not k.startswith("_") and _KEY_RE.match(k) and v in VALUES}


def normalise(raw):
    """{"payAsYouGo": "me"|"company"|None, "accounts": {key: "me"|"company"}}
    from a settings dict. A flat {key: value} dict is read as accounts. Bad
    keys and values are dropped, never guessed."""
    if not isinstance(raw, dict):
        return {"payAsYouGo": None, "accounts": {}}
    if "accounts" in raw or "payAsYouGo" in raw:
        payg = raw.get("payAsYouGo")
        return {"payAsYouGo": payg if payg in VALUES else None, "accounts": _clean_accounts(raw.get("accounts"))}
    return {"payAsYouGo": None, "accounts": _clean_accounts(raw)}


def load(target=None):
    """The saved settings, normalised; empty when the file is missing or unreadable."""
    try:
        with open(target or path()) as f:
            return normalise(json.load(f))
    except (OSError, ValueError):
        return normalise(None)


def validate_body(body):
    """Check a change set from the Settings page:
    {"payAsYouGo": "me"|"company"|"unlabelled"|"", "accounts": {key: "me"|"company"|"auto"|""}}.
    "auto", "unlabelled", "" and None clear a setting (returned as None). Raises ValueError."""
    if not isinstance(body, dict):
        raise ValueError("must be an object")
    extra = set(body) - {"payAsYouGo", "accounts"}
    if extra:
        raise ValueError("unknown fields: " + ", ".join(sorted(extra)))
    out = {}
    if "payAsYouGo" in body:
        v = body["payAsYouGo"]
        if v in (None, "", UNLABELLED, AUTO):
            out["payAsYouGo"] = None
        elif v in VALUES:
            out["payAsYouGo"] = v
        else:
            raise ValueError("payAsYouGo must be me, company or unlabelled")
    accounts = body.get("accounts")
    if accounts is not None:
        if not isinstance(accounts, dict):
            raise ValueError("accounts must be an object")
        if len(accounts) > MAX_KEYS:
            raise ValueError("too many entries")
        out["accounts"] = {}
        for key, value in accounts.items():
            if not isinstance(key, str) or not _KEY_RE.match(key) or ".." in key:
                raise ValueError("bad key: %r" % (key,))
            if value in (None, "", UNLABELLED, AUTO):
                out["accounts"][key] = None
            elif value in VALUES:
                out["accounts"][key] = value
            else:
                raise ValueError("%s must be me, company or auto" % key)
    return out


def merged(current, changes):
    out = normalise(current)
    if "payAsYouGo" in (changes or {}):
        out["payAsYouGo"] = changes["payAsYouGo"]
    for key, value in ((changes or {}).get("accounts") or {}).items():
        if value is None:
            out["accounts"].pop(key, None)
        else:
            out["accounts"][key] = value
    return out


def save(settings, target=None):
    s = normalise(settings)
    out = {}
    if s["payAsYouGo"]:
        out["payAsYouGo"] = s["payAsYouGo"]
    out["accounts"] = dict(sorted(s["accounts"].items()))
    data_dir.atomic_write_json(target or path(), out)


def _org_type(detection):
    for line in detection.get("evidence") or []:
        if isinstance(line, str) and line.startswith("organizationType="):
            return line.split("=", 1)[1].strip()
    return None


def derive(payload):
    """(auto, why, payg) from the plan and account data already in the
    /api/usage payload: {key: payer}, {key: reason}, and the set of keys whose
    usage is pay-as-you-go. Only keys the data decides are present."""
    out, why, payg = {}, {}, set()
    for det in (payload or {}).get("planDetection") or []:
        key = det.get("key")
        if not key or key == "grok":
            continue
        org = _org_type(det)
        payer = ORG_PAYER.get(org) or PLAN_PAYER.get(det.get("planId"))
        if payer:
            out[key] = payer
            why[key] = ("organizationType=%s" % org) if ORG_PAYER.get(org) else ("plan %s" % det.get("planId"))
    flags = []
    for a in ((payload or {}).get("grokBot") or {}).get("accounts") or []:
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
        kind = info.get("billing")
        if kind == "company":
            out["opencode:%s" % pid] = "company"
            why["opencode:%s" % pid] = "OpenCode backend billing = company"
        elif kind in PAYG_KINDS:
            payg.add("opencode:%s" % pid)
    return out, why, payg


class Rules:
    """The four-step rule: account setting, pay-as-you-go default, plan data,
    unlabelled."""

    def __init__(self, settings=None, derived=None, why=None, payg=None):
        s = normalise(settings)
        self.explicit = s["accounts"]
        self.payg_default = s["payAsYouGo"]
        self.derived = derived or {}
        self.why = why or {}
        self.payg = set(payg or ())

    def explain(self, keys):
        """(payer, rule) for ``keys`` (most specific first). rule is a short
        reason: "setting: <key>", "pay-as-you-go default", "plan: <evidence>",
        or None when unlabelled."""
        keys = [k for k in (keys or []) if k]
        for k in keys:
            if k in self.explicit:
                return self.explicit[k], "setting: %s" % k
        if self.payg_default and any(k in self.payg for k in keys):
            return self.payg_default, "pay-as-you-go default"
        for k in keys:
            if k in self.derived:
                return self.derived[k], "plan: %s" % (self.why.get(k) or k)
        return UNLABELLED, None

    def resolve(self, keys):
        return self.explain(keys)[0]

    def source(self, keys):
        return self.explain(keys)[1]


def rules(payer_map, payload):
    """A Rules for this payload; payer_map is the saved settings (see
    normalise) or already a Rules."""
    if isinstance(payer_map, Rules):
        return payer_map
    derived, why, payg = derive(payload)
    return Rules(payer_map, derived, why, payg)


def resolve(payers, keys):
    """The payer for ``keys`` (most specific first), from a Rules or from saved
    settings alone; "unlabelled" when nothing decides it."""
    if isinstance(payers, Rules):
        return payers.resolve(keys)
    return Rules(payers).resolve(keys)
