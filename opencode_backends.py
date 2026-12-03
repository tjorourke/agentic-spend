#!/usr/bin/env python3
"""Which backend each OpenCode model call actually went to, and who bills it.

OpenCode is a router, not a provider: the same session can send one prompt to
Google's Gemini API, the next to Amazon Bedrock and the next to a company
gateway. ccusage reports OpenCode spend per model only, so on its own the
dashboard could not tell real pay-as-you-go spend from usage covered by a
subscription. OpenCode's own SQLite store records the provider id on every
assistant message, and auth.json records whether that provider was signed in
with an API key or a subscription login. This module joins the two:

* ``scan_db`` reads (local day, model, provider, tokens) from opencode.db.
* ``classify`` turns a provider id into a name and a billing kind, using the
  auth.json credential type and the provider block in opencode.json(c).
* ``build`` returns the payload the dashboard uses to split each ccusage
  OpenCode model row across its backends for any date range. Each model
  also carries a display name and, where it can be resolved, the provider's
  own model id (for example ``us.amazon.ergo-1.0`` for OpenCode's ``ergo``)
  and whether that id has a list price.

Billing kinds: ``payg`` (API key, metered: real spend at list price),
``cloud`` (cloud account billing such as Bedrock or Vertex: also real spend),
``subscription`` (flat-rate plan login: covered), ``company`` (someone else's
gateway or key: not your money), ``free`` and ``unknown``. Only ``unknown``
needs Tom to pick one in Settings; a saved choice always wins over detection.
"""
import datetime
import glob
import json
import os
import re
import sqlite3
import threading
from urllib.parse import urlparse

import data_dir

DB_CANDIDATES = (
    "~/.local/share/opencode/opencode.db",
    "~/.opencode/opencode.db",
)
AUTH_PATH = "~/.local/share/opencode/auth.json"
CONFIG_CANDIDATES = (
    "~/.config/opencode/opencode.jsonc",
    "~/.config/opencode/opencode.json",
)
OVERRIDES_FILE = "opencode-providers.json"

BILLING_KINDS = ("payg", "cloud", "subscription", "company", "free", "unknown")
REAL_SPEND = {"payg": True, "cloud": True, "subscription": False,
              "company": False, "free": False, "unknown": None}
BILLING_LABELS = {
    "payg": "pay as you go",
    "cloud": "cloud account billing",
    "subscription": "covered by a subscription",
    "company": "paid by someone else (company key or gateway)",
    "free": "free tier",
    "unknown": "billing not known",
}

# OpenCode's built-in provider ids (models.dev ids) -> (name, billing when
# signed in with an API key). Signed in with a subscription login (auth type
# "oauth") the billing becomes "subscription" instead, see classify().
BUILTIN = {
    "google": ("Google AI Studio (Gemini API key)", "payg"),
    "google-vertex": ("Google Vertex AI", "cloud"),
    "google-vertex-anthropic": ("Google Vertex AI (Claude)", "cloud"),
    "openai": ("OpenAI API", "payg"),
    "anthropic": ("Anthropic API", "payg"),
    "xai": ("xAI API", "payg"),
    "openrouter": ("OpenRouter", "payg"),
    "amazon-bedrock": ("Amazon Bedrock", "cloud"),
    "azure": ("Azure OpenAI", "cloud"),
    "deepseek": ("DeepSeek API", "payg"),
    "mistral": ("Mistral API", "payg"),
    "groq": ("Groq API", "payg"),
    "fireworks-ai": ("Fireworks AI", "payg"),
    "togetherai": ("Together AI", "payg"),
    "cerebras": ("Cerebras", "payg"),
    "opencode": ("OpenCode Zen", "payg"),
    "opencode-go": ("OpenCode Go", "subscription"),
    "github-copilot": ("GitHub Copilot", "subscription"),
}
OAUTH_LABELS = {
    "openai": "ChatGPT subscription",
    "anthropic": "Claude subscription",
    "github-copilot": "GitHub Copilot",
}

