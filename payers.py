#!/usr/bin/env python3
"""Who pays for each account: you ("personal") or your employer ("work").

Set in Settings (Account names and who pays): a Personal / Work toggle on each
account row, plus one choice for pay-as-you-go usage and an optional name for
the work side, stored and shown back as typed. Nothing is assumed. The first
rule that applies decides each account:

  1. the account's own setting (Personal or Work; none means auto),
  2. the pay-as-you-go choice, for usage billed per token to an API key (an
     OpenCode backend whose billing is pay as you go or cloud account),
  3. the account's plan, read from data the app already has (auto):
     * Claude: a Team or Enterprise seat is work, a Pro or Max subscription is
       personal (organizationType in Claude's own profile).
     * Codex: ChatGPT Free, Go, Plus is personal; Enterprise or Edu is work.
     * Grok (Grok Bot and Grok CLI): work when Grok Bot reports a team seat
       (isTeamSeat), personal when every Grok Bot account is an individual plan.
     * OpenCode: a backend whose billing you set to "paid by someone else"
       (company key or gateway) is work. Other kinds do not say who owns the
       key, so they stay unlabelled.
     * Antigravity CLI (agy): signed in with a Gemini API key, its usage is
       pay as you go, so the pay-as-you-go choice applies. A Google account
       sign-in says nothing about who owns it, so it stays unlabelled.
  4. otherwise "unlabelled".

Account names are free text and are never read.

Saved in payers.json in the data directory (payers.json.example shows the
shape), written only by Settings (POST /api/settings, section "payers"); the
MCP tools only read it. Keys are the ids the app already uses: a Claude
account id, a tool name (codex, grok-cli, opencode, antigravity), grok-bot:<accountId>, or
opencode:<provider id>. A row is looked up by its account first, then its
tool. OpenCode records which provider id a request went to, not which key, so
two keys for one provider can only be told apart by giving the second its own
named provider entry in the opencode config (for example "openai-work").
Older files that say "me" and "company" still work.

Stdlib only, Python 3.9 compatible.
"""
import json
import re

import data_dir

FILE = "payers.json"
VALUES = ("personal", "work")
ALIASES = {"me": "personal", "company": "work"}  # the older names, still read
UNLABELLED = "unlabelled"
AUTO = "auto"
PAYG_KINDS = ("payg", "cloud")  # OpenCode backend billing kinds that are per-token API billing
MAX_KEYS = 500
MAX_WORK_NAME = 40
_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/|+\-]{0,160}$")

# organizationType (Claude) and plan ids (plan_detection) -> payer
ORG_PAYER = {"claude_team": "work", "claude_enterprise": "work",
             "claude_pro": "personal", "claude_max": "personal"}
PLAN_PAYER = {"claude/team-standard": "work", "claude/team-premium": "work",
              "claude/enterprise": "work", "chatgpt/enterprise": "work",
              "claude/pro": "personal", "claude/max": "personal", "claude/ultra": "personal",
              "chatgpt/free": "personal", "chatgpt/go": "personal", "chatgpt/plus": "personal"}


def path():
    return data_dir.path(FILE)


def _value(v):
    """personal / work from a stored value (older names accepted), else None."""
    v = ALIASES.get(v, v)
    return v if v in VALUES else None


def _clean_name(v):
    """The work name as typed: trimmed, no control characters, at most
    MAX_WORK_NAME characters; None when empty or not text."""
    if not isinstance(v, str):
        return None
    v = "".join(c for c in v if c.isprintable()).strip()
    return v[:MAX_WORK_NAME] or None


def _clean_accounts(raw):
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k, v in raw.items():
        if isinstance(k, str) and not k.startswith("_") and _KEY_RE.match(k) and _value(v):
            out[k] = _value(v)
    return out


def normalise(raw):
    """{"payAsYouGo": personal|work|None, "workName": str|None,
    "accounts": {key: personal|work}} from a settings dict. A flat
    {key: value} dict is read as accounts. Bad keys and values are dropped,
    never guessed."""
    empty = {"payAsYouGo": None, "workName": None, "accounts": {}}
    if not isinstance(raw, dict):
        return empty
    if "accounts" in raw or "payAsYouGo" in raw or "workName" in raw:
        return {"payAsYouGo": _value(raw.get("payAsYouGo")), "workName": _clean_name(raw.get("workName")),
                "accounts": _clean_accounts(raw.get("accounts"))}
    return dict(empty, accounts=_clean_accounts(raw))


