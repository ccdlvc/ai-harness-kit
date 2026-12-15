"""`ahk doctor`: what is installed, what is missing, which capability tier is active."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from . import config, update
from . import judge as judge_mod
from .judge import _kev_alive
from .util import harness_home, read_json


def _check(name: str, ok: bool, detail: str, tier: str) -> dict:
    return {"name": name, "ok": ok, "detail": detail, "tier": tier}


def run(repo: Path) -> dict:
    try:
        cfg = config.load(repo)
        cfg_error = None
    except config.ConfigError as exc:
        cfg, cfg_error = {}, str(exc)
    jcfg = cfg.get("judge", {})
    intake = cfg.get("intake", {})
    publish = cfg.get("knowledge", {}).get("publish", {})
    checks = [
        _check("git", bool(shutil.which("git")), shutil.which("git") or "missing", "core"),
        _check("python ≥ 3.11", sys.version_info >= (3, 11), sys.version.split()[0], "core"),
        _check("claude", bool(shutil.which("claude")), shutil.which("claude") or "Claude Code CLI not on PATH", "core"),
        _check("config", cfg_error is None, cfg_error or "ok", "core"),
        _check("kit up to date", not (read_json(update.cache_path(), {}) or {}).get("behind"), _kit_detail(), "core"),
        _check("project initialized", (repo / ".harness" / "harness.toml").is_file(),
               "ok" if (repo / ".harness" / "harness.toml").is_file() else "run: ahk init", "core"),
        _check("graphify", bool(shutil.which("graphify")), shutil.which("graphify") or "run: ahk install graph", "knowledge"),
        _check("code graph built", (repo / "graphify-out" / "graph.json").is_file(),
               "ok" if (repo / "graphify-out" / "graph.json").is_file() else "build it with the /graphify skill", "knowledge"),
        _check("local RAG", (harness_home() / "rag" / ".installed").exists() and bool(shutil.which("npx")),
               "ok" if (harness_home() / "rag" / ".installed").exists() else "optional: ahk install rag", "knowledge"),
        _check("knowledge index", *_index_health(), "knowledge"),
        _check("kev judge", _kev_alive(jcfg.get("kev", {}).get("url", "http://127.0.0.1:8009")),
               "reachable" if _kev_alive(jcfg.get("kev", {}).get("url", "http://127.0.0.1:8009"))
               else "optional: ahk install kev && ahk jev up", "judge"),
        _check("llm judge key", bool(os.environ.get(jcfg.get("llm", {}).get("api_key_env", "ANTHROPIC_API_KEY"))),
               "set" if os.environ.get(jcfg.get("llm", {}).get("api_key_env", "ANTHROPIC_API_KEY")) else "optional", "judge"),
        _check("tracker token", bool(os.environ.get(intake.get("jira_token_env", ""))), "optional", "integrations"),
        _check("wiki token", bool(os.environ.get(publish.get("token_env", ""))), "optional", "integrations"),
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
    backend = judge_mod.get(cfg).name if cfg else "none"
    return {"checks": checks, "tier": tier, "judge_backend": backend}


def _index_health() -> tuple[bool, str]:
    from .knowledge import search
    rag = harness_home() / "rag"
    failed = [f"{d}: {v['error']}" for d, v in search.index_state().items() if v.get("error")]
    if failed:
        return False, "last sync failed (ahk knowledge index to retry) — " + "; ".join(failed)[:300]
    if (rag / "lancedb" / "chunks.lance").exists():
        return True, "ok"
    return False, ("empty, search finds nothing: run ahk knowledge index" if (rag / ".installed").exists()
                   else "optional: ahk install rag")


def _kit_detail() -> str:
    """From the cached daily check only: doctor never touches the network."""
    cached = read_json(update.cache_path(), {}) or {}
    base = f"version {update.version()}"
    if cached.get("behind"):
        return f"{base}; {cached['behind']} new commit(s) on {cached.get('upstream')}: run ahk update"
    if cached.get("error"):
        return f"{base}; last check: {cached['error']}"
    return f"{base}; " + ("up to date at the last check" if cached else "not checked yet: ahk update --check")


def format_report(report: dict) -> str:
    lines = [f"{'✔' if c['ok'] else '✖'} {c['name']:<22} {c['detail']}" for c in report["checks"]]
    lines.append(f"Tier: {report['tier']} · judge backend: {report['judge_backend']}")
    return "\n".join(lines)
