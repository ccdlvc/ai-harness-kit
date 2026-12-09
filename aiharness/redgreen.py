"""Proof of red and green (design: docs/superpowers/specs/2026-12-02-proof-over-claims-design.md §E3).

The harness shows that the feature's tests specify its change: they pass with it (green), and with the
production files swapped back to the base commit — tests kept as they are now — they fail (red). The result
is signed evidence; nothing an agent writes counts. Limits, recorded with the proof: a red that comes only
from build or import errors (a test calling a function that does not exist yet) is still red, and mutation
testing at verification is what checks the tests' teeth; tests that live inside production files (Rust
`#[cfg(test)]` modules, doctests) are reverted with them.
"""
from __future__ import annotations

import datetime as _dt
import re
from pathlib import Path

from . import changes, config, evidence, inplace

BUILD_ERROR = re.compile(r"ImportError|ModuleNotFoundError|SyntaxError|NameError: name|ERROR collecting|"
                         r"Cannot find module|error TS\d+|cannot find symbol|COMPILATION ERROR|error\[E\d+\]|"
                         r"undefined: |build failed", re.I)
ASSERTION = re.compile(r"AssertionError|assert(?:ion)? failed|expected .* (?:but|got|received)|Expected:|"
                       r"\bFAIL(?:ED)?\b.*\btest|--- FAIL|panicked at|Failures?:", re.I)


def _cause(tail: str) -> str:
    """What made the red run fail, as far as its output tells: an assertion, or only a build/import error."""
    if ASSERTION.search(tail):
        return "assertion"
    return "build or import error" if BUILD_ERROR.search(tail) else "unknown"


def prove(repo: Path, fid: str) -> dict:
    cfg = config.load(repo)
    since = changes.base(repo, fid)
    diff = changes.changed(repo, since)
    chosen = changes.suites(cfg)
    if not chosen:
        raise ValueError("no verify suite with a command: configure [verify] suites and commands first")
    skipped = [p for s, p in diff if s != "D" and (repo / p).exists() and not changes.regular(repo, p)]
    tests = [p for s, p in diff if s != "D" and changes.is_test(cfg, p) and p not in skipped]
    kept = [p for s, p in diff if changes.is_build(cfg, p) and not changes.is_test(cfg, p)]
    production = [(s, p) for s, p in diff if not changes.is_test(cfg, p) and p not in skipped and p not in kept]
    code = [p for s, p in production if changes.is_code(p)]
    logs = evidence.folder(repo, fid, "redgreen") / "logs" / _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    record = {"base": since, "tests": tests, "code": code, "reverted": [p for _, p in production],
              "kept": kept, "skipped": skipped, "suites": [s["name"] for s in chosen], "green": None, "red": None,
              "logs": str(logs.relative_to(repo)), "notes": []}
    with inplace.session(repo) as notes:
        record["notes"] += notes
        record["green"], _, _ = changes.run_suites(repo, cfg, chosen, logs / "green")
        if record["green"] == "pass" and code and tests:
            swaps = {p: changes.at(repo, since, p) for _, p in production}
            modes = {p: m for p in swaps if swaps[p] is not None and (m := changes.mode_at(repo, since, p))}
            with inplace.swapped(repo, swaps, modes) as swap_notes:
                record["red"], _, tail = changes.run_suites(repo, cfg, chosen, logs / "red")
            record["notes"] += swap_notes
            record["red_cause"] = _cause(tail) if record["red"] == "fail" else None
    if skipped:
        record["notes"].append(f"left out (symlinks or submodules, not swapped): {', '.join(skipped)}")
    path = evidence.write(repo, fid, "redgreen", record)
    return {**record, "evidence": str(path.relative_to(repo))}


def verdict(repo: Path, fid: str) -> tuple[bool, str]:
    """What the latest signed proof says about the current code."""
    record, why = evidence.latest(repo, fid, "redgreen")
    if record is None:
        return False, f"{why}: run ahk tests prove {fid}"
    if why:
        return False, f"{why} (ahk tests prove {fid})"
    if record.get("base") != changes.base(repo, fid):
        return False, f"the proof was made against another base commit: run ahk tests prove {fid}"
    if record.get("green") != "pass":
        return False, f"the tests do not pass on the change ({record.get('green')}): fix them, then ahk tests prove {fid}"
    if not record.get("code"):
        return True, "no production code changed (only tests or other files): nothing to turn red"
    if not record.get("tests"):
        from .testaudit import NO_TESTS
        if NO_TESTS in evidence.accepted(repo, fid, "audit"):
            return True, "no test changed (accepted in the audit)"
        return False, (f"production code changed and no test did: add tests, or accept {NO_TESTS} "
                       f"(ahk tests audit {fid} --accept {NO_TESTS} --reason …)")
    if record.get("red") == "pass":
        return False, "the new tests pass without the change: they do not specify it"
    if record.get("red") != "fail":
        return False, f"the tests could not run without the change ({record.get('red')}): see {record.get('logs')}"
    note = "" if record.get("red_cause") == "assertion" else \
        f" (red came from: {record.get('red_cause')}; mutation testing checks what the tests catch)"
    return True, "red without the change, green with it (signed)" + note
