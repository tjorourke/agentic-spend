#!/usr/bin/env python3
"""First-run setup: has the person finished or skipped it?

wizard.json in the data directory holds {"done": bool, "skipped": bool}. It is
written only from Settings (POST /api/settings, section "wizard") and read back
as an additive flag. The setup opens by itself only on a machine where nothing
has been chosen yet; Settings can always run it again.

Stdlib only, Python 3.9 compatible.
"""
import json
import os

import data_dir

FILE = "wizard.json"
# Files only a person's own choices create. Account names are left out on
# purpose: the app seeds those itself the first time it reads usage.
CHOICE_FILES = ("payers.json", "seat-prices.json", "opencode-providers.json", "plans.json")


def path():
    return data_dir.path(FILE)


def load(target=None):
    try:
        with open(target or path()) as f:
            raw = json.load(f)
    except (OSError, ValueError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    return {"done": raw.get("done") is True, "skipped": raw.get("skipped") is True}


def validate_body(body):
    """{"done": bool, "skipped": bool} (either optional). Raises ValueError."""
    if not isinstance(body, dict):
        raise ValueError("must be an object")
    extra = set(body) - {"done", "skipped"}
    if extra:
        raise ValueError("unknown fields: " + ", ".join(sorted(extra)))
    out = {}
    for k in ("done", "skipped"):
        if k in body:
            if not isinstance(body[k], bool):
                raise ValueError(k + " must be true or false")
            out[k] = body[k]
    return out


def load_from(raw):
    raw = raw if isinstance(raw, dict) else {}
    return {"done": raw.get("done") is True, "skipped": raw.get("skipped") is True}


def merged(current, changes):
    out = load_from(current)
    out.update(changes or {})
    return out


def save(state, target=None):
    s = load_from(state)
    data_dir.atomic_write_json(target or path(), s)


def needed():
    """True when setup has not been finished or skipped and nothing has been
    chosen yet on this machine."""
    s = load()
    if s["done"] or s["skipped"]:
        return False
    return not any(os.path.exists(data_dir.path(f)) for f in CHOICE_FILES)


def state():
    s = load()
    return {"done": s["done"], "skipped": s["skipped"], "needed": needed()}
