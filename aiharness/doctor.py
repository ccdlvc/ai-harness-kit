"""`ahk doctor`: what is installed, what is missing, which capability tier is active."""
from __future__ import annotations

import os
import shutil
import sys
import tomllib
from pathlib import Path

from . import config, update
from . import judge as judge_mod
from .judge import _kev_alive
from .util import harness_home, read_json


SCHEMA_VERSION = 1
# ok: usable · fail: a requirement is broken · warn: works, needs attention · optional: a capability that is
# off · skipped: not looked at
STATUSES = ("ok", "fail", "warn", "optional", "skipped")
SYMBOLS = {"ok": "✔", "fail": "✖", "warn": "!", "optional": "○", "skipped": "–"}


def _check(name: str, status: str, detail: str, tier: str, action: str | None = None) -> dict:
    """One row of the report. `ok` is what older readers know: true exactly when the status is ok."""
    return {"name": name, "tier": tier, "status": status, "ok": status == "ok", "detail": detail,
            "action": None if status == "ok" else action}


def _row(name: str, tier: str, health: tuple[str, str, str]) -> dict:
    status, detail, action = health
    return _check(name, status, detail, tier, action)


def _tool(name: str, tool: str, tier: str, missing: str, detail: str, action: str) -> dict:
    found = shutil.which(tool)
    return _check(name, "ok" if found else missing, found or detail, tier, action)


def _token(name: str, env: str, where: str, tier: str) -> dict:
    if os.environ.get(env):
        return _check(name, "ok", "set", tier)
    return _check(name, "optional", "not set" if env else "not configured", tier,
                  f"set {env}" if env else f"name the variable in {where}")


def run(repo: Path, offline: bool = False) -> dict:
    try:
        cfg = config.load(repo)
        cfg_error = None
    except (config.ConfigError, tomllib.TOMLDecodeError) as exc:  # a file that does not parse is not a ConfigError
        cfg, cfg_error = {}, str(exc)
    jcfg = cfg.get("judge", {})
    kev_ok = not offline and _kev_alive(jcfg.get("kev", {}).get("url", "http://127.0.0.1:8009"))
    initialized = (repo / ".harness" / "harness.toml").is_file()
    graph = (repo / "graphify-out" / "graph.json").is_file()
    rag = (harness_home() / "rag" / ".installed").exists()
    checks = [
        _tool("git", "git", "core", "fail", "missing", "install git"),
        _check("python ≥ 3.11", "ok" if sys.version_info >= (3, 11) else "fail", sys.version.split()[0], "core",
               "run ahk with Python 3.11 or newer (AHK_PYTHON=<path to it>)"),
        _tool("claude", "claude", "core", "optional", "Claude Code CLI not on PATH", "install Claude Code"),
        _check("config", "fail" if cfg_error else "ok", cfg_error or "ok", "core",
               "fix .harness/harness.toml or the user config.toml, then: ahk doctor"),
        _row("kit up to date", "core", _kit_health()),
        _row("plugin", "core", _plugin_health()),
        _check("project initialized", "ok" if initialized else "warn",
               "ok" if initialized else "no .harness/harness.toml", "core", "run: ahk init"),
        _tool("graphify", "graphify", "knowledge", "optional", "not installed", "run: ahk install graph"),
        _check("code graph built", "ok" if graph else "optional", "ok" if graph else "not built", "knowledge",
               "build it with the /graphify skill"),
        _check("local RAG", "ok" if rag and shutil.which("npx") else "optional",
               "not installed" if not rag else "ok" if shutil.which("npx") else "installed, but npx is not on PATH",
               "knowledge", "install Node.js (npx)" if rag else "run: ahk install rag"),
        _row("knowledge index", "knowledge", _index_health(repo, cfg)),
        _check("kev judge", "ok" if kev_ok else "skipped" if offline else "optional",
               "reachable" if kev_ok else "offline: not probed" if offline else "not reachable", "judge",
               "run ahk doctor without --offline" if offline else "run: ahk install kev && ahk jev up"),
        _token("llm judge key", jcfg.get("llm", {}).get("api_key_env", "ANTHROPIC_API_KEY"), "[judge.llm] api_key_env",
               "judge"),
        _token("tracker token", cfg.get("intake", {}).get("jira_token_env", ""), "[intake] jira_token_env",
               "integrations"),
        _token("wiki token", cfg.get("knowledge", {}).get("publish", {}).get("token_env", ""),
               "[knowledge.publish] token_env", "integrations"),
    ]
    by_tier = {t: [c for c in checks if c["tier"] == t] for t in ("core", "knowledge", "judge", "integrations")}
    tier = "none"
    if all(c["ok"] for c in by_tier["core"][:2]):
        tier = "core"
        if by_tier["knowledge"][0]["ok"]:
            tier = "core+knowledge"
        if any(c["ok"] for c in by_tier["judge"]):
            tier += "+judge"
        if any(c["ok"] for c in by_tier["integrations"]):
            tier += "+integrations"
    backend = judge_mod.get(cfg, probe=not offline).name if cfg else "none"
    return {"schema_version": SCHEMA_VERSION, "tier": tier, "judge_backend": backend, "offline": offline,
            "summary": {s: sum(c["status"] == s for c in checks) for s in STATUSES}, "checks": checks}


