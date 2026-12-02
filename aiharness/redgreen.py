"""Proof of red and green (design: docs/superpowers/specs/2026-12-02-proof-over-claims-design.md §E3).

The harness shows that the feature's tests specify its change: they pass with it (green), and with the
production files swapped back to the base commit — tests kept as they are now — they fail (red). The result
is signed evidence; nothing an agent writes counts.
"""
from __future__ import annotations

import datetime as _dt
from pathlib import Path

from . import changes, config, evidence, inplace


def prove(repo: Path, fid: str) -> dict:
    cfg = config.load(repo)
    since = changes.base(repo, fid)
    diff = changes.changed(repo, since)
    tests = [p for s, p in diff if s != "D" and changes.is_test(cfg, p)]
    production = [(s, p) for s, p in diff if not changes.is_test(cfg, p)]
    code = [p for s, p in production if changes.is_code(p)]
    chosen = changes.suites(cfg)
    if not chosen:
        raise ValueError("no verify suite with a command: configure [verify] suites and commands first")
    logs = evidence.folder(repo, fid, "redgreen") / "logs" / _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    record = {"base": since, "tests": tests, "code": code, "reverted": [p for _, p in production],
              "suites": [s["name"] for s in chosen], "green": None, "red": None, "logs": str(logs.relative_to(repo))}
    record["green"], _ = changes.run_suites(repo, cfg, chosen, logs / "green")
    if record["green"] == "pass" and code and tests:
        swaps = {p: changes.at(repo, since, p) for _, p in production}
        with inplace.swapped(repo, swaps) as notes:
            record["red"], _ = changes.run_suites(repo, cfg, chosen, logs / "red")
        record["notes"] = notes
    path = evidence.write(repo, fid, "redgreen", record)
    return {**record, "evidence": str(path.relative_to(repo))}


def verdict(repo: Path, fid: str) -> tuple[bool, str]:
    """What the latest signed proof says about the current code."""
    record, why = evidence.latest(repo, fid, "redgreen")
    if record is None:
        return False, f"{why}: run ahk tests prove {fid}"
    if why:
        return False, f"{why} (ahk tests prove {fid})"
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
    return True, "red without the change, green with it (signed)"
