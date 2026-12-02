"""The registry of harness projects on this machine (~/.ai-harness/projects.json), for `ahk monitor`.
Best effort throughout: it only feeds the dashboard, so it must never fail `ahk init` or a feature."""
from __future__ import annotations

import sys
from pathlib import Path

from .util import harness_home, in_eval, now_iso, read_json, write_json


def registry_path() -> Path:
    return harness_home() / "projects.json"


def _load() -> dict:
    try:
        data = read_json(registry_path(), {})
    except (OSError, ValueError):  # unreadable or corrupt: start over, entries come back on the next init
        return {}
    return data if isinstance(data, dict) else {}


def remember(repo: Path) -> None:
    if in_eval():  # replay worktrees are temporary
        return
    data = _load()
    data[str(repo)] = {"last_seen": now_iso()}  # as given; matching uses real paths
    try:  # ponytail: unlocked read-modify-write; two concurrent inits can drop an entry until the next init
        write_json(registry_path(), data)
    except OSError as exc:
        print(f"ahk: could not update {registry_path()} ({exc.strerror}); `ahk monitor` may miss {repo}",
              file=sys.stderr)


def known() -> list[Path]:
    return [Path(p) for p in _load()]
