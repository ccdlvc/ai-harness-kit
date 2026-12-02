"""What an agent cites must exist (design: docs/superpowers/specs/2026-12-02-proof-over-claims-design.md §E2).

Reviewer verdicts cite findings (file, line) and, for an approval, quotes of the changed code they read;
stage artifacts cite repository paths. Each citation is checked against the repository, so an invented
file, a line past the end or a quote that is not there turns the claim into a problem a gate can see.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import config
from .util import SAFE_ID, read_json

QUOTE_MIN = 12   # non-blank characters a quote needs: "return" or "}" proves nothing
NEAR = 3         # lines around the cited one where the quote may sit
PATH = r"[\w.@+-]+(?:/[\w.@+-]+)*\.[A-Za-z0-9]{1,10}"
TICKED = re.compile(rf"`({PATH})(?::(\d+)(?:-(\d+))?)?`")
BARE = re.compile(rf"(?<![\w/.`:])((?:[\w.@+-]+/)+[\w.@+-]+\.[A-Za-z0-9]{{1,10}}):(\d+)(?:-(\d+))?")
MARKED = re.compile(r"\((?:new|external)\)|\bnew file\b", re.I)
GENERATED = ("AGENTS.md", "CLAUDE.md", ".mcp.json", ".gitignore")  # written by `ahk render`, not the feature's code


def _norm(text: str) -> str:
    return " ".join(str(text).split())


def _lines(path: Path) -> list[str] | None:
    try:
        return path.read_text(errors="replace").split("\n") if path.is_file() else None
    except OSError:
        return None


def _inside(repo: Path, path: Path) -> bool:
    try:
        return path.resolve().is_relative_to(repo.resolve())
    except OSError:
        return False


def _changed(repo: Path, fid: str) -> list[str]:
    from . import feature, review  # review imports feature, which imports checks, which imports this module
    files, _, _ = review._diff(repo, feature.load(repo, fid))
    return [f for f in files if (repo / f).is_file() and f not in GENERATED and not f.startswith(".claude/")]


def verdict_problems(repo: Path, fid: str, role: str, data: dict | None = None,
                     changed: list[str] | None = None) -> list[str]:
    """Why a reviewer's verdict cannot be trusted as written ([] when every citation resolves). A decision the
    user made (`ahk review decide`) is theirs and is not checked."""
    from . import feature
    if data is None:
        data = read_json(feature.feature_dir(repo, fid) / "review" / f"{role}.json", None)
    if not isinstance(data, dict) or data.get("decided_by") == "user":
        return []
    changed = _changed(repo, fid) if changed is None else changed
    problems = []
    for finding in data.get("findings") or []:
        if not isinstance(finding, dict) or not finding.get("file"):
            continue
        file, line = str(finding["file"]), finding.get("line")
        lines = _lines(repo / file) if _inside(repo, repo / file) else None
        if lines is None:
            problems.append(f"finding cites {file}, which does not exist")
        elif isinstance(line, int) and not 1 <= line <= len(lines):
            problems.append(f"finding cites {file}:{line}, beyond its {len(lines)} lines")
    verified = set()
    for item in data.get("evidence") or []:
        if not isinstance(item, dict) or not item.get("file") or not item.get("quote"):
            problems.append("an evidence entry needs file and quote")
            continue
        file, line, quote = str(item["file"]), item.get("line"), _norm(item["quote"])
        if file not in changed:
            problems.append(f"quotes {file}, which this feature did not change")
            continue
        if len(quote.replace(" ", "")) < QUOTE_MIN:
            problems.append(f"quote from {file} is too short to show it was read: {quote!r}")
            continue
        lines = _lines(repo / file) or []
        window = lines[max(0, line - 1 - NEAR): line + NEAR] if isinstance(line, int) else lines
        if quote not in _norm("\n".join(window)):
            problems.append(f"quote not found in {file}" + (f" near line {line}" if isinstance(line, int) else "")
                            + f": {quote[:80]!r}")
        else:
            verified.add(file)
    if data.get("verdict") == "approve":
        minimum = int(config.load(repo).get("tests", {}).get("review_min_evidence", 3))
        need = min(minimum, len(changed))
        if len(verified) < need:
            problems.append(f"the approval quotes {len(verified)} changed file(s) as read; quote at least {need} "
                            f"(evidence: [{{file, line, quote}}] copied from the code)")
    return problems


def verdicts(repo: Path, fid: str) -> dict[str, list[str]]:
    """Problems per reviewer verdict file of the feature (roles with none are left out)."""
    from . import feature
    rdir = feature.feature_dir(repo, fid) / "review"
    files = sorted(p for p in rdir.glob("*.json") if SAFE_ID.fullmatch(p.stem)) if rdir.is_dir() else []
    changed = _changed(repo, fid) if files else []
    found = {p.stem: verdict_problems(repo, fid, p.stem, read_json(p, None), changed) for p in files}
    return {role: problems for role, problems in found.items() if problems}


def artifact_problems(repo: Path, fdir: Path, text: str) -> list[str]:
    """Backticked repository paths and `path:line` references that do not resolve. A line marked `(new)` or
    `(external)` is skipped; bare file names without a folder are not checked (they are often concepts)."""
    problems = []
    for line in text.split("\n"):
        if MARKED.search(line):
            continue
        refs = [(m.group(1), m.group(2), m.group(3)) for m in TICKED.finditer(line)]
        refs += [(m.group(1), m.group(2), m.group(3)) for m in BARE.finditer(line)]
        for rel, start, end in refs:
            if "/" not in rel and not start or "://" in line[max(0, line.find(rel) - 8):line.find(rel)]:
                continue
            target = next((p for p in (repo / rel, fdir / rel) if _inside(repo, p) and p.is_file()), None)
            if target is None:
                problems.append(f"`{rel}` does not exist (mark it `(new)` or `(external)` if that is intended)")
                continue
            count = len(_lines(target) or [])
            for number in (start, end):
                if number and not 1 <= int(number) <= count:
                    problems.append(f"`{rel}:{number}` is beyond its {count} lines")
    return list(dict.fromkeys(problems))
