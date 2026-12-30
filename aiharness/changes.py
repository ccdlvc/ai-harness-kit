"""What a feature changed, for the proof checks (design: docs/superpowers/specs/2026-12-02-proof-over-claims-design.md).

The diff runs from the feature's base commit to the working tree, staged and untracked files included, and
leaves out the harness's own files and what `ahk render` generates.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

from . import feature
from .util import CODE_PATHS, GIT, git, glob_match

GENERATED = ("AGENTS.md", "CLAUDE.md", ".mcp.json", ".gitignore")
CODE = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".java", ".kt", ".kts", ".groovy", ".scala", ".go",
        ".rs", ".php", ".rb", ".swift", ".cs", ".c", ".cc", ".cpp", ".h", ".hpp", ".dart", ".ex", ".exs"}
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.M)


def base(repo: Path, fid: str) -> str:
    from . import review  # review imports feature
    found = review._base(repo, feature.load(repo, fid))
    if not found:
        raise feature.FeatureError(f"the base commit of {fid} is unknown, so its changes cannot be proven")
    return found


def _ours(path: str) -> bool:
    return path.startswith((".harness/", ".claude/")) or path in GENERATED


def changed(repo: Path, since: str) -> list[tuple[str, str]]:
    """(status A/M/D, path) for every file changed since `since`, untracked files as A."""
    out = git(repo, "diff", "--name-status", "--no-renames", "-z", since)
    if out is None:  # a base git cannot diff against (garbage-collected, shallow clone): fail closed
        raise feature.FeatureError(f"cannot diff against the feature's base {since[:12]}: fetch it, or start again")
    fields = [f for f in out.split("\0") if f]
    found = {path: status[0] for status, path in zip(fields[::2], fields[1::2])}
    untracked = git(repo, "ls-files", "--others", "--exclude-standard", "-z", *CODE_PATHS) or ""
    for path in filter(None, untracked.split("\0")):
        found.setdefault(path, "A")
    return sorted(((s, p) for p, s in found.items() if not _ours(p)), key=lambda sp: sp[1])


def test_globs(cfg: dict) -> list[str]:
    return [str(g) for g in (cfg.get("tests") or {}).get("globs", [])]


def is_test(cfg: dict, path: str) -> bool:
    return any(glob_match(path, g) for g in test_globs(cfg))


def is_build(cfg: dict, path: str) -> bool:
    """A build or dependency file (manifest, lockfile, build script, wrapper): the environment the code runs in,
    not the feature's code. The red run keeps it as it is now — tests that need a new dependency must still
    build — and mutation testing leaves it alone."""
    return any(glob_match(path, str(g)) for g in (cfg.get("tests") or {}).get("build_globs", []))


def is_production(cfg: dict, path: str) -> bool:
    return is_code(path) and not is_test(cfg, path) and not is_build(cfg, path)


def is_code(path: str) -> bool:
    return Path(path).suffix.lower() in CODE


def at(repo: Path, rev: str, path: str) -> bytes | None:
    done = subprocess.run([*GIT, "-C", str(repo), "show", f"{rev}:{path}"], capture_output=True)
    return done.stdout if done.returncode == 0 else None


def added_lines(repo: Path, since: str, path: str) -> set[int]:
    """Line numbers of the current file that the change added or modified (all of them for a new file)."""
    if git(repo, "ls-files", "--error-unmatch", path) is None and at(repo, since, path) is None:
        try:
            return set(range(1, len((repo / path).read_text(errors="replace").split("\n")) + 1))
        except OSError:
            return set()
    diff = git(repo, "diff", "-U0", "--no-renames", since, "--", path) or ""
    lines: set[int] = set()
    for match in HUNK.finditer(diff):
        start, count = int(match.group(1)), int(match.group(2) or 1)
        lines.update(range(start, start + count))
    return lines


def suites(cfg: dict) -> list[dict]:
    """The verify suites the proofs run: [tests] suites, else the first verify suite."""
    from .verify import expand
    declared = expand(cfg)
    every = [s for s in declared if s.get("command")]
    wanted = [str(s) for s in (cfg.get("tests") or {}).get("suites", [])]
    if wanted:
        named = [s for s in declared if s["name"] in wanted or s["name"].split(":")[0] in wanted]
        known = {s["name"] for s in named} | {s["name"].split(":")[0] for s in named}
        for name in wanted:  # a proof over fewer suites than [tests] names would prove less than it says
            if name not in known:
                names = ", ".join(dict.fromkeys(s["name"].split(":")[0] for s in declared))
                raise ValueError(f"[tests] suites takes the suite names of [verify] suites ({names}); "
                                 f"{name} is not one of them")
        for suite in named:
            if not suite.get("command"):
                raise ValueError(f"suite {suite['name']} in [tests] suites cannot run: "
                                 f"{suite.get('problem') or 'no command configured'}")
        return named
    testing = [s for s in every if re.search(r"unit|test", s["name"].split(":")[0], re.I)]
    return (testing or every)[:1]  # a suite that runs tests, not lint or a type check


def run_suites(repo: Path, cfg: dict, chosen: list[dict], logdir: Path,
               timeout: float | None = None) -> tuple[str, float, str]:
    """Run the suites in the working tree: ("pass" | "fail" | "blocked", seconds, the deciding output's tail).
    The first failure decides."""
    from .verify import _classify, _execute, log_path
    vcfg = cfg.get("verify", {})
    logdir.mkdir(parents=True, exist_ok=True)
    started, outcome, last = time.monotonic(), "pass", ""
    for suite in chosen:
        limit = int(timeout or vcfg.get("timeout_seconds", 3600))
        tail, rc = _execute(suite["command"], repo, {**os.environ, **suite["env"]}, limit,
                            log_path(logdir, suite["name"]))
        verdict, last = _classify(rc, tail, vcfg), tail
        if verdict != "pass":
            outcome = verdict
            break
    return outcome, round(time.monotonic() - started, 1), last


def regular(repo: Path, path: str) -> bool:
    """A plain file of the working tree: not a symlink, not a submodule or other folder."""
    target = repo / path
    return target.is_file() and not target.is_symlink()


def swappable(repo: Path, path: str) -> bool:
    """`path` can be put back to its base content in place: a plain file or nothing is there now, and no folder above
    it is a symlink (the swap would write through it) or has become a file."""
    target = repo / path
    folders = [repo / p for p in Path(path).parents if p != Path(".")]
    if any(f.is_symlink() or (f.exists() and not f.is_dir()) for f in folders):
        return False
    return not target.is_symlink() and (target.is_file() or not target.exists())


def _holds_source(target: str) -> bool:
    return is_code(target) or any(is_code(p.name) for p in Path(target).rglob("*"))


def linked_source(repo: Path, cfg: dict, since: str, path: str) -> bool:
    """`path` is now a link (dangling or not) in place of a source file, or one that leads or led to source: a file or
    a folder that holds some. It changes what runs, and the old code cannot be put back in its place."""
    link = repo / path
    if not link.is_symlink() or is_test(cfg, path) or is_build(cfg, path):
        return False
    if is_code(path) or _holds_source(os.path.realpath(link)):
        return True
    was_link = (git(repo, "ls-tree", since, "--", path) or "").startswith("120000")
    return was_link and _holds_source(os.path.realpath(link.parent / os.fsdecode(at(repo, since, path) or b"")))


def mode_at(repo: Path, rev: str, path: str) -> int | None:
    """The file mode git records at `rev` (0o755 for executables), so a file restored from it runs as before."""
    entry = git(repo, "ls-tree", rev, "--", path) or ""
    return 0o755 if entry.startswith("100755") else (0o644 if entry.startswith("100644") else None)