_lock = threading.Lock()


def _first_existing(paths):
    for p in paths:
        full = os.path.expanduser(p)
        if os.path.isfile(full):
            return full
    return None


def _strip_jsonc(text):
    # Drop // and /* */ comments outside strings, then trailing commas.
    out, i, n, in_str = [], 0, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
        elif c == '"':
            in_str = True
            out.append(c)
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        else:
            out.append(c)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def load_config(path=None):
    path = path or _first_existing(CONFIG_CANDIDATES)
    if not path:
        return {}
    try:
        with open(path) as f:
            return json.loads(_strip_jsonc(f.read())) or {}
    except (OSError, ValueError):
        return {}


def load_auth_types(path=None):
    """provider id -> credential type ("api", "oauth", "wellknown"). Never
    returns or logs the key itself."""
    try:
        with open(os.path.expanduser(path or AUTH_PATH)) as f:
            auth = json.load(f)
    except (OSError, ValueError):
        return {}
    return {k: (v or {}).get("type") for k, v in auth.items() if isinstance(v, dict)}


def load_overrides(path=None):
    try:
        with open(path or data_dir.path(OVERRIDES_FILE)) as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in (raw or {}).items()
            if isinstance(k, str) and v in BILLING_KINDS and v != "unknown"}


def validate_overrides(body):
    """Accept {providerId: billing}. An empty value or "unknown" clears it."""
    if not isinstance(body, dict):
        raise ValueError("OpenCode backend billing must be an object")
    clean = {}
    for k, v in body.items():
        if not isinstance(k, str) or ".." in k or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._@/-]{0,79}", k):
            raise ValueError("bad OpenCode provider id: %r" % (k,))
        if v in (None, "", "unknown"):
            continue
        if v not in BILLING_KINDS:
            raise ValueError("bad billing for %s: %r" % (k, v))
        clean[k] = v
    return clean


def save_overrides(overrides, path=None):
    with _lock:
        data_dir.atomic_write_json(path or data_dir.path(OVERRIDES_FILE), overrides)


def _host(url):
    try:
        return urlparse(url).hostname or ""
    except ValueError:
        return ""


def classify(provider_id, auth_types=None, config=None, overrides=None):
    auth_types = auth_types or {}
    custom = ((config or {}).get("provider") or {}).get(provider_id)
    auth = auth_types.get(provider_id)
    out = {"provider": provider_id, "label": None, "billing": "unknown",
           "detectedFrom": None, "setInSettings": False}

    if provider_id in BUILTIN and not (custom and (custom.get("options") or {}).get("baseURL")):
        name, billing = BUILTIN[provider_id]
        if auth == "oauth" and provider_id in OAUTH_LABELS:
            name, billing = OAUTH_LABELS[provider_id], "subscription"
            how = "subscription login in OpenCode's auth.json"
        elif auth == "api":
            how = "API key in OpenCode's auth.json"
        elif auth:
            how = "%s credential in OpenCode's auth.json" % auth
        else:
            how = "built-in provider, credentials from the environment"
        out.update(label=name, billing=billing, detectedFrom=how)
    elif custom is not None:
        base = (custom.get("options") or {}).get("baseURL") or ""
        host = _host(base)
        name = custom.get("name") or provider_id
        if host in ("127.0.0.1", "localhost", "::1"):
            out.update(label="%s (local proxy)" % name,
                       detectedFrom="custom provider pointing at a local proxy (%s); the proxy's own plan decides who pays" % host)
        else:
            out.update(label="%s (%s)" % (name, host) if host else name,
                       detectedFrom="custom provider in opencode.json%s" % (" at " + host if host else ""))
    else:
        out.update(label=provider_id,
                   detectedFrom="provider id seen in OpenCode history, no longer configured")

    ov = (overrides or {}).get(provider_id)
    if ov:
        out.update(billing=ov, setInSettings=True)
    out["billingLabel"] = BILLING_LABELS[out["billing"]]
    out["realSpend"] = REAL_SPEND[out["billing"]]
    return out