def _index_health(repo: Path, cfg: dict) -> tuple[str, str, str]:
    """(status, detail, action) of the knowledge index. The index is shared by every repository; only failures of
    directories this one searches are reported, because `ahk knowledge index` here retries only those."""
    from .knowledge import scopes, search
    try:
        mine = {str(d.resolve()) for d in scopes.dirs_for(list(scopes.SCOPES), repo, cfg)}
    except TypeError:
        return "warn", "[knowledge] docs is not a list of folders", "correct [knowledge] docs in .harness/harness.toml"
    rag = harness_home() / "rag"
    failed = [f"{d}: {v['error']}" for d, v in search.index_state().items() if d in mine and v.get("error")]
    if failed:
        return "warn", "last sync failed (ahk knowledge index to retry) — " + "; ".join(failed)[:300], "run: ahk knowledge index"
    if (rag / "lancedb" / "chunks.lance").exists():
        return "ok", "ok", ""
    if (rag / ".installed").exists():
        return "warn", "empty, search finds nothing: run ahk knowledge index", "run: ahk knowledge index"
    return "optional", "local RAG is not installed", "run: ahk install rag"


def _kit_health() -> tuple[str, str, str]:
    """(status, detail, action) from the cached daily check only: doctor never touches the network."""
    cached = read_json(update.cache_path(), {}) or {}
    base = f"version {update.version()}"
    if cached.get("behind"):
        return "warn", f"{base}; {cached['behind']} new commit(s) on {cached.get('upstream')}", "run: ahk update"
    if cached.get("error"):
        return "warn", f"{base}; last check: {cached['error']}", "run: ahk update --check"
    if "behind" not in cached:
        return "skipped", f"{base}; not checked yet", "run: ahk update --check"
    return "ok", f"{base}; up to date at the last check", ""


def _plugin_health() -> tuple[str, str, str]:
    """(status, detail, action) of the last plugin step of `ahk update`."""
    last = (read_json(update.cache_path(), {}) or {}).get("plugin") or {}
    if last.get("status") == "failed":
        return "warn", f"not refreshed after the last update: {last.get('detail')}", "run: ahk update --plugin"
    if last.get("status") == "skipped":
        return ("optional", f"not refreshed after the last update: {last.get('detail')}",
                "install Claude Code, then run: ahk update --plugin")
    return "ok", f"refreshed at {last['head']}" if last.get("head") else "no refresh pending", ""


def format_report(report: dict) -> str:
    lines = [f"{SYMBOLS[c['status']]} {c['name']:<22} {c['detail']}" + (f" → {c['action']}" if c["action"] else "")
             for c in report["checks"]]
    lines.append(f"Tier: {report['tier']} · judge backend: {report['judge_backend']}")
    return "\n".join(lines)
