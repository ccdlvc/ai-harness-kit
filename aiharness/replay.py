"""Golden-feature replay: re-implement a shipped feature with the kit under test, in a throwaway worktree at
the commit the feature started from, and score the result with the feature's own tests.
Design: docs/superpowers/specs/2026-12-02-eval-harness-design.md
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path, PurePosixPath

from . import config, egress, evals, feature, update
from . import stages as stages_mod
from .util import git, glob_match, kit_root, load_toml, now_iso, read_json, safe_id, toml_value, write_json

INSTRUCTION = ("Implement this feature in this repository, test first, following the repository's harness "
               "instructions. You are done when `ahk verify` passes. No one will answer questions during this "
               "run: decide, and list the assumptions you made in your final message.")
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


class EvalError(Exception):
    pass


def cases_dir(repo: Path) -> Path:
    return repo / ".harness" / "evals" / "cases"


def _baseline_file(repo: Path) -> Path:
    return repo / ".harness" / "evals" / "baseline-replay.json"


def _safe_rel(path: str) -> str:
    """A case path must stay inside the worktree: relative, no '..', not into .git."""
    rel = PurePosixPath(str(path))
    if not str(path) or rel.is_absolute() or ".." in rel.parts or rel.parts[0] == ".git" or "\\" in str(path):
        raise EvalError(f"case path leaves the repository: {path!r}")
    return rel.as_posix()


# --- capture ------------------------------------------------------------------------------------------------

def _commit(repo: Path, rev: str, what: str) -> str:
    sha = git(repo, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}") if rev else None
    if not sha:
        raise EvalError(f"{what} commit {rev or '(none recorded)'} is not in this repository")
    return sha


def _changed_tests(repo: Path, base: str, head: str, globs: list[str]) -> tuple[list[str], list[str]]:
    out = git(repo, "diff", "--name-status", "--no-renames", "-z", base, head) or ""
    fields = [f for f in out.split("\0") if f]
    hidden, removed = [], []
    for status, path in zip(fields[::2], fields[1::2]):
        if any(glob_match(path, g) for g in globs):
            (removed if status.startswith("D") else hidden).append(path)
    return hidden, removed


def _prompt(repo: Path, cfg: dict, state: dict) -> str:
    cap = int(cfg.get("evals", {}).get("artifact_chars", 12000))
    if state.get("size") == "small":
        names = ["feature.md"]
    else:
        names = []
        for stage in stages_mod.load(cfg):
            if stage["id"] == "implementation":
                break
            names.append(stage["artifact"])
    fdir = feature.feature_dir(repo, state["id"])
    parts = [f"# {state.get('title') or state['id']} ({state['id']})"]
    for name in names:
        path = fdir / name
        if path.is_file():
            text = path.read_text(errors="replace")
            parts.append(f"## {name}\n\n{text[:cap]}" + ("\n\n[truncated]" if len(text) > cap else ""))
    parts.append(INSTRUCTION)
    return egress.text(cfg, "\n\n".join(parts))


def capture(repo: Path, fid: str, head: str | None = None) -> Path:
    """Turn a shipped feature into a golden case: its start commit, its pre-implementation artifacts as the
    prompt, and the test files it changed as the hidden tests."""
    state = feature.load(repo, fid)
    cfg = config.load(repo)
    ecfg = cfg.get("evals", {})
    base = _commit(repo, state.get("base") or "", "base")
    head = _commit(repo, head or state.get("head") or "HEAD", "head")
    if base == head or git(repo, "merge-base", "--is-ancestor", base, head) is None:
        raise EvalError(f"base {base[:10]} is not an ancestor of head {head[:10]}")
    hidden, removed = _changed_tests(repo, base, head, ecfg.get("test_globs", []))
    if not hidden and not removed:
        raise EvalError(f"no test file changed between {base[:10]} and {head[:10]}: nothing to score a replay against")
    out = cases_dir(repo) / safe_id(fid, "feature id")
    if out.exists():
        shutil.rmtree(out)  # re-capturing replaces the case
    for rel in hidden:
        target = out / "hidden" / _safe_rel(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(subprocess.run(["git", "-C", str(repo), "show", f"{head}:{rel}"],
                                          capture_output=True, check=True).stdout)
    (out / "prompt.md").write_text(_prompt(repo, cfg, state))
    fields = {"id": fid, "title": state.get("title") or fid, "base": base, "head": head, "hidden": hidden,
              "removed": removed, "check": ecfg.get("check", "ahk verify"), "captured": now_iso(),
              "kit": update.version()}
    (out / "case.toml").write_text("".join(f"{k} = {toml_value(v)}\n" for k, v in fields.items()))
    return out


# --- replay -------------------------------------------------------------------------------------------------

def _load_case(path: Path) -> dict:
    case = load_toml(path / "case.toml")
    missing = [k for k in ("id", "base") if not case.get(k)]
    if missing:
        raise EvalError(f"{path / 'case.toml'}: missing {', '.join(missing)}")
    return {**case, "dir": path, "hidden": [_safe_rel(p) for p in case.get("hidden", [])],
            "removed": [_safe_rel(p) for p in case.get("removed", [])]}


def load_cases(repo: Path, ids: list[str] | None = None) -> list[dict]:
    cases = [_load_case(p) for p in sorted(cases_dir(repo).glob("*")) if (p / "case.toml").is_file()]
    if ids:
        unknown = sorted(set(ids) - {c["id"] for c in cases})
        if unknown:
            raise EvalError(f"unknown case(s): {', '.join(unknown)}")
        cases = [c for c in cases if c["id"] in ids]
    if not cases:
        raise EvalError("no golden cases yet: ahk eval capture <feature id>")
    return cases


def _run(argv, cwd: Path, env: dict, timeout: float, stdin: str | None = None, shell: bool = False):
    """(returncode, stdout, stderr); returncode None on timeout. The whole process group is killed on timeout,
    so test runners the agent started do not outlive the trial."""
    proc = subprocess.Popen(argv, cwd=cwd, env=env, shell=shell, text=True, start_new_session=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = proc.communicate(stdin, timeout=timeout)
        return proc.returncode, out, err
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, err = proc.communicate()
        return None, out, err


def _env(run_id: str) -> dict:
    return {**os.environ, "AHK_EVAL": run_id,
            "PATH": f"{kit_root() / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}"}


def _prepare(repo: Path, wt: Path, env: dict) -> str | None:
    """Make the worktree look like the repository under the kit being evaluated; an error, or None."""
    if not (wt / ".harness" / "harness.toml").is_file():  # local-only harness: config is not in git
        (wt / ".harness").mkdir(exist_ok=True)
        for src in (repo / ".harness").glob("*"):
            if src.is_file() and src.suffix in (".toml", ".md"):
                shutil.copy2(src, wt / ".harness" / src.name)
    rc, out, err = _run([str(kit_root() / "bin" / "ahk"), "render"], wt, env, 300)
    return None if rc == 0 else f"ahk render failed: {(err or out).strip()[-300:]}"


def _snapshot(wt: Path) -> str | None:
    git(wt, "add", "-A")
    return git(wt, "write-tree")


def _diffstat(wt: Path, before: str | None) -> str:
    git(wt, "add", "-A")
    return (git(wt, "diff-index", "--cached", "--shortstat", before) or "") if before else ""


def _json_result(stdout: str) -> dict:
    for chunk in (stdout, *reversed(stdout.strip().splitlines())):
        try:
            data = json.loads(chunk)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return {}


def _number(value) -> float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _agent(wt: Path, prompt: str, ecfg: dict, env: dict, logs: Path) -> dict:
    values = {"{kit}": str(kit_root()), "{budget}": str(ecfg.get("budget_usd", 5))}
    argv = []
    for arg in ecfg.get("agent", []):
        for key, value in values.items():
            arg = str(arg).replace(key, value)
        argv.append(arg)
    if not argv:
        return {"error": "agent could not start: [evals] agent is empty"}
    try:
        rc, out, err = _run(argv, wt, env, float(ecfg.get("timeout_minutes", 45)) * 60, stdin=prompt)
    except OSError as exc:
        return {"error": f"agent could not start: {argv[0]}: {exc.strerror or exc}"}
    (logs / "agent.out").write_text(out or "")
    (logs / "agent.err").write_text(err or "")
    data = _json_result(out or "")
    used = data.get("usage") if isinstance(data.get("usage"), dict) else None
    return {"rc": rc, "error": "agent timed out" if rc is None else None,
            "cost": _number(data.get("total_cost_usd")), "turns": _number(data.get("num_turns")),
            "tokens": sum(int(_number(used.get(k)) or 0) for k in USAGE_KEYS) if used else None,
            "session": data.get("session_id") if isinstance(data.get("session_id"), str) else None}


def _restore(case: dict, wt: Path) -> str | None:
    """Put the hidden tests in place over whatever the agent left; an error, or None."""
    root = wt.resolve()
    for rel in case["hidden"] + case["removed"]:
        target = wt / rel
        if not target.parent.resolve().is_relative_to(root):  # the agent may have left a symlinked directory
            return f"hidden path leaves the worktree: {rel}"
        if target.is_symlink() or target.is_file():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
        if rel in case["hidden"]:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((case["dir"] / "hidden" / rel).read_bytes())
    return None


def _attempt(repo: Path, case: dict, wt: Path, logs: Path, ecfg: dict, env: dict) -> dict:
    added = subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", "-q", str(wt), case["base"]],
                           capture_output=True, text=True)
    if added.returncode:
        return {"outcome": "blocked", "error": f"git worktree add: {added.stderr.strip()[-300:]}"}
    error = _prepare(repo, wt, env)
    if error:
        return {"outcome": "blocked", "error": error}
    before = _snapshot(wt)
    agent = _agent(wt, (case["dir"] / "prompt.md").read_text(), ecfg, env, logs)
    if "rc" not in agent:
        return {"outcome": "blocked", **agent}
    record = {**agent, "diff": _diffstat(wt, before)}
    error = _restore(case, wt)
    if error:
        return {**record, "outcome": "blocked", "error": error}
    check = case.get("check") or ecfg.get("check") or "ahk verify"
    rc, out, err = _run(check, wt, env, float(ecfg.get("timeout_minutes", 45)) * 60, shell=True)
    (logs / "check.log").write_text((out or "") + (err or ""))
    return {**record, "check_rc": rc, "outcome": "pass" if rc == 0 else "fail" if rc == 1 else "blocked"}


def _trial(repo: Path, case: dict, n: int, rundir: Path, ecfg: dict, keep: bool) -> dict:
    logs = rundir / f"{case['id']}-{n}"
    logs.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="ahk-eval-"))
    wt, started = tmp / "work", time.monotonic()
    try:
        result = _attempt(repo, case, wt, logs, ecfg, _env(rundir.name))
    finally:
        if not keep:
            subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)], capture_output=True)
            shutil.rmtree(tmp, ignore_errors=True)
            subprocess.run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True)
    return {"trial": n, **result, "seconds": round(time.monotonic() - started, 1),
            **({"worktree": str(wt)} if keep else {})}


def _summary(runs: list[dict]) -> dict:
    decisive = [r for r in runs if r["outcome"] in ("pass", "fail")]
    passes = sum(r["outcome"] == "pass" for r in decisive)
    return {"trials": len(runs), "decisive": len(decisive), "passes": passes,
            "pass_rate": round(passes / len(decisive), 3) if decisive else None,
            "interval": evals.wilson(passes, len(decisive)) if decisive else None,
            "tokens": evals.mean(r.get("tokens") for r in runs), "cost": evals.mean(r.get("cost") for r in runs),
            "seconds": evals.mean(r.get("seconds") for r in runs)}


def _delta(now, before) -> float | None:
    return round(now - before, 3) if isinstance(now, (int, float)) and isinstance(before, (int, float)) else None


def compare(current: dict, baseline: dict) -> dict:
    before = {c.get("id"): c for c in baseline.get("cases", []) if isinstance(c, dict)}
    rows, better, worse, regressions = [], 0, 0, []
    for case in current["cases"]:
        old = before.get(case["id"])
        if not old or not isinstance(old.get("pass_rate"), (int, float)) or case["pass_rate"] is None:
            continue
        delta = round(case["pass_rate"] - old["pass_rate"], 3)
        better, worse = better + (delta > 0), worse + (delta < 0)
        if old["pass_rate"] == 1 and case["pass_rate"] == 0:
            regressions.append(case["id"])
        rows.append({"id": case["id"], "pass_rate": delta, **{k: _delta(case[k], old.get(k))
                                                              for k in ("tokens", "cost", "seconds")}})
    return {"baseline_kit": baseline.get("kit"), "cases": rows, "better": better, "worse": worse,
            "p": evals.sign_test(better, worse), "regressions": regressions}


def replay(repo: Path, case_ids: list[str] | None = None, trials: int | None = None, keep: bool = False,
           save_baseline: bool = False) -> dict:
    ecfg = config.load(repo).get("evals", {})
    cases = load_cases(repo, case_ids)
    trials = int(trials or ecfg.get("trials", 1))
    if trials < 1:
        raise EvalError("trials must be at least 1")
    rundir = evals.run_dir(repo, "replay")
    rows = []
    for case in cases:
        runs = [_trial(repo, case, n, rundir, ecfg, keep) for n in range(1, trials + 1)]
        rows.append({"id": case["id"], "title": case.get("title"), **_summary(runs), "runs": runs})
    every = [r for row in rows for r in row["runs"]]
    result = {"kit": update.version(), "run": rundir.name, "cases": rows, "overall": _summary(every)}
    baseline = read_json(_baseline_file(repo), None)
    if isinstance(baseline, dict):
        result["compare"] = compare(result, baseline)
    write_json(rundir / "result.json", result)
    if save_baseline:
        write_json(_baseline_file(repo), {k: v for k, v in result.items() if k != "compare"})
    return result


def report(result: dict) -> str:
    """A short human summary of a replay result."""
    lines = [f"kit {result['kit']} · run {result['run']}"]
    deltas = {c["id"]: c for c in (result.get("compare") or {}).get("cases", [])}
    for case in result["cases"] + [{"id": "overall", **result["overall"]}]:
        rate = "n/a" if case["pass_rate"] is None else f"{case['passes']}/{case['decisive']}"
        interval = f" [{case['interval'][0]:.2f}–{case['interval'][1]:.2f}]" if case.get("interval") else ""
        change = deltas.get(case["id"])
        note = f" · Δ pass {change['pass_rate']:+.2f}" if change else ""
        lines.append(f"  {case['id']}: pass {rate}{interval} · tokens {case['tokens']} · ${case['cost']} · "
                     f"{case['seconds']}s{note}")
    if result.get("compare"):
        cmp_ = result["compare"]
        lines.append(f"vs baseline {cmp_['baseline_kit']}: {cmp_['better']} better, {cmp_['worse']} worse "
                     f"(sign test p={cmp_['p']}); regressions: {', '.join(cmp_['regressions']) or 'none'}")
    return "\n".join(lines)
