"""Mutation testing on what the feature changed (design: docs/superpowers/specs/2026-12-02-proof-over-claims-design.md §E5).

Tests that pass are not yet tests that catch mistakes. Each mutant makes one small wrong change to a line the
feature added or changed — a flipped comparison, a swapped operator, an off-by-one literal, a negated
condition, a Python return replaced by `return None` — and the suites run against it in place. A mutant the
tests notice is killed; one they do not survives; one that does not even build is not viable (left out of
the score); one whose run is blocked by the environment leaves the result undecided. The score
(killed / killed + survived) is signed evidence. A person may accept a survivor that cannot be told apart
from the original (an equivalent mutant) with a reason, or accept that changed code offers nothing to mutate.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import os
import re
import shlex
from pathlib import Path

from . import changes, config, evidence, inplace
from .judge import ledger
from .util import git_out, worktree_digest

MIN_TIMEOUT = 30  # seconds a mutant may run at least; a hanging mutant counts as killed
NO_MUTANTS = "no-mutants@feature"
HASH = {".py", ".rb", ".feature"}
WORD_LOGIC = {".py", ".rb"}
SWAP = {"===": "!==", "!==": "===", "==": "!=", "!=": "==", "<=": "<", ">=": ">", "<": "<=", ">": ">=",
        "&&": "||", "||": "&&", "+": "-", "-": "+", "*": "/", "/": "*", "%": "*", "and": "or", "or": "and",
        "true": "false", "false": "true", "True": "False", "False": "True"}
OPERATOR = re.compile(r"(?<= )(===|!==|==|!=|<=|>=|<|>|&&|\|\||\+|-|\*|/|%)(?= )")
WORDS = re.compile(r"(?<= )(and|or)(?= )")
BOOLEAN = re.compile(r"\b(true|false|True|False)\b")
INTEGER = re.compile(r"(?<![\w.])(\d+)(?![\w.])")
CONDITION = re.compile(r"^(\s*)(if|elif|while)\s+(.+?)\s*:\s*$")
RETURN = re.compile(r"^(\s*)return\s+(?!None\s*$)(\S.*?)\s*$")
DECLARATION = re.compile(r"^\s*(?:import|export|from|package|use|using|require|include|#include|class|module|"
                         r"interface|extends)\b")
NONVIABLE = re.compile(r"\bSyntaxError\b|\bIndentationError\b|\bTabError\b|\berror TS\d+|COMPILATION ERROR|"
                       r"compilation failed|cannot find symbol|error\[E\d+\]|\bsyntax error\b|Unexpected token|"
                       r"incompatible types|does not compile|could not compile", re.I)


def _spans(text: str, suffix: str, strings: bool = False, blocks: bool = True) -> dict[int, list[tuple[int, int]]]:
    """Per line, the column ranges that are code: outside comments (block comments only when `blocks`), and
    outside strings unless `strings` (a small lexer, enough to keep mutants out of text and to read tests
    without their comments)."""
    hash_comments, spans, state = suffix in HASH, {}, None
    for number, line in enumerate(text.split("\n"), 1):
        kept = state is None or (strings and state[0] == "str")
        out, i, start, size = [], 0, (0 if kept else None), len(line)
        while i < size:
            if state is None:
                if (hash_comments and line[i] == "#") or (not hash_comments and line.startswith("//", i)):
                    break
                opener = None
                if blocks and not hash_comments and line.startswith("/*", i):
                    opener = ("block", "*/")
                elif hash_comments and line.startswith(('"""', "'''"), i):
                    opener = ("str", line[i:i + 3])
                elif line[i] in "'\"" or (not hash_comments and line[i] == "`"):
                    opener = ("str", line[i])
                if opener:
                    if not (strings and opener[0] == "str"):
                        if start is not None and i > start:
                            out.append((start, i))
                        start = None
                    state = opener
                    i += len(opener[1]) if opener[0] == "str" else 2
                    continue
                i += 1
            elif state[0] == "str" and line[i] == "\\":
                i += 2
            elif line.startswith(state[1], i):
                i += len(state[1])
                state, start = None, (i if start is None else start)
            else:
                i += 1
        if start is not None and start < i:
            out.append((start, min(i, size)))
        if state and state[0] == "str" and state[1] in ("'", '"'):
            state = None  # an unclosed short string ends with its line (Rust lifetimes, C chars)
        spans[number] = out
    return spans


