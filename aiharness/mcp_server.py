"""Stdio MCP server (newline-delimited JSON-RPC): a small, task-focused tool surface."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import config, context, egress, experience
from . import judge as judge_mod
from .judge.kev import JudgeUnavailable
from .knowledge import search as ksearch
from .util import repo_root

S = {"type": "string"}
ARR = {"type": "array", "items": {"type": "string"}}
TOOLS = {
    "context_prepare": ("Assemble a budgeted context pack (pointers) for a task; expand items on demand.",
                        {"query": S, "stage": S, "task_type": S}, ["query"]),
    "context_expand": ("Return the full body of one item from the last context pack.", {"id": S}, ["id"]),
    "knowledge_search": ("Search knowledge scopes (company, project, cross, engineering) and verify relevance.",
                         {"query": S, "scopes": ARR}, ["query"]),
    "memory_recall": ("Recall verified experience (past failures, fixes, decisions) relevant to a problem.",
                      {"query": S}, ["query"]),
    "judge_rank": ("Rank candidate approaches for a task.", {"task": S, "candidates": ARR}, ["task", "candidates"]),
    "judge_verify": ("Score whether text chunks help with a task.", {"task": S, "chunks": ARR}, ["task", "chunks"]),
    "judge_evaluate": ("Answer yes/no checks about material.", {"task": S, "checks": ARR}, ["task", "checks"]),
    "judge_gate": ("Decide whether a risky action is safe: allow, ask_user or block.",
                   {"action": S, "intent": S}, ["action", "intent"]),
}


def _repo() -> Path:
    return repo_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()))


def call(name: str, args: dict) -> object:
    repo = _repo()
    cfg = config.load(repo)
    if name == "context_prepare":
        pack = context.prepare(repo, args["query"], stage=args.get("stage"), task_type_=args.get("task_type"))
        return pack["text"]
    if name == "context_expand":
        return context.expand(repo, args["id"])
    if name == "knowledge_search":
        kept, withheld = ksearch.search_guarded(repo, cfg, args["query"],
                                                args.get("scopes") or ["company", "project", "cross", "engineering"])
        return [{k: h.get(k) for k in ("id", "scope", "title", "ref", "verdict", "relevance", "stale_source", "unverified_source")}
                | {"text": h["text"][:1200]} for h in ksearch.verify(cfg, args["query"], kept)] \
            + [{k: w[k] for k in ("id", "title", "withheld")} for w in withheld]
    if name == "memory_recall":
        hits = egress.guard(repo, cfg, [{**h, "source": "experience"} for h in experience.recall(repo, args["query"])])
        return [{k: h.get(k) for k in ("id", "score", "summary", "full", "withheld")} for h in hits]
    judge = judge_mod.get(cfg)
    try:
        if name == "judge_rank":
            return judge.rank(args["task"], args["candidates"])
        if name == "judge_verify":
            return judge.verify(args["task"], args["chunks"])
        if name == "judge_evaluate":
            return judge.evaluate(args["task"], args["checks"])
        if name == "judge_gate":
            return judge.gate(args["action"], args["intent"])
    except JudgeUnavailable as exc:
        return {"backend": "none", "decision": "ask_user", "error": str(exc)}
    raise KeyError(f"unknown tool {name}")


def _reply(rid, result=None, error=None) -> None:
    msg = {"jsonrpc": "2.0", "id": rid}
    msg.update({"error": error} if error else {"result": result})
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def serve() -> int:
    try:
        sys.stdin.reconfigure(errors="replace")
    except AttributeError:
        pass
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(msg, dict):
            continue
        try:
            _handle(msg)
        except Exception as exc:  # noqa: BLE001 — never let one message stop the server
            if msg.get("id") is not None:
                _reply(msg["id"], error={"code": -32603, "message": str(exc)})
    return 0


def _handle(msg: dict) -> None:
    rid, method = msg.get("id"), msg.get("method")
    if rid is None:
        return  # notifications (e.g. notifications/initialized) get no reply
    if method == "ping":
        _reply(rid, {})
    elif method == "initialize":
        _reply(rid, {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                     "serverInfo": {"name": "ai-harness", "version": "0.1.0"}})
    elif method == "tools/list":
        _reply(rid, {"tools": [{"name": n, "description": d, "inputSchema": {
            "type": "object", "properties": p, "required": r}} for n, (d, p, r) in TOOLS.items()]})
    elif method == "tools/call":
        params = msg.get("params") or {}
        try:
            out = call(params.get("name"), params.get("arguments") or {})
            text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, default=str)
            _reply(rid, {"content": [{"type": "text", "text": text}]})
        except Exception as exc:  # noqa: BLE001 — report tool errors to the client, keep serving
            _reply(rid, {"content": [{"type": "text", "text": f"error: {exc}"}], "isError": True})
    else:
        _reply(rid, error={"code": -32601, "message": f"method not found: {method}"})
