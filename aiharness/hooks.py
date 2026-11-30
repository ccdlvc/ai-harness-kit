"""Claude Code hook entrypoints: `harness hook <event>` reads the hook JSON on stdin.

Policy is enforced here, not left to the agent's memory. A hook must never break a session:
any internal error is logged to .harness/hooks.log and the hook stays silent.
"""
from __future__ import annotations

import json
import re
import sys
import time
import traceback
from pathlib import Path

from . import config, context, events, feature, feedback, graph, notify
from . import judge as judge_mod
from .judge import ledger
from .judge.kev import JudgeUnavailable
from .util import glob_match, now_iso, repo_root

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
FAILING = re.compile(r"\bFAIL(ED)?\b|AssertionError|Tests? failed|BUILD FAILED|\d+ failing")


_match = glob_match


def _decision(decision: str, reason: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                   "permissionDecisionReason": reason}}


def _context(event: str, text: str) -> dict | None:
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}} if text else None


def _rel(repo: Path, file_path: str) -> str | None:
    try:
        return str(Path(file_path).resolve().relative_to(repo.resolve()))
    except ValueError:
        return None


def _gate(repo: Path, cfg: dict, command: str, intent: str) -> dict | None:
    hit = next((g for g in cfg.get("gate_actions", []) if re.search(g["pattern"], command)), None)
    if not hit:
        return None
    judge = judge_mod.get(cfg)
    try:
        result = judge.gate(command, intent or "no intent given")
    except JudgeUnavailable:
        result = judge_mod.none.NoneJudge().gate(command, intent)
    ledger.record(repo, feature=feature.active(repo), stage=None, kind="gate", task=intent or command,
                  candidates=[command], result=result, profile=cfg.get("profile"))
    decision = result["decision"]
    if decision == "allow":
        return None  # normal permission flow still applies
    events.emit(repo, "gate_ask" if decision == "ask_user" else "gate_block", action_name=hit["name"],
                feature=feature.active(repo), judge=result["backend"])
    reason = f"gated action '{hit['name']}' (judge: {result['backend']} → {decision})"
    return _decision("ask" if decision == "ask_user" else "deny", reason)


def _scope(repo: Path, cfg: dict, payload: dict, rel: str) -> dict | None:
    for pattern in cfg.get("protected", {}).get("paths", []):
        if _match(rel, pattern):
            return _decision("deny", f"{rel} is protected: file a proposal (harness feedback) instead of editing it")
    agent = payload.get("agent_type") or payload.get("subagent_type")
    layers = cfg.get("layers", {})
    mine = next((l for n, l in layers.items() if l.get("agent", f"{n}-engineer") == agent), None)
    if mine and not any(_match(rel, p) for p in mine["paths"]):
        owner = next((l.get("agent", f"{n}-engineer") for n, l in layers.items()
                      if any(_match(rel, p) for p in l["paths"])), "another layer")
        return _decision("deny", f"{rel} is outside {agent}'s layer; it belongs to {owner} — report the needed change")
    return None


def pre_tool(repo: Path, cfg: dict, payload: dict) -> dict | None:
    tool, args = payload.get("tool_name"), payload.get("tool_input", {})
    if tool == "Bash":
        return _gate(repo, cfg, args.get("command", ""), args.get("description", ""))
    if tool in EDIT_TOOLS:
        rel = _rel(repo, args.get("file_path") or args.get("notebook_path") or "")
        return _scope(repo, cfg, payload, rel) if rel else None
    return None


def _reminder(repo: Path, rel: str) -> str:
    fid = feature.active(repo)
    if not fid or rel.startswith(".harness/") or rel.startswith("docs/"):
        return ""
    marker = repo / ".harness" / "context" / f"reminded-{fid}"
    if marker.exists():
        return ""
    try:
        problems = feature.check_before(repo, fid, "implementation")
    except (feature.FeatureError, KeyError):
        return ""
    if not problems:
        return ""
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(now_iso())
    return (f"Reminder: feature {fid} has not passed `harness check {fid} --before implementation`:\n- "
            + "\n- ".join(problems[:5]))


def post_tool(repo: Path, cfg: dict, payload: dict) -> dict | None:
    tool, args = payload.get("tool_name"), payload.get("tool_input", {})
    if tool in EDIT_TOOLS:
        rel = _rel(repo, args.get("file_path") or "")
        if not rel:
            return None
        feedback.note_agent_edit(repo, rel, args.get("new_string") or args.get("content") or "")
        stamp = repo / ".harness" / "context" / "graph-updated"
        if not stamp.exists() or time.time() - stamp.stat().st_mtime > 30:
            if graph.update_background(repo):
                stamp.parent.mkdir(parents=True, exist_ok=True)
                stamp.write_text(now_iso())
        return _context("PostToolUse", _reminder(repo, rel))
    if tool == "Bash":
        resp = payload.get("tool_response", "")
        text = resp if isinstance(resp, str) else (resp.get("stdout", "") + resp.get("stderr", ""))
        if FAILING.search(text):
            return _context("PostToolUse", context.signal_pointers(repo, text[-2000:]))
    return None


def session_start(repo: Path, cfg: dict, payload: dict) -> dict | None:
    return _context("SessionStart", context.l0(repo))


def prompt_submit(repo: Path, cfg: dict, payload: dict) -> dict | None:
    prompt = payload.get("prompt", "")
    if feedback.is_correction(prompt):
        feedback.capture(repo, "prompt", prompt)
    return _context("UserPromptSubmit", context.signal_pointers(repo, prompt))


def stop(repo: Path, cfg: dict, payload: dict) -> dict | None:
    feedback.scan_rework(repo)
    notify.flush(repo)
    return None


HANDLERS = {"pre-tool": pre_tool, "post-tool": post_tool, "session-start": session_start,
            "prompt-submit": prompt_submit, "stop": stop}


def handle(event: str, payload: dict) -> dict | None:
    repo = None
    try:
        cwd = Path(payload.get("cwd") or ".")
        if not cwd.is_dir():
            return None
        repo = repo_root(cwd)
        if not (repo / ".harness" / "harness.toml").is_file():
            return None  # not a harness-initialized repo: stay out of the way
        return HANDLERS[event](repo, config.load(repo), payload)
    except Exception:  # noqa: BLE001 — a hook must never break the session
        if repo is not None:
            log = repo / ".harness" / "hooks.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a") as handle_:
                handle_.write(f"{now_iso()} {event}\n{traceback.format_exc()}\n")
        return None


def main(event: str) -> int:
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        return 0
    out = handle(event, payload)
    if out:
        sys.stdout.write(json.dumps(out))
    return 0
