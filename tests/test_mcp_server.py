import datetime
import http.client
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir))
os.environ.setdefault("AGENTIC_SPEND_DATA_DIR", tempfile.mkdtemp(prefix="agentic-spend-test-"))

import mcp_server  # noqa: E402
sys.path.insert(0, os.path.dirname(__file__))
from test_query import payload_with_backends  # noqa: E402

T = datetime.date(2026, 12, 5)


def tools(pm=None):
    return mcp_server.Tools(source=payload_with_backends, payer_map=lambda: dict(pm or {}), today=T,
                            tz=datetime.timezone.utc, allowance=lambda s, e: [])


def rpc(server, method, params=None, id_=1):
    msg = {"jsonrpc": "2.0", "id": id_, "method": method}
    if params is not None:
        msg["params"] = params
    return server.handle(msg)


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.s = mcp_server.McpServer(tools({"u-work": "company"}))

    def test_initialize_negotiates_version(self):
        r = rpc(self.s, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}})["result"]
        self.assertEqual(r["protocolVersion"], "2025-03-26")
        self.assertEqual(r["capabilities"], {"tools": {"listChanged": False}})
        self.assertEqual(r["serverInfo"]["name"], "agentic-spend")
        r = rpc(self.s, "initialize", {"protocolVersion": "1999-01-01"})["result"]
        self.assertEqual(r["protocolVersion"], mcp_server.PROTOCOL_VERSIONS[0])

    def test_tools_list_all_read_only(self):
        tl = rpc(self.s, "tools/list")["result"]["tools"]
        self.assertEqual([t["name"] for t in tl],
                         ["query", "summary", "compare_periods", "spend_by_payer", "plans", "dimensions"])
        for t in tl:
            self.assertTrue(t["annotations"]["readOnlyHint"])
            self.assertFalse(t["annotations"]["destructiveHint"])
            self.assertEqual(t["inputSchema"]["type"], "object")

    def test_errors_and_notifications(self):
        self.assertIsNone(self.s.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual(rpc(self.s, "nope")["error"]["code"], -32601)
        self.assertEqual(self.s.handle_text("{bad")["error"]["code"], -32700)
        self.assertEqual(self.s.handle({"id": 1, "method": "ping"})["error"]["code"], -32600)
        self.assertEqual(rpc(self.s, "ping")["result"], {})
        self.assertEqual(rpc(self.s, "resources/list")["result"], {"resources": []})
        batch = self.s.handle([{"jsonrpc": "2.0", "id": 1, "method": "ping"},
                               {"jsonrpc": "2.0", "method": "notifications/initialized"}])
        self.assertEqual(len(batch), 1)

    def call(self, name, args=None):
        return rpc(self.s, "tools/call", {"name": name, "arguments": args or {}})["result"]

    def test_query_tool(self):
        r = self.call("query", {"period": "last_month", "group_by": ["payer"], "compare": True})
        self.assertFalse(r["isError"])
        sc = r["structuredContent"]
        self.assertEqual(json.loads(r["content"][0]["text"])["totals"], sc["totals"])
        self.assertEqual(sc["totals"]["cost"], 42.0)
        self.assertIn("company", {x["payer"] for x in sc["rows"]})
        self.assertIn("delta", sc)

    def test_bad_arguments_are_tool_errors(self):
        for args in ({"period": "fortnight"}, {"colour": 1}, {"group_by": "tool"}, {"limit": "5"},
                     {"start": "2026-12-05", "end": "2026-12-01"}, {"group_by": ["colour"]}):
            r = self.call("query", args)
            self.assertTrue(r["isError"], args)
        self.assertTrue(self.call("nope")["isError"])

    def test_other_tools(self):
        sm = self.call("summary")["structuredContent"]
        self.assertEqual(sm["thisMonth"]["totals"]["cost"], 4.0)
        self.assertEqual(sm["thisMonth"]["previous"]["totals"]["cost"], 20.0)
        cp = self.call("compare_periods", {"unit": "month", "compare_mode": "full_previous", "group_by": ["tool"]})["structuredContent"]
        self.assertEqual(cp["previous"]["totals"]["cost"], 42.0)
        pay = self.call("spend_by_payer", {"period": "last_month"})["structuredContent"]
        company = next(r for r in pay["rows"] if r["payer"] == "company")
        self.assertEqual(company["cost"], 29.0)
        self.assertEqual(company["accounts"][0]["account"], "u-work")
        self.assertIn("seats", pay)
        pl = self.call("plans", {"date": "2026-11-20"})["structuredContent"]
        self.assertEqual(pl["date"], "2026-11-20")
        dm = self.call("dimensions")["structuredContent"]
        self.assertEqual(dm["dateSpan"]["first"], "2026-11-03")
        self.assertIn("claude", [t["id"] for t in dm["tools"]])
        work = next(a for a in dm["accounts"] if a["id"] == "u-work")
        self.assertEqual(work["payer"], "company")

    def _payer_tools(self, p, settings):
        return mcp_server.McpServer(mcp_server.Tools(source=lambda: p, payer_map=lambda: settings, today=T,
                                                     tz=datetime.timezone.utc, allowance=lambda s_, e: []))

    def _by_payer(self, s, period="last_month"):
        return rpc(s, "tools/call", {"name": "spend_by_payer", "arguments": {"period": period}})["result"]["structuredContent"]

    def test_payer_rules_and_basis(self):
        import copy
        p = copy.deepcopy(payload_with_backends())
        p["planDetection"] = [
            {"key": "u-work", "planId": "claude/team-premium", "evidence": ["organizationType=claude_team"]},
            {"key": "u-home", "planId": "claude/max", "evidence": ["organizationType=claude_max"]}]
        p["opencodeBackends"]["providers"]["bedrock"]["billing"] = "cloud"  # per-token API billing
        # nothing set: plan data decides the seats, pay-as-you-go stays unlabelled
        out = self._by_payer(self._payer_tools(p, {}))
        by = {r["payer"]: r for r in out["rows"]}
        self.assertEqual(by["company"]["cost"], 29.0)
        self.assertEqual([a["account"] for a in by["company"]["accounts"]], ["u-work"])
        self.assertEqual(out["basis"]["u-work"]["rule"], "plan: organizationType=claude_team")
        self.assertEqual(out["basis"]["opencode:bedrock"], {"label": "OpenCode: Amazon Bedrock", "payer": "unlabelled",
                                                           "rule": "none (unlabelled)"})
        # a pay-as-you-go default: company; an account's own setting wins over it
        out = self._by_payer(self._payer_tools(p, {"payAsYouGo": "company"}))
        self.assertEqual(out["basis"]["opencode:bedrock"]["payer"], "company")
        self.assertEqual(out["basis"]["opencode:bedrock"]["rule"], "pay-as-you-go default")
        self.assertEqual(out["basis"]["u-work"]["rule"], "plan: organizationType=claude_team")  # seats unaffected
        out = self._by_payer(self._payer_tools(p, {"payAsYouGo": "company", "accounts": {"opencode:bedrock": "me", "u-work": "me"}}))
        self.assertEqual(out["basis"]["opencode:bedrock"], {"label": "OpenCode: Amazon Bedrock", "payer": "me",
                                                           "rule": "setting: opencode:bedrock"})
        self.assertEqual(out["basis"]["u-work"]["rule"], "setting: u-work")
        self.assertNotIn("company", {r["payer"] for r in out["rows"]})
        # the legacy flat form still reads as account settings
        out = self._by_payer(self._payer_tools(p, {"u-work": "me"}))
        self.assertEqual(out["basis"]["u-work"]["rule"], "setting: u-work")

    def test_server_down_is_a_tool_error(self):
        s = mcp_server.McpServer(mcp_server.Tools(source=mcp_server.UsageSource("http://127.0.0.1:9").get, today=T))
        r = rpc(s, "tools/call", {"name": "summary", "arguments": {}})["result"]
        self.assertTrue(r["isError"])
        self.assertIn("agentic-spend --no-open", r["content"][0]["text"])

    def test_stdio(self):
        out = io.StringIO()
        lines = "\n".join([json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                           json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                           "", json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})]) + "\n"
        mcp_server.serve_stdio(self.s, io.StringIO(lines), out)
        got = [json.loads(x) for x in out.getvalue().splitlines()]
        self.assertEqual([g["id"] for g in got], [1, 2])


