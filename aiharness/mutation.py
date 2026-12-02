"""Mutation testing on what the feature changed (design: docs/superpowers/specs/2026-12-02-proof-over-claims-design.md §E5).

Tests that pass are not yet tests that catch mistakes. Each mutant makes one small wrong change to a line the
feature added or changed — a flipped comparison, a swapped operator, an off-by-one literal, a negated
condition — and the suites run against it in place. A mutant the tests notice is killed; one they do not
survives. The score (killed / decided) is signed evidence; a person may accept a survivor that cannot be told
apart from the original (an equivalent mutant) with a reason.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import os
import re
from pathlib import Path

from . import changes, config, evidence, inplace
from .judge import ledger

MIN_TIMEOUT = 30  # seconds a mutant may run at least; a hanging mutant counts as killed
HASH = {".py", ".rb"}
WORD_LOGIC = {".py", ".rb"}
SWAP = {"===": "!==", "!==": "===", "==": "!=", "!=": "==", "<=": "<", ">=": ">", "<": "<=", ">": ">=",
        "&&": "||", "||": "&&", "+": "-", "-": "+", "*": "/", "/": "*", "%": "*", "and": "or", "or": "and",
        "true": "false", "false": "true", "True": "False", "False": "True"}
OPERATOR = re.compile(r"(?<= )(===|!==|==|!=|<=|>=|<|>|&&|\|\||\+|-|\*|/|%)(?= )")
WORDS = re.compile(r"(?<= )(and|or)(?= )")
BOOLEAN = re.compile(r"\b(true|false|True|False)\b")
INTEGER = re.compile(r"(?<![\w.])(\d+)(?![\w.])")
CONDITION = re.compile(r"^(\s*)(if|elif|while)\s+(.+?)\s*:\s*$")


def _spans(text: str, suffix: str) -> dict[int, list[tuple[int, int]]]:
    """Per line, the column ranges that are code: outside strings and comments (a small lexer, enough to keep
    mutants out of text)."""
    hash_comments, spans, state = suffix in HASH, {}, None
    for number, line in enumerate(text.split("\n"), 1):
        out, i, start, size = [], 0, (0 if state is None else None), len(line)
        while i < size:
            if state is None:
                if (hash_comments and line[i] == "#") or (not hash_comments and line.startswith("//", i)):
                    break
                opener = None
                if not hash_comments and line.startswith("/*", i):
                    opener = ("block", "*/")
                elif hash_comments and line.startswith(('"""', "'''"), i):
                    opener = ("str", line[i:i + 3])
                elif line[i] in "'\"" or (not hash_comments and line[i] == "`"):
                    opener = ("str", line[i])
                if opener:
                    if start is not None and i > start:
                        out.append((start, i))
                    start, state = None, opener
                    i += len(opener[1]) if opener[0] == "str" else 2
                    continue
                i += 1
            elif state[0] == "str" and line[i] == "\\":
                i += 2
            elif line.startswith(state[1], i):
                i += len(state[1])
                state, start = None, i + 0
            else:
                i += 1
        if state is None and start is not None and start < i:
            out.append((start, i if i <= size else size))
        if state and state[0] == "str" and state[1] in ("'", '"'):
            state = None  # an unclosed short string ends with its line (Rust lifetimes, C chars)
        spans[number] = out
    return spans


