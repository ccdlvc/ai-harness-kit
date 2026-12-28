"""Token usage from Claude Code transcripts: ~/.claude/projects/<project>/<session>.jsonl and the subagent
transcripts under <session>/. Claude Code writes an assistant message once per content block, each line
carrying the same usage, so usage is counted once per message id. Parsed files are cached by size + mtime,
in this process and on disk. Transcripts are untrusted input: odd values count as zero, unreadable files
are skipped.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import tempfile
from pathlib import Path

from .util import harness_home, sha256_text

FIELDS = {"input": "input_tokens", "output": "output_tokens", "cache_write": "cache_creation_input_tokens",
          "cache_read": "cache_read_input_tokens"}
CACHE_VERSION = 3
MAX_TOOL_MS = 24 * 3600 * 1000              # a longer wait between a call and its result is a broken clock
_MEMO: dict[str, tuple[int, float, list[dict]]] = {}  # path -> (size, mtime, rows) for this process


def claude_projects_dir() -> Path:
    return Path(os.environ.get("AHK_CLAUDE_PROJECTS") or Path.home() / ".claude" / "projects").expanduser()


def _cache(path: Path) -> Path:
    return harness_home() / "cache" / "usage" / f"{sha256_text(str(path))[:16]}.json"


def _count(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _utc(stamp) -> str:
    """The timestamp in UTC ISO form (so stamps compare as strings), or '' when unreadable."""
    try:
        when = _dt.datetime.fromisoformat(str(stamp))
        return (when if when.tzinfo else when.replace(tzinfo=_dt.timezone.utc)).astimezone(_dt.timezone.utc).isoformat()
    except (ValueError, OverflowError):          # year 1 or 9999 with an offset leaves the calendar
        return ""


def local_day(stamp: str) -> str:
    try:
        return _dt.datetime.fromisoformat(stamp).astimezone().date().isoformat()
    except ValueError:
        return ""


def _when(stamp) -> _dt.datetime | None:
    try:
        when = _dt.datetime.fromisoformat(str(stamp))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=_dt.timezone.utc)


def _blocks(message, kind: str) -> list[dict]:
    content = message.get("content") if isinstance(message, dict) else None
    return [b for b in content if isinstance(b, dict) and b.get("type") == kind] if isinstance(content, list) else []


def _tool(row: dict, name: str) -> dict:
    return row["tools"].setdefault(name, {"calls": 0, "errors": 0, "ms": 0})


def _parse(path: Path) -> list[dict]:
    """One row per assistant message. Its tool calls are counted on it by name: calls, failed results, and the
    time from the call to its result. Names and numbers only: no input, no result text."""
    found: dict[str, dict] = {}
    open_calls: dict[str, tuple[str, str, _dt.datetime | None]] = {}   # tool_use id -> (message id, name, at)
    counted: set[str] = set()                    # a call's line can repeat, also after its result
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if '"usage"' not in line and '"tool_result"' not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            message = entry.get("message") if isinstance(entry, dict) else None
            if not isinstance(message, dict):
                continue
            for block in _blocks(message, "tool_result"):
                mid, name, started = open_calls.pop(block.get("tool_use_id"), (None, None, None)) \
                    if isinstance(block.get("tool_use_id"), str) else (None, None, None)
                if mid is None:
                    continue
                tool, ended = _tool(found[mid], name), _when(entry.get("timestamp"))
                tool["errors"] += 1 if block.get("is_error") is True else 0
                took = round((ended - started).total_seconds() * 1000) if started and ended else 0
                tool["ms"] += took if 0 < took <= MAX_TOOL_MS else 0
            if not isinstance(message.get("usage"), dict):
                continue
            mid = message.get("id") or entry.get("requestId") or entry.get("uuid")
            if not isinstance(mid, str) or not mid:
                continue
            cwd, used = entry.get("cwd"), message["usage"]
            tools = found[mid]["tools"] if mid in found else {}     # one line per content block, the same id
            found[mid] = {"id": mid, "cwd": cwd if isinstance(cwd, str) else "", "at": _utc(entry.get("timestamp")),
                          "model": str(message.get("model") or "unknown"), "session": str(entry.get("sessionId") or ""),
                          "sidechain": bool(entry.get("isSidechain")), "tools": tools,
                          **{k: _count(used.get(v)) for k, v in FIELDS.items()}}
            for block in _blocks(message, "tool_use"):
                tid, name = block.get("id"), block.get("name")
                if isinstance(tid, str) and isinstance(name, str) and name and tid not in counted:
                    counted.add(tid)
                    open_calls[tid] = (mid, name, _when(entry.get("timestamp")))
                    _tool(found[mid], name)["calls"] += 1
    return list(found.values())


def _save(path: Path, data: dict) -> None:
    """Compact and atomic. A cache that cannot be written only costs a re-parse next time."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
        with os.fdopen(fd, "w") as handle:
            json.dump(data, handle, separators=(",", ":"))
        os.replace(tmp, path)
    except OSError:
        pass


