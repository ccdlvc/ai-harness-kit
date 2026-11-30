"""Append-only event log consumed by notifiers, feedback and evaluation."""
from __future__ import annotations

from pathlib import Path

from .util import append_jsonl, now_iso, read_jsonl


def path(repo: Path) -> Path:
    return repo / ".harness" / "events.jsonl"


def emit(repo: Path, type_: str, **data) -> dict:
    event = {"at": now_iso(), "type": type_, **data}
    append_jsonl(path(repo), event)
    return event


def read(repo: Path) -> list[dict]:
    return read_jsonl(path(repo))
