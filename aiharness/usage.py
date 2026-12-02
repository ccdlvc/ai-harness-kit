"""Token usage from Claude Code transcripts: ~/.claude/projects/<project>/<session>.jsonl and the subagent
transcripts under <session>/. Claude Code writes an assistant message once per content block, each line
carrying the same usage, so usage is counted once per message id. Parsed files are cached by size + mtime.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .util import harness_home, read_json, sha256_text, write_json

FIELDS = {"input": "input_tokens", "output": "output_tokens", "cache_write": "cache_creation_input_tokens",
          "cache_read": "cache_read_input_tokens"}


def claude_projects_dir() -> Path:
    return Path(os.environ.get("AHK_CLAUDE_PROJECTS") or Path.home() / ".claude" / "projects").expanduser()


def _cache(path: Path) -> Path:
    return harness_home() / "cache" / "usage" / f"{sha256_text(str(path))[:16]}.json"


def _parse(path: Path) -> list[dict]:
    found: dict[str, dict] = {}
    with path.open(errors="ignore") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            message = entry.get("message") if isinstance(entry, dict) else None
            if not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
                continue
            mid = message.get("id") or entry.get("requestId") or entry.get("uuid")
            if not mid:
                continue
            used = message["usage"]
            found[mid] = {"id": mid, "cwd": entry.get("cwd", ""), "at": entry.get("timestamp", ""),
                          "model": message.get("model", "unknown"), "session": entry.get("sessionId", ""),
                          "sidechain": bool(entry.get("isSidechain")),
                          **{k: int(used.get(v) or 0) for k, v in FIELDS.items()}}
    return list(found.values())


def collect(root: Path | None = None) -> list[dict]:
    """Every assistant message with usage, once, across all transcripts (subagents included)."""
    root = root or claude_projects_dir()
    messages: dict[str, dict] = {}
    for path in sorted(root.rglob("*.jsonl")) if root.is_dir() else []:
        try:
            stat = path.stat()
        except OSError:
            continue
        cache = _cache(path)
        cached = read_json(cache, {}) or {}
        if cached.get("size") == stat.st_size and cached.get("mtime") == stat.st_mtime:
            rows = cached.get("messages", [])
        else:
            rows = _parse(path)
            write_json(cache, {"size": stat.st_size, "mtime": stat.st_mtime, "messages": rows})
        for row in rows:
            messages[row["id"]] = row
    return list(messages.values())


def _price(model: str, prices: dict) -> dict | None:
    match = max((p for p in prices if model.startswith(p)), key=len, default=None)
    return prices.get(match) if match else None


def aggregate(messages: list[dict], prices: dict | None = None) -> dict:
    """Totals, per day and per model; cost only when the user configured prices (per million tokens)."""
    blank = lambda: {k: 0 for k in FIELDS}
    total, days, models, sessions, last, cost = blank(), {}, {}, set(), "", 0.0
    priced = bool(prices)
    for m in messages:
        day, model = m["at"][:10], m["model"]
        days.setdefault(day, blank())
        models.setdefault(model, blank())
        for k in FIELDS:
            total[k] += m[k]
            days[day][k] += m[k]
            models[model][k] += m[k]
        sessions.add(m["session"])
        last = max(last, m["at"])
        price = _price(model, prices or {})
        if price:
            cost += sum(m[k] * float(price.get(k, 0)) for k in FIELDS) / 1_000_000
    return {"total": total, "days": dict(sorted(days.items())), "models": models, "sessions": len(sessions),
            "messages": len(messages), "last": last, "cost": round(cost, 2) if priced else None}
