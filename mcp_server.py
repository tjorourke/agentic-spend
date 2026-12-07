#!/usr/bin/env python3
"""Agentic Spend as a read-only MCP server: ask it anything about usage and cost.

    agentic-spend mcp                     stdio (for a local MCP client)
    agentic-spend mcp --http [--port N]   streamable HTTP on 127.0.0.1

The tools only read. They take the usage payload from the dashboard server
already running on this machine (GET /api/usage on 127.0.0.1, the same
figures the dashboard shows) and work everything out with query.py. They
never write plans.json, payers.json or any setting.

HTTP needs a bearer token on every request. It is read from a file that only
you can read (default: mcp-token in the data directory), created with a
random value when missing. The token is never printed or logged. HTTP binds
127.0.0.1 unless --allow-remote is given; to reach it from another machine,
put an authenticated private proxy in front (for example `tailscale serve`).

JSON-RPC 2.0 over newline-delimited stdio, or one POST per message to /mcp
answered with application/json (the streamable HTTP transport without
server-sent events, which the spec allows). Stdlib only, Python 3.9.
"""
import argparse
import datetime
import hmac
import http.server
import json
import os
import secrets
import stat
import sys
import threading
import time
import urllib.error
import urllib.request

import allowance_history
import app_version
import data_dir
import payers as payers_mod
import query

SERVER_NAME = "agentic-spend"
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_HTTP_PORT = int(os.environ.get("AGENTIC_SPEND_MCP_PORT", "8788"))
MAX_BODY = 1024 * 1024
PAYLOAD_TTL = 10.0
TOKEN_FILE = "mcp-token"
LOOPBACK = ("127.0.0.1", "::1", "localhost")


def _log(msg):
    sys.stderr.write("agentic-spend mcp: %s\n" % msg)
    sys.stderr.flush()


# --- payload ---------------------------------------------------------------

class UsageSource:
    """The dashboard server's /api/usage payload, cached for a few seconds."""

    def __init__(self, url=None, ttl=PAYLOAD_TTL, timeout=120):
        port = os.environ.get("AGENTIC_SPEND_PORT", "8787")
        self.url = url or os.environ.get("AGENTIC_SPEND_URL") or ("http://127.0.0.1:%s" % port)
        self.ttl, self.timeout = ttl, timeout
        self._lock = threading.Lock()
        self._data, self._at = None, 0.0

    def get(self):
        with self._lock:
            if self._data is not None and time.time() - self._at < self.ttl:
                return self._data
            try:
                with urllib.request.urlopen(self.url.rstrip("/") + "/api/usage", timeout=self.timeout) as r:
                    data = json.loads(r.read().decode("utf-8"))
            except (urllib.error.URLError, OSError, ValueError) as e:
                raise RuntimeError("Could not read usage from the Agentic Spend server at %s (%s). "
                                   "Start it with `agentic-spend --no-open`." % (self.url, getattr(e, "reason", e)))
            if not isinstance(data, dict) or (data.get("error") and not data.get("daily")):
                raise RuntimeError("The Agentic Spend server returned an error: %s" % (data or {}).get("error"))
            self._data, self._at = data, time.time()
            return data


def _allowance(start, end):
    try:
        return allowance_history.load(since=(start - datetime.timedelta(days=8)).isoformat(),
                                      until=(end + datetime.timedelta(days=8)).isoformat())
    except Exception:
        return []


# --- tools -----------------------------------------------------------------