def _inside(col: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(a <= col and end <= b for a, b in spans)


def mutants_of(path: str, text: str, lines: set[int] | None) -> list[dict]:
    suffix = Path(path).suffix.lower()
    spans = _spans(text, suffix)
    found = []
    for number, line in enumerate(text.split("\n"), 1):
        if lines is not None and number not in lines or not spans.get(number):
            continue
        code = spans[number]
        patterns = [OPERATOR, BOOLEAN, INTEGER] + ([WORDS] if suffix in WORD_LOGIC else [])
        for pattern in patterns:
            for match in pattern.finditer(line):
                token, col = match.group(1), match.start(1)
                if not _inside(col, match.end(1), code):
                    continue
                if pattern is BOOLEAN and (token in ("True", "False")) != (suffix == ".py"):
                    continue
                after = str(int(token) + 1 if token not in ("1",) else 0) if pattern is INTEGER else SWAP[token]
                found.append(_mutant(path, number, col, token, after, line[:col] + after + line[match.end(1):]))
        condition = CONDITION.match(line) if suffix == ".py" else None
        if condition and _inside(len(condition.group(1)), len(line.rstrip()), code):
            indent, keyword, test = condition.groups()
            before = line.strip()
            found.append(_mutant(path, number, len(indent), before, f"{keyword} not ({test}):",
                                 f"{indent}{keyword} not ({test}):", slug="negate"))
    return found


def _mutant(path: str, line: int, col: int, before: str, after: str, text: str, slug: str | None = None) -> dict:
    return {"id": f"{path}:{line}:{col + 1}:{slug or f'{before}>{after}'}", "file": path, "line": line,
            "before": before, "after": after, "text": text}


def sample(candidates: list[dict], limit: int) -> list[dict]:
    """Up to `limit` mutants, spread across files and lines, the same choice every time."""
    by_file: dict[str, list[dict]] = {}
    for c in candidates:
        by_file.setdefault(c["file"], []).append(c)
    queues = [sorted(group, key=lambda c: hashlib.sha256(c["id"].encode()).hexdigest())
              for _, group in sorted(by_file.items())]
    chosen = []
    while len(chosen) < limit and any(queues):
        for queue in queues:
            if queue and len(chosen) < limit:
                chosen.append(queue.pop(0))
    return chosen


def _native(repo: Path, fid: str, cfg: dict, tests: dict) -> dict:
    from .verify import _execute
    logs = evidence.folder(repo, fid, "mutation") / "logs" / _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    logs.mkdir(parents=True, exist_ok=True)
    tail, rc = _execute(tests["mutation_command"], repo, dict(os.environ),
                        int(cfg.get("verify", {}).get("timeout_seconds", 3600)), logs / "native.log")
    found = re.search(str(tests.get("mutation_score_pattern") or ""), tail) if tests.get("mutation_score_pattern") else None
    if not found or "score" not in found.groupdict():
        raise ValueError(f"mutation_command ran (exit {rc}) but mutation_score_pattern found no score: see {logs}")
    score = float(found.group("score"))
    record = {"native": tests["mutation_command"], "exit": rc, "score": round(score / 100 if score > 1 else score, 4),
              "results": [], "survived": [], "killed": None, "logs": str(logs.relative_to(repo))}
    evidence.write(repo, fid, "mutation", record)
    return record


def run(repo: Path, fid: str) -> dict:
    cfg = config.load(repo)
    tests = cfg.get("tests") or {}
    if tests.get("mutation_command"):
        return _native(repo, fid, cfg, tests)
    since = changes.base(repo, fid)
    files = [p for s, p in changes.changed(repo, since)
             if s != "D" and changes.is_code(p) and not changes.is_test(cfg, p) and (repo / p).is_file()]
    candidates = []
    for path in files:
        text = (repo / path).read_text(errors="replace")
        candidates += mutants_of(path, text, changes.added_lines(repo, since, path))
    chosen = sample(candidates, int(tests.get("mutation_max_mutants", 15)))
    logs = evidence.folder(repo, fid, "mutation") / "logs" / _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    record = {"candidates": len(candidates), "results": [], "survived": [], "killed": 0, "score": None,
              "logs": str(logs.relative_to(repo))}
    if not chosen:
        record["note"] = "nothing to mutate in the changed production code"
        evidence.write(repo, fid, "mutation", record)
        return record
    suites = changes.suites(cfg)
    if not suites:
        raise ValueError("no verify suite with a command: configure [verify] suites and commands first")
    clean, seconds = changes.run_suites(repo, cfg, suites, logs / "clean")
    if clean != "pass":
        raise ValueError(f"the suites must pass before mutation testing ({clean}): see {logs / 'clean'}")
    limit = max(MIN_TIMEOUT, float(tests.get("mutation_timeout_factor", 3)) * seconds)
    for n, mutant in enumerate(chosen, 1):
        original = (repo / mutant["file"]).read_text(errors="replace").split("\n")
        mutated = original[:mutant["line"] - 1] + [mutant["text"]] + original[mutant["line"]:]
        with inplace.swapped(repo, {mutant["file"]: "\n".join(mutated).encode()}):
            outcome, _ = changes.run_suites(repo, cfg, suites, logs / f"mutant-{n}", timeout=limit)
        status = {"fail": "killed", "pass": "survived"}.get(outcome, "error")
        record["results"].append({k: mutant[k] for k in ("id", "file", "line", "before", "after")} | {"status": status})
    record["killed"] = sum(1 for r in record["results"] if r["status"] == "killed")
    record["survived"] = [r for r in record["results"] if r["status"] == "survived"]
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
    """Accept survivors of the latest (current) run as equivalent mutants, by id, with a reason."""
    if not reason.strip():
        raise ValueError("say why the mutant cannot be told apart from the original: --reason …")
    record, why = evidence.latest(repo, fid, "mutation")
    if record is None or why:
        raise ValueError(f"run ahk tests mutate {fid} first ({why})")
    survivors = {s["id"] for s in record.get("survived", [])}
    unknown = [i for i in ids if i not in survivors]
    if unknown or not ids:
        raise ValueError(f"not a surviving mutant of the latest run: {', '.join(unknown) or '(none given)'}")
    evidence.accept(repo, fid, "mutation", ids, reason)
    ledger.record(repo, feature=fid, stage="verification", kind="decision", task="accept equivalent mutants",
                  candidates=list(ids), human={"choice": "accept", "reason": reason[:300]})


def verdict(repo: Path, fid: str) -> tuple[bool, str]:
    record, why = evidence.latest(repo, fid, "mutation")
    if record is None:
        return False, f"{why}: run ahk tests mutate {fid}"
    if why:
        return False, f"{why} (ahk tests mutate {fid})"
    minimum = float((config.load(repo).get("tests") or {}).get("mutation_min_score", 0.6))
    accepted = evidence.accepted(repo, fid, "mutation")
    value = score(record, accepted)
    if value is None:
        return True, record.get("note") or "nothing to mutate: no mutant was decided"
    open_ = [s for s in record.get("survived", []) if s["id"] not in accepted]
    if value < minimum:
        listed = "; ".join(f"{s['id']} ({s['before']} → {s['after']})" for s in open_[:5])
        return False, (f"mutation score {value:.2f} < {minimum}: {len(open_)} mutant(s) survived — add tests that "
                       f"catch them, or accept equivalent ones (ahk tests mutate {fid} --accept <id> --reason …): {listed}")
    return True, f"mutation score {value:.2f} ≥ {minimum}" + (f" ({len(open_)} survived)" if open_ else "")