def scan_db(db_path=None, since_ms=0):
    """[(local YYYY-MM-DD, model, provider, tokens, messages)] for assistant
    messages. Opened read-only so a running OpenCode is never disturbed."""
    db_path = db_path or _first_existing(DB_CANDIDATES)
    if not db_path:
        return []
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True, timeout=2)
    except sqlite3.Error:
        return []
    try:
        rows = con.execute(
            "SELECT time_created, json_extract(data,'$.modelID'), json_extract(data,'$.providerID'),"
            " coalesce(json_extract(data,'$.tokens.input'),0) + coalesce(json_extract(data,'$.tokens.output'),0)"
            " + coalesce(json_extract(data,'$.tokens.cache.read'),0) + coalesce(json_extract(data,'$.tokens.cache.write'),0)"
            " FROM message WHERE json_extract(data,'$.role')='assistant' AND time_created >= ?",
            (since_ms,)).fetchall()
    except sqlite3.Error:
        return []
    finally:
        con.close()
    agg = {}
    for ts, model, provider, tokens in rows:
        if not model or not provider:
            continue
        day = datetime.datetime.fromtimestamp(ts / 1000).strftime("%Y-%m-%d")
        key = (day, model, provider)
        t, m = agg.get(key, (0, 0))
        agg[key] = (t + (tokens or 0), m + 1)
    return [(d, mo, p, t, m) for (d, mo, p), (t, m) in sorted(agg.items())]


LITELLM_PREFIXES = (
    "", "gemini/", "vertex_ai/", "openai/", "anthropic/", "xai/", "bedrock/",
    "openrouter/", "deepseek/", "mistral/", "groq/", "fireworks_ai/",
)
MODELS_DEV_GLOB = os.path.expanduser(
    "~/.cache/ccusage/http-cache/models.dev-api.json-*.cache")
_UNSET = object()


def _first_json_object(raw):
    """Parse JSON that may have an HTTP-cache etag prefix before the object."""
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    start = raw.find(b"{")
    if start < 0:
        return None
    data = json.loads(raw[start:])
    return data if isinstance(data, dict) and data else None


def load_models_dev(pattern=None):
    """models.dev catalogue from ccusage's HTTP cache, flattened to
    ``{model id: entry}``. Missing or unreadable cache returns None."""
    paths = sorted(glob.glob(pattern or MODELS_DEV_GLOB), key=os.path.getmtime, reverse=True)
    for path in paths:
        try:
            with open(path, "rb") as f:
                data = _first_json_object(f.read())
        except (OSError, ValueError):
            continue
        if not data:
            continue
        flat = _flatten_models_dev(data)
        if flat:
            return flat
    return None


def _flatten_models_dev(data):
    """Accept the models.dev API shape ({provider: {models: {id: entry}}})
    or an already-flat {id: entry} map."""
    if not isinstance(data, dict):
        return {}
    flat = {}
    # Already flat: values look like model entries (have name/id/cost) and
    # are not provider blocks with a models dict.
    provider_blocks = 0
    for key, val in data.items():
        if not isinstance(val, dict):
            continue
        models = val.get("models")
        if isinstance(models, dict):
            provider_blocks += 1
            for mid, entry in models.items():
                if isinstance(entry, dict):
                    flat[mid] = entry
                    eid = entry.get("id")
                    if isinstance(eid, str) and eid and eid not in flat:
                        flat[eid] = entry
        elif any(k in val for k in ("cost", "name", "id")) and "models" not in val:
            flat[key] = val
    if provider_blocks:
        return flat
    return flat or ({k: v for k, v in data.items() if isinstance(v, dict)} or {})