def load(target=None):
    """The saved settings, normalised; empty when the file is missing or unreadable."""
    try:
        with open(target or path()) as f:
            return normalise(json.load(f))
    except (OSError, ValueError):
        return normalise(None)


def validate_body(body):
    """Check a change set from the Settings page:
    {"payAsYouGo": personal|work|unlabelled|"", "workName": text,
     "accounts": {key: personal|work|auto|""}}.
    "auto", "unlabelled", "" and None clear a setting (returned as None).
    Raises ValueError."""
    if not isinstance(body, dict):
        raise ValueError("must be an object")
    extra = set(body) - {"payAsYouGo", "workName", "accounts"}
    if extra:
        raise ValueError("unknown fields: " + ", ".join(sorted(extra)))
    out = {}
    if "payAsYouGo" in body:
        v = body["payAsYouGo"]
        if v in (None, "", UNLABELLED, AUTO):
            out["payAsYouGo"] = None
        elif _value(v):
            out["payAsYouGo"] = _value(v)
        else:
            raise ValueError("payAsYouGo must be personal, work or unlabelled")
    if "workName" in body:
        v = body["workName"]
        if v is not None and not isinstance(v, str):
            raise ValueError("workName must be text")
        out["workName"] = _clean_name(v)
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
            elif _value(value):
                out["accounts"][key] = _value(value)
            else:
                raise ValueError("%s must be personal, work or auto" % key)
    return out


def merged(current, changes):
    out = normalise(current)
    changes = changes or {}
    for field in ("payAsYouGo", "workName"):
        if field in changes:
            out[field] = changes[field]
    for key, value in (changes.get("accounts") or {}).items():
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
    if s["workName"]:
        out["workName"] = s["workName"]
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
        payer = "work" if a.get("isTeamSeat") else "personal"
        out["grok-bot:%s" % a["accountId"]] = payer
        why["grok-bot:%s" % a["accountId"]] = "Grok Bot isTeamSeat=%s" % bool(a.get("isTeamSeat"))
        flags.append(payer)
    if flags and len(set(flags)) == 1:
        out["grok"] = flags[0]
        why["grok"] = "every Grok Bot account is %s" % ("a team seat" if flags[0] == "work" else "an individual plan")
    for pid, info in (((payload or {}).get("opencodeBackends") or {}).get("providers") or {}).items():
        kind = info.get("billing")
        if kind == "company":  # OpenCode's own billing kind: paid by someone else
            out["opencode:%s" % pid] = "work"
            why["opencode:%s" % pid] = "OpenCode backend billing = paid by someone else"
        elif kind in PAYG_KINDS:
            payg.add("opencode:%s" % pid)
    if ((payload or {}).get("antigravity") or {}).get("billing") == "payg":
        payg.add("antigravity")  # agy on a Gemini API key is billed per token
    return out, why, payg


class Rules:
    """The four-step rule: account setting, pay-as-you-go choice, plan data,
    unlabelled."""

    def __init__(self, settings=None, derived=None, why=None, payg=None):
        s = normalise(settings)
        self.explicit = s["accounts"]
        self.payg_default = s["payAsYouGo"]
        self.work_name = s["workName"]
        self.derived = derived or {}
        self.why = why or {}
        self.payg = set(payg or ())

    def explain(self, keys, ignore_setting=False):
        """(payer, rule) for ``keys`` (most specific first). rule is a short
        reason: "setting: <key>", "pay-as-you-go choice", "plan: <evidence>",
        or None when unlabelled. ignore_setting asks what auto would give."""
        keys = [k for k in (keys or []) if k]
        if not ignore_setting:
            for k in keys:
                if k in self.explicit:
                    return self.explicit[k], "setting: %s" % k
        if self.payg_default and any(k in self.payg for k in keys):
            return self.payg_default, "pay-as-you-go choice"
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