_RANGE_PROPS = {
    "period": {"type": "string", "enum": list(query.PRESETS),
               "description": "Preset range. Ignored when start or end is given. Default this_month."},
    "start": {"type": "string", "description": "First day, YYYY-MM-DD (inclusive)."},
    "end": {"type": "string", "description": "Last day, YYYY-MM-DD (inclusive). Default today."},
}
_FILTER_PROPS = {k: {"description": "Only rows whose %s matches (case-insensitive). A string or a list." % k,
                     "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]}
                 for k in query.FILTERS}
_RO = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = [
    {"name": "query",
     "title": "Query usage and cost",
     "description": ("Flexible question over usage and cost. Group by any of: " + ", ".join(query.DIMENSIONS)
                     + ". Metrics per row: cost (API-equivalent list value, USD), tokens (input+output, no cache), "
                       "input, output, cacheWrite, cacheRead, real, covered, unknown. Optional compare with the "
                       "previous period (like for like, or full previous month) with change and %. "
                       "include_seats adds seat fees for the range."),
     "inputSchema": {"type": "object", "properties": dict(_RANGE_PROPS, **{
         "group_by": {"type": "array", "items": {"type": "string", "enum": list(query.DIMENSIONS)},
                      "description": "Dimensions to group by, in order. Empty = totals only."},
         "filters": {"type": "object", "properties": _FILTER_PROPS, "additionalProperties": False},
         "compare": {"type": "boolean", "description": "Also return the previous period and the change."},
         "compare_mode": {"type": "string", "enum": ["like_for_like", "full_previous"],
                          "description": "Month to date vs the same days last month (default) or vs the whole previous month."},
         "compare_start": {"type": "string", "description": "Explicit comparison start, YYYY-MM-DD."},
         "compare_end": {"type": "string", "description": "Explicit comparison end, YYYY-MM-DD."},
         "sort": {"type": "string", "enum": list(query.METRICS) + ["key"], "description": "Default cost."},
         "limit": {"type": "integer", "minimum": 1, "maximum": 1000, "description": "Max rows, default 50."},
         "include_seats": {"type": "boolean", "description": "Add seat fees (subscriptions) for the range."},
     }), "additionalProperties": False},
     "annotations": _RO},
    {"name": "summary",
     "title": "Usage summary",
     "description": "Today, this week and this month at a glance: cost, tokens, real vs covered, top tools and models, and live plan limits.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": _RO},
    {"name": "compare_periods",
     "title": "Compare periods",
     "description": "This day/week/month vs the previous one (like for like by default), optionally grouped, with change and %.",
     "inputSchema": {"type": "object", "properties": {
         "unit": {"type": "string", "enum": ["day", "week", "month"], "description": "Default month."},
         "group_by": {"type": "array", "items": {"type": "string", "enum": list(query.DIMENSIONS)}},
         "compare_mode": {"type": "string", "enum": ["like_for_like", "full_previous"]},
         "filters": {"type": "object", "properties": _FILTER_PROPS, "additionalProperties": False},
     }, "additionalProperties": False},
     "annotations": _RO},
    {"name": "spend_by_payer",
     "title": "Personal vs work cost",
     "description": "Usage value, real vs covered spend and seat fees split by who pays (personal / work / unlabelled), with the accounts behind each. `workName` is the name the user gave the work side in Settings, if any.",
     "inputSchema": {"type": "object", "properties": dict(_RANGE_PROPS), "additionalProperties": False},
     "annotations": _RO},
    {"name": "plans",
     "title": "Plans and seat fees",
     "description": "Every subscription: detected plan, dated plan history, any manual override, the plan in force on a date, and seat fees for that month.",
     "inputSchema": {"type": "object", "properties": {
         "date": {"type": "string", "description": "YYYY-MM-DD, default today."},
         "key": {"type": "string", "description": "One plan key or label (e.g. codex, grok, a Claude account id)."},
     }, "additionalProperties": False},
     "annotations": _RO},
    {"name": "dimensions",
     "title": "What can be asked",
     "description": "The tools, accounts, providers, models, projects and payer labels in the data, the date span, presets and caveats.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": _RO},
]


class ToolError(Exception):
    pass


def _check_args(tool, args):
    schema = tool["inputSchema"]
    props = schema.get("properties") or {}
    if not isinstance(args, dict):
        raise ToolError("arguments must be an object")
    for k, v in args.items():
        if k not in props:
            raise ToolError("unknown argument %r for %s" % (k, tool["name"]))
        p = props[k]
        t = p.get("type")
        if t == "string" and not isinstance(v, str):
            raise ToolError("%s must be a string" % k)
        if t == "boolean" and not isinstance(v, bool):
            raise ToolError("%s must be true or false" % k)
        if t == "integer" and (not isinstance(v, int) or isinstance(v, bool)):
            raise ToolError("%s must be a whole number" % k)
        if t == "array" and not isinstance(v, list):
            raise ToolError("%s must be a list" % k)
        if t == "object" and not isinstance(v, dict):
            raise ToolError("%s must be an object" % k)
        if "enum" in p and v not in p["enum"]:
            raise ToolError("%s must be one of %s" % (k, ", ".join(p["enum"])))


class Tools:
    """Tool handlers. ``source`` returns the /api/usage payload; ``payer_map``
    returns payers.json; ``today`` and ``tz`` are injectable for tests."""

    def __init__(self, source=None, payer_map=None, today=None, tz=None, allowance=None):
        self.source = source or UsageSource().get
        self.payer_map = payer_map or payers_mod.load
        self._today = today
        self.tz = tz
        self.allowance = allowance or _allowance

    def today(self):
        return self._today or datetime.date.today()

    def call(self, name, args):
        tool = next((t for t in TOOLS if t["name"] == name), None)
        if tool is None:
            raise ToolError("unknown tool %r" % name)
        _check_args(tool, args or {})
        return getattr(self, "t_" + name)(**(args or {}))

    def _q(self, payload, **kw):
        s, e = query.resolve_range(kw.get("period"), kw.get("start"), kw.get("end"), today=self.today(), payload=payload)
        lo = s
        if kw.get("compare") or kw.get("compare_start"):
            lo = min(s, query.previous_range(s, e, kw.get("compare_mode") or "like_for_like")[0])
            if kw.get("compare_start"):
                lo = min(lo, query._date(kw["compare_start"], "compare_start"))
        try:
            return query.run_query(payload, today=self.today(), tz=self.tz, allowance=self.allowance(lo, e),
                                   payer_map=self.payer_map(), **kw)
        except ValueError as ex:
            raise ToolError(str(ex))

    def _meta(self, payload):
        return {"dataGeneratedAt": payload.get("generatedAt"), "stale": bool(payload.get("stale")),
                "currency": "USD (list price)"}

    def t_query(self, **kw):
        payload = self.source()
        out = self._q(payload, **kw)
        out["meta"] = self._meta(payload)
        return out

    @staticmethod
    def _plan_limit(p):
        """One plan's limits. The 5-hour session and the weekly window each carry
        their own reset: `session`/`sessionPace` are the 5-hour window, `week` and
        `forecast` the weekly one. `resetAt` and `pct` are the plan's main window
        (weekly for Claude and Grok Bot, 30 days for Codex), named by windowSeconds."""
        out = {k: p.get(k) for k in ("key", "tool", "label", "pct", "resetAt", "windowSeconds", "forecast", "note")}
        out["toolLabel"] = query.tool_label(p.get("tool"))
        for k in ("session", "week", "sessionPace"):
            if p.get(k) is not None:
                out[k] = p[k]
        return out

    def t_summary(self):
        payload = self.source()
        out = {"meta": self._meta(payload)}
        for name, period in (("today", "today"), ("thisWeek", "this_week"), ("thisMonth", "this_month")):
            out[name] = self._q(payload, period=period, compare=True)
            out[name] = {"range": out[name]["range"], "totals": out[name]["totals"],
                         "previous": out[name]["previous"], "delta": out[name]["delta"]}
        month_tools = self._q(payload, period="this_month", group_by=["tool"], limit=10)["rows"]
        month_models = self._q(payload, period="this_month", group_by=["model"], limit=5)["rows"]
        out["thisMonth"]["byTool"] = month_tools
        out["thisMonth"]["topModels"] = month_models
        out["planLimits"] = [self._plan_limit(p) for p in payload.get("planInsights") or []]
        out["notes"] = list(query.CAVEATS)
        return out

    def t_compare_periods(self, unit="month", group_by=None, compare_mode="like_for_like", filters=None):
        payload = self.source()
        period = {"day": "today", "week": "this_week", "month": "this_month"}[unit]
        out = self._q(payload, period=period, group_by=group_by or [], compare=True,
                      compare_mode=compare_mode, filters=filters)
        out["meta"] = self._meta(payload)
        return out

    def t_spend_by_payer(self, period=None, start=None, end=None):
        payload = self.source()
        out = self._q(payload, period=period, start=start, end=end, group_by=["payer"], include_seats=True)
        detail = self._q(payload, period=period, start=start, end=end, group_by=["payer", "account"], limit=200)
        by = {}
        for r in detail["rows"]:
            by.setdefault(r["payer"], []).append({k: r.get(k) for k in ("account", "accountLabel", "cost", "real", "covered", "unknown", "tokens")})
        for r in out["rows"]:
            r["accounts"] = by.get(r["payer"], [])
            r["seatFees"] = out["seats"]["byPayer"].get(r["payer"], {})
        out["howToRead"] = ("Cost to a payer = their real spend (usage outside any plan, at list prices) "
                            "plus their seat fees. Covered usage is already paid for by a seat. Who pays follows the "
                            "Settings rule: the account's own setting, then the pay-as-you-go choice (API-key usage), "
                            "then plan data (Team/Enterprise seat = work, Pro/Max = personal), else unlabelled. "
                            "`basis` shows which rule decided each account. Past usage under one OpenCode provider id "
                            "cannot be split between two keys; give the second key its own named provider in the "
                            "opencode config.")
        rules = payers_mod.rules(self.payer_map(), payload)
        s0, e0 = query.resolve_range(period, start, end, today=self.today(), payload=payload)
        basis = {}
        for f in query.build_facts(payload, s0, e0, tz=self.tz, allowance=[], payer_map=rules):
            basis.setdefault(f["account"], {"label": f["accountLabel"], "payer": f["payer"], "rule": f["payerRule"] or "none (unlabelled)"})
        for r in out["seats"]["rows"]:
            basis.setdefault(r["key"], {"label": r["label"], "payer": r["payer"], "rule": r["payerRule"] or "none (unlabelled)"})
        out["basis"] = basis
        out["workName"] = rules.work_name
        out["meta"] = self._meta(payload)
        return out

    def t_plans(self, date=None, key=None):
        payload = self.source()
        try:
            day = query._date(date, "date") if date else self.today()
            rows = query.plans(payload, day=day, key=key, today=self.today())
        except ValueError as ex:
            raise ToolError(str(ex))
        seats = query.seats(payload, day.replace(day=1), day, today=self.today(), payer_map=self.payer_map())
        return {"date": day.isoformat(), "plans": rows, "seats": seats, "meta": self._meta(payload),
                "notes": ["A plan change is recorded automatically the first time a new tier is detected; "
                          "plans.json entries are optional overrides.",
                          "Seat fees for a month to date count as the whole month, as on the dashboard; "
                          "amounts are in each seat's own currency and never converted."]}

    def t_dimensions(self):
        payload = self.source()
        today = self.today()
        first = query.earliest_day(payload)
        s = query._date(first, "start") if first else today
        rules = payers_mod.rules(self.payer_map(), payload)
        facts = query.build_facts(payload, s, today, tz=self.tz, allowance=[], payer_map=rules)
        seen = {k: {} for k in ("tool", "provider", "account", "project", "model")}
        for f in facts:
            for k in seen:
                v = f[k]
                e = seen[k].setdefault(v, {"cost": 0.0, "label": f.get("accountLabel") if k == "account" else None,
                                           "tool": f.get("tool") if k == "account" else None})
                e["cost"] += f["cost"]

        def lst(k, n=50):
            items = sorted(seen[k].items(), key=lambda kv: -kv[1]["cost"])[:n]
            out = []
            for v, e in items:
                row = {"id": v, "costAllTime": round(e["cost"], 2)}
                if k == "account":
                    row["label"], row["tool"] = e["label"], e["tool"]
                    row["payer"] = rules.resolve([v, e["tool"]] + (["grok"] if e["tool"] == "grok-cli" else []))
                out.append(row)
            return out
        return {
            "dateSpan": {"first": first, "last": today.isoformat()},
            "presets": list(query.PRESETS), "groupBy": list(query.DIMENSIONS), "metrics": list(query.METRICS),
            "tools": lst("tool"), "providers": lst("provider"), "accounts": lst("account", 100),
            "models": lst("model", 40), "projects": lst("project", 40), "projectCount": len(seen["project"]),
            "payers": {"settings": self.payer_map(), "auto": rules.derived, "payAsYouGoKeys": sorted(rules.payg), "values": list(payers_mod.VALUES) + [payers_mod.UNLABELLED]},
            "notes": list(query.CAVEATS), "meta": self._meta(payload),
        }


# --- JSON-RPC --------------------------------------------------------------

def _err(id_, code, message):
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


class McpServer:
    def __init__(self, tools=None):
        self.tools = tools or Tools()

    def handle(self, msg):
        """One parsed message (or a batch list) -> a response, or None for a
        notification."""
        if isinstance(msg, list):
            if not msg:
                return _err(None, -32600, "empty batch")
            out = [r for r in (self.handle(m) for m in msg) if r is not None]
            return out or None
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method", ""), str):
            return _err(msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid request")
        if "method" not in msg:
            return None  # a response from the client; nothing to do
        method, id_ = msg["method"], msg.get("id")
        is_note = "id" not in msg
        params = msg.get("params") or {}
        try:
            if method == "initialize":
                want = params.get("protocolVersion")
                version = want if want in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
                result = {"protocolVersion": version,
                          "capabilities": {"tools": {"listChanged": False}},
                          "serverInfo": {"name": SERVER_NAME, "title": "Agentic Spend", "version": app_version.VERSION},
                          "instructions": ("Read-only usage and cost for AI coding tools on this machine. "
                                           "Start with `dimensions` to see what exists, use `query` for anything "
                                           "specific, `spend_by_payer` for personal vs work. Costs are API-equivalent "
                                           "list values in USD; seat fees are in their own currency.")}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                name = params.get("name")
                try:
                    data = self.tools.call(name, params.get("arguments") or {})
                    result = {"content": [{"type": "text", "text": json.dumps(data, indent=1, default=str)}],
                              "structuredContent": data, "isError": False}
                except (ToolError, RuntimeError, ValueError) as e:
                    result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
            elif method in ("resources/list", "prompts/list", "resources/templates/list"):
                key = {"resources/list": "resources", "prompts/list": "prompts",
                       "resources/templates/list": "resourceTemplates"}[method]
                result = {key: []}
            elif method.startswith("notifications/"):
                return None
            else:
                return None if is_note else _err(id_, -32601, "method not found: %s" % method)
        except Exception as e:  # never kill the server over one request
            _log("internal error in %s: %s" % (method, type(e).__name__))
            return None if is_note else _err(id_, -32603, "internal error: %s" % e)
        return None if is_note else {"jsonrpc": "2.0", "id": id_, "result": result}

    def handle_text(self, text):
        try:
            msg = json.loads(text)
        except ValueError:
            return _err(None, -32700, "parse error")
        return self.handle(msg)


def serve_stdio(server, stdin=None, stdout=None):
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        resp = server.handle_text(line)
        if resp is not None:
            stdout.write(json.dumps(resp, default=str) + "\n")
            stdout.flush()


# --- token -----------------------------------------------------------------

def token_path(path=None):
    return path or os.environ.get("AGENTIC_SPEND_MCP_TOKEN_FILE") or data_dir.path(TOKEN_FILE)


def load_or_create_token(path=None):
    """The bearer token from a file only the owner can read. Creates it with
    a random value when missing and tightens loose permissions. Never logs
    the value."""
    path = token_path(path)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        mode = stat.S_IMODE(os.stat(path).st_mode)
        if mode & 0o077:
            os.chmod(path, 0o600)
            _log("tightened %s to 0600" % path)
    else:
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32) + "\n")
        _log("created a new token in %s" % path)
    with open(path) as f:
        token = f.read().strip()
    if len(token) < 16:
        raise SystemExit("agentic-spend mcp: the token in %s is missing or too short" % path)
    return token


