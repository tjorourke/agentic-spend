#!/usr/bin/env python3
"""How a tool is named and which icon it gets, for everything the server hands
to the menu bar app. The dashboard keeps its own copy of the same map
(AGENT_NAMES, CLIENT_ICONS and CLIENT_ICON_FILE in dashboard.html) because it
is a single file with no build step; tests/test_v1818_antigravity.py fails if
the two drift apart.

Ids are ccusage's agent ids plus the app's own (grok-cli, grok-bot). A tool not
listed is shown under its id with the neutral icon. Icon files and their
licences: icons/NOTICE.md. Stdlib only."""
import os

NAMES = {
    "claude": "Claude", "codex": "Codex", "grok": "Grok", "grok-cli": "Grok CLI", "grok-bot": "Grok Bot",
    "opencode": "OpenCode", "antigravity": "Antigravity", "gemini": "Gemini CLI", "copilot": "GitHub Copilot CLI",
    "amp": "Amp", "droid": "Droid", "codebuff": "Codebuff", "hermes": "Hermes Agent", "pi": "pi-agent",
    "goose": "Goose", "openclaw": "OpenClaw", "kilo": "Kilo", "kimi": "Kimi", "qwen": "Qwen", "zcode": "ZCode",
    "cline": "Cline", "dsh": "DeepSeek Harness", "cursor": "Cursor",
}
ICONS = ("claude", "codex", "grok", "antigravity", "opencode", "cursor", "gemini", "copilot", "amp",
         "cline", "goose", "kimi", "qwen", "dsh", "openclaw", "pi", "kilo")
ICON_FILE = {"grok-cli": "grok", "grok-bot": "grok"}  # share another tool's icon
FALLBACK_ICON = "unknown"


def name_for(tool):
    return NAMES.get(tool) or str(tool or "unknown")


def icon_for(tool):
    """File stem under icons/ for this tool: its own, a shared one, or "unknown"."""
    stem = ICON_FILE.get(tool, tool)
    return stem if stem in ICONS else FALLBACK_ICON


def icons_dir():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")