def _rows(path: Path, size: int, mtime: float) -> list[dict]:
    memo = _MEMO.get(str(path))
    if memo and memo[:2] == (size, mtime):
        return memo[2]
    cache, rows = _cache(path), None
    try:
        cached = json.loads(cache.read_text())
        if cached.get("v") == CACHE_VERSION and (cached.get("size"), cached.get("mtime")) == (size, mtime):
            rows = cached.get("messages") if isinstance(cached.get("messages"), list) else None
    except (OSError, ValueError, AttributeError):
        rows = None
    if rows is None:
        rows = _parse(path)
        _save(cache, {"v": CACHE_VERSION, "size": size, "mtime": mtime, "messages": rows})
    _MEMO[str(path)] = (size, mtime, rows)
    return rows


def collect(root: Path | None = None) -> list[dict]:
    """Every assistant message with usage, once, across all transcripts (subagents included)."""
    root = root or claude_projects_dir()
    messages: dict[str, dict] = {}
    for path in sorted(root.rglob("*.jsonl")) if root.is_dir() else []:
        try:
            stat = path.stat()
            rows = _rows(path, stat.st_size, stat.st_mtime)
        except OSError:  # deleted mid-scan or unreadable: that file only
            continue
        for row in rows:
            messages[row["id"]] = row
    return list(messages.values())


def _price(model: str, prices: dict) -> dict | None:
    match = max((p for p in prices if isinstance(p, str) and model.startswith(p)), key=len, default=None)
    found = prices.get(match) if match else None
    return found if isinstance(found, dict) else None


def _rate(price: dict, key: str) -> float:
    try:
        return float(price.get(key, 0))
    except (TypeError, ValueError):
        return 0.0


def aggregate(messages: list[dict], prices: dict | None = None) -> dict:
    """Totals, per local day and per model; cost only when the user configured prices (per million tokens)."""
    blank = lambda: {k: 0 for k in FIELDS}
    total, days, models, sessions, last, cost = blank(), {}, {}, set(), "", 0.0
    tools: dict[str, dict] = {}
    priced = isinstance(prices, dict) and bool(prices)
    for m in messages:
        day, model = local_day(m["at"]), m["model"]
        models.setdefault(model, blank())
        if day:
            days.setdefault(day, blank())
        for k in FIELDS:
            total[k] += m[k]
            models[model][k] += m[k]
            if day:
                days[day][k] += m[k]
        for name, seen in (m["tools"] if isinstance(m.get("tools"), dict) else {}).items():   # a cached row is untrusted
            tool = tools.setdefault(name, {"calls": 0, "errors": 0, "ms": 0})
            for k in tool:
                tool[k] += _count(seen.get(k)) if isinstance(seen, dict) else 0
        sessions.add(m["session"])
        last = max(last, m["at"])
        price = _price(model, prices) if priced else None
        if price:
            cost += sum(m[k] * _rate(price, k) for k in FIELDS) / 1_000_000
    return {"total": total, "days": dict(sorted(days.items())), "models": models, "sessions": len(sessions),
            "messages": len(messages), "last": last, "cost": round(cost, 2) if priced else None,
            "tools": dict(sorted(tools.items()))}
