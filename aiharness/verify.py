"""Verification gate: run the profile's suites (matrix-expanded), keep logs and a result.json per run.

Outcome precedence: fail > blocked > pass. `blocked` (missing Docker, credentials, tools) is never a pass.
A fail → pass transition leaves an experience candidate with both results as evidence.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

from . import config, events, experience, feature
from .util import git, now_iso, read_json, write_json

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
                            "env": {f"HARNESS_MATRIX_{var.upper()}": value}})
        else:
            out.append({"name": suite, "command": commands.get(suite), "env": {}})
    return out


def _classify(rc: int, output: str, vcfg: dict) -> str:
    if rc == 0:
        return "pass"
    if rc in vcfg.get("blocked_exit_codes", [2, 126, 127]) or any(
            p in output for p in vcfg.get("blocked_patterns", [])):
        return "blocked"
    return "fail"


def _run_dir(base: Path) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    existing = [int(p.name) for p in base.iterdir() if p.is_dir() and p.name.isdigit()]
    run = base / f"{(max(existing) + 1) if existing else 1:03d}"
    run.mkdir()
    return run


def run(repo: Path, fid: str | None = None, only: list[str] | None = None, timeout: int = 3600) -> dict:
    cfg = config.load(repo)
    vcfg = cfg.get("verify", {})
    base = (feature.feature_dir(repo, fid) if fid else repo / ".harness") / "verify"
    previous = sorted(base.glob("*/result.json")) if base.is_dir() else []
    rundir = _run_dir(base)
    started, results = time.time(), []
    for suite in expand(cfg):
        if only and suite["name"].split(":")[0] not in only and suite["name"] not in only:
            continue
        log = rundir / f"{suite['name'].replace(':', '_')}.log"
        if not suite["command"]:
            log.write_text(f"no command configured for suite {suite['name']}\n")
            results.append({"name": suite["name"], "outcome": "blocked", "rc": None, "log": log.name, "seconds": 0})
            continue
        t0 = time.time()
        try:
            proc = subprocess.run(suite["command"], shell=True, cwd=repo, capture_output=True, text=True,
                                  timeout=timeout, env={**os.environ, **suite["env"]})
            output, rc = proc.stdout + proc.stderr, proc.returncode
        except subprocess.TimeoutExpired as exc:
            output, rc = f"timeout after {timeout}s\n{exc.stdout or ''}", 124
        log.write_text(f"$ {suite['command']}\n{output}")
        results.append({"name": suite["name"], "outcome": _classify(rc, output, vcfg), "rc": rc,
                        "log": log.name, "seconds": round(time.time() - t0, 1)})
    outcomes = {r["outcome"] for r in results}
    outcome = "fail" if "fail" in outcomes else ("blocked" if "blocked" in outcomes or not results else "pass")
    result = {"outcome": outcome, "suites": results, "started": now_iso(),
              "seconds": round(time.time() - started, 1), "head": git(repo, "rev-parse", "HEAD"),
              "dirty": bool(git(repo, "status", "--porcelain")), "profile": cfg.get("profile")}
    write_json(rundir / "result.json", result)
    events.emit(repo, f"verify_{outcome if outcome != 'fail' else 'failed'}", feature=fid,
                suites=[r["name"] for r in results if r["outcome"] != "pass"])
    # blocked runs say nothing about the code, so compare with the last decisive run
    decisive = [p for p in previous if read_json(p, {}).get("outcome") in ("pass", "fail")]
    if fid and decisive and read_json(decisive[-1]).get("outcome") == "fail" and outcome == "pass":
        failed = [s["name"] for s in read_json(decisive[-1])["suites"] if s["outcome"] == "fail"]
        fdir = feature.feature_dir(repo, fid)
        experience.capture(repo, fid, {
            "type": "failure", "trigger": f"{', '.join(failed)} failing during {fid}",
            "root_cause": "fill in: why it failed", "resolution": "fill in: what fixed it (see diff between runs)",
            "evidence": [str(decisive[-1].relative_to(fdir)), str((rundir / 'result.json').relative_to(fdir))]})
    return {**result, "dir": str(rundir)}
