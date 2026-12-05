#!/usr/bin/env python3
"""Who pays for each account or tool: you ("me") or your employer ("company").

Optional and per machine. Nothing is assumed: a key with no entry is shown as
"unlabelled". Stored in payers.json in the data directory (see data_dir.py),
never in the repo; payers.json.example shows the shape. Written only by the
Settings page (POST /api/settings, section "payers"). The MCP tools read it
and never write it.

Keys are the ids this app already uses, so they work for any user:
  * a Claude account id (as in account-labels.json),
  * a tool name: codex, grok-cli, opencode, ...,
  * a Grok Bot account: grok-bot or grok-bot:<accountId>,
  * an OpenCode backend: opencode:<provider id> (as in Settings > OpenCode
    backends).
The most specific key wins: a usage row is looked up by its account first,
then its tool, then any alias (Grok CLI usage also matches "grok").

Stdlib only, Python 3.9 compatible.
"""
import json
import re

import data_dir

FILE = "payers.json"
VALUES = ("me", "company")
UNLABELLED = "unlabelled"
_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/+\-]{0,160}$")
MAX_KEYS = 500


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


def validate_body(body):
    """Check a {key: value} change set from the Settings page. A value of
    None, "" or "unlabelled" clears that key (returned as None). Raises
    ValueError on anything else."""
    if not isinstance(body, dict):
        raise ValueError("must be an object")
    if len(body) > MAX_KEYS:
        raise ValueError("too many entries")
    out = {}
    for key, value in body.items():
        if not isinstance(key, str) or not _KEY_RE.match(key) or ".." in key:
            raise ValueError("bad key: %r" % (key,))
        if value in (None, "", UNLABELLED):
            out[key] = None
        elif value in VALUES:
            out[key] = value
        else:
            raise ValueError("%s must be me, company or unlabelled" % key)
    return out


def merged(current, changes):
    out = dict(current or {})
    for key, value in (changes or {}).items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = value
    return out


def save(payers, target=None):
    data_dir.atomic_write_json(target or path(), dict(sorted((payers or {}).items())))


def resolve(payers, keys):
    """The payer for the first key in ``keys`` that has one (most specific
    first), else "unlabelled"."""
    for key in keys or []:
        if key and key in (payers or {}):
            return payers[key]
    return UNLABELLED