# --- HTTP ------------------------------------------------------------------

def make_handler(server, token, allowed_origins=()):
    expected = ("Bearer " + token).encode()
    origins = set(allowed_origins or ())

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "agentic-spend-mcp"
        sys_version = ""

        def log_message(self, fmt, *args):
            pass  # headers carry the token; log nothing per request

        def _send(self, code, obj=None, extra=None):
            body = b"" if obj is None else json.dumps(obj, default=str).encode()
            self.send_response(code)
            if obj is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if self.close_connection:
                self.send_header("Connection", "close")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _read_body(self):
            """The request body, always consumed (up to MAX_BODY) so a refused
            request cannot leave bytes on a kept-alive connection to be misread
            as the next request. None when it is missing or too large; the
            connection is then closed after the reply."""
            raw_len = self.headers.get("Content-Length") or "0"
            if not raw_len.isdigit() or int(raw_len) > MAX_BODY:
                self.close_connection = True
                return None
            return self.rfile.read(int(raw_len)) if int(raw_len) else b""

        def _authorised(self):
            got = (self.headers.get("Authorization") or "").strip().encode()
            if not hmac.compare_digest(got, expected):
                self._send(401, {"error": "unauthorized"}, {"WWW-Authenticate": 'Bearer realm="agentic-spend"'})
                return False
            origin = self.headers.get("Origin")
            if origin:
                host = origin.split("://", 1)[-1].split("/", 1)[0].rsplit(":", 1)[0].strip("[]").lower()
                if host not in LOOPBACK and origin not in origins:
                    self._send(403, {"error": "origin not allowed"})
                    return False
            return True

        def _path_ok(self):
            if self.path.split("?", 1)[0] != "/mcp":
                self._send(404, {"error": "not found"})
                return False
            return True

        def do_POST(self):
            body = self._read_body()
            if not self._authorised() or not self._path_ok():
                return
            if body is None:
                self._send(413 if (self.headers.get("Content-Length") or "").isdigit() else 411,
                           {"error": "body missing or too large"})
                return
            resp = server.handle_text(body.decode("utf-8", "replace"))
            if resp is None:
                self._send(202)
            else:
                self._send(200, resp)

        def do_GET(self):
            self._read_body()
            if not self._authorised() or not self._path_ok():
                return
            self._send(405, {"error": "use POST"}, {"Allow": "POST"})

        def do_DELETE(self):
            self.do_GET()

    return Handler


