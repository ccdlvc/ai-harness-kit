"""Verification gate: run the profile's suites (matrix-expanded), keep logs and a result.json per run.

Outcome precedence: fail > blocked > pass. `blocked` (missing Docker, credentials, tools) is never a pass.
A fail → pass transition leaves an experience candidate with both results as evidence.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path

from . import config, events, evidence, experience, feature, guardrails
from .knowledge.redact import redact, sensitive_fields
from .util import git, git_out, now_iso, read_json, sha256_text, worktree_digest, worktree_state, write_json

MATRIX_SUITE = re.compile(r"^([\w-]+):\$\{matrix\.(\w+)\}$")
LOG_UNSAFE = re.compile(r"[^\w.-]")


def log_path(directory: Path, suite: str) -> Path:
    """The log file of a suite in this run: its name without the characters a file name should not hold, and
    never a file another suite of the run already has ("a:b" and "a_b" would otherwise share one)."""
    stem = LOG_UNSAFE.sub("_", suite)
    path = directory / f"{stem}.log"
    while path.exists():
        stem += "_"
        path = directory / f"{stem}.log"
    return path


def config_digest(cfg: dict) -> str:
    """Fingerprint of the configuration that decides what a run does and how it is judged: the merged [verify]
    and [matrix] tables, whichever layer (kit, profile, org pack, project, user) their values come from."""
    tables = {"verify": cfg.get("verify", {}), "matrix": cfg.get("matrix", {})}
    return sha256_text(json.dumps(tables, sort_keys=True, separators=(",", ":"), default=str))[:16]


def outdated(result: dict, repo: Path) -> str | None:
    """Why a signed result does not speak for the repository as it is now, or None while it does:
    "unfingerprinted" (recorded before the verify configuration was fingerprinted), "config" (the verify
    configuration changed since) or "code" (the code changed since). Every gate reading a result asks this."""
    if "config" not in result:
        return "unfingerprinted"
    if result["config"] != config_digest(config.load(repo)):
        return "config"
    return "code" if result.get("worktree") != worktree_digest(repo) else None


class UnknownSuite(ValueError):
    """`--suite` named something [verify] suites does not declare: nothing runs, nothing is recorded."""


def _matrix_problem(var: str, values: object) -> str | None:
    """Why this matrix variable cannot be expanded, or None: a non-empty list of unique, non-empty strings."""
    if values is None or values == []:
        return f"matrix.{var} is not configured or empty; set [matrix] {var} = [...] in .harness/harness.toml"
    if not isinstance(values, list) or not all(isinstance(v, str) and v for v in values):
        return f"matrix.{var} must be a list of strings, each one non-empty; got {values!r}"
    repeated = next((v for v in values if values.count(v) > 1), None)
    return f"matrix.{var} has a duplicate value: {repeated}" if repeated else None


def expand(cfg: dict) -> list[dict]:
    """Every declared suite as the entries to run. A matrix suite that cannot be expanded stays in the list
    under its declared name, without a command and with the `problem`: a declared suite never goes missing."""
    vcfg = cfg.get("verify", {})
    commands = vcfg.get("commands", {})
    matrix = cfg.get("matrix", {})
    declared = list(dict.fromkeys(vcfg.get("suites", [])))  # the same entry twice is one suite
    seen = {suite for suite in declared if not MATRIX_SUITE.match(suite)}
    out = []
    for suite in declared:
        match = MATRIX_SUITE.match(suite)
        if not match:
            out.append({"name": suite, "command": commands.get(suite), "env": {}})
            continue
        name, var = match.groups()
        values = matrix.get(var)
        problem = _matrix_problem(var, values)
        if not problem:
            clash = next((f"{name}:{value}" for value in values if f"{name}:{value}" in seen), None)
            problem = f"{clash} is declared more than once in [verify] suites" if clash else None
        if problem:
            out.append({"name": suite, "command": None, "env": {}, "problem": problem})
            continue
        cmd = commands.get(name)
        for value in values:
            seen.add(f"{name}:{value}")
            out.append({"name": f"{name}:{value}", "command": cmd.replace("${" + var + "}", value) if cmd else None,
                        "env": {f"AHK_MATRIX_{var.upper()}": value}})
    return out


def _selected(suites: list[dict], only: list[str] | None) -> list[dict]:
    """The suites `--suite` picks: a declared name (every instance of it), one instance, or all of them."""
    if not only:
        return suites
    declared = list(dict.fromkeys(s["name"].split(":")[0] for s in suites)) + ["guardrails"]
    unknown = [name for name in only if name not in declared and name not in {s["name"] for s in suites}]
    if unknown:
        raise UnknownSuite(f"unknown suite: {', '.join(unknown)} (declared: {', '.join(declared)})")
    return [s for s in suites if s["name"].split(":")[0] in only or s["name"] in only]


def _classify(rc: int, output: str, vcfg: dict) -> str:
    if rc == 0:
        return "pass"
    tail = "\n".join(output.splitlines()[-40:])  # a test that merely prints a pattern must still fail
    if rc in vcfg.get("blocked_exit_codes", [126, 127]) or any(p in tail for p in vcfg.get("blocked_patterns", [])):
        return "blocked"
    return "fail"


FIX_PATCH_MAX = 200_000  # characters kept from the fix diff, cut at a file boundary


def _fix_patch(repo: Path, head: str | None, rundir: Path, fields: list[str]) -> Path | None:
    """What changed between the failing run's commit and this passing run (design §4.2): tracked changes plus
    new files, redacted, outside .harness/. Unrelated edits made in between are included too."""
    if not head:
        return None
    diff = git_out(repo, "diff", head, "--", ".", ":(exclude).harness") or ""
    for name in (git_out(repo, "ls-files", "--others", "--exclude-standard") or "").splitlines():
        if name and not name.startswith(".harness/"):  # diff --no-index exits 1 when the files differ
            diff += git_out(repo, "diff", "--no-index", "--", "/dev/null", name, codes=(0, 1)) or ""
    if not diff.strip():
        return None
    diff = redact(diff, fields)
    if len(diff) > FIX_PATCH_MAX:
        cut = diff.rfind("\ndiff --git", 0, FIX_PATCH_MAX)
        diff = diff[: cut + 1 if cut > 0 else FIX_PATCH_MAX] + "# truncated: the fix diff is larger than kept here\n"
    path = rundir / "fix.patch"
    path.write_text(diff)
    return path


def runs(base: Path) -> list[Path]:
    """result.json files ordered by run number (numeric, not lexical)."""
    found = [p for p in base.glob("*/result.json") if p.parent.name.isdigit()] if base.is_dir() else []
    return sorted(found, key=lambda p: int(p.parent.name))


def _run_dir(base: Path) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    while True:
        existing = [int(p.name) for p in base.iterdir() if p.is_dir() and p.name.isdigit()]
        run = base / f"{(max(existing) + 1) if existing else 1:03d}"
        try:
            run.mkdir()
            return run
        except FileExistsError:  # a concurrent run took this number
            continue


class Interrupted(Exception):
    """SIGTERM / Ctrl-C during a run: the suite tree is killed and the run is recorded as blocked."""


_current: dict = {}
TAIL_BYTES = 65536


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)  # kill the whole tree, not just the shell
    except OSError:
        pass


def _tail(path: Path) -> str:
    with path.open("rb") as handle:
        handle.seek(max(0, path.stat().st_size - TAIL_BYTES))
        return handle.read().decode("utf-8", "replace")


def _execute(command: str, cwd: Path, env: dict, timeout: int, log: Path) -> tuple[str, int]:
    """Stream output into `log` while the suite runs; return the tail (for classification) and the exit code."""
    with log.open("w") as handle:
        handle.write(f"$ {command}\n")
        handle.flush()
        proc = subprocess.Popen(command, shell=True, cwd=cwd, env=env, stdout=handle, stderr=subprocess.STDOUT,
                                start_new_session=True)
        _current["proc"] = proc
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            proc.wait()
            handle.write(f"\ntimeout after {timeout}s\n")
            rc = 124
        except BaseException:
            _kill_tree(proc)
            proc.wait()
            handle.write("\ninterrupted\n")
            raise
        finally:
            _current.pop("proc", None)
    return _tail(log), rc


def _on_sigterm(signum, frame):
    raise Interrupted()


def latest_signed(repo: Path, fid: str | None) -> dict | None:
    """The newest verification result this harness signed for this feature and repository (None if none)."""
    base = (feature.feature_dir(repo, fid) if fid else repo / ".harness") / "verify"
    for path in reversed(runs(base)):
        data = read_json(path, None)
        if evidence.bound(data, repo, fid):
            return data
    return None


def run(repo: Path, fid: str | None = None, only: list[str] | None = None, timeout: int = 3600,
        on_start=None) -> dict:
    from . import inplace
    if inplace.busy(repo):  # files are swapped for a proof or a mutant: a run now would test the wrong code
        raise inplace.SwapError("an `ahk tests` run is changing files in this repository; verify after it ends")
    cfg = config.load(repo)
    vcfg = cfg.get("verify", {})
    chosen = _selected(expand(cfg), only)  # an unknown --suite stops here, before a run directory exists
    base = (feature.feature_dir(repo, fid) if fid else repo / ".harness") / "verify"
    previous = runs(base)
    rundir = _run_dir(base)
    started, results, interrupted = time.time(), [], False
    digest_before, before = worktree_state(repo)  # what the suites are about to run on
    main = threading.current_thread() is threading.main_thread()
    previous_handler = signal.signal(signal.SIGTERM, _on_sigterm) if main else None
    try:
        for suite in chosen:
            log = log_path(rundir, suite["name"])
            if not suite["command"]:
                log.write_text(f"{suite.get('problem') or 'no command configured for suite ' + suite['name']}\n")
                results.append({"name": suite["name"], "outcome": "blocked", "rc": None, "log": log.name, "seconds": 0})
                continue
            if on_start:
                on_start({"name": suite["name"], "command": suite["command"], "log": str(log)})
            t0 = time.time()
            try:
                limit = int(vcfg.get("timeouts", {}).get(suite["name"].split(":")[0], vcfg.get("timeout_seconds", timeout)))
                output, rc = _execute(suite["command"], repo, {**os.environ, **suite["env"]}, limit, log)
            except (Interrupted, KeyboardInterrupt):
                interrupted = True
                results.append({"name": suite["name"], "outcome": "blocked", "rc": None, "log": log.name,
                                "seconds": round(time.time() - t0, 1), "interrupted": True})
                break
            results.append({"name": suite["name"], "outcome": _classify(rc, output, vcfg), "rc": rc,
                            "log": log.name, "seconds": round(time.time() - t0, 1)})
    finally:
        if main:
            signal.signal(signal.SIGTERM, previous_handler)
    if not interrupted and (not only or "guardrails" in only):
        rules = guardrails.run_suite(repo, rundir)  # design §4.3 L4: adopted rules run with every verify
        if rules:
            results.append(rules)
    outcomes = {r["outcome"] for r in results}
    outcome = "fail" if "fail" in outcomes else ("blocked" if "blocked" in outcomes or not results else "pass")
    digest, after = worktree_state(repo)
    changed = sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))
    if digest != digest_before and not changed:  # a tree that cannot be listed still has a digest that moved
        changed = ["(the working tree could not be listed)"]
    if changed and outcome == "pass":  # the suites passed on code that is no longer there: that proves nothing
        outcome = "blocked"
    result = {"outcome": outcome, "suites": results, "started": now_iso(),
              "seconds": round(time.time() - started, 1), "head": git(repo, "rev-parse", "HEAD"),
              "dirty": bool(git(repo, "status", "--porcelain")), "profile": cfg.get("profile"),
              "partial": bool(only) or interrupted, "interrupted": interrupted,
              "worktree": digest, "config": config_digest(cfg), "inputs_changed": bool(changed),
              "changed": changed}
    result.update(feature=fid, repo=evidence.repo_id(repo))
    write_json(rundir / "result.json", evidence.sign(result))  # signed and bound: edited or copied proves nothing
    events.emit(repo, f"verify_{outcome if outcome != 'fail' else 'failed'}", feature=fid,
                suites=[r["name"] for r in results if r["outcome"] != "pass"], inputs_changed=bool(changed))
    # blocked runs say nothing about the code, so compare with the last decisive run
    decisive = [p for p in previous if read_json(p, {}).get("outcome") in ("pass", "fail")]
    if fid and decisive and read_json(decisive[-1]).get("outcome") == "fail" and outcome == "pass":
        failed = [s["name"] for s in read_json(decisive[-1])["suites"] if s["outcome"] == "fail"]
        fdir = feature.feature_dir(repo, fid)
        runs_seen = [str(decisive[-1].relative_to(fdir)), str((rundir / "result.json").relative_to(fdir))]
        fix = _fix_patch(repo, read_json(decisive[-1]).get("head"), rundir, sensitive_fields(cfg))
        experience.capture(repo, fid, {
            "type": "failure", "trigger": f"{', '.join(failed)} failing during {fid}",
            "root_cause": "fill in: why it failed", "resolution": "fill in: what fixed it (see fix.patch)",
            "evidence": runs_seen + ([str(fix.relative_to(fdir))] if fix else [])})
    return {**result, "dir": str(rundir)}
