"""Test integrity audit (design: docs/superpowers/specs/2026-12-02-proof-over-claims-design.md §E4).

Looks at what the feature did to its tests: deleted or fewer tests, fewer assertions, skips and focus markers,
tests without assertions, assertions that cannot fail, edited expected values, production code that checks
whether it runs under test, and production code changed without any test. A person accepts a finding by its
id with a reason; the acceptance is signed and recorded as a decision.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import changes, config, evidence
from .judge import ledger
from .util import git, sha256_text

P = re.compile
RULES = {
    "py": {"test": P(r"^[ \t]*(?:async[ \t]+)?def[ \t]+test\w*[ \t]*\(", re.M),
           "assert": P(r"\bassert\b|self\.assert\w+\s*\(|\bpytest\.raises\b|\.assert_\w+\s*\(|self\.fail\s*\("
                       r"|\bassert_\w+\s*\("),
           "skip": P(r"@pytest\.mark\.(?:skip|skipif|xfail)\b|@unittest\.(?:skip|skipIf|skipUnless|expectedFailure)\b"
                     r"|\bpytest\.skip\s*\(|self\.skipTest\s*\("),
           "tautology": [P(r"\bassert\s+(?:True|1)\s*(?:#|$)"), P(r"assertTrue\(\s*True\s*\)"),
                         P(r"\bassert\s+([\w.]+)\s*==\s*\1\s*(?:#|$)"), P(r"assert(?:Equal|Equals)\(\s*([\w.]+)\s*,\s*\1\s*\)")]},
    "js": {"test": P(r"\b(?:it|test)(?:\.each\([^)]*\))?\s*\(", re.M),
           "assert": P(r"\bexpect\s*\(|\bassert(?:\.\w+)?\s*\(|\.should\b|toMatchSnapshot"),
           "skip": P(r"\b(?:it|test|describe)\.(?:skip|only|todo)\s*\(|\bx(?:it|describe|test)\s*\(|\bf(?:it|describe)\s*\("),
           "tautology": [P(r"expect\(\s*(?:true|1)\s*\)\.(?:toBe|toEqual|toStrictEqual)\(\s*(?:true|1)\s*\)"),
                         P(r"expect\(\s*([\w.]+)\s*\)\.(?:toBe|toEqual|toStrictEqual)\(\s*\1\s*\)"),
                         P(r"\bassert\(\s*true\s*\)")]},
    "jvm": {"test": P(r"@(?:Test|ParameterizedTest|RepeatedTest|Property|TestFactory)\b"),
            "assert": P(r"\bassert\w*\s*\(|\bverify\s*\(|\bexpect\w*\s*\(|\bshould\w+\b"),
            "skip": P(r"@(?:Disabled|Ignore|Ignored)\b|assumeTrue\(\s*false\s*\)"),
            "tautology": [P(r"assertTrue\(\s*true\s*\)"), P(r"assert(?:Equals|That)\(\s*([\w.]+)\s*,\s*\1\s*\)"),
                          P(r"assertThat\(\s*true\s*\)\.isTrue\(\)")]},
    "go": {"test": P(r"^func\s+Test\w*\s*\(", re.M),
           "assert": P(r"\bt\.(?:Error|Errorf|Fatal|Fatalf|Fail|FailNow)\b|\b(?:assert|require)\.\w+\("),
           "skip": P(r"\bt\.Skip(?:f|Now)?\s*\("),
           "tautology": [P(r"assert\.True\(\s*t\s*,\s*true\s*\)"), P(r"assert\.Equal\(\s*t\s*,\s*([\w.]+)\s*,\s*\1\s*\)")]},
    "rust": {"test": P(r"#\[(?:tokio::)?test\]|proptest!"),
             "assert": P(r"\bassert(?:_eq|_ne)?!\s*\(|#\[should_panic"),
             "skip": P(r"#\[ignore\]"),
             "tautology": [P(r"assert!\(\s*true\s*\)"), P(r"assert_eq!\(\s*([\w.]+)\s*,\s*\1\s*\)")]},
    "php": {"test": P(r"function\s+test\w*\s*\(|@test\b|#\[Test\]"),
            "assert": P(r"\$this->assert\w+\s*\(|self::assert\w+\s*\(|\bexpect\s*\("),
            "skip": P(r"markTestSkipped|markTestIncomplete"),
            "tautology": [P(r"assertTrue\(\s*true\s*\)")]},
    "ruby": {"test": P(r"^[ \t]*(?:it|specify|test)[ \t]+['\"]|^[ \t]*def[ \t]+test_", re.M),
             "assert": P(r"\bexpect\s*[({]|\bassert\w*\b|\.should\b|\bmust_\w+|\bwont_\w+"),
             "skip": P(r"^[ \t]*(?:xit|skip|pending)\b", re.M),
             "tautology": [P(r"expect\(\s*true\s*\)\.to\s+(?:be|eq)\(?\s*true")]},
    "swift": {"test": P(r"func\s+test\w*\s*\(|@Test\b"),
              "assert": P(r"XCTAssert\w*\s*\(|#expect\s*\(|#require\s*\(|XCTFail\s*\("),
              "skip": P(r"XCTSkip\w*|\.disabled\s*\("),
              "tautology": [P(r"XCTAssertTrue\(\s*true\s*\)")]},
    "cs": {"test": P(r"\[(?:Test|Fact|Theory|TestMethod|TestCase)\b"),
           "assert": P(r"\bAssert\.\w+\s*\(|\.Should\(\)"),
           "skip": P(r"\[Ignore\b|Skip\s*="),
           "tautology": [P(r"Assert\.(?:True|IsTrue)\(\s*true\s*\)"),
                         P(r"Assert\.(?:AreEqual|Equal)\(\s*([\w.]+)\s*,\s*\1\s*\)")]},
}
FAMILY = {".py": "py", ".js": "js", ".jsx": "js", ".ts": "js", ".tsx": "js", ".mjs": "js", ".cjs": "js",
          ".java": "jvm", ".kt": "jvm", ".kts": "jvm", ".groovy": "jvm", ".scala": "jvm", ".go": "go", ".rs": "rust",
          ".php": "php", ".rb": "ruby", ".swift": "swift", ".cs": "cs"}
DETECTION = P(r"[\"']pytest[\"']\s+in\s+sys\.modules|PYTEST_CURRENT_TEST|os\.(?:environ\.get|getenv)\(\s*[\"']TESTING"
              r"|NODE_ENV\s*[!=]==?\s*[\"']test[\"']|[\"']test[\"']\s*[!=]==?\s*process\.env\.NODE_ENV"
              r"|process\.env\.(?:JEST_WORKER_ID|VITEST)\b|\bcfg!\(test\)|\btesting\.Testing\(\)|\bisTestEnvironment\b")
LITERAL = P(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'|\b\d+(?:\.\d+)?\b")
AC = P(r"\bAC-\d+\b")
NO_TESTS = "no-tests@feature"
WHY = {
    "test-deleted": "a test file was deleted",
    "tests-removed": "fewer tests than before in this file",
    "assertions-removed": "fewer assertions than before in this file",
    "skip-added": "a skip, ignore or focus marker was added",
    "no-assertion": "a test without any assertion",
    "tautology": "an assertion that cannot fail",
    "expected-changed": "an existing assertion's expected value was edited",
    "test-detection": "production code that checks whether it runs under test",
    "no-tests": "production code changed and no test did",
}


def _finding(rule: str, file: str, key: str, line: int | None = None, text: str = "") -> dict:
    fid = NO_TESTS if rule == "no-tests" else f"{rule}@{file}#{sha256_text(key)[:8]}"
    return {"id": fid, "rule": rule, "file": file, "line": line, "why": WHY[rule], "text": text.strip()[:160]}


def _family(path: str) -> dict | None:
    return RULES.get(FAMILY.get(Path(path).suffix.lower(), ""))


def _diff_lines(repo: Path, since: str, path: str) -> tuple[list[str], list[str]]:
    diff = git(repo, "diff", "-U0", "--no-renames", since, "--", path) or ""
    removed = [l[1:] for l in diff.split("\n") if l.startswith("-") and not l.startswith("---")]
    added = [l[1:] for l in diff.split("\n") if l.startswith("+") and not l.startswith("+++")]
    return removed, added


def _hollow_python(text: str) -> list[tuple[int, str]]:
    """Python test functions whose body holds no assertion."""
    lines, found = text.split("\n"), []
    for i, line in enumerate(lines):
        match = re.match(r"^(\s*)(?:async\s+)?def\s+(test\w*)\s*\(", line)
        if not match:
            continue
        indent, body = len(match.group(1)), []
        for later in lines[i + 1:]:
            if later.strip() and len(later) - len(later.lstrip()) <= indent and not later.lstrip().startswith(")"):
                break
            body.append(later)
        if not RULES["py"]["assert"].search("\n".join(body)):
            found.append((i + 1, match.group(2)))
    return found


def _skeleton(line: str) -> str:
    return " ".join(LITERAL.sub("#", line).split())


def _test_file(repo: Path, since: str, status: str, path: str) -> list[dict]:
    if status == "D":
        return [_finding("test-deleted", path, path)]
    family = _family(path)
    try:
        now = (repo / path).read_text(errors="replace")
    except OSError:
        return []
    if not family:
        return []
    before = (changes.at(repo, since, path) or b"").decode("utf-8", "replace")
    added_numbers = changes.added_lines(repo, since, path)
    lines = now.split("\n")
    found = []
    for number in sorted(added_numbers):
        text = lines[number - 1] if number <= len(lines) else ""
        if family["skip"].search(text):
            found.append(_finding("skip-added", path, text, number, text))
        if any(p.search(text) for p in family["tautology"]):
            found.append(_finding("tautology", path, text, number, text))
    if before:
        for rule, kind in (("tests-removed", "test"), ("assertions-removed", "assert")):
            was, is_ = len(family[kind].findall(before)), len(family[kind].findall(now))
            if is_ < was:
                found.append(_finding(rule, path, f"{was}->{is_}", None, f"{was} → {is_}"))
        removed, added = _diff_lines(repo, since, path)
        changed_asserts = {_skeleton(a): a for a in added if family["assert"].search(a)}
        for old in (r for r in removed if family["assert"].search(r)):
            new = changed_asserts.get(_skeleton(old))
            if new is not None and new.strip() != old.strip():
                found.append(_finding("expected-changed", path, old, None, f"{old.strip()} → {new.strip()}"))
    if path.endswith(".py"):
        found += [_finding("no-assertion", path, name, number, name) for number, name in _hollow_python(now)]
    elif family["test"].search(now) and not family["assert"].search(now):
        found.append(_finding("no-assertion", path, path, None, "tests without assertions"))
    return found


def audit(repo: Path, fid: str) -> list[dict]:
    cfg = config.load(repo)
    since = changes.base(repo, fid)
    diff = changes.changed(repo, since)
    tests = [(s, p) for s, p in diff if changes.is_test(cfg, p)]
    code = [(s, p) for s, p in diff if not changes.is_test(cfg, p) and changes.is_code(p) and s != "D"]
    found = []
    for status, path in tests:
        found += _test_file(repo, since, status, path)
    for status, path in code:
        lines = (repo / path).read_text(errors="replace").split("\n") if (repo / path).is_file() else []
        for number in sorted(changes.added_lines(repo, since, path)):
            text = lines[number - 1] if number <= len(lines) else ""
            if DETECTION.search(text):
                found.append(_finding("test-detection", path, text, number, text))
    if code and not any(s != "D" for s, _ in tests):
        found.append(_finding("no-tests", "-", "feature"))
    return list({f["id"]: f for f in found}.values())


def open_findings(repo: Path, fid: str) -> list[dict]:
    accepted = evidence.accepted(repo, fid, "audit")
    return [f for f in audit(repo, fid) if f["id"] not in accepted]


def accept(repo: Path, fid: str, ids: list[str], reason: str) -> None:
    """Accept findings by their exact ids (no rule-wide acceptance) with a reason; signed and recorded."""
    if not reason.strip():
        raise ValueError("say why: --reason …")
    current = {f["id"] for f in audit(repo, fid)}
    unknown = [i for i in ids if i not in current]
    if unknown or not ids:
        raise ValueError(f"not a current finding id: {', '.join(unknown) or '(none given)'} (ahk tests audit {fid})")
    evidence.accept(repo, fid, "audit", ids, reason)
    ledger.record(repo, feature=fid, stage="implementation", kind="decision", task=f"accept test audit findings",
                  candidates=list(ids), human={"choice": "accept", "reason": reason[:300]})


def ac_tagged(repo: Path, fid: str) -> set[str]:
    """AC ids that tag a test the feature added or changed: on an added line, on or just above a test."""
    cfg = config.load(repo)
    since = changes.base(repo, fid)
    found: set[str] = set()
    for status, path in changes.changed(repo, since):
        family = _family(path)
        if status == "D" or not family or not changes.is_test(cfg, path) or not (repo / path).is_file():
            continue
        lines = (repo / path).read_text(errors="replace").split("\n")
        text = "\n".join(lines)
        if not family["assert"].search(text):
            continue
        tests = {text.count("\n", 0, m.start()) + 1 for m in family["test"].finditer(text)}
        for number in changes.added_lines(repo, since, path):
            for ac in AC.findall(lines[number - 1] if number <= len(lines) else ""):
                if any(number <= t <= number + 3 for t in tests):
                    found.add(ac)
    return found