def code_text(text: str, suffix: str, strings: bool = False, blocks: bool = True) -> str:
    """The text without its comments (block comments only when `blocks`; strings too unless `strings`), line
    for line."""
    spans = _spans(text, suffix.lower(), strings, blocks)
    return "\n".join("".join(line[a:b] for a, b in spans[n]) for n, line in enumerate(text.split("\n"), 1))


def _inside(col: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(a <= col and end <= b for a, b in spans)


def mutants_of(path: str, text: str, lines: set[int] | None) -> list[dict]:
    suffix = Path(path).suffix.lower()
    spans = _spans(text, suffix)
    found = []
    for number, line in enumerate(text.split("\n"), 1):
        if lines is not None and number not in lines or not spans.get(number) or DECLARATION.match(line):
            continue
        code = spans[number]
        patterns = [OPERATOR, BOOLEAN, INTEGER] + ([WORDS] if suffix in WORD_LOGIC else [])
        for pattern in patterns:
            for match in pattern.finditer(line):
                token, col, end = match.group(1), match.start(1), match.end(1)
                if not _inside(col, end, code):
                    continue
                if pattern is BOOLEAN and (token in ("True", "False")) != (suffix == ".py"):
                    continue
                if pattern is OPERATOR and token in ("+", "-") and (line[:col].rstrip()[-1:] in "\"'`"
                                                                    or line[end:].lstrip()[:1] in "\"'`"):
                    continue  # "a" + b: in typed languages the mutant would not even build
                after = str(int(token) + 1 if token != "1" else 0) if pattern is INTEGER else SWAP[token]
                found.append(_mutant(path, number, col, token, after, line[:col] + after + line[end:]))
        if suffix == ".py":
            condition = CONDITION.match(line)
            if condition and _inside(len(condition.group(1)), len(line.rstrip()), code):
                indent, keyword, test = condition.groups()
                found.append(_mutant(path, number, len(indent), line.strip(), f"{keyword} not ({test}):",
                                     f"{indent}{keyword} not ({test}):", slug="negate"))
            returned = RETURN.match(line)
            if returned and _inside(len(returned.group(1)), len(line.rstrip()), code):
                found.append(_mutant(path, number, len(returned.group(1)), line.strip(), "return None",
                                     f"{returned.group(1)}return None", slug="return-none"))
    return found


def _mutant(path: str, line: int, col: int, before: str, after: str, text: str, slug: str | None = None) -> dict:
    return {"id": f"{path}:{line}:{col + 1}:{slug or f'{before}>{after}'}", "file": path, "line": line,
            "before": before, "after": after, "text": text}


def sample(candidates: list[dict], limit: int, seed: str = "") -> list[dict]:
    """Up to `limit` mutants, spread across files and lines. The seed (the code's digest) changes the choice
    whenever the code changes, so tests cannot be written for a known sample."""
    by_file: dict[str, list[dict]] = {}
    for c in candidates:
        by_file.setdefault(c["file"], []).append(c)
    queues = [sorted(group, key=lambda c: hashlib.sha256((seed + c["id"]).encode()).hexdigest())
              for _, group in sorted(by_file.items())]
    chosen = []
    while len(chosen) < limit and any(queues):
        for queue in queues:
            if queue and len(chosen) < limit:
                chosen.append(queue.pop(0))
    return chosen


def _status(outcome: str, tail: str) -> str:
    if outcome == "pass":
        return "survived"
    if outcome == "fail":
        return "nonviable" if NONVIABLE.search(tail) else "killed"
    return "error"


def _tool(tests: dict) -> dict | None:
    """A project's own mutation command, or None for the built-in mutator. The built-in one is the default on
    purpose: the harness picks the mutants and reads only exit codes, while a native tool's report also prints
    what the agent controls (test names, file names, opt-out comments)."""
    if not tests.get("mutation_command"):
        return None
    return {"name": "command", "command": tests["mutation_command"],
            "pattern": tests.get("mutation_score_pattern") or "", "scale": tests.get("mutation_score_scale", "percent")}


def _measure(output: str, tool: dict) -> tuple[float | None, int | None, int | None]:
    """(score, killed, survived) from the tool's own output: one pattern holding either a `score` group or
    `killed` and `survived` groups, taken from its first match (or its last, `pick = "last"`, for tools that
    print progress lines first)."""
    try:
        pattern = re.compile(str(tool.get("pattern") or ""))
    except re.error as exc:
        raise ValueError(f"mutation tool {tool.get('name')}: pattern is not a valid regular expression: {exc}") from exc
    groups = set(pattern.groupindex)
    if "score" not in groups and not {"killed", "survived"} <= groups:
        raise ValueError(f"mutation tool {tool.get('name')}: pattern needs (?P<score>…) or (?P<killed>…) and "
                         "(?P<survived>…)")
    found = list(pattern.finditer(output))
    if not found:
        return None, None, None
    match = found[-1] if str(tool.get("pick", "first")) == "last" else found[0]
    if "score" in groups and match.group("score") is not None:
        value = float(match.group("score")) / (100 if str(tool.get("scale", "percent")) == "percent" else 1)
        return round(value, 4), None, None
    killed, survived = match.group("killed"), match.group("survived")
    if killed is None and survived is None:
        return None, None, None
    k, s = int(killed or 0), int(survived or 0)
    return (round(k / (k + s), 4) if k + s else None), k, s


def _diff(repo: Path, since: str, files: list[str]) -> str:
    """The feature's diff of its production files, new (untracked) ones included."""
    text = git_out(repo, "diff", since, "--", *files) or "" if files else ""
    tracked = set((git_out(repo, "ls-files", "--", *files) or "").split("\n")) if files else set()
    for path in (f for f in files if f not in tracked):
        text += git_out(repo, "diff", "--no-index", "--", "/dev/null", path, codes=(0, 1)) or ""
    return text


def _native(repo: Path, fid: str, cfg: dict, tool: dict, files: list[str], since: str) -> dict:
    from .verify import _execute
    logs = evidence.folder(repo, fid, "mutation") / "logs" / _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    logs.mkdir(parents=True, exist_ok=True)
    diff = logs / "feature.diff"
    diff.write_text(_diff(repo, since, files))
    command = str(tool["command"]).replace("{files}", ",".join(shlex.quote(f) for f in files)) \
        .replace("{diff}", shlex.quote(str(diff)))
    log = logs / "native.log"
    with inplace.session(repo):  # the tool mutates the tree too: nothing else may run meanwhile
        _, rc = _execute(command, repo, dict(os.environ), int(cfg.get("verify", {}).get("timeout_seconds", 3600)), log)
    if rc in (124, 126, 127):
        raise ValueError(f"the mutation tool did not run to the end (exit {rc}: timed out, not installed or not "
                         f"executable): see {log}")
    output = log.read_text(errors="replace").removeprefix(f"$ {command}\n")  # its own words, not our command line
    value, killed, survived = _measure(output, tool)
    if value is None:
        raise ValueError(f"the mutation tool ran (exit {rc}) but its output held no score: see {log}")
    record = {"native": command, "tool": tool.get("name"), "exit": rc, "score": value, "results": [],
              "survived": [], "killed": killed, "survivors": survived, "code_files": files,
              "logs": str(logs.relative_to(repo))}
    evidence.write(repo, fid, "mutation", record)
    return record


def run(repo: Path, fid: str) -> dict:
    cfg = config.load(repo)
    tests = cfg.get("tests") or {}
    since = changes.base(repo, fid)
    files = [p for s, p in changes.changed(repo, since)
             if s != "D" and changes.is_code(p) and not changes.is_test(cfg, p) and changes.regular(repo, p)]
    tool = _tool(tests)
    if tool:
        return _native(repo, fid, cfg, tool, files, since)
    candidates = []
    for path in files:
        text = (repo / path).read_text(errors="replace")
        candidates += mutants_of(path, text, changes.added_lines(repo, since, path))
    chosen = sample(candidates, int(tests.get("mutation_max_mutants", 15)), seed=worktree_digest(repo))
    logs = evidence.folder(repo, fid, "mutation") / "logs" / _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    record = {"code_files": files, "candidates": len(candidates), "results": [], "survived": [], "killed": 0,
              "score": None, "logs": str(logs.relative_to(repo)), "notes": []}
    if not chosen:
        record["note"] = "nothing to mutate in the changed production code" if files else "no production code changed"
        evidence.write(repo, fid, "mutation", record)
        return record
    suites = changes.suites(cfg)
    if not suites:
        raise ValueError("no verify suite with a command: configure [verify] suites and commands first")
    with inplace.session(repo) as notes:
        record["notes"] += notes
        clean, seconds, _ = changes.run_suites(repo, cfg, suites, logs / "clean")
        if clean != "pass":
            raise ValueError(f"the suites must pass before mutation testing ({clean}): see {logs / 'clean'}")
        limit = max(MIN_TIMEOUT, float(tests.get("mutation_timeout_factor", 3)) * seconds)
        for n, mutant in enumerate(chosen, 1):
            original = (repo / mutant["file"]).read_bytes().decode("utf-8", "surrogateescape").split("\n")
            mutated = original[:mutant["line"] - 1] + [mutant["text"]] + original[mutant["line"]:]
            with inplace.swapped(repo, {mutant["file"]: "\n".join(mutated).encode("utf-8", "surrogateescape")}) \
                    as swap_notes:
                outcome, _, tail = changes.run_suites(repo, cfg, suites, logs / f"mutant-{n}", timeout=limit)
            record["notes"] += swap_notes
            record["results"].append({k: mutant[k] for k in ("id", "file", "line", "before", "after")}
                                     | {"status": _status(outcome, tail)})
    record["killed"] = sum(1 for r in record["results"] if r["status"] == "killed")
    record["survived"] = [r for r in record["results"] if r["status"] == "survived"]
    record["errors"] = sum(1 for r in record["results"] if r["status"] == "error")
    record["nonviable"] = sum(1 for r in record["results"] if r["status"] == "nonviable")
    record["score"] = score(record, {})
    evidence.write(repo, fid, "mutation", record)
    return record


def score(record: dict, accepted: dict) -> float | None:
    """Killed / (killed + survivors not accepted as equivalent); None when nothing was decided."""
    if record.get("native"):
        return record.get("score")
    survivors = [s for s in record.get("survived", []) if s["id"] not in accepted]
    decided = int(record.get("killed") or 0) + len(survivors)
    return round(int(record.get("killed") or 0) / decided, 4) if decided else None


def accept(repo: Path, fid: str, ids: list[str], reason: str) -> None:
    """Accept survivors of the latest (current) run as equivalent mutants — or, for changed code that offers
    nothing to mutate, `no-mutants@feature` — by id, with a reason."""
    if not reason.strip():
        raise ValueError("say why the mutant cannot be told apart from the original: --reason …")
    record, why = evidence.latest(repo, fid, "mutation")
    if record is None or why:
        raise ValueError(f"run ahk tests mutate {fid} first ({why})")
    allowed = {s["id"] for s in record.get("survived", [])}
    if record.get("code_files") and not record.get("results"):
        allowed.add(NO_MUTANTS)
    unknown = [i for i in ids if i not in allowed]
    if unknown or not ids:
        raise ValueError(f"not a surviving mutant of the latest run: {', '.join(unknown) or '(none given)'}")
    evidence.accept(repo, fid, "mutation", ids, reason)
    ledger.record(repo, feature=fid, stage="verification", kind="decision", task="accept mutants",
                  candidates=list(ids), human={"choice": "accept", "reason": reason[:300]})


def verdict(repo: Path, fid: str) -> tuple[bool, str]:
    record, why = evidence.latest(repo, fid, "mutation")
    if record is None:
        return False, f"{why}: run ahk tests mutate {fid}"
    if why:
        return False, f"{why} (ahk tests mutate {fid})"
    accepted = evidence.accepted(repo, fid, "mutation")
    if record.get("errors"):
        return False, (f"could not run {record['errors']} mutant(s): the environment blocked the suites — fix it "
                       f"and run ahk tests mutate {fid} again (see {record.get('logs')})")
    if not record.get("native") and not record.get("results"):
        if not record.get("code_files"):
            return True, record.get("note") or "no production code changed"
        if NO_MUTANTS in accepted:
            return True, "nothing to mutate in the changed code (accepted)"
        return False, (f"the changed code offers nothing to mutate, so nothing shows the tests catch mistakes: "
                       f"add a check worth mutating, or a person accepts it (ahk tests mutate {fid} --accept "
                       f"{NO_MUTANTS} --reason …)")
    minimum = float((config.load(repo).get("tests") or {}).get("mutation_min_score", 0.6))
    value = score(record, accepted)
    if value is None:
        return False, (f"no mutant was decided ({record.get('nonviable', 0)} did not build): "
                       f"run ahk tests mutate {fid} again or accept {NO_MUTANTS}")
    open_ = [s for s in record.get("survived", []) if s["id"] not in accepted]
    if value < minimum:
        listed = "; ".join(f"{s['id']} ({s['before']} → {s['after']})" for s in open_[:5])
        return False, (f"mutation score {value:.2f} < {minimum}: {len(open_)} mutant(s) survived — add tests that "
                       f"catch them, or accept equivalent ones (ahk tests mutate {fid} --accept <id> --reason …): {listed}")
    return True, f"mutation score {value:.2f} ≥ {minimum}" + (f" ({len(open_)} survived)" if open_ else "")
