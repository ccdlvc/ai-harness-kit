"""Test integrity audit (design: docs/superpowers/specs/2026-12-02-proof-over-claims-design.md §E4).

Looks at what the feature did to its tests: deleted or fewer tests, fewer assertions, skips and focus markers,
tests without assertions, assertions that cannot fail, edited expected values, production code that checks
whether it runs under test, and production code changed without any test. A person accepts a finding by its
id with a reason; the acceptance is signed and recorded as a decision.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from . import changes, config, evidence
from .judge import ledger
from .mutation import code_text
from .util import git, sha256_text

P = re.compile
RULES = {
    "py": {"test": P(r"^[ \t]*(?:async[ \t]+)?def[ \t]+test\w*[ \t]*\(", re.M),
           "assert": P(r"\bassert\b|self\.assert\w+\s*\(|\bpytest\.(?:raises|fail|warns|approx)\b|\.assert_\w+\s*\("
                       r"|self\.fail\s*\(|\b(?:assert|check|verify|expect)_\w*\s*\("),
           "skip": P(r"\bpytest\.mark\.(?:skip|skipif|xfail)\b|@unittest\.(?:skip|skipIf|skipUnless|expectedFailure)\b"
                     r"|@skip(?:If|Unless)?\b|\bpytest\.skip\s*\(|self\.skipTest\s*\("),
           "tautology": [P(r"\bassert\s+(?:True|1)\s*(?:#|$)"), P(r"assertTrue\(\s*True\s*\)"),
                         P(r"\bassert\s+([\w.]+)\s*==\s*\1\s*(?:#|$)"), P(r"assert(?:Equal|Equals)\(\s*([\w.]+)\s*,\s*\1\s*\)")]},
    "js": {"test": P(r"\b(?:it|test)(?:\.each\([^)]*\))?\s*\(", re.M),
           "assert": P(r"\bexpect\s*\(|\bassert(?:\.\w+)?\s*\(|\.should\b|toMatchSnapshot"),
           "skip": P(r"\b(?:it|test|describe)\.(?:skip|only|todo)\s*\(|\bx(?:it|describe|test)\s*\(|\bf(?:it|describe)\s*\("),
           "tautology": [P(r"expect\(\s*(?:true|1)\s*\)\.(?:toBe|toEqual|toStrictEqual)\(\s*(?:true|1)\s*\)"),
                         P(r"\bfc\.(?:async)?[Pp]roperty\(.*=>\s*true\s*\)"),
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
           "tautology": [P(r"assert\.True\(\s*t\s*,\s*true\s*\)"), P(r"assert\.Equal\(\s*t\s*,\s*([\w.]+)\s*,\s*\1\s*\)"),
                         P(r"\bfunc\s*\([^)]*\)\s*bool\s*\{\s*return\s+true\s*\}")]},
    "rust": {"test": P(r"#\[(?:tokio::)?test\]"),
             "assert": P(r"\b(?:prop_)?assert(?:_eq|_ne)?!\s*\(|#\[should_panic"),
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
    # Cucumber: a scenario is a test and a `Then` step is its assertion; the steps' own code is not read.
    "gherkin": {"test": P(r"^[ \t]*(?:Scenario(?: Outline| Template)?|Example):", re.M),
                "assert": P(r"^[ \t]*Then\b", re.M),
                "skip": P(r"^[ \t]*(?:@\S+[ \t]+)*@(?:ignore|ignored|skip|wip|disabled)\b", re.I | re.M),
                "tautology": []},
}
FAMILY = {".py": "py", ".js": "js", ".jsx": "js", ".ts": "js", ".tsx": "js", ".mjs": "js", ".cjs": "js",
          ".java": "jvm", ".kt": "jvm", ".kts": "jvm", ".groovy": "jvm", ".scala": "jvm", ".go": "go", ".rs": "rust",
          ".php": "php", ".rb": "ruby", ".swift": "swift", ".cs": "cs", ".feature": "gherkin"}
DETECTION = P(r"[\"']pytest[\"']\s+in\s+sys\.modules|PYTEST_CURRENT_TEST|os\.(?:environ\.get|getenv)\(\s*[\"']TESTING"
              r"|NODE_ENV\s*[!=]==?\s*[\"']test[\"']|[\"']test[\"']\s*[!=]==?\s*process\.env\.NODE_ENV"
              r"|process\.env\.(?:JEST_WORKER_ID|VITEST)\b|\bcfg!\(test\)|\btesting\.Testing\(\)|\bisTestEnvironment\b")
LITERAL = P(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'|\b\d+(?:\.\d+)?\b")
AC = P(r"\bAC-\d+\b")
BLOCKLESS = (RULES["py"], RULES["ruby"], RULES["gherkin"])  # tests end by indentation, `end` or the next one
SKELETON = P(r"\b(?:AC|EDGE|CT|PROP|INV)-\d+ is not written yet\b")  # the failure a generated skeleton holds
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
    "linked-source": "a link in place of source files, or that leads or led to some: the red run cannot put the old code back",
    "skeleton": "a generated test skeleton that is not written yet",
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


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def regions(text: str, family: dict, path: str) -> list[tuple[int, int, int]]:
    """(first line, last line, marker line) of each test, 1-based: from its decorators or annotation to the
    next test (Python: to the end of its indented body). A test commented out is no test."""
    lines, python = text.split("\n"), path.endswith(".py")
    live = "\n".join(_views(text, path)[0])
    markers = sorted({live.count("\n", 0, m.start()) + 1 for m in family["test"].finditer(live)})
    found = []
    for n, marker in enumerate(markers):
        start, indent = marker, _indent(lines[marker - 1])
        if python:  # decorators, black-wrapped ones included: `@given(` … `)` above the def
            top = marker
            while top > 1 and lines[top - 2].strip() and (lines[top - 2].lstrip().startswith(("@", ")"))
                                                         or _indent(lines[top - 2]) > indent):
                top -= 1
            start = next((k for k in range(top, marker)
                          if lines[k - 1].lstrip().startswith("@") and _indent(lines[k - 1]) == indent), marker)
        end = (markers[n + 1] - 1) if n + 1 < len(markers) else len(lines)
        if python:
            for later in range(marker + 1, end + 1):
                text_line = lines[later - 1]
                if text_line.strip() and _indent(text_line) <= indent and not text_line.lstrip().startswith(")"):
                    end = later - 1
                    break
            while end > marker and not lines[end - 1].strip():
                end -= 1
        found.append((start, end, marker))
    return found


def _code_line(line: str) -> bool:
    """A line that changes what a test does: not blank, not only a comment."""
    stripped = line.strip()
    return bool(stripped) and not stripped.startswith(("#", "//", "/*", "*", "--"))


def _views(text: str, path: str) -> tuple[list[str], list[str]]:
    """The text's lines without line comments (`//`, `#`), and the lines an assertion must be found in: the
    same, and for Python without strings and docstrings too. A commented-out assertion checks nothing. Block
    comments and other languages' strings stay: text blocks, raw strings and regex literals would fool a
    small lexer into swallowing the rest of a file."""
    suffix = Path(path).suffix.lower()
    live = code_text(text, suffix, strings=True, blocks=False).split("\n")
    return live, (code_text(text, suffix).split("\n") if suffix == ".py" else live)


def _hollow(text: str, family: dict, path: str) -> list[tuple[int, str, str]]:
    """Tests whose own lines hold no assertion (the test line included: one-liners count): (marker line, what
    names the test, the test's own text — each test its own finding)."""
    lines, code = text.split("\n"), _views(text, path)[1]
    found = []
    for start, end, marker in regions(text, family, path):
        if family["assert"].search("\n".join(code[marker - 1:end])):
            continue
        own = [line.strip() for line in lines[start - 1:end]]
        name = next((line for line in own[marker - start:] if not line.startswith(("@", "#["))), own[marker - start])
        found.append((marker, name, "\n".join(own)))
    return found


def _skeleton(line: str) -> str:
    return " ".join(LITERAL.sub("#", line).split())


def _renames(repo: Path, since: str) -> dict[str, str]:
    """new path → old path for files git sees as renamed since `since` (a moved test is not a deleted one)."""
    out = git(repo, "diff", "-M", "--name-status", "-z", since) or ""
    fields = [f for f in out.split("\0") if f]
    found, i = {}, 0
    while i < len(fields):
        status = fields[i]
        if status.startswith(("R", "C")) and i + 2 < len(fields):
            found[fields[i + 2]] = fields[i + 1]
            i += 3
        else:
            i += 2
    return found


def _test_file(repo: Path, since: str, status: str, path: str, renamed_from: str | None = None) -> list[dict]:
    if status == "D":
        return [_finding("test-deleted", path, path)]
    family = _family(path)
    try:
        now = (repo / path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if not family:
        return []
    before = (changes.at(repo, since, renamed_from or path) or b"").decode("utf-8", "replace")
    added_numbers = changes.added_lines(repo, since, path)
    lines, live = now.split("\n"), _views(now, path)[0]
    found = []
    for number in sorted(added_numbers):
        text = lines[number - 1] if number <= len(lines) else ""
        code = live[number - 1] if number <= len(live) else ""
        if family["skip"].search(code):
            found.append(_finding("skip-added", path, text, number, text))
        if any(p.search(code) for p in family["tautology"]):
            found.append(_finding("tautology", path, text, number, text))
        if SKELETON.search(text):
            found.append(_finding("skeleton", path, text, number, text))
    if before:
        was_text, now_text = ("\n".join(_views(t, path)[0]) for t in (before, now))
        for rule, kind in (("tests-removed", "test"), ("assertions-removed", "assert")):
            was, is_ = len(family[kind].findall(was_text)), len(family[kind].findall(now_text))
            if is_ < was:
                found.append(_finding(rule, path, f"{was}->{is_}", None, f"{was} → {is_}"))
        removed, added = _diff_lines(repo, since, path)
        changed_asserts = {_skeleton(a): a for a in added if family["assert"].search(a)}
        for old in (r for r in removed if family["assert"].search(r)):
            new = changed_asserts.get(_skeleton(old))
            if new is not None and new.strip() != old.strip():
                found.append(_finding("expected-changed", path, old, None, f"{old.strip()} → {new.strip()}"))
    found += [_finding("no-assertion", path, key, number, name) for number, name, key in _hollow(now, family, path)]
    return found


def audit(repo: Path, fid: str) -> list[dict]:
    cfg = config.load(repo)
    since = changes.base(repo, fid)
    diff = changes.changed(repo, since)
    tests = [(s, p) for s, p in diff if changes.is_test(cfg, p)]
    code = [(s, p) for s, p in diff if changes.is_production(cfg, p) and s != "D"]
    renames = _renames(repo, since)
    moved_away = set(renames.values())
    found = []
    for status, path in tests:
        if status == "D" and path in moved_away:
            continue  # moved, not deleted: its new path is audited against the old content
        found += _test_file(repo, since, "M" if path in renames else status, path, renames.get(path))
    for status, path in code:
        lines = (repo / path).read_text(encoding="utf-8", errors="replace").split("\n") if (repo / path).is_file() else []
        for number in sorted(changes.added_lines(repo, since, path)):
            text = lines[number - 1] if number <= len(lines) else ""
            if DETECTION.search(text):
                found.append(_finding("test-detection", path, text, number, text))
    linked = [p for s, p in diff if s != "D" and changes.linked_source(repo, cfg, since, p)]
    for path in linked:
        target = os.readlink(repo / path)
        found.append(_finding("linked-source", path, target, None, f"→ {target}"))  # another target, another finding
    if (code or linked) and not any(s != "D" for s, _ in tests):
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


def _body_end(code: list[str], marker: int, end: int) -> int | None:
    """The line where the test's first brace block closes (brace languages), read outside strings and comments."""
    depth, opened = 0, False
    for n in range(marker, end + 1):
        for ch in code[n - 1]:
            if ch == "{":
                depth, opened = depth + 1, True
            elif ch == "}":
                depth -= 1
                if opened and depth <= 0:
                    return n
    return None


def _spans_of(lines: list[str], code: list[str], found: list[tuple[int, int, int]],
              braces: bool) -> list[tuple[int, int, int, int]]:
    """(window start, start, own end, end) per test. Its own lines end where its body closes (brace languages)
    or at its last code line, so what follows — the next test's comment or `describe` — is not its; its window
    adds up to three lines above it that belong to no earlier test (a comment, an enclosing `describe("AC-1")`,
    a class docstring)."""
    out, previous = [], 0
    for start, end, marker in found:
        own = (_body_end(code, marker, end) if braces else None) or \
            next((n for n in range(end, start - 1, -1)  # tags and annotations at the end lead the next test
                  if _code_line(lines[n - 1]) and not lines[n - 1].lstrip().startswith("@")), end)
        top = start
        while top - 1 > previous and start - top < 3:
            top -= 1
        out.append((top, start, max(own, marker), end))
        previous = max(own, marker)
    return out


def _tagged_regions(repo: Path, fid: str, pattern: re.Pattern, need: re.Pattern | None = None,
                    asserted: bool = True):
    """(id, file, the test's own lines) for each id (AC-n, PROP-n…) that tags a test the feature added or
    changed: written in the test or in the comments just above it, where the test's own lines changed and
    hold an assertion outside line comments (and, in Python, outside strings) and are no unwritten skeleton —
    unless not `asserted` — and match `need` outside line comments, when given (a property-based framework)."""
    cfg = config.load(repo)
    since = changes.base(repo, fid)
    for status, path in changes.changed(repo, since):
        family = _family(path)
        if status == "D" or not family or not changes.is_test(cfg, path) or not (repo / path).is_file():
            continue
        text = (repo / path).read_text(encoding="utf-8", errors="replace")
        lines, added = text.split("\n"), changes.added_lines(repo, since, path)
        uncommented, code = _views(text, path)
        bodies = code_text(text, Path(path).suffix.lower(), blocks=False).split("\n")
        for top, start, own, end in _spans_of(lines, bodies, regions(text, family, path), family not in BLOCKLESS):
            changed_code = [n for n in added & set(range(start, end + 1)) if _code_line(lines[n - 1])]
            if not changed_code or (asserted and not family["assert"].search("\n".join(code[start - 1:end]))) \
                    or (need is not None and not need.search("\n".join(uncommented[start - 1:end]))) \
                    or (asserted and SKELETON.search("\n".join(lines[start - 1:end]))):
                continue
            for ident in dict.fromkeys(pattern.findall("\n".join(lines[top - 1:own]))):
                yield ident, path, (start, own)


def tagged(repo: Path, fid: str, pattern: re.Pattern, need: re.Pattern | None = None,
           asserted: bool = True) -> dict[str, list[str]]:
    """id → files of the tests it tags (see _tagged_regions)."""
    found: dict[str, list[str]] = {}
    for ident, path, _ in _tagged_regions(repo, fid, pattern, need, asserted):
        found.setdefault(ident, []).append(path)
    return found


def tagged_texts(repo: Path, fid: str, pattern: re.Pattern) -> dict[str, list[tuple[str, int, int]]]:
    """id → (file, first line, last line) of the own lines of each written test it tags."""
    found: dict[str, list[tuple[str, int, int]]] = {}
    for ident, path, (start, own) in _tagged_regions(repo, fid, pattern):
        found.setdefault(ident, []).append((path, start, own))
    return found


def ac_tagged(repo: Path, fid: str) -> set[str]:
    return set(tagged(repo, fid, AC))
