"""Properties and formal checks (design: docs/superpowers/specs/2026-12-02-proof-over-claims-design.md §E6).

Logic with mathematical structure states what must hold for every input — `- PROP-n: <statement>` or
`- INV-n: <statement>` in any feature artifact: invariants, round trips, idempotence, commutativity,
monotonicity, conservation, bounds, metamorphic relations, equivalence with a reference. Each one must be
tested for many generated inputs (a property-based test the feature added or changed, naming the id) or, when
marked `(formal)`, proved by a verify suite named `formal` (TLA+, Dafny, Kani, CBMC, an SMT script…) in a
signed, current verification run.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import changes, config, evidence, feature
from .util import read_json, worktree_digest

DEFINITION = re.compile(r"^\s*(?:[-*]\s*)?\**((?:PROP|INV)-\d+)\**\s*[:\-—]\s*(.+?)\s*$", re.M)
PBT = re.compile(
    r"@given\s*\(|\bfrom\s+hypothesis\b|\bimport\s+hypothesis\b"                       # Python: Hypothesis
    r"|\bfc\.(?:assert|property|asyncProperty)\s*\(|['\"]fast-check['\"]"               # JS/TS: fast-check
    r"|@Property\b|net\.jqwik|\bforAll\s*\(|\bcheckAll\s*\(|io\.kotest\.property"         # JVM: jqwik, Kotest
    r"|\brapid\.Check\s*\(|\bquick\.Check(?:Equal)?\s*\(|gopter"                         # Go
    r"|\bproptest!|#\[quickcheck\]|\bquickcheck::"                                        # Rust
    r"|\bSwiftCheck\b|\bproperty\s*\(\s*\"|\bEris\\|\bFsCheck\b|\bProp\.forAll\b"          # Swift, PHP, .NET
    r"|\bScalaCheck\b|\bStreamData\b|\bExUnitProperties\b")                              # Scala, Elixir


def definitions(repo: Path, fid: str) -> dict[str, str]:
    """PROP-n / INV-n declared in the feature's artifacts (the first statement of each id wins)."""
    found: dict[str, str] = {}
    for doc in sorted(feature.feature_dir(repo, fid).glob("*.md")):
        for ident, statement in DEFINITION.findall(doc.read_text(errors="replace")):
            found.setdefault(ident, statement)
    return found


def _formal_passed(repo: Path, fid: str) -> tuple[bool, str]:
    """A verify suite named `formal` passed in the latest signed verification run of the current code."""
    from .verify import runs
    found = runs(feature.feature_dir(repo, fid) / "verify")
    if not found:
        return False, f"no verification run: ahk verify {fid} (with a verify suite named formal)"
    result = read_json(found[-1], None)
    if not evidence.valid(result):
        return False, "the latest verification is not signed by this harness; run: ahk verify"
    if result.get("worktree") != worktree_digest(repo):
        return False, "the code changed since the latest verification; run: ahk verify"
    formal = [s for s in result.get("suites", []) if str(s.get("name", "")).split(":")[0] == "formal"]
    if not formal:
        return False, "no verify suite named formal ran (configure [verify] suites and commands)"
    if any(s.get("outcome") != "pass" for s in formal):
        return False, "the formal suite did not pass"
    return True, "the formal suite passed"


def check(repo: Path, fid: str) -> tuple[bool, str]:
    cfg = config.load(repo)
    declared = definitions(repo, fid)
    if not declared:
        if (cfg.get("tests") or {}).get("require_properties"):
            return False, "declare at least one property (- PROP-n: … or - INV-n: …) for this feature"
        return True, "no properties declared"
    since = changes.base(repo, fid)
    tests = {}
    for status, path in changes.changed(repo, since):
        if status != "D" and changes.is_test(cfg, path) and (repo / path).is_file():
            tests[path] = (repo / path).read_text(errors="replace")
    problems, formal = [], None
    for ident, statement in declared.items():
        if "(formal)" in statement.lower():
            if formal is None:
                formal = _formal_passed(repo, fid)
            if not formal[0]:
                problems.append(f"{ident} is formal: {formal[1]}")
            continue
        naming = [p for p, text in tests.items() if re.search(rf"\b{re.escape(ident)}\b", text)]
        if not naming:
            problems.append(f"{ident}: no test the feature added or changed names it")
        elif not any(PBT.search(tests[p]) for p in naming):
            problems.append(f"{ident}: {', '.join(naming)} names it but is not property-based (generate inputs: "
                            "Hypothesis, fast-check, jqwik, rapid, proptest…)")
    if problems:
        return False, "; ".join(problems)
    return True, f"{len(declared)} propert{'y' if len(declared) == 1 else 'ies'} tested"
