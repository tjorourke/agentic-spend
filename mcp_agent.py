#!/usr/bin/env python3
"""Keep the MCP HTTP server running: a macOS LaunchAgent that starts it at
login and restarts it if it stops.

    agentic-spend mcp --install-agent [--port N] [--token-file PATH]
    agentic-spend mcp --uninstall-agent
    agentic-spend mcp --agent-status

The agent runs `agentic-spend mcp --http --port N` (RunAtLoad, KeepAlive).
Nothing secret goes in the plist: the server reads the bearer token from its
token file (mcp-token in the data directory, created 0600 when missing), and
only a custom token path, never a value, can be passed. Logs go to
.mcp-agent.log in the data directory. Which program it runs is worked out
for whoever installs it: the Homebrew launcher when this code lives in a
brew install, else this folder's mcp_server.py under python3.

This is separate from `agentic-spend login on` (the dashboard server), and
the two do not touch each other. macOS only; on Linux run
`agentic-spend mcp --http` under your own service manager.

Stdlib only, Python 3.9 compatible.
"""
import os
import plistlib
import shutil
import subprocess
import sys

import data_dir
import login_item
import mcp_server

LABEL = "com.agenticspend.mcp"
HERE = os.path.dirname(os.path.abspath(__file__))
LOG_NAME = ".mcp-agent.log"


def plist_path(home=None):
    home = home or os.path.expanduser("~")
    return os.path.join(home, "Library", "LaunchAgents", LABEL + ".plist")


def resolve_program(here=HERE, which=shutil.which, exists=os.path.exists, env=None, python=None):
    """(argument list for the server without its options, description). The
    stable brew launcher when this code is part of a brew install, so the agent
    survives `brew upgrade`; otherwise this folder's mcp_server.py."""
    env = os.environ if env is None else env
    derived = login_item._brew_bin_from_libexec(here)
    explicit = env.get("AGENTIC_SPEND_LAUNCHER")
    for c in (explicit, derived):
        if c and exists(c):
            return [c, "mcp"], "brew launcher"
    py = python or which("python3") or sys.executable or "/usr/bin/python3"
    return [py, os.path.join(here, "mcp_server.py")], "mcp_server.py from this folder"


def build_plist(program, port, token_file=None, home=None, path_env=None, data_dir_env=None, log_dir=None):
    """The LaunchAgent as a dict (plistlib-ready). No token, ever."""
    home = home or os.path.expanduser("~")
    args = list(program) + ["--http", "--port", str(int(port))]
    if token_file:
        args += ["--token-file", token_file]
    log_dir = log_dir or data_dir.DATA_DIR
    env_vars = {"PATH": login_item._login_path(args, path_env)}
    if data_dir_env:
        env_vars["AGENTIC_SPEND_DATA_DIR"] = data_dir_env
    for k in ("AGENTIC_SPEND_PORT", "AGENTIC_SPEND_URL"):  # where the dashboard server is
        if os.environ.get(k):
            env_vars[k] = os.environ[k]
    log = os.path.join(log_dir, LOG_NAME)
    return {
        "Label": LABEL,
        "ProgramArguments": args,
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "ProcessType": "Background",
        "WorkingDirectory": home,
        "EnvironmentVariables": env_vars,
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }


def _domain():
    return "gui/%d" % os.getuid()


def _launchctl(args, runner=subprocess.run):
    try:
        r = runner(["launchctl"] + args, capture_output=True, text=True, timeout=15)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return 1, str(e)


def status(home=None, runner=subprocess.run):
    path = plist_path(home)
    installed = os.path.exists(path)
    program = None
    if installed:
        try:
            with open(path, "rb") as f:
                program = plistlib.load(f).get("ProgramArguments")
        except Exception:
            program = None
    code, out = _launchctl(["print", "%s/%s" % (_domain(), LABEL)], runner)
    loaded = code == 0 and LABEL in out
    pid = None
    if loaded:
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("pid = "):
                try:
                    pid = int(line.split("=", 1)[1].strip())
                except ValueError:
                    pass
    return {"installed": installed, "loaded": loaded, "running": pid is not None, "pid": pid,
            "label": LABEL, "plistPath": path, "programArguments": program}


def install(port=mcp_server.DEFAULT_HTTP_PORT, token_file=None, home=None, runner=subprocess.run,
            program=None, how=None):
    if sys.platform != "darwin" and runner is subprocess.run:
        raise RuntimeError("--install-agent is macOS only. On Linux run `agentic-spend mcp --http` "
                           "under your own service manager (a systemd user unit, for example).")
    if not 1 <= int(port) <= 65535:
        raise ValueError("port must be 1-65535")
    if program is None:
        program, how = resolve_program()
    # Make sure a token exists before the first start, with the same 0600 rules.
    mcp_server.load_or_create_token(token_file)
    plist = build_plist(program, port, token_file=token_file, home=home,
                        data_dir_env=os.environ.get("AGENTIC_SPEND_DATA_DIR"))
    path = plist_path(home)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    os.makedirs(os.path.dirname(plist["StandardOutPath"]), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        plistlib.dump(plist, f)
    os.replace(tmp, path)
    # Reload so changed arguments take effect.
    if status(home, runner)["loaded"]:
        _launchctl(["bootout", "%s/%s" % (_domain(), LABEL)], runner)
    _launchctl(["bootstrap", _domain(), path], runner)
    result = status(home, runner)
    result["program"] = how
    result["port"] = int(port)
    result["log"] = plist["StandardOutPath"]
    return result


def uninstall(home=None, runner=subprocess.run):
    path = plist_path(home)
    if status(home, runner)["loaded"]:
        _launchctl(["bootout", "%s/%s" % (_domain(), LABEL)], runner)
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    return status(home, runner)
