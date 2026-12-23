"""Keeping the installed kit current: check, fast-forward, refresh the Claude Code plugin, daily notice.

The kit is a git checkout (install.sh clones it). Updates are fast-forward only and refused when the
checkout has local changes or commits. By default the kit only *tells* the user (code that runs in hooks
should not change silently); `[update] auto = true` in the user config applies updates in the background.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import config
from .util import harness_home, kit_root, read_json, write_json

CHECK_EVERY = _dt.timedelta(days=1)
GIT_TIMEOUT = 30


class UpdateError(Exception):
    pass


def cache_path() -> Path:
    return harness_home() / "cache" / "update.json"


def _settings() -> dict:
    user = config.load_user().get("update", {})
    return {"check": user.get("check", True) is not False, "auto": user.get("auto", False) is True}


def _git(kit: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(kit), *args], capture_output=True, text=True, timeout=GIT_TIMEOUT)


def _out(kit: Path, *args: str) -> str | None:
    try:
        done = _git(kit, *args)
    except (subprocess.SubprocessError, OSError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def version(kit: Path | None = None) -> str:
    kit = kit or kit_root()
    manifest = read_json(kit / "plugin" / ".claude-plugin" / "plugin.json", {}) or {}
    return f"{manifest.get('version', 'unknown')} ({_out(kit, 'rev-parse', '--short', 'HEAD') or 'no git'})"


def status(kit: Path | None = None, fetch: bool = True) -> dict:
    kit = kit or kit_root()
    if _out(kit, "rev-parse", "--is-inside-work-tree") != "true":
        return {"error": "the kit is not a git checkout (installed from an archive?): reinstall it to update"}
    if fetch:
        try:
            done = _git(kit, "fetch", "--quiet")
        except (subprocess.SubprocessError, OSError) as exc:
            return {"error": f"fetch failed: {exc}"}
        if done.returncode != 0:
            return {"error": f"fetch failed: {done.stderr.strip()[-200:]}"}
    upstream = _out(kit, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if not upstream:
        return {"error": "the kit's branch tracks no remote branch"}
    counts = (_out(kit, "rev-list", "--left-right", "--count", "HEAD...@{u}") or "0 0").split()
    return {"upstream": upstream, "ahead": int(counts[0]), "behind": int(counts[1]),
            "dirty": bool(_out(kit, "status", "--porcelain", "--untracked-files=no")),
            "head": _out(kit, "rev-parse", "--short", "HEAD")}


def _marketplace(kit: Path) -> str:
    return (read_json(kit / ".claude-plugin" / "marketplace.json", {}) or {}).get("name", "ai-harness-kit")


def _plugin_step(kit: Path) -> tuple[str, str]:
    """(status, detail) of letting Claude Code load the new plugin: refreshed, failed or skipped."""
    market = _marketplace(kit)
    if not shutil.which("claude"):
        return "skipped", f"claude not found: inside Claude Code run /plugin update ai-harness@{market}"
    for cmd in (["claude", "plugin", "marketplace", "update", market],
                ["claude", "plugin", "update", f"ai-harness@{market}"]):
        step = " ".join(cmd[1:-1])
        try:
            done = subprocess.run(cmd, cwd=kit, capture_output=True, text=True, timeout=120)  # not the open repo
        except (subprocess.SubprocessError, OSError) as exc:
            return "failed", f"{step}: {exc}"
        if done.returncode != 0:  # the exit code decides; a failure may print nothing at all
            said = (done.stderr or done.stdout).strip()[-200:]
            return "failed", f"{step} exited {done.returncode}" + (f": {said}" if said else "")
    return "refreshed", ""


def refresh_plugin(kit: Path | None = None) -> dict:
    """Run the plugin step alone and remember how it ended, so a failed one is retried by the next update."""
    kit = kit or kit_root()
    status, detail = _plugin_step(kit)
    outcome = {"status": status, "detail": detail, "head": _out(kit, "rev-parse", "--short", "HEAD")}
    write_json(cache_path(), {**(read_json(cache_path(), {}) or {}), "plugin": outcome})
    return outcome


def plugin_pending() -> dict | None:
    """The remembered plugin step when it still has to run again (failed, or skipped for want of `claude`)."""
    outcome = (read_json(cache_path(), {}) or {}).get("plugin") or {}
    return outcome if outcome.get("status") in ("failed", "skipped") else None


def apply(kit: Path | None = None) -> dict:
    kit = kit or kit_root()
    st = status(kit, fetch=True)
    if st.get("error"):
        raise UpdateError(st["error"])
    if st["dirty"]:
        raise UpdateError("the kit checkout has local changes; commit or stash them, then: ahk update")
    if st["ahead"]:
        raise UpdateError(f"the kit checkout has {st['ahead']} local commit(s) not on {st['upstream']}; "
                          "update it with git yourself")
    if not st["behind"]:
        _remember({**st, "behind": 0})
        return {"updated": False, "head": st["head"], "upstream": st["upstream"],
                "plugin": refresh_plugin(kit) if plugin_pending() else None}
    old = _out(kit, "rev-parse", "HEAD")
    done = _git(kit, "merge", "--ff-only", "--quiet", "@{u}")
    if done.returncode != 0:
        raise UpdateError(f"fast-forward failed: {done.stderr.strip()[-200:]}")
    log = (_out(kit, "log", "--oneline", "--no-decorate", f"{old}..HEAD") or "").splitlines()[:20]
    _remember({**status(kit, fetch=False), "applied": _dt.datetime.now(_dt.timezone.utc).isoformat()})
    return {"updated": True, "from": old[:7] if old else None, "to": _out(kit, "rev-parse", "--short", "HEAD"),
            "log": log, "plugin": refresh_plugin(kit)}


def _remember(st: dict) -> None:
    """Replace the cached check; the outcome of the plugin step is not part of a check and stays."""
    kept = {k: v for k, v in (read_json(cache_path(), {}) or {}).items() if k == "plugin"}
    write_json(cache_path(), {**st, **kept, "checked_at": _dt.datetime.now(_dt.timezone.utc).isoformat()})


def check(kit: Path | None = None) -> dict:
    """`ahk update --check`: fetch and remember the result, so `ahk doctor` and the session digest show it."""
    st = status(kit, fetch=True)
    _remember(st)
    return st


def refresh_cache(kit: Path | None = None) -> dict:
    """The background check: fetch, remember how far behind; apply when `[update] auto = true`."""
    st = status(kit, fetch=True)
    if not st.get("error") and st["behind"] and _settings()["auto"] and not st["dirty"] and not st["ahead"]:
        try:
            apply(kit)
            return read_json(cache_path(), {})
        except UpdateError as exc:
            st = {**st, "error": str(exc)}
    _remember(st)
    return st


def notice() -> str | None:
    """One line for the session digest, from the cached check (never touches the network)."""
    if not _settings()["check"]:
        return None
    cached = read_json(cache_path(), {}) or {}
    if cached.get("behind"):
        return (f"ai-harness-kit: {cached['behind']} new commit(s) on {cached.get('upstream', 'its remote')}; "
                "run `ahk update`")
    return None


def maybe_check_in_background() -> None:
    """At most once a day, check in a detached process so session start never waits for the network."""
    if not _settings()["check"]:
        return
    cached = read_json(cache_path(), {}) or {}
    try:
        last = _dt.datetime.fromisoformat(cached.get("checked_at", ""))
    except ValueError:
        last = None
    if last and _dt.datetime.now(_dt.timezone.utc) - last < CHECK_EVERY:
        return
    write_json(cache_path(), {**cached, "checked_at": _dt.datetime.now(_dt.timezone.utc).isoformat()})  # one spawn
    kit = kit_root()
    env = {**os.environ, "PYTHONPATH": str(kit) + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")}
    subprocess.Popen([sys.executable, "-m", "aiharness", "update", "--refresh-cache"], cwd=kit, env=env,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
