"""The registry of harness projects on this machine (~/.ai-harness/projects.json), for `ahk monitor`."""
from __future__ import annotations

from pathlib import Path

from .util import harness_home, now_iso, read_json, write_json


def registry_path() -> Path:
    return harness_home() / "projects.json"


def remember(repo: Path) -> None:
    data = read_json(registry_path(), {}) or {}
    data[str(repo)] = {"last_seen": now_iso()}  # as given; matching uses real paths
    write_json(registry_path(), data)


def known() -> list[Path]:
    return [Path(p) for p in (read_json(registry_path(), {}) or {})]
