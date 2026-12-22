"""Stdio MCP server (newline-delimited JSON-RPC): a small, task-focused tool surface."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import config, context, egress, experience, feature
from . import judge as judge_mod
from .judge import ledger
from .judge.kev import JudgeUnavailable
from .knowledge import search as ksearch
from .util import repo_root, sha256_text

S = {"type": "string"}
ARR = {"type": "array", "items": {"type": "string"}}
TOOLS = {
    "context_prepare": ("Assemble a budgeted context pack (pointers) for a task; expand items on demand.",
                        {"query": S, "stage": S, "task_type": S, "live": {"type": "boolean"}}, ["query"]),
    "context_expand": ("Return the full body of one item of a context pack (`pack`: the id its header names; "
                       "default: the newest pack holding the item).", {"id": S, "pack": S}, ["id"]),
    "knowledge_search": ("Search knowledge scopes (company, project, cross, engineering) and verify relevance.",
                         {"query": S, "scopes": ARR}, ["query"]),
    "memory_recall": ("Recall verified experience (past failures, fixes, decisions) relevant to a problem.",
                      {"query": S}, ["query"]),
    "judge_rank": ("Rank candidate approaches for a task; similar past decisions come back as precedents.",
                   {"task": S, "candidates": ARR, "refs": ARR}, ["task", "candidates"]),
    "judge_verify": ("Score whether text chunks help with a task.", {"task": S, "chunks": ARR, "refs": ARR},
                     ["task", "chunks"]),
    "judge_evaluate": ("Answer yes/no checks about material.", {"task": S, "checks": ARR, "refs": ARR},
                       ["task", "checks"]),
    "judge_gate": ("Decide whether a risky action is safe: allow, ask_user or block.",
                   {"action": S, "intent": S, "refs": ARR}, ["action", "intent"]),
}


def _repo() -> Path:
    return repo_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()))


def call(name: str, args: dict, repo: Path | None = None) -> object:
    repo = repo or _repo()
    cfg = config.load(repo)
    if name == "context_prepare":
        pack = context.prepare(repo, args["query"], stage=args.get("stage"), live=bool(args.get("live")), task_type_=args.get("task_type"))
        return pack["text"]
    if name == "context_expand":
        return context.expand(repo, args["id"], args.get("pack"))
    if name == "knowledge_search":
        kept, withheld, info = ksearch.search_guarded(repo, cfg, args["query"],
                                                      args.get("scopes") or ["company", "project", "cross", "engineering"])
        context._log(repo, kind="search", **info)  # the result is a plain list, so the engine goes to the log
        return [{k: h.get(k) for k in ("id", "scope", "title", "ref", "verdict", "relevance", "stale_source", "unverified_source")}
                | {"text": h["text"][:1200]} for h in ksearch.verify(cfg, args["query"], kept)] \
            + [{k: w[k] for k in ("id", "title", "withheld")} for w in withheld]
    if name == "memory_recall":
        hits = egress.guard(repo, cfg, [{**h, "source": "experience"} for h in experience.recall(repo, args["query"])])
        return [{k: h.get(k) for k in ("id", "score", "summary", "full", "withheld")} for h in hits]
    if name not in ("judge_rank", "judge_verify", "judge_evaluate", "judge_gate"):
        raise KeyError(f"unknown tool {name}")
    return _judge(repo, cfg, name.removeprefix("judge_"), args)


def _judge(repo: Path, cfg: dict, kind: str, args: dict) -> dict:
    """Every judge call the agent makes is a ledger entry (design §4.1); rank also reads precedents."""
    judge = judge_mod.get(cfg)
    found = ledger.precedents(repo, args["task"], cfg) if kind == "rank" else []
    try:
        result = {"rank": lambda: judge.rank(args["task"] + ledger.precedent_text(found), args["candidates"]),
                  "verify": lambda: judge.verify(args["task"], args["chunks"]),
                  "evaluate": lambda: judge.evaluate(args["task"], args["checks"]),
                  "gate": lambda: judge.gate(args["action"], args["intent"])}[kind]()
    except JudgeUnavailable as exc:
        result = {"backend": "none", "decision": "ask_user", "error": str(exc)}
    fid, stage = feature.current(repo)
    candidates = {"rank": args.get("candidates", []), "evaluate": args.get("checks", []),
                  "verify": [sha256_text(c)[:12] for c in args.get("chunks", [])],  # chunks are content: digests only
                  "gate": [args.get("action", "")]}[kind]
    ledger.record_call(repo, cfg, kind=kind, task=args.get("task") or args.get("intent", ""), candidates=candidates,
                       result=result, refs=args.get("refs") or [], feature=fid, stage=stage)
    return {**result, "precedents": found} if found else result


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
