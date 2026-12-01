"""Code intelligence through graphify (AST graph of code and docs) plus git co-change."""
from __future__ import annotations

import json
import shutil
import subprocess
from collections import Counter
from functools import lru_cache
from pathlib import Path

from .util import git


def available() -> bool:
    return shutil.which("graphify") is not None


def graph_path(repo: Path) -> Path:
    return repo / "graphify-out" / "graph.json"


@lru_cache(maxsize=8)
def _labels(path: str, mtime: float) -> frozenset[str]:
    data = json.loads(Path(path).read_text())
    return frozenset(str(n.get("label", "")).lower() for n in data.get("nodes", []))


def symbol_exists(repo: Path, symbol: str) -> bool | None:
    """True/False when a graph exists; None when unknown (no graph)."""
    path = graph_path(repo)
    if not path.is_file():
        return None
    labels = _labels(str(path), path.stat().st_mtime)
    parts = [p.lower() for p in symbol.replace("#", ".").split(".") if p]
    return any(p in labels for p in parts)


def _run(repo: Path, *args: str, timeout: int = 60) -> str | None:
    if not available() or not graph_path(repo).is_file():
        return None
    try:
        res = subprocess.run(["graphify", *args], cwd=repo, capture_output=True, text=True, timeout=timeout)
    except (subprocess.SubprocessError, OSError):
        return None
    return res.stdout.strip() if res.returncode == 0 else None


def query(repo: Path, question: str, budget: int = 650, graph: Path | None = None) -> str | None:
    """Ask the repo's code graph, or another graph (the merged cross-repository one)."""
    if graph is None:
        return _run(repo, "query", question, "--budget", str(budget))
    if not available() or not graph.is_file():
        return None
    try:
        res = subprocess.run(["graphify", "query", question, "--budget", str(budget), "--graph", str(graph)],
                             cwd=repo, capture_output=True, text=True, timeout=60)
    except (subprocess.SubprocessError, OSError):
        return None
    return res.stdout.strip() if res.returncode == 0 else None


def explain(repo: Path, symbol: str) -> str | None:
    return _run(repo, "explain", symbol)


def section(repo: Path, heading: str) -> str | None:
    return _run(repo, "section", heading)


def update_background(repo: Path) -> bool:
    """Refresh the AST graph after edits without blocking the agent."""
    if not available() or not graph_path(repo).is_file():
        return False
    subprocess.Popen(["graphify", "update", "."], cwd=repo, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    return True


def co_change(repo: Path, path: str, limit: int = 5, commits: int = 200) -> list[tuple[str, int]]:
    """Files that most often change in the same commits as `path` (two git calls, whatever the history)."""
    shas = (git(repo, "log", f"-{commits}", "--format=%H", "--", path) or "").split()
    if not shas:
        return []
    shown = git(repo, "-c", "core.quotepath=off", "show", "--name-only", "--format=%x00", *shas) or ""
    counter: Counter = Counter()
    for chunk in shown.split("\x00"):  # one chunk per commit, one file name per line (spaces allowed)
        counter.update({f.strip() for f in chunk.splitlines() if f.strip() and f.strip() != path})
    return counter.most_common(limit)
