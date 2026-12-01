"""Guardrails, L4 of the promotion ladder (design §4.3): machine-checked rules with fixtures, run by verify.

Active rules live in .harness/guardrails/<id>.toml (protected: people adopt them); drafts in _proposed/,
retired rules in _retired/. Engines: `regex` (built in; fixtures required) and `command` (exit 0 clean,
1 violations, anything else blocked). A line holding `harness-ignore: <id>` is skipped and counted.
"""
from __future__ import annotations

import datetime as _dt
import re
import subprocess
import time
import tomllib
from pathlib import Path

from . import events, feedback
from .util import SAFE_ID, glob_match, read_json, repo_files, safe_id, sha256_text

IGNORE = "harness-ignore:"
FILE_MAX = 1_000_000          # bytes read per scanned file
COMMAND_TIMEOUT = 900         # seconds for a command-engine rule
QUIET_RUNS = 10               # never fired in this many runs …
QUIET_DAYS = 90               # … and adopted this long ago → retirement candidate
NOISY_SUPPRESSIONS = 3        # suppressed this often → retirement candidate
TEMPLATE = '''id = "{id}"
description = "{description}"
source = "{source}"
engine = "regex"                         # regex (built in) | command
paths = ["src/**"]                       # globs relative to the repository
pattern = 'TODO: a regex; every match is a violation'
baseline = []                            # filled by `ahk guardrail adopt --baseline`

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


def active(repo: Path) -> list[dict]:
    base = root(repo)
    return [load_rule(p) for p in sorted(base.glob("*.toml"))] if base.is_dir() else []


def fixture_errors(rule: dict) -> list[str]:
    if rule.get("engine", "regex") != "regex":
        return []
    fixtures = rule.get("fixtures", {})
    bad, good = fixtures.get("bad", []), fixtures.get("good", [])
    errors = [] if bad and good else [f"{rule['id']}: fixtures need at least one bad and one good example"]
    errors += [f"{rule['id']}: bad fixture not caught: {b!r}" for b in bad if not rule["_regex"].search(b)]
    errors += [f"{rule['id']}: good fixture flagged: {g!r}" for g in good if rule["_regex"].search(g)]
    return errors


def fingerprint(path: str, line: str) -> str:
    """Stable across moves within a file: the path and the line's text, not its number."""
    return f"{path}:{sha256_text(line.strip())[:12]}"


def _regex_scan(repo: Path, rule: dict) -> dict:
    baseline, marker = set(rule.get("baseline", [])), f"{IGNORE} {rule['id']}"
    violations, suppressed = [], 0
    for rel in repo_files(repo):
        if rel.startswith(".harness/") or not any(glob_match(rel, g) for g in rule["paths"]):
            continue
        try:
            with (repo / rel).open("rb") as handle:
                text = handle.read(FILE_MAX).decode("utf-8", errors="ignore")
        except OSError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if not rule["_regex"].search(line):
                continue
            if marker in line:
                suppressed += 1
            elif fingerprint(rel, line) not in baseline:
                violations.append({"path": rel, "line": number, "excerpt": line.strip()[:160],
                                   "fingerprint": fingerprint(rel, line)})
    return {"violations": violations, "suppressed": suppressed, "blocked": None}


def _command_scan(repo: Path, rule: dict) -> dict:
    try:
        proc = subprocess.run(rule["command"], shell=True, cwd=repo, capture_output=True, text=True,
                              timeout=COMMAND_TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"violations": [], "suppressed": 0, "blocked": f"timed out after {COMMAND_TIMEOUT}s"}
    tail = (proc.stdout + proc.stderr).strip()[-2000:]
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
    """The `guardrails` verify suite; None when no rule is active."""
    try:
        rules = active(repo)
    except GuardrailError as exc:
        rules, broken = [], str(exc)
    else:
        broken = None
    if not rules and not broken:
        return None
    started = time.time()
    results = [_result(repo, r) for r in rules]
    lines = [f"broken rule file: {broken}"] if broken else []
    for r in results:
        lines += [f"{r['id']}: {e}" for e in r["fixtures"]]
        lines += [f"{r['id']}: {v['path']}:{v['line']}: {v['excerpt']}" for v in r["violations"]]
        lines += [f"{r['id']}: blocked: {r['blocked']}"] if r["blocked"] else []
    log = rundir / "guardrails.log"
    log.write_text("\n".join(lines or ["all guardrails pass"]) + "\n")
    outcomes = {r["outcome"] for r in results} | ({"fail"} if broken else set())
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
    proposal = next((p for p in read_json(feedback._dir() / "proposals.json", []) if p.get("id") == source), {})
    path = root(repo) / "_proposed" / f"{rid}.toml"
    if path.exists():
        raise GuardrailError(f"{path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    description = str(proposal.get("summary", "TODO: what the rule enforces")).replace('"', "'")[:200]
    path.write_text(TEMPLATE.format(id=rid, description=description, source=source or ""))
    return path


def adopt(repo: Path, rid: str, baseline: bool = False) -> Path:
    """Draft → active, after its fixtures pass and the repo is clean (or its current violations are baselined)."""
    safe_id(rid, "guardrail id")
    draft = root(repo) / "_proposed" / f"{rid}.toml"
    if not draft.is_file():
        raise GuardrailError(f"no draft {draft}; start one with: ahk guardrail new {rid}")
    rule = load_rule(draft)
    errors = fixture_errors(rule)
    if errors:
        raise GuardrailError("fixtures fail: " + "; ".join(errors))
    found = scan(repo, rule)
    if found["blocked"]:
        raise GuardrailError(f"cannot run the rule here: {found['blocked']}")
    text = draft.read_text()
    if found["violations"]:
        if not baseline or rule.get("engine") == "command":
            listed = "; ".join(f"{v['path']}:{v['line']}" for v in found["violations"][:10])
            raise GuardrailError(f"{len(found['violations'])} existing violations ({listed}); fix them first or "
                                 "adopt with --baseline to accept them as known")
        prints = ", ".join(f'"{v["fingerprint"]}"' for v in found["violations"])
        text = _set_key(text, "baseline", f"[{prints}]")
    target = root(repo) / f"{rid}.toml"
    target.write_text(_set_key(text, "adopted", _dt.date.today().isoformat()))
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
    text = _set_key(source.read_text(), "retired_reason", '"' + reason.replace('"', "'") + '"')
    target.write_text(_set_key(text, "retired", _dt.date.today().isoformat()))
    source.unlink()
    events.emit(repo, "guardrail_retired", id=rid)
    return target


def _history(repo: Path) -> list[dict]:
    paths = list((repo / ".harness" / "verify").glob("*/result.json"))
    paths += list((repo / ".harness" / "features").glob("*/verify/*/result.json"))
    out = []
    for path in paths:
        data = read_json(path)
        suites = data.get("suites", []) if isinstance(data, dict) else []
        out += [s.get("rules", {}) for s in suites if isinstance(s, dict) and s.get("name") == "guardrails"]
    return out


def report(repo: Path) -> list[dict]:
    """Per active rule: runs, fires, suppressions; flags quiet and noisy rules for retirement (§4.3 self-cleaning)."""
    history = _history(repo)
    rows = []
    for rule in active(repo):
        seen = [h[rule["id"]] for h in history if rule["id"] in h]
        fires = sum(int(s.get("fires", 0)) for s in seen)
        suppressed = sum(int(s.get("suppressed", 0)) for s in seen)
        adopted = rule.get("adopted")
        age = (_dt.date.today() - adopted).days if type(adopted) is _dt.date else 0
        flag = ""
        if suppressed >= NOISY_SUPPRESSIONS:
            flag = f"suppressed {suppressed} times: false positives? consider `ahk guardrail retire`"
        elif not fires and len(seen) >= QUIET_RUNS and age >= QUIET_DAYS:
            flag = f"never fired in {len(seen)} runs over {age} days: still needed?"
        rows.append({"id": rule["id"], "runs": len(seen), "fires": fires, "suppressed": suppressed, "flag": flag})
    return rows

