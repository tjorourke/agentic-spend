import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir))
os.environ.setdefault("AGENTIC_SPEND_DATA_DIR", tempfile.mkdtemp(prefix="agentic-spend-test-"))
os.environ["AGENTIC_SPEND_NO_RESTART"] = "1"

import server  # noqa: E402


class PeerLoopbackTests(unittest.TestCase):
    def test_loopback_addresses(self):
        self.assertTrue(server.peer_is_loopback(("127.0.0.1", 54321)))
        self.assertTrue(server.peer_is_loopback(("::1", 54321)))
        self.assertTrue(server.peer_is_loopback(("::ffff:127.0.0.1", 54321)))
        self.assertFalse(server.peer_is_loopback(("8.8.8.8", 54321)))
        self.assertFalse(server.peer_is_loopback(None))


class UpgradeEndpointTests(unittest.TestCase):
    def setUp(self):
        self.httpd = server.http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def _request(self, method, path, body=None, headers=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            headers=headers or {},
            method=method,
        )
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, json.load(res)
        except urllib.error.HTTPError as e:
            payload = e.read().decode()
            return e.code, json.loads(payload) if payload else {}

    def test_foreign_origin_is_forbidden_and_does_not_run_brew(self):
        with mock.patch.object(server.app_version, "upgrade") as upgrade:
            code, payload = self._request(
                "POST", "/api/upgrade",
                {},
                {"Content-Type": "application/json", "Origin": "https://example.com"},
            )
        self.assertEqual(code, 403)
        self.assertFalse(payload["ok"])
        upgrade.assert_not_called()

    def test_non_loopback_peer_is_forbidden(self):
        with mock.patch.object(server, "peer_is_loopback", return_value=False):
            with mock.patch.object(server.app_version, "upgrade") as upgrade:
                code, payload = self._request(
                    "POST", "/api/upgrade",
                    {},
                    {"Content-Type": "application/json"},
                )
        self.assertEqual(code, 403)
        self.assertFalse(payload["ok"])
        upgrade.assert_not_called()

    def test_clone_install_is_refused(self):
        # This test process is a git checkout, not a Cellar path, so the
        # real upgrade() must refuse without calling brew.
        def boom(*args, **kwargs):
            raise AssertionError("subprocess must not run")

        with mock.patch.object(server.app_version.subprocess, "run", boom):
            code, payload = self._request(
                "POST", "/api/upgrade",
                {},
                {"Content-Type": "application/json"},
            )
        self.assertEqual(code, 200)
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["restart"])
        self.assertIn("isn't from Homebrew", payload["reason"])

    def test_mocked_brew_success_schedules_restart(self):
        result = {"ok": True, "restart": True, "reason": None, "outputTail": "Upgrading", "installed": "1.8.9"}
        with mock.patch.object(server.app_version, "upgrade", return_value=result):
            with mock.patch.object(server, "schedule_restart") as restart:
                code, payload = self._request(
                    "POST", "/api/upgrade",
                    {},
                    {"Content-Type": "application/json"},
                )
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["installed"], "1.8.9")
        restart.assert_called_once()

    def test_mocked_brew_failure_does_not_restart(self):
        result = {"ok": False, "restart": False, "reason": "Upgrade didn't finish.", "outputTail": "Error: failed", "installed": "1.8.8"}
        with mock.patch.object(server.app_version, "upgrade", return_value=result):
            with mock.patch.object(server, "schedule_restart") as restart:
                code, payload = self._request(
                    "POST", "/api/upgrade",
                    {},
                    {"Content-Type": "application/json"},
                )
        self.assertEqual(code, 200)
        self.assertFalse(payload["ok"])
        self.assertIn("failed", payload["outputTail"])
        restart.assert_not_called()

    def test_version_endpoint_returns_installed(self):
        with mock.patch.object(server.app_version, "check", return_value={
            "installed": "1.8.8",
            "status": "ok",
            "newer": True,
            "latest": "1.8.9",
        }) as check:
            code, payload = self._request("GET", "/api/version")
        self.assertEqual(code, 200)
        self.assertEqual(payload["installed"], "1.8.8")
        self.assertTrue(payload["newer"])
        check.assert_called_once()


if __name__ == "__main__":
    unittest.main()
