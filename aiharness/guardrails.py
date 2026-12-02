"""Guardrails, L4 of the promotion ladder (design §4.3): machine-checked rules with fixtures, run by verify.

Active rules live in .harness/guardrails/<id>.toml (protected: people adopt them); drafts in _proposed/,
retired rules in _retired/. Engines: `regex` (built in; fixtures required) and `command` (exit 0 clean,
1 violations, anything else blocked). A line holding `harness-ignore: <id>` is skipped and counted.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import signal
import subprocess
import time
import tomllib
from collections import Counter
from pathlib import Path

from . import events, feedback
from .util import SAFE_ID, glob_match, read_json, repo_files, safe_id, sha256_text

IGNORE = "harness-ignore:"
FILE_MAX = 5_000_000          # bytes read per scanned file (larger files are scanned up to here, and logged)
LINE_MAX = 4_000              # characters of a line given to the regex (bounds backtracking on minified code)
COMMAND_TIMEOUT = 900         # seconds for a command-engine rule
QUIET_RUNS = 10               # never fired in this many runs …
QUIET_DAYS = 90               # … and adopted this long ago → retirement candidate
NOISY_SUPPRESSIONS = 3        # suppressed this often → retirement candidate
TEMPLATE = '''id = "{id}"
description = {description}
source = {source}
engine = "regex"                         # regex (built in) | command
paths = ["src/**"]                       # globs relative to the repository
pattern = 'TODO: a regex; every match is a violation'

[fixtures]                               # the rule must catch every `bad` line and none of the `good` ones
bad = ["TODO: code the rule must catch"]
good = ["TODO: code the rule must accept"]
'''


class GuardrailError(Exception):
    pass


def root(repo: Path) -> Path:
    return repo / ".harness" / "guardrails"


def load_rule(path: Path) -> dict:
    try:
        rule = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise GuardrailError(f"{path.name}: {exc}") from exc
    rid = rule.get("id")
    if not isinstance(rid, str) or not SAFE_ID.fullmatch(rid):
        raise GuardrailError(f"{path.name}: id must be letters, digits, . _ -")
    engine = rule.get("engine", "regex")
    if engine == "regex":
        try:
            rule["_regex"] = re.compile(str(rule.get("pattern", "")))
        except re.error as exc:
            raise GuardrailError(f"{rid}: pattern does not compile: {exc}") from exc
        if not isinstance(rule.get("paths"), list) or not rule["paths"]:
            raise GuardrailError(f"{rid}: paths must list the globs the rule scans")
    elif engine == "command":
        if not isinstance(rule.get("command"), str) or not rule["command"].strip():
            raise GuardrailError(f"{rid}: a command rule needs `command`")
    else:
        raise GuardrailError(f"{rid}: engine must be regex or command")
    return {**rule, "_path": path}


def _rule_files(repo: Path) -> list[Path]:
    """Active rule files: not drafts (`_proposed/`), not underscore names (unprotected by design)."""
    base = root(repo)
    return [p for p in sorted(base.glob("*.toml")) if not p.name.startswith("_")] if base.is_dir() else []


def _load_active(repo: Path) -> tuple[list[dict], list[str]]:
    rules, broken = [], []
    for path in _rule_files(repo):
        try:
            rule = load_rule(path)
        except GuardrailError as exc:
            broken.append(str(exc))
            continue
        if rule["id"] != path.stem:
            broken.append(f"{path.name}: id {rule['id']!r} must match the file name")
            continue
        rules.append(rule)
    return rules, broken


def active(repo: Path) -> list[dict]:
    return _load_active(repo)[0]


def broken(repo: Path) -> list[str]:
    """Rule files that cannot run (unparsable, invalid, or an id that does not match the file name)."""
    return _load_active(repo)[1]


def fixture_errors(rule: dict) -> list[str]:
    if rule.get("engine", "regex") != "regex":
        return []
    fixtures = rule.get("fixtures", {})
    bad, good = fixtures.get("bad", []), fixtures.get("good", [])
    errors = [] if bad and good else [f"{rule['id']}: fixtures need at least one bad and one good example"]
    errors += [f"{rule['id']}: bad fixture not caught: {b!r}" for b in bad if not rule["_regex"].search(b)]
    errors += [f"{rule['id']}: good fixture flagged: {g!r}" for g in good if rule["_regex"].search(g)]
    return errors


def fingerprint(path: str, line: str, occurrence: int = 1) -> str:
    """Stable across moves within a file (the path and the line's text, not its number); the occurrence keeps
    a baselined line from accepting later copies of itself."""
    return f"{path}:{sha256_text(line.strip())[:12]}:{occurrence}"


def _baseline_path(rule: dict) -> Path:
    return rule["_path"].with_suffix(".baseline")


def _baseline(rule: dict) -> set[str]:
    path = _baseline_path(rule)
    lines = path.read_text().split() if path.is_file() else []
    return set(rule.get("baseline", [])) | set(lines)


def _regex_scan(repo: Path, rule: dict) -> dict:
    baseline = _baseline(rule)
    marker = re.compile(rf"{re.escape(IGNORE)}\s*{re.escape(rule['id'])}(?![\w.-])")
    violations, suppressed, truncated = [], 0, []
    for rel in repo_files(repo):
        if rel.startswith(".harness/") or not any(glob_match(rel, g) for g in rule["paths"]):
            continue
        try:
            with (repo / rel).open("rb") as handle:
                raw = handle.read(FILE_MAX + 1)
        except OSError:
            continue
        if len(raw) > FILE_MAX:
            truncated.append(rel)
        seen: Counter = Counter()
        for number, line in enumerate(raw[:FILE_MAX].decode("utf-8", errors="ignore").split("\n"), 1):
            line = line.rstrip("\r")
            if not rule["_regex"].search(line[:LINE_MAX]):
                continue
            if marker.search(line):
                suppressed += 1
                continue
            seen[line.strip()] += 1
            print_ = fingerprint(rel, line, seen[line.strip()])
            if print_ not in baseline:
                violations.append({"path": rel, "line": number, "excerpt": line.strip()[:160], "fingerprint": print_})
    return {"violations": violations, "suppressed": suppressed, "blocked": None, "truncated": truncated}


def _command_scan(repo: Path, rule: dict) -> dict:
    proc = subprocess.Popen(rule["command"], shell=True, cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=COMMAND_TIMEOUT)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)  # the whole group: a shell's children must not outlive it
        proc.communicate()
        return {"violations": [], "suppressed": 0, "blocked": f"timed out after {COMMAND_TIMEOUT}s"}
    tail = (out or "").strip()[-2000:]
    if proc.returncode == 0:
        return {"violations": [], "suppressed": 0, "blocked": None}
    if proc.returncode == 1:
        return {"violations": [{"path": "-", "line": 0, "excerpt": tail, "fingerprint": ""}], "suppressed": 0,
                "blocked": None}
    return {"violations": [], "suppressed": 0, "blocked": f"exit {proc.returncode}: {tail[-300:]}"}


def scan(repo: Path, rule: dict) -> dict:
    return _command_scan(repo, rule) if rule.get("engine") == "command" else _regex_scan(repo, rule)


def _result(repo: Path, rule: dict) -> dict:
    errors = fixture_errors(rule)
    found = scan(repo, rule) if not errors else {"violations": [], "suppressed": 0, "blocked": None}
    outcome = "fail" if errors or found["violations"] else ("blocked" if found["blocked"] else "pass")
    return {"id": rule["id"], "outcome": outcome, "fixtures": errors, **found}


def check(repo: Path, rid: str | None = None) -> list[dict]:
    rules = [r for r in active(repo) if rid in (None, r["id"])]
    if rid and not rules:
        raise GuardrailError(f"no active guardrail {rid} in {root(repo)}")
    return [_result(repo, r) for r in rules]


def run_suite(repo: Path, rundir: Path) -> dict | None:
    """The `guardrails` verify suite; None when no rule file exists. A broken file fails the suite without
    hiding the other rules' results."""
    rules, bad = _load_active(repo)
    if not rules and not bad:
        return None
    started = time.time()
    results = [_result(repo, r) for r in rules]
    lines = [f"broken rule file: {b}" for b in bad]
    for r in results:
        lines += [f"{r['id']}: {e}" for e in r["fixtures"]]
        lines += [f"{r['id']}: {v['path']}:{v['line']}: {v['excerpt']}" for v in r["violations"]]
        lines += [f"{r['id']}: blocked: {r['blocked']}"] if r["blocked"] else []
        lines += [f"{r['id']}: scanned only the first {FILE_MAX} bytes of {t}" for t in r.get("truncated", [])]
    log = rundir / "guardrails.log"
    log.write_text("\n".join(lines or ["all guardrails pass"]) + "\n")
    outcomes = {r["outcome"] for r in results} | ({"fail"} if bad else set())
    outcome = "fail" if "fail" in outcomes else ("blocked" if "blocked" in outcomes else "pass")
    return {"name": "guardrails", "outcome": outcome, "rc": 0 if outcome == "pass" else 1, "log": log.name,
            "seconds": round(time.time() - started, 1),
            "rules": {r["id"]: {"fires": len(r["violations"]), "suppressed": r["suppressed"]} for r in results}}


def _set_key(text: str, key: str, value: str) -> str:
    """Set a top-level TOML key (single line): replace it, or insert it before the first table."""
    pattern = re.compile(rf"^{re.escape(key)}\s*=.*$", re.M)
    if pattern.search(text):
        return pattern.sub(lambda _: f"{key} = {value}", text, count=1)
    table = re.search(r"^\[", text, re.M)
    at = table.start() if table else len(text)
    return text[:at] + f"{key} = {value}\n" + text[at:]


def new(repo: Path, rid: str, source: str | None = None) -> Path:
    safe_id(rid, "guardrail id")
    proposal = next((p for p in read_json(feedback._dir() / "proposals.json", []) if p.get("id") == source), None)
    if source and proposal is None:
        raise GuardrailError(f"no feedback proposal {source} (ahk feedback review lists them)")
    path = root(repo) / "_proposed" / f"{rid}.toml"
    if path.exists():
        raise GuardrailError(f"{path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    description = str((proposal or {}).get("summary", "TODO: what the rule enforces"))[:200]
    # json.dumps writes a valid TOML basic string (quotes, backslashes and newlines escaped)
    path.write_text(TEMPLATE.format(id=rid, description=json.dumps(description), source=json.dumps(source or "")))
    return path


def adopt(repo: Path, rid: str, baseline: bool = False) -> Path:
    """Draft → active, after its fixtures pass and the repo is clean (or its current violations are baselined)."""
    safe_id(rid, "guardrail id")
    draft = root(repo) / "_proposed" / f"{rid}.toml"
    if not draft.is_file():
        raise GuardrailError(f"no draft {draft}; start one with: ahk guardrail new {rid}")
    rule = load_rule(draft)
    if rule["id"] != rid:
        raise GuardrailError(f"the draft's id is {rule['id']!r}, not {rid!r}")
    target = root(repo) / f"{rid}.toml"
    if target.exists():
        raise GuardrailError(f"{rid} is already active; retire it first (ahk guardrail retire {rid} --reason …)")
    errors = fixture_errors(rule)
    if errors:
        raise GuardrailError("fixtures fail: " + "; ".join(errors))
    found = scan(repo, rule)
    if found["blocked"]:
        raise GuardrailError(f"cannot run the rule here: {found['blocked']}")
    if found["violations"]:
        if rule.get("engine") == "command":
            raise GuardrailError("the command reports violations now; command rules cannot be baselined, fix them first")
        if not baseline:
            listed = "; ".join(f"{v['path']}:{v['line']}" for v in found["violations"][:10])
            raise GuardrailError(f"{len(found['violations'])} existing violations ({listed}); fix them first or "
                                 "adopt with --baseline to accept them as known")
        target.with_suffix(".baseline").write_text("\n".join(v["fingerprint"] for v in found["violations"]) + "\n")
    target.write_text(_set_key(draft.read_text(), "adopted", _dt.date.today().isoformat()))
    draft.unlink()
    events.emit(repo, "guardrail_adopted", id=rid, baseline=len(found["violations"]))
    return target


def retire(repo: Path, rid: str, reason: str) -> Path:
    safe_id(rid, "guardrail id")
    if not reason.strip():
        raise GuardrailError("--reason is required: retiring weakens enforcement")
    source = root(repo) / f"{rid}.toml"
    if not source.is_file():
        raise GuardrailError(f"no active guardrail {rid}")
    target = root(repo) / "_retired" / f"{rid}.toml"
    target.parent.mkdir(parents=True, exist_ok=True)
    text = _set_key(source.read_text(), "retired_reason", json.dumps(reason))
    target.write_text(_set_key(text, "retired", _dt.date.today().isoformat()))
    source.unlink()
    if source.with_suffix(".baseline").exists():
        source.with_suffix(".baseline").replace(target.with_suffix(".baseline"))
    events.emit(repo, "guardrail_retired", id=rid)
    return target


def _history(repo: Path) -> list[dict]:
    paths = list((repo / ".harness" / "verify").glob("*/result.json"))
    paths += list((repo / ".harness" / "features").glob("*/verify/*/result.json"))
    runs = []
    from . import evidence
    for path in paths:
        data = read_json(path)
        if evidence.valid(data):  # only runs this harness signed feed retirement and statistics
            runs.append((str(data.get("started") or ""), str(path), data.get("suites", [])))
    out = []
    for _, _, suites in sorted(runs):  # chronological: the last entry is the latest run
        out += [s.get("rules", {}) for s in suites if isinstance(s, dict) and s.get("name") == "guardrails"]
    return out


def report(repo: Path) -> list[dict]:
    """Per active rule: runs, fires, suppressions; flags quiet and noisy rules for retirement (§4.3 self-cleaning)."""
    history = _history(repo)
    rows = []
    for rule in active(repo):
        seen = [h[rule["id"]] for h in history if rule["id"] in h]
        fires = sum(int(s.get("fires", 0)) for s in seen)
        suppressed = int(seen[-1].get("suppressed", 0)) if seen else 0  # suppressions in the code now
        adopted = rule.get("adopted")
        if type(adopted) is not _dt.date:
            adopted = _dt.date.fromtimestamp(rule["_path"].stat().st_mtime)
        age = (_dt.date.today() - adopted).days
        flag = ""
        if suppressed >= NOISY_SUPPRESSIONS:
            flag = f"suppressed {suppressed} times: false positives? consider `ahk guardrail retire`"
        elif not fires and len(seen) >= QUIET_RUNS and age >= QUIET_DAYS:
            flag = f"never fired in {len(seen)} runs over {age} days: still needed?"
        rows.append({"id": rule["id"], "runs": len(seen), "fires": fires, "suppressed": suppressed, "flag": flag})
    return rows