def make_http_server(server, token, host="127.0.0.1", port=DEFAULT_HTTP_PORT, allowed_origins=()):
    httpd = http.server.ThreadingHTTPServer((host, port), make_handler(server, token, allowed_origins))
    httpd.daemon_threads = True
    return httpd


def main(argv=None):
    ap = argparse.ArgumentParser(prog="agentic-spend mcp", description="Read-only MCP server for Agentic Spend.")
    ap.add_argument("--http", action="store_true", help="serve streamable HTTP instead of stdio")
    ap.add_argument("--host", default="127.0.0.1", help="HTTP bind address (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=DEFAULT_HTTP_PORT, help="HTTP port (default %d)" % DEFAULT_HTTP_PORT)
    ap.add_argument("--token-file", help="bearer token file (default: mcp-token in the data directory)")
    ap.add_argument("--allow-remote", action="store_true", help="allow a non-loopback --host")
    ap.add_argument("--allow-origin", action="append", default=[], help="extra allowed Origin (repeatable)")
    ap.add_argument("--usage-url", help="dashboard server URL (default http://127.0.0.1:$AGENTIC_SPEND_PORT)")
    ap.add_argument("--token-path", action="store_true", help="create the token if needed and print its path (not the token)")
    ap.add_argument("--install-agent", action="store_true",
                    help="macOS: start the HTTP server at login and restart it if it stops (a LaunchAgent)")
    ap.add_argument("--uninstall-agent", action="store_true", help="macOS: remove that LaunchAgent")
    ap.add_argument("--agent-status", action="store_true", help="macOS: show whether the LaunchAgent is loaded and running")
    a = ap.parse_args(argv)
    if a.install_agent or a.uninstall_agent or a.agent_status:
        import mcp_agent
        try:
            if a.install_agent:
                st = mcp_agent.install(port=a.port, token_file=a.token_file)
            elif a.uninstall_agent:
                st = mcp_agent.uninstall()
            else:
                st = mcp_agent.status()
        except (RuntimeError, ValueError) as e:
            raise SystemExit("agentic-spend mcp: %s" % e)
        print(json.dumps(st, indent=2))
        return 0
    if a.token_path:
        load_or_create_token(a.token_file)
        print(token_path(a.token_file))
        return 0
    server = McpServer(Tools(source=UsageSource(a.usage_url).get))
    if not a.http:
        serve_stdio(server)
        return 0
    if a.host not in LOOPBACK and not a.allow_remote:
        raise SystemExit("agentic-spend mcp: refusing to bind %s without --allow-remote" % a.host)
    token = load_or_create_token(a.token_file)
    httpd = make_http_server(server, token, a.host, a.port, a.allow_origin)
    _log("serving MCP on http://%s:%d/mcp (bearer token from %s)" % (a.host, a.port, token_path(a.token_file)))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
