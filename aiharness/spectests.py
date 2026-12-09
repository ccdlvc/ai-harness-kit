"""Gates for spec-first tests (design: docs/superpowers/specs/2026-12-02-spec-first-tests-design.md).

At the contract stage, against happy-path bias and wrong boundary assumptions: every parameter of the declared
interfaces is named by an edge case (`EDGE-n`) that states its expected result, and interfaces that cross a
service or database boundary declare contract checks (`CT-n`). At implementation: each EDGE-n and CT-n has a
written test, a changed boundary file (an API schema, a migration, a pact) comes with a declared CT-n, and each
acceptance test states the expected values of its AC's example — a test that asserts a value the agent made up
fails even when it passes.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import changes, config, declared, testaudit
from .mutation import code_text
from .util import glob_match, stem, stem_words

CODE = re.compile(r"```[^\n]*\n(.*?)```|`([^`\n]+)`", re.S)
GENERIC = r"(?:<[^<>()]*(?:<[^<>()]*>[^<>()]*)*>)?"
CALL = re.compile(rf"([A-Za-z_][\w.]*)\s*{GENERIC}\s*\(((?:[^()]|\([^()]*\))*)\)")
ARROW_FN = re.compile(r"(?m)^[ \t]*(?:export\s+)?(?:(?:const|let|var)\s+)?([A-Za-z_]\w*)\s*(?::[^=()\n]*)?[=:]\s*"
                      r"(?:async\s*)?\(((?:[^()]|\([^()]*\))*)\)\s*(?::\s*[^=\n]+?)?\s*=>")  # a declaration, not a parameter
NOT_FUNCTIONS = {"if", "for", "while", "switch", "catch", "return", "sizeof", "typeof", "new", "assert", "print",
                 "func", "fn", "def", "function", "isinstance", "issubclass", "len", "range", "hasattr", "getattr",
                 "setattr", "super", "VALUES", "values"}
SQL_BEFORE = re.compile(r"\b(?:TABLE|INTO|VALUES|INDEX|ON|REFERENCES|KEY|EXISTS)\s*$", re.I)
SKIP = {"self", "cls", "this", "_", "ctx", "None", "True", "False", "null", "nil", "true", "false", "undefined"}
TYPE_WORDS = {"int", "long", "short", "byte", "char", "boolean", "bool", "double", "float", "decimal", "string",
              "object", "var", "uint", "ulong", "ushort", "sbyte", "dynamic", "void", "String", "Object"}
MODIFIERS = re.compile(r"^(?:\*{1,2}|&|\.\.\.|mut\s+|vararg\s+|readonly\s+|public\s+|private\s+|protected\s+|"
                       r"final\s+|val\s+|var\s+|out\s+|ref\s+|in\s+|params\s+|this\s+|scoped\s+|"
                       r"@\w+(?:\([^)]*\))?\s+|\[\w+(?:\([^)]*\))?\]\s*)+")
HTTP = re.compile(r"\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b[\s|`'\"]*(?:(?:on|at|to)\s+[`'\"]?)?(?:https?://|/)")
PROSE_CALL = re.compile(r"\b[A-Za-z_]\w*\((?:[^()`]*\w)?\)")  # name(args) written outside code
BOUNDARY = re.compile(r"\bopen\s?api\b|\bswagger\b|\basyncapi\b|\.proto\b|\bgrpc\b|\bgraphql\b|\bwebhooks?\b|"
                      r"\b(?:kafka|rabbitmq|amqp|sqs|sns|pub/?sub|nats|kinesis|event\s?bridge)\b|\btopics?\b|"
                      r"\bqueues?\b|\b(?:database|db|sql|schema)\b|\bmigrations?\b|\bcolumns?\b|"
                      r"\b(?:create|alter|drop)\s+table\b|\binsert\s+into\b|\bthe\s+[\w`'\".-]+\s+table\b|"
                      r"\btable\s+[`'\"]\w", re.I)
NEGATED = re.compile(r"\b(?:no|not|none|without|unchanged|nothing|neither|nor|never)\b|n't\b", re.I)
SUGGEST = ((r"list|array|\[|vec|slice|\bset\b|seq|collection|iterable|\bmap\b|dict", "empty, one item, many, duplicates"),
           (r"str|text|char|name|code|currenc|email|url|uri|path", "empty, blank, too long, malformed"),
           (r"int|long|short|float|double|decimal|number|\bnum\b|amount|price|count|size|limit|qty|quantity|money|"
            r"\b[iuf]\d+\b", "0, negative, the largest allowed, one past it"),
           (r"date|time|instant|duration|token|expir|ttl|deadline", "expired, exactly at the boundary, far future"),
           (r"bool", "true and false"),
           (r"option|nullable|none|null|\?|undefined", "missing or null"))
ARROW = re.compile(r"→|->|=>|⇒")
QUOTED = re.compile(r'"([^"\n]+)"|“([^”\n]+)”|(?<!\w)\'([^\'\n]+)\'(?!\w)|‘([^’\n]+)’|`([^`\n]+)`')
SPEC_NUMBER = re.compile(r"(?<![\w.,])-?\d(?:[\d.,_\u00a0\u202f]*\d)?(?![\w])")
CODE_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:_\d+)*(?:\.\d+)?(?:[lLfFdDmMuU]{1,2}|_?[iuf](?:8|16|32|64|128|size))?(?!\w)")
DOCSTRING = re.compile(r"(?m)^[ \t]*(\"\"\"|''')[\s\S]*?\1")  # prose about a value checks nothing
COMMON_SHORT = {"to", "at", "by", "in", "on", "of", "or", "an", "as", "is", "it", "if", "no", "so", "up", "we",
                "me", "my", "be", "do", "go"}


def _split(params: str) -> list[str]:
    """Top-level comma-separated parts (generics, brackets and arrow types kept whole)."""
    out, depth, current, previous = [], 0, "", ""
    for ch in params:
        if ch in "([{<":
            depth += 1
        elif ch in ")]}" or (ch == ">" and previous not in "=-"):
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            out.append(current)
            current = ""
        else:
            current += ch
        previous = ch
    return out + [current]


def _parameter(param: str) -> tuple[str, str] | None:
    """(name, type text) of one declared parameter; None for literals, receivers and anything unreadable."""
    text = re.split(r"(?<![=!<>])=(?![=>])", param.strip(), maxsplit=1)[0].strip()
    text = MODIFIERS.sub("", text)
    if not text or text[0] in "\"'`[{0123456789-":
        return None
    if ":" in text:
        name, kind = text.split(":", 1)
    else:
        tokens = re.findall(r"[A-Za-z_]\w*", text)
        if not tokens:
            return None
        typed_first = tokens[0][0].isupper() or tokens[0] in TYPE_WORDS or re.match(r"[\w.]+[<\[]", text)
        spans = [m.span() for m in re.finditer(r"[A-Za-z_]\w*", text)]
        a, b = spans[-1] if len(tokens) > 1 and typed_first else spans[0]
        name, kind = text[a:b], text[:a] + " " + text[b:]
    name = name.strip().lstrip("*&").rstrip("?!").strip()
    if not re.fullmatch(r"[A-Za-z_]\w*", name) or name in SKIP:
        return None
    return name, kind.strip()


def parameters(text: str) -> list[tuple[str, str, str]]:
    """(function, parameter, type text) for each signature written in code in `text`."""
    found = []
    for block in CODE.finditer(text):
        code = block.group(1) or block.group(2)
        for regex in (CALL, ARROW_FN):
            for call in regex.finditer(code):
                function = call.group(1).rsplit(".", 1)[-1]
                if function in NOT_FUNCTIONS or SQL_BEFORE.search(code[:call.start()]):
                    continue
                for part in _split(call.group(2)):
                    parsed = _parameter(part)
                    if parsed and (function, *parsed) not in found:
                        found.append((function, *parsed))
    return found


def _names(name: str, statement: str) -> bool:
    """The statement names the parameter: its word (a one-letter name only as code: `a`, a = …, a is …), or all
    the stems of its words."""
    if len(name) == 1 or name.lower() in COMMON_SHORT:
        return bool(re.search(rf"`{re.escape(name)}`|(?<![\w`]){re.escape(name)}\s*(?:[=:<>≤≥]|is\b|are\b|equals\b)",
                              statement))
    words = [w for w in re.split(r"_|(?<=[a-z0-9])(?=[A-Z])", name) if w]
    stems = {stem(w) for w in words if len(w) >= 3}
    return bool(re.search(rf"\b{re.escape(name)}\b", statement, re.I)) or bool(stems and stems <= stem_words(statement))


def _suggest(name: str, kind: str) -> str:
    hints = [h for pattern, h in SUGGEST if re.search(pattern, f"{kind} {name}", re.I)]
    return "; ".join(dict.fromkeys(hints)) or "missing, malformed"


def _tests(repo: Path) -> dict:
    return config.load(repo).get("tests") or {}


def _states_expected(statement: str) -> bool:
    return bool(ARROW.search(statement)) or " | " in statement


def edges_declared(repo: Path, fid: str, text: str) -> tuple[bool, str]:
    if not _tests(repo).get("require_edges", True):
        return True, "edge cases are not required ([tests] require_edges)"
    interfaces = declared.section(text, "interfaces")
    interfaces = text if interfaces is None else interfaces
    edges = declared.definitions(repo, fid, "edges")
    vague = [i for i, s in edges.items() if not _states_expected(s)]
    if vague:
        return False, (f"{', '.join(vague)} state no expected result: write - EDGE-n: <input> → <expected result or "
                       "error> (or a table row | EDGE-n | <input> | <expected> |)")
    params = parameters(interfaces)
    prose = PROSE_CALL.search(CODE.sub(" ", interfaces))
    if prose and not params:
        return False, (f"write the interfaces' signatures as code (`{prose.group(0)}` with its parameter types) so "
                       "the harness can check that every parameter has an edge case")
    missing = [(f, p, k) for f, p, k in params if not any(_names(p, s) for s in edges.values())]
    if missing:
        listed = "; ".join(f"{f}({p}): try {_suggest(p, k)}" for f, p, k in missing[:6])
        return False, (f"happy path only — no edge case names {len(missing)} parameter(s): {listed}. Declare each "
                       "boundary and invalid input as - EDGE-n: <input> → <expected result or error> (a table row "
                       "| EDGE-n | … | works too)")
    if not params and HTTP.search(interfaces) and not edges:
        return False, ("the interfaces have endpoints and no edge case: declare boundary and invalid requests as "
                       "- EDGE-n: <request> → <expected status or error>")
    if not params:
        return True, "no parameters in the interfaces"
    return True, f"{len(edges)} edge case(s) name every parameter of the interfaces"


def _boundary(text: str) -> str | None:
    """The first sign of a service or database boundary that its own clause does not deny ("No database
    changes.", "never stored in the database"). A denial counts only in the 40 characters before the sign, in the
    same clause or table cell, and outside code (`Receipt | None`)."""
    for line in text.split("\n"):
        prose = CODE.sub(lambda m: " " * len(m.group(0)), line)  # code masked, positions kept
        for found in [*HTTP.finditer(line), *BOUNDARY.finditer(line)]:
            clause = re.split(r"[,;:.!?|—(]", prose[max(0, found.start() - 40):found.start()])[-1]
            if not NEGATED.search(clause):
                return found.group(0).strip()
    return None


def contract_tests_declared(repo: Path, fid: str, text: str) -> tuple[bool, str]:
    if not _tests(repo).get("require_contract_tests", True):
        return True, "contract tests are not required ([tests] require_contract_tests)"
    scope = "\n".join(part for name in ("interfaces", "compatibility") if (part := declared.section(text, name)))
    found = _boundary(scope or text)
    tests = declared.definitions(repo, fid, "contract")
    if found and not tests:
        return False, (f"the interfaces cross a service or database boundary ({found!r}): declare - CT-n: <boundary> "
                       "— <what must match> for each, tested against the real thing (schema validation, a pact, a "
                       "database with the migrations applied)")
    return True, f"{len(tests)} contract test(s) declared" if tests else "no service or database boundary"


def _unwritten(repo: Path, fid: str, kind: str) -> tuple[dict, list[str]]:
    ids = declared.definitions(repo, fid, kind)
    pattern = declared.ids_of(kind)
    written = testaudit.tagged(repo, fid, pattern)
    named = testaudit.tagged(repo, fid, pattern, asserted=False)
    problems = []
    for ident in ids:
        if ident in named and ident not in written:
            problems.append(f"{ident}: its test in {', '.join(sorted(set(named[ident])))} checks nothing yet: write it")
        elif ident not in written:
            problems.append(f"{ident}: no test the feature added or changed names it")
    return ids, problems


def edges_tested(repo: Path, fid: str) -> tuple[bool, str]:
    ids, problems = _unwritten(repo, fid, "edges")
    if problems:
        return False, "; ".join(problems)
    return True, f"{len(ids)} edge case(s) tested" if ids else "no edge cases declared"


def contracts_tested(repo: Path, fid: str) -> tuple[bool, str]:
    tests = _tests(repo)
    ids, problems = _unwritten(repo, fid, "contract")
    if not ids and tests.get("require_contract_tests", True):
        cfg, globs = config.load(repo), [str(g) for g in tests.get("boundary_globs") or []]
        touched = [p for s, p in changes.changed(repo, changes.base(repo, fid))
                   if any(glob_match(p, g) for g in globs) and not changes.is_test(cfg, p)]
        if touched:
            problems.append(f"the feature changes a service or database boundary ({', '.join(touched[:3])}): declare "
                            "- CT-n: … in the contract and test it against the real thing")
    if problems:
        return False, "; ".join(problems)
    return True, f"{len(ids)} contract test(s) written" if ids else "no contract tests declared"


def _readings(token: str, listed: bool) -> list[list[Decimal]]:
    """The ways a number in prose can be read, each a list of numbers that must all appear: 1,000 and 1.000
    are a thousand, 2,5 and 2.5 two and a half, 1 000 (no-break spaces) a thousand, and inside brackets
    ([1,2,3], (2,3)) comma-separated numbers are a list."""
    token = token.replace("_", "").replace("\u00a0", "").replace("\u202f", "")
    marks = [c for c in token if c in ".,"]
    readings = []
    if not marks:
        readings.append([token])
    elif "." in marks and "," in marks:
        decimal_mark = token.rstrip("0123456789")[-1]
        other = "," if decimal_mark == "." else "."
        readings.append([token.replace(other, "").replace(decimal_mark, ".")])   # 1,250.50 · 1.250,50
    elif listed and marks[0] == ",":
        readings.append([g for g in token.split(",") if g])                      # a list: [1,2,3]
    else:
        mark = marks[0]
        groups = token.split(mark)
        thousands = all(len(g) == 3 for g in groups[1:]) and 1 <= len(groups[0].lstrip("-")) <= 3 \
            and not groups[0].lstrip("-").startswith("0")
        if thousands:
            readings.append([token.replace(mark, "")])                           # 1,000 · 1.000 · 1.000.000
        elif len(groups) == 2:
            readings.append([token.replace(mark, ".")])                          # 2,5 · 2.5 · 0.125
    out = []
    for reading in readings:
        try:
            out.append([Decimal(n) for n in reading])
        except InvalidOperation:
            continue
    return out


def expected_values(example: str) -> tuple[list[str], list[list[list[Decimal]]]]:
    """The quoted strings, and the readings of each number, that an example expects: after its arrow
    (`input → expected`), or in the last cell of a table row."""
    strings, numbers = [], []
    for part in example.replace("−", "-").split(";"):
        pieces = ARROW.split(part)
        tail = pieces[-1] if len(pieces) > 1 else (part.rsplit(" | ", 1)[1] if " | " in part else None)
        if tail is None:
            continue
        strings += [next(g for g in m.groups() if g) for m in QUOTED.finditer(tail)]
        bare = QUOTED.sub(" ", tail)
        for m in SPEC_NUMBER.finditer(bare):
            listed = bare[:m.start()].rstrip()[-1:] in ("[", "(", "{", ",")
            if r := _readings(m.group(0), listed):
                numbers.append(r)
    return strings, numbers


def _stated(repo: Path, texts: list[tuple[str, int, int]]) -> tuple[str, set[Decimal]]:
    """The tests' own lines without comments (block comments too, read over the whole file so one opened above a
    test counts) and docstrings, and the numbers in them."""
    parts = []
    for path, start, own in texts:
        raw = (repo / path).read_text(encoding="utf-8", errors="replace")
        suffix = Path(path).suffix.lower()
        balanced = raw.count("/*") <= raw.count("*/")  # an unclosed one is a lexer slip: read the test alone
        lines = code_text(raw if balanced else "\n".join(raw.split("\n")[start - 1:own]), suffix,
                          strings=True).split("\n")
        own_lines = "\n".join(lines[start - 1:own] if balanced else lines)
        parts.append(own_lines if suffix == ".feature" else DOCSTRING.sub(" ", own_lines))  # Gherkin """: data
    body = "\n".join(parts)
    found = set()
    for n in CODE_NUMBER.findall(body):
        try:
            found.add(Decimal(re.sub(r"[_lLfFdDmMuU]", "", re.sub(r"_?[iuf](?:8|16|32|64|128|size)$", "", n))))
        except InvalidOperation:
            continue
    return body, found


def acceptance_examples_tested(repo: Path, fid: str) -> tuple[bool, str]:
    if not _tests(repo).get("require_example_values", True):
        return True, "example values are not required ([tests] require_example_values)"
    texts = testaudit.tagged_texts(repo, fid, declared.ids_of("acceptance"))
    problems, checked, unread = [], 0, []
    for ident, example in declared.examples(repo, fid).items():
        strings, numbers = expected_values(example)
        if not (strings or numbers):
            unread.append(ident)
            continue
        if ident not in texts:
            continue  # an untested AC is tests_added_for_each_ac's to report
        checked += 1
        body, seen = _stated(repo, texts[ident])
        missing = [repr(s) for s in strings if s not in body]
        missing += [str(r[0][0]) for r in numbers if not any(set(reading) <= seen for reading in r)]
        if missing:
            problems.append(f"{ident}: its test never states the example's expected {', '.join(missing)} "
                            f"(example: {example})")
    note = f"; not checked, no `→ expected` in the example: {', '.join(unread)}" if unread else ""
    if problems:
        return False, "; ".join(problems) + " — write the ticket's example into the test, not a value that passes"
    return True, (f"{checked} acceptance test(s) state their example's expected values" if checked
                  else "no example with expected values to check") + note
