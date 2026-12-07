#!/usr/bin/env python3
"""How Google's Antigravity CLI (`agy`) is signed in, read from its settings file.

Token counts and prices for agy come from ccusage (its `antigravity` source
reads agy's local conversation databases under ~/.gemini/antigravity-cli/).
What ccusage cannot say is who is billed. agy has two ways to sign in
(https://antigravity.google/docs/cli/install/):

* a Google account (the default): usage runs against that account's plan or
  quota, so the dollar figure is an API-equivalent value, not a charge;
* a Gemini API key: `"modelProvider": "gemini"` in
  ~/.gemini/antigravity-cli/settings.json plus GEMINI_API_KEY in the
  environment. Requests go straight to the Gemini Developer API and are billed
  per token. Google documents "gemini" as the only accepted value.

This module reads that one setting and nothing else. It never reads the key,
the environment, or any other part of the file's contents, and never makes a
network call. Stdlib only.
"""
import json
import os

SETTINGS = os.path.join(".gemini", "antigravity-cli", "settings.json")
CONVERSATIONS = os.path.join(".gemini", "antigravity-cli", "conversations")

API_KEY_NOTE = ("Signed in with a Gemini API key (modelProvider is gemini in agy's settings.json): "
                "billed per token at Gemini Developer API prices. Cost is ccusage's price for the "
                "tokens in agy's local conversation database.")
ACCOUNT_NOTE = ("agy's settings.json has no modelProvider, so it is signed in with a Google account: "
                "usage runs against that account's plan or quota. Cost is the API-equivalent value "
                "ccusage works out from the tokens in agy's local conversation database.")


def detect(home=None):
    """{"found", "auth", "billing", "note"} for agy on this machine.

    auth is "api-key" (modelProvider is gemini), "account" (settings readable,
    no modelProvider) or "unknown" (no settings file, or one we cannot read, or
    an unrecognised value). billing is "payg" only for "api-key", else
    "unknown": nothing here guesses a plan."""
    home = home if home is not None else os.path.expanduser("~")
    settings = os.path.join(home, SETTINGS)
    has_settings = os.path.isfile(settings)
    found = has_settings or os.path.isdir(os.path.join(home, CONVERSATIONS))
    out = {"found": found, "auth": "unknown", "billing": "unknown", "note": None}
    if not has_settings:
        return out
    try:
        with open(settings, encoding="utf-8") as f:
            provider = (json.load(f) or {}).get("modelProvider")
    except (OSError, ValueError, AttributeError):
        return out
    if provider == "gemini":
        out.update(auth="api-key", billing="payg", note=API_KEY_NOTE)
    elif provider in (None, ""):
        out.update(auth="account", note=ACCOUNT_NOTE)
    return out
