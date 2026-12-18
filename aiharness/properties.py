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

from . import changes, config, evidence
from .util import read_json

IDS = re.compile(r"\b(?:PROP|INV)-\d+\b")
FORMAL_SPECS = ("**/*.tla", "**/*.cfg", "**/*.dfy", "**/*.smt2", "**/*.als", "**/*.lean", "**/*.v", "**/*.thy",
                "**/*.pml", "**/*.ivy", "**/*.qnt")
NO_OP = re.compile(r"^\s*(?:true|:|exit\s+0|echo\b[^|;&]*|printf\b[^|;&]*)\s*$")
PBT = re.compile(
    r"@given\s*\(|\bfrom\s+hypothesis\b|\bimport\s+hypothesis\b"                       # Python: Hypothesis
    r"|\bfc\.(?:assert|property|asyncProperty)\s*\(|['\"]fast-check['\"]"               # JS/TS: fast-check
    r"|@Property\b|net\.jqwik|\bforAll\s*\(|\bcheckAll\s*\(|io\.kotest\.property"         # JVM: jqwik, Kotest
    r"|\brapid\.Check\s*\(|\bquick\.Check(?:Equal)?\s*\(|gopter"                         # Go
    r"|\bproptest!|\bfn\s+\w+\s*\([^{;]*?\s+in\s|#\[quickcheck\]|\bquickcheck::"                # Rust
    r"|\bSwiftCheck\b|\bproperty\s*\(\s*\"|\bEris\\|\bFsCheck\b|\bProp\.forAll\b"          # Swift, PHP, .NET
    r"|\bScalaCheck\b|\bStreamData\b|\bExUnitProperties\b")                              # Scala, Elixir


def definitions(repo: Path, fid: str) -> dict[str, str]:
    """PROP-n / INV-n declared in the feature's artifacts (the first statement of each id wins)."""
    from . import declared
    return declared.definitions(repo, fid, "properties")


def _formal_passed(repo: Path, fid: str) -> tuple[bool, str]:
    """A verify suite named `formal` passed in the latest signed verification run of the current code."""
    from .verify import latest_signed, outdated
    result = latest_signed(repo, fid)
    if result is None:
        return False, f"no signed verification run: ahk verify {fid} (with a verify suite named formal)"
    why = outdated(result, repo)
    if why:
        return False, {
            "unfingerprinted": "the latest verification was recorded before verify inputs were fingerprinted",
            "config": "the verify configuration changed since the latest verification",
            "code": "the code changed since the latest verification"}[why] + "; run: ahk verify"
    if result.get("inputs_changed"):  # the formal suite's own row may say pass, on code that moved under it
        return False, "the code changed during the latest verification; run: ahk verify"
    formal = [s for s in result.get("suites", []) if str(s.get("name", "")).split(":")[0] == "formal"]
    if not formal:
        return False, "no verify suite named formal ran (configure [verify] suites and commands)"
    command = str((config.load(repo).get("verify", {}).get("commands") or {}).get("formal") or "")
    if NO_OP.match(command):
        return False, f"the formal suite's command does nothing ({command!r}): point it at the model checker or prover"
    if any(s.get("outcome") != "pass" for s in formal):
        return False, "the formal suite did not pass"
    return True, "the formal suite passed"


def _specs_naming(repo: Path, ident: str) -> list[str]:
    from .util import glob_match, repo_files
    pattern = re.compile(rf"\b{re.escape(ident)}\b|\b{re.escape(ident.replace('-', '_'))}\b")
    found = []
    for rel in repo_files(repo):
        if any(glob_match(rel, g) for g in FORMAL_SPECS):
            try:
                if pattern.search((repo / rel).read_text(errors="replace")):
                    found.append(rel)
            except OSError:
                continue
    return found


def check(repo: Path, fid: str) -> tuple[bool, str]:
    cfg = config.load(repo)
    declared = definitions(repo, fid)
    if not declared:
        if (cfg.get("tests") or {}).get("require_properties"):
            return False, "declare at least one property (- PROP-n: … or - INV-n: …) for this feature"
        return True, "no properties declared"
    from . import testaudit
    property_based = testaudit.tagged(repo, fid, IDS, need=PBT)
    any_test = testaudit.tagged(repo, fid, IDS)
    named = testaudit.tagged(repo, fid, IDS, asserted=False)
    problems, formal = [], None
    for ident, statement in declared.items():
        if "(formal)" in statement.lower():
            if formal is None:
                formal = _formal_passed(repo, fid)
            specs = _specs_naming(repo, ident)
            if not formal[0]:
                problems.append(f"{ident} is formal: {formal[1]}")
            elif not specs:
                problems.append(f"{ident} is formal: no formal specification names it ({', '.join(FORMAL_SPECS[:4])}…)")
            continue
        if ident in property_based:
            continue
        if ident in any_test:
            problems.append(f"{ident}: {', '.join(any_test[ident])} names it in a test that is not property-based "
                            "(generate inputs: Hypothesis, fast-check, jqwik, rapid, proptest…)")
        elif ident in named:
            problems.append(f"{ident}: its test in {', '.join(named[ident])} checks nothing yet: write the property")
        else:
            problems.append(f"{ident}: no test the feature added or changed is tagged with it (recording the "
                            f"stage that declares it writes a skeleton)")
    if problems:
        return False, "; ".join(problems)
    return True, f"{len(declared)} propert{'y' if len(declared) == 1 else 'ies'} tested"
