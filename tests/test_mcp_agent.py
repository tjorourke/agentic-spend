import os
import plistlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir))
os.environ.setdefault("AGENTIC_SPEND_DATA_DIR", tempfile.mkdtemp(prefix="agentic-spend-test-"))

import data_dir  # noqa: E402
import mcp_agent  # noqa: E402
import mcp_server  # noqa: E402


class FakeLaunchctl:
    """Records calls and models loaded/unloaded state for `print`, `bootstrap`, `bootout`."""

    def __init__(self):
        self.calls = []
        self.loaded = False

    def __call__(self, cmd, **kw):
        self.calls.append(cmd[1:])
        verb = cmd[1]
        out, code = "", 0
        if verb == "print":
            if self.loaded:
                out = "gui/501/%s = {\n\tpid = 4242\n}" % mcp_agent.LABEL
            else:
                code, out = 113, "Could not find service"
        elif verb == "bootstrap":
            self.loaded = True
        elif verb == "bootout":
            self.loaded = False
        r = mock.Mock()
        r.returncode, r.stdout, r.stderr = code, out, ""
        return r


class PlistTests(unittest.TestCase):
    def test_plist_shape_and_no_secret(self):
        pl = mcp_agent.build_plist(["/opt/homebrew/bin/agentic-spend", "mcp"], 8797, home="/Users/someone",
                                   log_dir="/Users/someone/.agentic-spend")
        self.assertEqual(pl["Label"], "com.agenticspend.mcp")
        self.assertEqual(pl["ProgramArguments"], ["/opt/homebrew/bin/agentic-spend", "mcp", "--http", "--port", "8797"])
        self.assertTrue(pl["RunAtLoad"])
        self.assertTrue(pl["KeepAlive"])
        self.assertGreaterEqual(pl["ThrottleInterval"], 5)
        self.assertEqual(pl["StandardOutPath"], "/Users/someone/.agentic-spend/.mcp-agent.log")
        self.assertEqual(pl["StandardErrorPath"], pl["StandardOutPath"])
        flat = repr(pl).lower()
        for word in ("token", "bearer", "secret"):
            self.assertNotIn(word, flat.replace("--token-file", ""))
        self.assertNotIn("--host", pl["ProgramArguments"])  # loopback by default, never widened here

    def test_custom_token_file_is_a_path_only(self):
        pl = mcp_agent.build_plist(["py", "mcp_server.py"], 9000, token_file="/x/y/tok")
        self.assertEqual(pl["ProgramArguments"][-2:], ["--token-file", "/x/y/tok"])

    def test_nothing_user_specific_in_source(self):
        src = open(mcp_agent.__file__).read()
        self.assertNotIn("thomasorourke", src)
        self.assertNotIn("/Users/", src)


class ResolveTests(unittest.TestCase):
    def test_brew_install_uses_stable_launcher(self):
        prog, how = mcp_agent.resolve_program(here="/opt/homebrew/opt/agentic-spend/libexec", env={},
                                              exists=lambda p: p == "/opt/homebrew/bin/agentic-spend")
        self.assertEqual((prog, how), (["/opt/homebrew/bin/agentic-spend", "mcp"], "brew launcher"))
        prog, _ = mcp_agent.resolve_program(here="/usr/local/Cellar/agentic-spend/1.9.0/libexec", env={},
                                            exists=lambda p: p == "/usr/local/bin/agentic-spend")
        self.assertEqual(prog, ["/usr/local/bin/agentic-spend", "mcp"])

    def test_git_clone_runs_this_folder(self):
        prog, how = mcp_agent.resolve_program(here="/home/me/code/agentic-spend", env={}, exists=lambda p: False,
                                              which=lambda n: "/usr/bin/python3")
        self.assertEqual(prog, ["/usr/bin/python3", "/home/me/code/agentic-spend/mcp_server.py"])
        self.assertIn("this folder", how)

    def test_explicit_launcher_wins(self):
        prog, _ = mcp_agent.resolve_program(here="/x", env={"AGENTIC_SPEND_LAUNCHER": "/my/launch"},
                                            exists=lambda p: p == "/my/launch")
        self.assertEqual(prog, ["/my/launch", "mcp"])


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.d = tempfile.mkdtemp()
        self.p = mock.patch.object(data_dir, "DATA_DIR", self.d)
        self.p.start()
        self.lc = FakeLaunchctl()

    def tearDown(self):
        self.p.stop()
        shutil.rmtree(self.home)
        shutil.rmtree(self.d)

    def install(self, **kw):
        tok = os.path.join(self.d, "mcp-token")
        return mcp_agent.install(port=8797, token_file=tok, home=self.home, runner=self.lc,
                                 program=["/usr/bin/python3", "/code/mcp_server.py"], how="test", **kw)

    def test_install_writes_plist_loads_and_creates_token(self):
        st = self.install()
        path = mcp_agent.plist_path(self.home)
        self.assertTrue(os.path.exists(path))
        with open(path, "rb") as f:
            pl = plistlib.load(f)
        self.assertEqual(pl["ProgramArguments"][:2], ["/usr/bin/python3", "/code/mcp_server.py"])
        self.assertTrue(st["installed"] and st["loaded"] and st["running"])
        self.assertEqual(st["pid"], 4242)
        self.assertTrue(os.path.exists(os.path.join(self.d, "mcp-token")))
        self.assertEqual(oct(os.stat(os.path.join(self.d, "mcp-token")).st_mode & 0o777), "0o600")
        self.assertIn(["bootstrap", mcp_agent._domain(), path], self.lc.calls)
        # the token's value is not in the plist
        with open(os.path.join(self.d, "mcp-token")) as f:
            token = f.read().strip()
        with open(path, "rb") as f:
            self.assertNotIn(token.encode(), f.read())

    def test_reinstall_reloads(self):
        self.install()
        self.lc.calls.clear()
        self.install()
        verbs = [c[0] for c in self.lc.calls]
        self.assertLess(verbs.index("bootout"), verbs.index("bootstrap"))

    def test_uninstall(self):
        self.install()
        st = mcp_agent.uninstall(home=self.home, runner=self.lc)
        self.assertFalse(st["installed"] or st["loaded"])
        self.assertFalse(os.path.exists(mcp_agent.plist_path(self.home)))
        st = mcp_agent.uninstall(home=self.home, runner=self.lc)  # idempotent
        self.assertFalse(st["installed"])

    def test_bad_port_refused(self):
        with self.assertRaises(ValueError):
            mcp_agent.install(port=70000, home=self.home, runner=self.lc, program=["x"], how="t")

    def test_does_not_touch_the_dashboard_login_item(self):
        import login_item
        self.assertNotEqual(mcp_agent.LABEL, login_item.LABEL)
        self.install()
        self.assertFalse(os.path.exists(login_item.plist_path(self.home)))

    def test_linux_refused(self):
        with mock.patch.object(sys, "platform", "linux"):
            with self.assertRaises(RuntimeError):
                mcp_agent.install(port=8797, home=self.home)


class CliTests(unittest.TestCase):
    def test_flags_exist(self):
        with self.assertRaises(SystemExit) as cm, mock.patch("sys.stdout"):
            mcp_server.main(["--help"])
        self.assertEqual(cm.exception.code, 0)

    def test_status_flag_prints_json(self):
        out = []
        with mock.patch.object(mcp_agent, "status", return_value={"installed": False}), \
                mock.patch("builtins.print", side_effect=lambda *a, **k: out.append(a[0])):
            self.assertEqual(mcp_server.main(["--agent-status"]), 0)
        self.assertIn("installed", out[0])


if __name__ == "__main__":
    unittest.main()
