#!/usr/bin/env python3
"""Installed version, a once-a-day GitHub release check, and the Homebrew upgrade.

The dashboard's About panel shows the version this process is running, the
date that version was released, and whether a newer GitHub release exists.
The check hits the public releases API at most once a day and caches the
result in the data dir. Failures are returned as a plain "couldn't check"
with no error text.

Upgrade is only offered for a Homebrew install when `brew` is on PATH.
A git clone, or Linux without Homebrew, is refused with a short reason.
Stdlib only. No tokens: the releases request is unauthenticated.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

import data_dir
import platform_info

VERSION = "1.8.19"
RELEASES_API = "https://api.github.com/repos/tjorourke/agentic-spend/releases"
CACHE_NAME = "update-check.json"
CACHE_TTL_SECONDS = 24 * 60 * 60
OUTPUT_TAIL_LINES = 40
BREW_FORMULA = "tjorourke/agentic-spend/agentic-spend"
BREW_CASK = "tjorourke/agentic-spend/agentic-spend-app"
_CELLAR_RE = re.compile(r"[/\\]Cellar[/\\]agentic-spend[/\\]([^/\\]+)(?:[/\\]|$)")


def parse_version(value):
    """'1.8.9' or 'v1.8.9' -> (1, 8, 9). Non-numeric tails are dropped."""
    if not value or not isinstance(value, str):
        return (0,)
    text = value.strip()
    if text.lower().startswith("v") and len(text) > 1 and text[1].isdigit():
        text = text[1:]
    parts = []
    for bit in text.split("."):
        if bit.isdigit():
            parts.append(int(bit))
        else:
            m = re.match(r"^(\d+)", bit)
            if m:
                parts.append(int(m.group(1)))
            break
    return tuple(parts) or (0,)


def is_newer(latest, installed):
    return parse_version(latest) > parse_version(installed)


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _from_iso(value):
    if not value:
        return None
    text = value.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def cellar_version(path):
    """Version from a Homebrew Cellar path, or None if this is not one."""
    if not path:
        return None
    try:
        resolved = os.path.realpath(path)
    except OSError:
        resolved = path
    m = _CELLAR_RE.search(resolved.replace("\\", "/"))
    return m.group(1) if m else None


def installed(script_path=None, which=shutil.which, sys_name=None):
    """Where this process is running from, and whether Upgrade can run."""
    path = script_path if script_path is not None else os.path.abspath(__file__)
    # The server imports this module from the same folder, so default to
    # this file's path; callers pass server.py when they have it.
    version = cellar_version(path)
    if version:
        source = "homebrew"
        brew = which("brew") if which else None
        if brew:
            return {
                "version": version,
                "source": source,
                "upgradeable": True,
                "upgradeDisabledReason": None,
            }
        return {
            "version": version,
            "source": source,
            "upgradeable": False,
            "upgradeDisabledReason": (
                "Homebrew isn't installed, so Upgrade isn't available on this computer."
            ),
        }
    return {
        "version": VERSION,
        "source": "clone",
        "upgradeable": False,
        "upgradeDisabledReason": (
            "This install isn't from Homebrew, so Upgrade isn't available here. "
            "Install with Homebrew, or pull the new version in this folder."
        ),
    }


def _cache_path():
    return data_dir.path(CACHE_NAME)


def _read_cache(path=None):
    p = path or _cache_path()
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("releases"), list):
        return None
    return data


def _write_cache(payload, path=None):
    data_dir.atomic_write_json(path or _cache_path(), payload)


def _fetch_releases(url=None, opener=None):
    """Public GitHub releases, unauthenticated. Raises on failure."""
    req = urllib.request.Request(
        url or RELEASES_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"agentic-spend/{VERSION}",
        },
        method="GET",
    )
    open_url = opener or urllib.request.urlopen
    with open_url(req, timeout=15) as res:
        body = json.loads(res.read().decode("utf-8"))
    if not isinstance(body, list):
        raise ValueError("unexpected releases payload")
    releases = []
    for item in body:
        if not isinstance(item, dict):
            continue
        if item.get("draft") or item.get("prerelease"):
            continue
        tag = (item.get("tag_name") or "").strip()
        if tag.lower().startswith("v"):
            tag = tag[1:]
        if not tag:
            continue
        releases.append({
            "tag": tag,
            "publishedAt": item.get("published_at") or item.get("created_at"),
            "htmlUrl": item.get("html_url") or "",
            "name": item.get("name") or "",
        })
    return releases


def check(now=None, fetch=None, cache_path=None, script_path=None, which=shutil.which, sys_name=None, force=False):
    """Installed version plus whether a newer GitHub release exists.

    Hits the network at most once a day (unless force=True). On a failed
    fetch, a still-valid or stale cache is used; with no cache at all the
    update line is "couldn't check" and no error text is included.
    """
    info = installed(script_path=script_path, which=which, sys_name=sys_name)
    now = now or _now()
    result = {
        "installed": info["version"],
        "installedPublishedAt": None,
        "source": info["source"],
        "upgradeable": info["upgradeable"],
        "upgradeDisabledReason": info["upgradeDisabledReason"],
        "latest": None,
        "latestPublishedAt": None,
        "newer": False,
        "checkedAt": None,
        "status": "couldn't check",
        "releaseUrl": None,
    }
    path = cache_path or _cache_path()
    cached = _read_cache(path)
    releases = None
    checked_at = None
    used_cache = False
    if cached and not force:
        checked_at = _from_iso(cached.get("checkedAt"))
        if checked_at and (now - checked_at).total_seconds() < CACHE_TTL_SECONDS:
            releases = cached["releases"]
            used_cache = True
    if releases is None:
        try:
            releases = (fetch or _fetch_releases)()
            checked_at = now
            _write_cache({"checkedAt": _iso(now), "releases": releases}, path)
        except Exception:
            if cached and cached.get("releases"):
                releases = cached["releases"]
                checked_at = _from_iso(cached.get("checkedAt"))
                used_cache = True
                # Stale cache after a failed refresh: still "couldn't check"
                # if the cache is past TTL, so we never hide a failed check
                # behind yesterday's "up to date". Within TTL we already
                # returned above.
                if checked_at and (now - checked_at).total_seconds() < CACHE_TTL_SECONDS:
                    used_cache = True
                else:
                    # Keep the installed version; don't claim newer/same.
                    result["checkedAt"] = _iso(checked_at) if checked_at else None
                    return result
            else:
                return result
    if not releases:
        return result

    by_tag = {r["tag"]: r for r in releases if r.get("tag")}
    current = by_tag.get(info["version"])
    if current:
        result["installedPublishedAt"] = current.get("publishedAt")
    # Latest is the first listed (GitHub returns newest first) with the
    # highest parseable version, in case the order is surprising.
    latest = max(releases, key=lambda r: parse_version(r.get("tag")))
    result["latest"] = latest.get("tag")
    result["latestPublishedAt"] = latest.get("publishedAt")
    result["releaseUrl"] = latest.get("htmlUrl") or None
    result["newer"] = is_newer(latest.get("tag"), info["version"])
    result["checkedAt"] = _iso(checked_at) if checked_at else _iso(now)
    result["status"] = "ok"
    return result


def _tail(text, lines=OUTPUT_TAIL_LINES):
    if not text:
        return ""
    parts = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(parts[-lines:]).strip()


def upgrade(run=None, which=shutil.which, sys_name=None, script_path=None):
    """Run brew upgrade for the formula, and the menu-bar cask on macOS.

    Does not restart the server; the caller does that after a successful
    formula upgrade, once the HTTP response has been sent. On failure the
    current process is left running and the brew output tail is returned.
    """
    info = installed(script_path=script_path, which=which, sys_name=sys_name)
    if not info["upgradeable"]:
        return {
            "ok": False,
            "restart": False,
            "reason": info["upgradeDisabledReason"],
            "outputTail": "",
            "installed": info["version"],
        }
    brew = which("brew")
    run = run or subprocess.run
    chunks = []
    formula_ok = False
    try:
        formula = run(
            [brew, "upgrade", BREW_FORMULA],
            capture_output=True,
            text=True,
            timeout=600,
            env={**os.environ, "HOMEBREW_NO_ENV_HINTS": "1"},
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return {
            "ok": False,
            "restart": False,
            "reason": "Upgrade didn't finish.",
            "outputTail": _tail(str(e)),
            "installed": info["version"],
        }
    chunks.append((formula.stdout or "") + (formula.stderr or ""))
    formula_ok = formula.returncode == 0
    if not formula_ok:
        return {
            "ok": False,
            "restart": False,
            "reason": "Upgrade didn't finish.",
            "outputTail": _tail("\n".join(chunks)),
            "installed": info["version"],
        }

    cask_note = None
    s = platform_info.system(None if sys_name is None else {"macos": "darwin", "linux": "linux", "windows": "win32"}.get(sys_name, sys_name))
    if s == platform_info.MACOS:
        try:
            cask = run(
                [brew, "upgrade", "--cask", BREW_CASK],
                capture_output=True,
                text=True,
                timeout=600,
                env={**os.environ, "HOMEBREW_NO_ENV_HINTS": "1"},
            )
            chunks.append((cask.stdout or "") + (cask.stderr or ""))
            if cask.returncode != 0:
                cask_note = "The dashboard formula was upgraded, but the menu bar app was not."
        except (OSError, subprocess.TimeoutExpired) as e:
            chunks.append(str(e))
            cask_note = "The dashboard formula was upgraded, but the menu bar app was not."

    # After a successful formula upgrade the Cellar path is the new version.
    new_ver = cellar_version(script_path or os.path.abspath(__file__)) or VERSION
    try:
        prefix = run([brew, "--prefix", "agentic-spend"], capture_output=True, text=True, timeout=30)
        if prefix.returncode == 0:
            new_path = os.path.join(prefix.stdout.strip(), "libexec", "server.py")
            new_ver = cellar_version(new_path) or new_ver
    except (OSError, subprocess.TimeoutExpired):
        pass

    return {
        "ok": True,
        "restart": True,
        "reason": cask_note,
        "outputTail": _tail("\n".join(chunks)),
        "installed": new_ver,
    }


def brew_server_path(which=shutil.which, run=subprocess.run):
    brew = which("brew") if which else None
    if not brew:
        return None
    try:
        r = run([brew, "--prefix", "agentic-spend"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    path = os.path.join(r.stdout.strip(), "libexec", "server.py")
    return path if os.path.isfile(path) else None
