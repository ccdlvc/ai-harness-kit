"""Verification gate: run the profile's suites (matrix-expanded), keep logs and a result.json per run.

Outcome precedence: fail > blocked > pass. `blocked` (missing Docker, credentials, tools) is never a pass.
A fail → pass transition leaves an experience candidate with both results as evidence.
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path

from . import config, events, evidence, experience, feature, guardrails
from .knowledge.redact import redact, sensitive_fields
from .util import git, git_out, now_iso, read_json, worktree_digest, write_json

MATRIX_SUITE = re.compile(r"^([\w-]+):\$\{matrix\.(\w+)\}$")


def expand(cfg: dict) -> list[dict]:
    vcfg = cfg.get("verify", {})
    commands = vcfg.get("commands", {})
    matrix = cfg.get("matrix", {})
    out = []
    for suite in vcfg.get("suites", []):
        match = MATRIX_SUITE.match(suite)
        if match:
            name, var = match.groups()
            for value in matrix.get(var, []):
                cmd = commands.get(name)
                out.append({"name": f"{name}:{value}", "command": cmd.replace("${" + var + "}", value) if cmd else None,
                            "env": {f"AHK_MATRIX_{var.upper()}": value}})
        else:
            out.append({"name": suite, "command": commands.get(suite), "env": {}})
    return out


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
    base = (feature.feature_dir(repo, fid) if fid else repo / ".harness") / "verify"
    previous = runs(base)
    rundir = _run_dir(base)
    started, results, interrupted = time.time(), [], False
    main = threading.current_thread() is threading.main_thread()
    previous_handler = signal.signal(signal.SIGTERM, _on_sigterm) if main else None
    try:
        for suite in expand(cfg):
            if only and suite["name"].split(":")[0] not in only and suite["name"] not in only:
                continue
            log = rundir / f"{suite['name'].replace(':', '_')}.log"
            if not suite["command"]:
                log.write_text(f"no command configured for suite {suite['name']}\n")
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
    result = {"outcome": outcome, "suites": results, "started": now_iso(),
              "seconds": round(time.time() - started, 1), "head": git(repo, "rev-parse", "HEAD"),
              "dirty": bool(git(repo, "status", "--porcelain")), "profile": cfg.get("profile"),
              "partial": bool(only) or interrupted, "interrupted": interrupted,
              "worktree": worktree_digest(repo)}
    result.update(feature=fid, repo=evidence.repo_id(repo))
    write_json(rundir / "result.json", evidence.sign(result))  # signed and bound: edited or copied proves nothing
    events.emit(repo, f"verify_{outcome if outcome != 'fail' else 'failed'}", feature=fid,
                suites=[r["name"] for r in results if r["outcome"] != "pass"])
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
