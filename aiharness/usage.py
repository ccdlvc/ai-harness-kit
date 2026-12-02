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
CACHE_VERSION = 2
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
    except ValueError:
        return ""
    return (when if when.tzinfo else when.replace(tzinfo=_dt.timezone.utc)).astimezone(_dt.timezone.utc).isoformat()


def local_day(stamp: str) -> str:
    try:
        return _dt.datetime.fromisoformat(stamp).astimezone().date().isoformat()
    except ValueError:
        return ""


def _parse(path: Path) -> list[dict]:
    found: dict[str, dict] = {}
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if '"usage"' not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            message = entry.get("message") if isinstance(entry, dict) else None
            if not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
                continue
            mid = message.get("id") or entry.get("requestId") or entry.get("uuid")
            if not isinstance(mid, str) or not mid:
                continue
            cwd, used = entry.get("cwd"), message["usage"]
            found[mid] = {"id": mid, "cwd": cwd if isinstance(cwd, str) else "", "at": _utc(entry.get("timestamp")),
                          "model": str(message.get("model") or "unknown"), "session": str(entry.get("sessionId") or ""),
                          "sidechain": bool(entry.get("isSidechain")),
                          **{k: _count(used.get(v)) for k, v in FIELDS.items()}}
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
        sessions.add(m["session"])
        last = max(last, m["at"])
        price = _price(model, prices) if priced else None
        if price:
            cost += sum(m[k] * _rate(price, k) for k in FIELDS) / 1_000_000
    return {"total": total, "days": dict(sorted(days.items())), "models": models, "sessions": len(sessions),
            "messages": len(messages), "last": last, "cost": round(cost, 2) if priced else None}