class ReadOnlyTests(unittest.TestCase):
    def test_tools_write_nothing(self):
        d = tempfile.mkdtemp()
        try:
            for name, body in (("plans.json", "{}"), ("payers.json", '{"codex": "me"}'), ("notifications.json", "{}")):
                with open(os.path.join(d, name), "w") as f:
                    f.write(body)
            def snap():
                out = {}
                for n in sorted(os.listdir(d)):
                    with open(os.path.join(d, n)) as f:
                        out[n] = (os.stat(os.path.join(d, n)).st_mtime_ns, f.read())
                return out
            before = snap()
            import data_dir
            import payers
            with mock.patch.object(data_dir, "DATA_DIR", d):
                s = mcp_server.McpServer(mcp_server.Tools(source=payload_with_backends, payer_map=payers.load, today=T,
                                                          allowance=lambda a, b: []))
                for t in mcp_server.TOOLS:
                    rpc(s, "tools/call", {"name": t["name"], "arguments": {}})
            self.assertEqual(snap(), before)
        finally:
            shutil.rmtree(d)


class TokenTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.path = os.path.join(self.d, "mcp-token")

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_created_0600_and_stable(self):
        t = mcp_server.load_or_create_token(self.path)
        self.assertGreaterEqual(len(t), 32)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(mcp_server.load_or_create_token(self.path), t)

    def test_loose_permissions_tightened(self):
        with open(self.path, "w") as f:
            f.write("x" * 40 + "\n")
        os.chmod(self.path, 0o644)
        self.assertEqual(mcp_server.load_or_create_token(self.path), "x" * 40)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_short_token_refused(self):
        with open(self.path, "w") as f:
            f.write("abc")
        os.chmod(self.path, 0o600)
        self.assertRaises(SystemExit, mcp_server.load_or_create_token, self.path)


