"""Code intelligence through graphify (AST graph of code and docs) plus git co-change."""
from __future__ import annotations

import json
import shutil
import subprocess
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from .util import git, isolated_env, unsafe_link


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


# Links that make one file's behaviour depend on another's; structure (contains, defines…) and prose do not.
CODE_LINKS = frozenset({"calls", "indirect_call", "imports", "imports_from", "dynamic_import", "uses", "references",
                        "inherits"})


GRAPH_MAX = 200_000_000  # bytes; a larger graph.json is not read for review triggers


@lru_cache(maxsize=4)
def _file_links(path: str, mtime: float, size: int) -> dict[str, frozenset[str]]:
    """file → files one code link away. An unreadable graph is an empty one, and cached like any other, so
    a broken file is parsed once rather than once per changed file."""
    if size > GRAPH_MAX:
        return {}
    try:
        data = json.loads(Path(path).read_text())
        owner = {n.get("id"): n.get("source_file") for n in data.get("nodes", [])
                 if isinstance(n, dict) and isinstance(n.get("source_file"), str)}
        linked: dict[str, set[str]] = defaultdict(set)
        for link in data.get("links", []):
            if not isinstance(link, dict) or link.get("relation") not in CODE_LINKS:
                continue
            a, b = owner.get(link.get("source")), owner.get(link.get("target"))
            if a and b and a != b:
                linked[a].add(b)
                linked[b].add(a)
    except (OSError, ValueError, TypeError, AttributeError, RecursionError, MemoryError):
        return {}
    return {name: frozenset(others) for name, others in linked.items()}


def linked_files(repo: Path, path: str) -> frozenset[str]:
    """Files one code link away from `path`, in either direction; empty without a readable graph.
    The graph is a file in the repository: callers may only use this to add work, never to skip it."""
    # ponytail: one hop, direction ignored; walk callers transitively if one hop misses real blast radius
    file = graph_path(repo)
    try:
        stat = file.stat()
    except OSError:
        return frozenset()
    return _file_links(str(file), stat.st_mtime, stat.st_size).get(path, frozenset())


def _run(repo: Path, *args: str, timeout: int = 60) -> str | None:
    if not available() or not graph_path(repo).is_file():
        return None
    try:
        res = subprocess.run(["graphify", *args], cwd=repo, env=isolated_env(), capture_output=True, text=True,
                             timeout=timeout)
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
                             cwd=repo, env=isolated_env(), capture_output=True, text=True, timeout=60)
    except (subprocess.SubprocessError, OSError):
        return None
    return res.stdout.strip() if res.returncode == 0 else None


def explain(repo: Path, symbol: str) -> str | None:
    return _run(repo, "explain", symbol)


def section(repo: Path, heading: str) -> str | None:
    return _run(repo, "section", heading)


def update_background(repo: Path) -> bool:
    """Refresh the AST graph after edits without blocking the agent; never through a link out of the repository."""
    if not available() or not graph_path(repo).is_file() or unsafe_link(repo, "graphify-out"):
        return False
    subprocess.Popen(["graphify", "update", "."], cwd=repo, env=isolated_env(), stdout=subprocess.DEVNULL,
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
