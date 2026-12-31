"""What an agent cites must exist (design: docs/superpowers/specs/2026-12-02-proof-over-claims-design.md §E2).

Reviewer verdicts cite findings (file, line) and, for an approval, quotes of the changed code they read;
stage artifacts cite repository paths. Each citation is checked against the repository, so an invented
file, a line past the end or a quote that is not there turns the claim into a problem a gate can see.
An approval also has to be about the code as it is now, and a user's decision only counts when the harness
signed it (`ahk review decide`).
"""
from __future__ import annotations

import re
from pathlib import Path

from . import config
from .util import SAFE_ID, read_json, worktree_digest

QUOTE_MIN = 12   # non-blank characters a quote needs: "return" or "}" proves nothing
NEAR = 3         # lines around the cited one where the quote may sit
EXT = (r"(?:py|js|jsx|ts|tsx|mjs|cjs|java|kt|kts|groovy|scala|go|rs|rb|php|swift|cs|c|cc|cpp|h|hpp|dart|ex|exs|md|toml|"
       r"ya?ml|json|sql|sh|xml|gradle|properties|html|css|scss|proto|graphql|tf|ini|cfg|txt|feature)")
PATH = r"[\w.@+-]+(?:/[\w.@+-]+)*\.[A-Za-z0-9]{1,10}"
TICKED = re.compile(rf"`({PATH})(?::(\d+)(?:-(\d+))?)?`")
BARE = re.compile(rf"(?<![\w/.`:@-])((?:[\w.@+-]+/)+[\w.@+-]+\.{EXT})(?::(\d+)(?:-(\d+))?)?(?![\w/`])")
MARK = re.compile(r"^\W{0,4}\((?:new|external)\)|^\W{0,4}new file\b", re.I)
EXTERNAL = re.compile(r"^\W{0,4}\(external\)", re.I)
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


def _added(repo: Path, fid: str, file: str, cache: dict) -> set[int]:
    if file not in cache:
        from . import changes
        try:
            cache[file] = changes.added_lines(repo, changes.base(repo, fid), file)
        except Exception:  # noqa: BLE001 — an unknown base: nothing counts as changed
            cache[file] = set()
    return cache[file]


def _quote_lines(lines: list[str], quote: str, line: object) -> list[int]:
    """1-based line numbers the quote covers, searched within NEAR lines of the cited line ([] if absent)."""
    numbers = range(max(1, line - NEAR), min(len(lines), line + NEAR) + 1) if isinstance(line, int) \
        else range(1, len(lines) + 1)
    for size in range(1, 9):  # the smallest span holding the quote: its own lines, not their neighbours
        for start in numbers:
            end = min(len(lines), start + size - 1)
            if quote in _norm("\n".join(lines[start - 1:end])):
                return list(range(start, end + 1))
    return []


def _stale_approval(repo: Path, fid: str, role: str, data: dict) -> str | None:
    """An approval is about the code it was written for: the snapshot `ahk review` took of it holds the digest."""
    from . import feature, review
    snaps = review._snapshots(feature.feature_dir(repo, fid), role)
    last = read_json(snaps[-1], None) if snaps else None
    if not isinstance(last, dict) or review._key(last) != review._key(data) or "_digest" not in last:
        return None
    if last["_digest"] != worktree_digest(repo):
        return "the code changed since this approval: review it again (write the verdict again)"
    return None


def verdict_problems(repo: Path, fid: str, role: str, data: dict | None = None,
                     changed: list[str] | None = None) -> list[str]:
    """Why a reviewer's verdict cannot be trusted as written ([] when every citation resolves)."""
    from . import evidence, feature, review
    if data is None:
        review.sync(repo, fid)
        data = read_json(feature.feature_dir(repo, fid) / "review" / f"{role}.json", None)
    if not isinstance(data, dict):
        return []
    if data.get("decided_by") == "user":
        if evidence.bound(data, repo, fid) and data.get("role") == role:
            return []
        return ["says decided_by user, but no decision signed by `ahk review decide` backs it"]
    changed = _changed(repo, fid) if changed is None else changed
    problems, added = [], {}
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
        covered = _quote_lines(_lines(repo / file) or [], quote, line)
        if not covered:
            problems.append(f"quote not found in {file}" + (f" near line {line}" if isinstance(line, int) else "")
                            + f": {quote[:80]!r}")
        elif not set(covered) & _added(repo, fid, file, added):
            problems.append(f"quote from {file} is not on a line the feature changed: quote the change itself")
        else:
            verified.add(file)
    if data.get("verdict") == "approve":
        minimum = int(config.load(repo).get("tests", {}).get("review_min_evidence", 3))
        need = min(minimum, len(changed))
        if len(verified) < need:
            problems.append(f"the approval quotes {len(verified)} changed file(s) as read; quote at least {need} "
                            f"(evidence: [{{file, line, quote}}] copied from changed lines)")
        stale = _stale_approval(repo, fid, role, data)
        if stale:
            problems.append(stale)
    return problems


def verdicts(repo: Path, fid: str, record: bool = True) -> dict[str, list[str]]:
    """Problems per reviewer verdict file of the feature (roles with none are left out). `record=False` only
    reads: the verdicts are not snapshotted first."""
    from . import feature, review
    if record:
        review.sync(repo, fid)
    rdir = feature.feature_dir(repo, fid) / "review"
    files = sorted(p for p in rdir.glob("*.json") if SAFE_ID.fullmatch(p.stem)) if rdir.is_dir() else []
    changed = _changed(repo, fid) if files else []
    found = {p.stem: verdict_problems(repo, fid, p.stem, read_json(p, None), changed) for p in files}
    return {role: problems for role, problems in found.items() if problems}


def _at_base(repo: Path, fdir: Path, rel: str) -> bool:
    from . import changes
    try:
        return changes.at(repo, changes.base(repo, fdir.name), rel) is not None
    except Exception:  # noqa: BLE001 — no base: cannot tell
        return False


def artifact_problems(repo: Path, fdir: Path, text: str) -> list[str]:
    """Repository paths an artifact cites (backticked, or folder/file.ext in prose, optionally :line) that do
    not resolve. A path followed by `(new)` must not exist at the feature's base; one followed by `(external)`
    belongs to another repository. A bare file name without a folder is not checked (often a concept)."""
    problems = []
    for line in text.split("\n"):
        refs = [(m.group(1), m.group(2), m.group(3), m.end()) for m in TICKED.finditer(line)]
        refs += [(m.group(1), m.group(2), m.group(3), m.end()) for m in BARE.finditer(line)
                 if not any(m.start() >= t.start() and m.end() <= t.end() for t in TICKED.finditer(line))]
        for rel, start, end, after in refs:
            if "://" in line[max(0, line.find(rel) - 8):line.find(rel)]:
                continue
            marker = MARK.match(line[after:])
            if marker and EXTERNAL.match(line[after:]):
                continue
            if marker:
                if _at_base(repo, fdir, rel):
                    problems.append(f"`{rel}` is marked new but already exists at the feature's base")
                continue
            if "/" not in rel and not start:
                continue
            target = next((p for p in (repo / rel, fdir / rel) if _inside(repo, p) and p.is_file()), None)
            if target is None:
                problems.append(f"`{rel}` does not exist (mark it `(new)` or `(external)` right after the path)")
                continue
            count = len(_lines(target) or [])
            for number in (start, end):
                if number and not 1 <= int(number) <= count:
                    problems.append(f"`{rel}:{number}` is beyond its {count} lines")
    return list(dict.fromkeys(problems))