class HttpTests(unittest.TestCase):
    TOKEN = "t" * 43

    def setUp(self):
        self.httpd = mcp_server.make_http_server(mcp_server.McpServer(tools()), self.TOKEN, "127.0.0.1", 0)
        self.port = self.httpd.server_address[1]
        self.th = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.th.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def req(self, method="POST", path="/mcp", body=None, token=TOKEN, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if token:
            h["Authorization"] = "Bearer " + token
        h.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, (json.loads(raw) if raw else None), r

    def test_token_required(self):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        st, j, r = self.req(body=body, token=None)
        self.assertEqual(st, 401)
        self.assertIn("Bearer", r.getheader("WWW-Authenticate"))
        self.assertEqual(self.req(body=body, token="wrong")[0], 401)
        self.assertEqual(self.req(path="/other", token=None)[0], 401)
        st, j, _ = self.req(body=body)
        self.assertEqual(st, 200)
        self.assertEqual(len(j["result"]["tools"]), 6)

    def test_notification_202_get_405_origin_403(self):
        self.assertEqual(self.req(body={"jsonrpc": "2.0", "method": "notifications/initialized"})[0], 202)
        self.assertEqual(self.req("GET")[0], 405)
        self.assertEqual(self.req(path="/nope", body={})[0], 404)
        body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        self.assertEqual(self.req(body=body, headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.req(body=body, headers={"Origin": "http://localhost:3000"})[0], 200)

    def test_refused_request_does_not_poison_the_connection(self):
        # A 401 used to leave the unread body on a kept-alive connection, so the
        # next request on it came back 501 (seen through `tailscale serve`).
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        try:
            for _ in range(3):
                c.request("POST", "/mcp", body=body, headers={"Content-Type": "application/json"})
                r = c.getresponse()
                r.read()
                self.assertEqual(r.status, 401)
                c.request("POST", "/mcp", body=body, headers={"Content-Type": "application/json",
                                                              "Authorization": "Bearer wrong"})
                r = c.getresponse()
                r.read()
                self.assertEqual(r.status, 401)
                c.request("POST", "/mcp", body=body, headers={"Content-Type": "application/json",
                                                              "Authorization": "Bearer " + self.TOKEN})
                r = c.getresponse()
                self.assertEqual(r.status, 200)
                self.assertEqual(len(json.loads(r.read())["result"]["tools"]), 6)
            c.request("POST", "/nope", body=body, headers={"Authorization": "Bearer " + self.TOKEN})
            r = c.getresponse()
            r.read()
            self.assertEqual(r.status, 404)
            c.request("POST", "/mcp", body=body, headers={"Authorization": "Bearer " + self.TOKEN})
            r = c.getresponse()
            r.read()
            self.assertEqual(r.status, 200)
        finally:
            c.close()

    def test_oversize_body_refused_and_connection_closed(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            c.putrequest("POST", "/mcp")
            c.putheader("Authorization", "Bearer " + self.TOKEN)
            c.putheader("Content-Length", str(mcp_server.MAX_BODY + 1))
            c.endheaders()
            r = c.getresponse()
            r.read()
            self.assertEqual(r.status, 413)
            self.assertEqual(r.getheader("Connection"), "close")
        finally:
            c.close()

    def test_tool_call_over_http(self):
        st, j, _ = self.req(body={"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                                  "params": {"name": "query", "arguments": {"period": "last_month"}}})
        self.assertEqual(st, 200)
        self.assertEqual(j["result"]["structuredContent"]["totals"]["cost"], 42.0)


class CliTests(unittest.TestCase):
    def test_refuses_non_loopback_without_flag(self):
        self.assertRaises(SystemExit, mcp_server.main, ["--http", "--host", "0.0.0.0", "--port", "0"])


if __name__ == "__main__":
    unittest.main()