def _config_model_blocks(config, model, provider_ids=None):
    """Yield (provider id, models.<id> block) from opencode.jsonc."""
    providers = (config or {}).get("provider") or {}
    ordered, seen = [], set()
    for pid in list(provider_ids or []) + list(providers):
        if not pid or pid in seen:
            continue
        seen.add(pid)
        block = ((providers.get(pid) or {}).get("models") or {}).get(model)
        if isinstance(block, dict):
            ordered.append((pid, block))
    return ordered


def catalog_keys_for(model, catalog):
    """Keys in a price catalogue that refer to this OpenCode model id.

    Matches the exact id, the usual LiteLLM prefixes, and dotted ids such as
    ``us.amazon.ergo-1.0`` for OpenCode's short id ``ergo``.
    """
    if not model or not catalog:
        return []
    bare = model.split("/")[-1]
    if not bare:
        return []
    found = []
    for prefix in LITELLM_PREFIXES:
        for cand in (prefix + model, prefix + bare):
            if cand in catalog and cand not in found:
                found.append(cand)
    # A short id like "ergo" should also match "us.amazon.ergo-1.0": the
    # short id sits at a dotted or slashed boundary and may be followed by
    # a version suffix (-1.0).
    pat = re.compile(r"(?:^|[./])" + re.escape(bare) + r"(?:[./-]|$)")
    for key in catalog:
        if key in found:
            continue
        if pat.search(key):
            found.append(key)
    return found


def _has_price(model, litellm, resolved_id=None, models_dev=None):
    """True when a list price exists for this model or its resolved id.
    None when no catalogue was supplied, so the caller can tell 'unknown'
    from 'looked up and missing'."""
    if not litellm and not models_dev:
        return None
    candidates = [model]
    if resolved_id and resolved_id not in candidates:
        candidates.append(resolved_id)
    for cand in candidates:
        if litellm and catalog_keys_for(cand, litellm):
            return True
        if models_dev and catalog_keys_for(cand, models_dev):
            return True
    return False


def resolve_model(model, provider_ids=None, config=None, litellm=None, models_dev=None):
    """Map an OpenCode short model id to a display name, a provider model id
    and a list-price flag.

    Resolution order: ``opencode.jsonc`` ``models.<id>.id`` / ``.name`` for
    the providers this model was actually seen on (then any other provider
    that defines it), then a unique key in the LiteLLM or models.dev
    catalogues.
    """
    display = None
    resolved = None
    for _pid, block in _config_model_blocks(config, model, provider_ids):
        name = block.get("name")
        if not display and isinstance(name, str) and name.strip():
            display = name.strip()
        mid = block.get("id")
        if not resolved and isinstance(mid, str) and mid.strip():
            resolved = mid.strip()
        if display and resolved:
            break
    if not resolved:
        matches = []
        for catalog in (litellm, models_dev):
            for key in catalog_keys_for(model, catalog):
                if key not in matches:
                    matches.append(key)
        if len(matches) == 1:
            resolved = matches[0]
        elif model in matches:
            resolved = model
    if not display and models_dev:
        entry = (models_dev.get(resolved) if resolved else None) or {}
        if not entry and not resolved:
            names = []
            for key in catalog_keys_for(model, models_dev):
                n = (models_dev.get(key) or {}).get("name")
                if isinstance(n, str) and n.strip() and n.strip() not in names:
                    names.append(n.strip())
            if len(names) == 1:
                display = names[0]
        else:
            name = entry.get("name") if isinstance(entry, dict) else None
            if isinstance(name, str) and name.strip():
                display = name.strip()
    return {
        "displayName": display,
        "resolvedId": resolved,
        "listPrice": _has_price(model, litellm, resolved_id=resolved, models_dev=models_dev),
    }


def model_label(model, info, providers=None, provider_id=None):
    """'Amazon Ergo 1.0 · Amazon Bedrock' when a display name and a single
    backend label are known; otherwise the best name we have."""
    display = ((info or {}).get("displayName") or model or "").strip() or (model or "")
    pids = [provider_id] if provider_id else list((info or {}).get("providers") or [])
    labels = []
    for p in pids:
        if not p:
            continue
        lab = ((providers or {}).get(p) or {}).get("label") or p
        if lab and lab not in labels:
            labels.append(lab)
    if len(labels) == 1:
        return "%s · %s" % (display, labels[0])
    if labels:
        return "%s · %s" % (display, ", ".join(labels))
    return display


def build(db_path=None, auth_path=None, config_path=None, overrides_path=None,
          litellm=None, models_dev=_UNSET):
    """Payload for /api/usage. ``daily[day][model][provider]`` is that
    provider's share (0-1, by tokens) of the model's OpenCode use that day, so
    the dashboard can split ccusage's per-model cost for any range.

    Each models[id] entry has ``providers``, ``displayName``, ``resolvedId``
    and ``listPrice``. ``models_dev`` defaults to the ccusage cache; pass
    None or a dict in tests to avoid reading the disk.
    """
    if models_dev is _UNSET:
        models_dev = load_models_dev()
    rows = scan_db(db_path)
    if not rows:
        return {"found": False, "providers": {}, "daily": {}, "models": {}}
    auth_types = load_auth_types(auth_path)
    config = load_config(config_path)
    overrides = load_overrides(overrides_path)
    per_day_model = {}
    for day, model, provider, tokens, msgs in rows:
        per_day_model.setdefault(day, {}).setdefault(model, {})[provider] = (tokens, msgs)
    daily = {}
    for day, models in per_day_model.items():
        for model, provs in models.items():
            total_tokens = sum(t for t, _ in provs.values())
            total_msgs = sum(m for _, m in provs.values())
            daily.setdefault(day, {})[model] = {
                p: round((t / total_tokens) if total_tokens else (m / total_msgs), 6)
                for p, (t, m) in provs.items()
            }
    provider_ids = sorted({p for _, _, p, _, _ in rows})
    providers = {p: classify(p, auth_types, config, overrides) for p in provider_ids}
    models = {}
    for _, model, provider, _, _ in rows:
        info = models.setdefault(model, {"providers": []})
        if provider not in info["providers"]:
            info["providers"].append(provider)
    for model, info in models.items():
        resolved = resolve_model(model, info["providers"], config, litellm, models_dev)
        info["displayName"] = resolved["displayName"]
        info["resolvedId"] = resolved["resolvedId"]
        info["listPrice"] = resolved["listPrice"]
        info["label"] = model_label(model, info, providers)
    return {"found": True, "providers": providers, "daily": daily, "models": models,
            "lastDay": rows[-1][0] if rows else None}


def split_cost(daily_rows, backends, in_range):
    """Split ccusage's OpenCode cost across backends for the days where
    ``in_range(period)`` is true. Returns {provider id: USD}; cost for a model
    with no matching OpenCode history row lands under ``None``."""
    shares = (backends or {}).get("daily") or {}
    out = {}
    for d in daily_rows or []:
        period = d.get("period")
        if not in_range(period):
            continue
        day = str(period)[:10]
        for sub in d.get("agents") or []:
            if sub.get("agent") != "opencode":
                continue
            for mb in sub.get("modelBreakdowns") or []:
                cost = mb.get("cost") or 0.0
                split = (shares.get(day) or {}).get(mb.get("modelName")) or {}
                if not split:
                    out[None] = out.get(None, 0.0) + cost
                    continue
                for provider, share in split.items():
                    out[provider] = out.get(provider, 0.0) + cost * share
    return out


def real_and_covered(daily_rows, backends, in_range):
    """(real USD, covered USD, unknown USD) for OpenCode in a range. Unknown
    is reported separately; callers count it on the unverified side."""
    providers = (backends or {}).get("providers") or {}
    real = covered = unknown = 0.0
    for provider, cost in split_cost(daily_rows, backends, in_range).items():
        flag = (providers.get(provider) or {}).get("realSpend") if provider else None
        if flag is True:
            real += cost
        elif flag is False:
            covered += cost
        else:
            unknown += cost
    return real, covered, unknown
