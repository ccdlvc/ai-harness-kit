"""Golden-feature replay: re-implement a shipped feature with the kit under test, in a throwaway worktree at
the commit the feature started from, and score the result with the feature's own tests.
Design: docs/superpowers/specs/2026-12-02-eval-harness-design.md
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
import signal
import subprocess
import tempfile
import time
import traceback
from pathlib import Path, PurePosixPath

from . import changes, config, egress, evals, feature, update, verify
from . import stages as stages_mod
from .knowledge.redact import redact
from .util import (git, glob_match, kit_root, load_toml, now_iso, plain_name, read_json, safe_id, sha256_file, toml_value,
                   write_json)

INSTRUCTION = ("Implement this feature in this repository, test first, following the repository's harness "
               "instructions. You are done when `ahk verify` passes. No one will answer questions during this "
               "run: decide, and list the assumptions you made in your final message.")
BARE_INSTRUCTION = ("Implement this feature in this repository, test first. Run the tests with `ahk verify`; you "
                    "are done when it passes. No one will answer questions during this run: decide, and list the "
                    "assumptions you made in your final message.")
ARMS = ("kit", "bare")  # ahk eval ab: the same case with the kit, and without it
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
CONFIG_SUFFIXES = (".toml", ".md")  # the top-level .harness files that define how a run is scored
OUTCOMES = ("pass", "fail", "blocked")
MANIFEST_SCHEMA = 1
PERCENTILES_FROM = 5  # trials of a case before a median and a 95th percentile of its time mean anything


class EvalError(Exception):
    pass


def cases_dir(repo: Path) -> Path:
    return repo / ".harness" / "evals" / "cases"


def _baseline_file(repo: Path) -> Path:
    return repo / ".harness" / "evals" / "baseline-replay.json"


def _safe_rel(path: str) -> str:
    """A case path must stay inside the worktree: relative, no '..', not into .git."""
    rel = PurePosixPath(str(path))
    if (not rel.parts or rel.is_absolute() or ".." in rel.parts or rel.parts[0].lower() == ".git"
            or "\\" in str(path) or rel.as_posix() == "."):
        raise EvalError(f"case path leaves the repository: {path!r}")
    return rel.as_posix()


# --- processes ----------------------------------------------------------------------------------------------

def _kill(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _run(argv, cwd: Path, env: dict, timeout: float, stdin: str | None = None, shell: bool = False):
    """(returncode, stdout, stderr); returncode None on timeout. The command runs in its own process group,
    killed when it ends, times out or is interrupted, so nothing it started outlives the trial."""
    proc = subprocess.Popen(argv, cwd=cwd, env=env, shell=shell, text=True, errors="replace",
                            start_new_session=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    try:
        out, err = proc.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(proc)
        try:
            out, err = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:  # a descendant that left the group still holds the pipes
            out, err = "", ""
        return None, out, err
    except BaseException:  # Ctrl+C included: the agent must not keep running in a deleted worktree
        _kill(proc)
        raise
    _kill(proc)  # whatever it left running in the background
    return proc.returncode, out, err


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


def _modes(repo: Path, head: str, paths: list[str]) -> dict[str, str]:
    out = git(repo, "ls-tree", "-z", head, "--", *paths) or "" if paths else ""
    modes = {}
    for entry in filter(None, out.split("\0")):
        meta, _, path = entry.partition("\t")
        modes[path] = meta.split()[0]
    return modes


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


def _build(repo: Path, cfg: dict, state: dict, base: str, head: str, out: Path, expect: str | None = None) -> dict:
    ecfg = cfg.get("evals", {})
    hidden, removed = _changed_tests(repo, base, head, changes.test_globs(cfg))
    modes = _modes(repo, head, hidden)
    skipped = [p for p in hidden if modes.get(p, "100644") not in ("100644", "100755")]  # symlinks, submodules
    hidden = [p for p in hidden if p not in skipped]
    if not hidden and not removed:
        raise EvalError(f"no test file changed between {base[:10]} and {head[:10]}: nothing to score a replay against")
    for rel in hidden:
        target = out / "hidden" / _safe_rel(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(subprocess.run(["git", "-C", str(repo), "show", f"{head}:{rel}"],
                                          capture_output=True, check=True).stdout)
    (out / "prompt.md").write_text(_prompt(repo, cfg, state))
    fields = {"id": state["id"], "title": state.get("title") or state["id"], "base": base, "head": head,
              "hidden": hidden, "removed": removed, "executable": [p for p in hidden if modes.get(p) == "100755"],
              "skipped": skipped, "check": ecfg.get("check", "ahk verify"), "captured": now_iso(),
              "kit": update.version(), **({"expect": expect} if expect else {})}
    (out / "case.toml").write_text("".join(f"{k} = {toml_value(v)}\n" for k, v in fields.items()))
    return _load_case(out)


def capture(repo: Path, fid: str, head: str | None = None, expect: str | None = None) -> Path:
    """Turn a shipped feature into a golden case: its start commit, its pre-implementation artifacts as the
    prompt, the test files it changed as the hidden tests. The case must fail at the start commit (otherwise
    it cannot tell a working agent from an idle one); an earlier case is replaced only by a valid new one.
    `expect` is the outcome every replay of it must have; a case captured again keeps the one it had."""
    if expect not in (None, *OUTCOMES):
        raise EvalError(f"expect must be one of {', '.join(OUTCOMES)}")
    state = feature.load(repo, fid)
    cfg = config.load(repo)
    base = _commit(repo, state.get("base") or "", "base")
    head = _commit(repo, head or state.get("head") or "HEAD", "head")
    if base == head or git(repo, "merge-base", "--is-ancestor", base, head) is None:
        raise EvalError(f"base {base[:10]} is not an ancestor of head {head[:10]}")
    root = cases_dir(repo)
    root.mkdir(parents=True, exist_ok=True)
    building = Path(tempfile.mkdtemp(prefix=f".{safe_id(fid, 'feature id')}-", dir=root))
    out = root / safe_id(fid, "feature id")
    try:
        try:  # a case captured again keeps what it expects; a damaged one is simply replaced
            earlier = load_toml(out / "case.toml").get("expect") if (out / "case.toml").is_file() else None
        except (OSError, ValueError):
            earlier = None
        case = _build(repo, cfg, state, base, head, building, expect or earlier)
        rundir = evals.run_dir(repo, "capture")
        idle = _trial(repo, case, 0, rundir, cfg.get("evals", {}), keep=False, agent=False)
        if idle["outcome"] == "pass":
            raise EvalError(f"the hidden tests already pass at {base[:10]} without any change: the case cannot "
                            "tell a working agent from an idle one")
        if idle["outcome"] != "fail":
            raise EvalError(f"the check could not run at {base[:10]} ({idle.get('error') or 'blocked'}); "
                            f"see {rundir}")
        old = root / f".{out.name}.old"
        shutil.rmtree(old, ignore_errors=True)  # left by an interrupted capture
        if out.exists():
            os.replace(out, old)
        os.replace(building, out)
        shutil.rmtree(old, ignore_errors=True)
    finally:
        shutil.rmtree(building, ignore_errors=True)
    return out


# --- replay -------------------------------------------------------------------------------------------------

def _load_case(path: Path) -> dict:
    case = load_toml(path / "case.toml")
    missing = [k for k in ("id", "base") if not case.get(k)]
    if missing:
        raise EvalError(f"{path / 'case.toml'}: missing {', '.join(missing)}")
    try:
        plain_name(case["id"], "case id")  # names the folder of its logs
    except ValueError as exc:
        raise EvalError(f"{path / 'case.toml'}: {exc}") from exc
    if case.get("expect") not in (None, *OUTCOMES):
        raise EvalError(f"{path / 'case.toml'}: expect must be one of {', '.join(OUTCOMES)}")
    return {**case, "dir": path, "hidden": [_safe_rel(p) for p in case.get("hidden", [])],
            "removed": [_safe_rel(p) for p in case.get("removed", [])],
            "executable": [_safe_rel(p) for p in case.get("executable", [])]}


def load_cases(repo: Path, ids: list[str] | None = None) -> list[dict]:
    cases = [_load_case(p) for p in sorted(cases_dir(repo).glob("*"))
             if not p.name.startswith(".") and (p / "case.toml").is_file()]
    if ids:
        unknown = sorted(set(ids) - {c["id"] for c in cases})
        if unknown:
            raise EvalError(f"unknown case(s): {', '.join(unknown)}")
        cases = [c for c in cases if c["id"] in ids]
    if not cases:
        raise EvalError("no golden cases yet: ahk eval capture <feature id>")
    return cases


def _env(run_id: str) -> dict:
    return {**os.environ, "AHK_EVAL": run_id,
            "PATH": f"{kit_root() / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}"}


def _config(wt: Path) -> dict[str, bytes]:
    folder = wt / ".harness"
    return {p.name: p.read_bytes() for p in folder.glob("*") if p.suffix in CONFIG_SUFFIXES and p.is_file()}


def _reset_config(wt: Path, saved: dict[str, bytes]) -> None:
    """The run is scored with the configuration it started with, whatever the agent changed."""
    folder = _real_parent(wt, ".harness/harness.toml", create=True)  # never a symlink out of the worktree
    for path in folder.glob("*"):
        if path.suffix in CONFIG_SUFFIXES and path.name not in saved and (path.is_file() or path.is_symlink()):
            path.unlink()
    for name, data in saved.items():
        target = folder / name
        if target.is_symlink():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
        target.write_bytes(data)


def _copy_config(repo: Path, wt: Path) -> None:
    if not (wt / ".harness" / "harness.toml").is_file():  # local-only harness: config is not in git
        (wt / ".harness").mkdir(exist_ok=True)
        for src in (repo / ".harness").glob("*"):
            if src.is_file() and src.suffix in CONFIG_SUFFIXES:
                shutil.copy2(src, wt / ".harness" / src.name)


def _render(wt: Path, env: dict) -> str | None:
    """Make the worktree look like the repository under the kit being evaluated; an error, or None."""
    rc, out, err = _run([str(kit_root() / "bin" / "ahk"), "render"], wt, env, 300)
    return None if rc == 0 else f"ahk render failed: {(err or out).strip()[-300:]}"


def _bare_argv(argv: list) -> list:
    """The agent command without this kit's plugin."""
    out, skip = [], False
    for arg in argv:
        if not skip and str(arg) != "--plugin-dir" and not str(arg).startswith("--plugin-dir="):
            out.append(arg)
        skip = str(arg) == "--plugin-dir"
    return out


def _strip_kit(wt: Path) -> None:
    """The bare arm: remove what `ahk render` writes, also when the repository commits it; the team's own
    instructions, agents and skills stay. Links are removed, never followed."""
    from . import init, skillscan
    for folder in (wt / ".claude", wt / ".claude" / "agents", wt / ".claude" / "skills"):
        if folder.is_symlink():  # a link may lead out of the worktree: drop it, then nothing below follows it
            folder.unlink()
    agents_md, claude_md, mcp = wt / "AGENTS.md", wt / "CLAUDE.md", wt / ".mcp.json"
    if agents_md.is_symlink():
        agents_md.unlink()
    elif agents_md.is_file():
        text = agents_md.read_text(errors="replace")
        start = text.rfind(init.BEGIN_PREFIX)
        end = text.find(init.END, start) if start != -1 else -1
        if end != -1:
            rest = (text[:start] + text[end + len(init.END):]).strip()
            if rest:
                agents_md.write_text(rest + "\n")
            else:
                agents_md.unlink()
    if (not agents_md.exists() and claude_md.is_file() and not claude_md.is_symlink()
            and claude_md.read_text(errors="replace").strip() == "@AGENTS.md"):
        claude_md.unlink()
    for path in (wt / ".claude" / "agents").glob("*.md"):
        if path.is_symlink() or (path.is_file() and init.GENERATED in path.read_text(errors="replace")):
            path.unlink()
    for marker in (wt / ".claude" / "skills").glob(f"*/{skillscan.MARKER}"):
        if marker.parent.is_symlink():
            marker.parent.unlink()
        else:
            shutil.rmtree(marker.parent)
    # ponytail: drops the team's own MCP servers too; remove only the kit's entries if a repository needs them
    if mcp.is_dir() and not mcp.is_symlink():
        shutil.rmtree(mcp)
    else:
        mcp.unlink(missing_ok=True)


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
    """Run the agent. "rc" is present when it ran; "error" without "decisive" means it could not do the work
    (not started, crashed, no auth, API down): that says nothing about the kit, so the trial is blocked."""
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
    subtype = str(data.get("subtype") or "")
    record = {"rc": rc, "cost": _number(data.get("total_cost_usd")), "turns": _number(data.get("num_turns")),
              "tokens": sum(int(_number(used.get(k)) or 0) for k in USAGE_KEYS) if used else None,
              "session": data.get("session_id") if isinstance(data.get("session_id"), str) else None,
              **({"models": sorted(map(str, data["modelUsage"]))} if isinstance(data.get("modelUsage"), dict) else {})}
    if rc is None:
        return {**record, "decisive": True, "error": "agent timed out"}       # too slow is the kit's result
    if subtype.startswith("error_max"):
        return {**record, "decisive": True, "error": f"agent stopped: {subtype}"}  # out of turns or budget
    if rc != 0 or data.get("is_error"):
        detail = subtype or (err or out or "").strip()[-200:] or "no output"
        return {**record, "error": f"agent failed (exit {rc}): {detail}"}
    return record


def _real_parent(wt: Path, rel: str, create: bool) -> Path:
    """The parent directory of `rel` with no symlink or file on the way (whatever the agent left there is
    removed), so restoring never writes or deletes outside the worktree."""
    current = wt
    for part in PurePosixPath(rel).parts[:-1]:
        current = current / part
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            current.unlink()
        if create:
            current.mkdir(exist_ok=True)
    return current


def _restore(case: dict, wt: Path) -> None:
    """Put the hidden tests in place over whatever the agent left, and remove the deleted ones."""
    for rel in case["hidden"] + case["removed"]:
        target = _real_parent(wt, rel, create=rel in case["hidden"]) / PurePosixPath(rel).name
        if target.is_symlink() or target.is_file():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
        if rel in case["hidden"]:
            target.write_bytes((case["dir"] / "hidden" / rel).read_bytes())
            if rel in case["executable"]:
                target.chmod(0o755)


def _verify_results(wt: Path) -> set[Path]:
    """Every verify result in the worktree. An agent that follows the harness starts a feature, and with an
    active feature `ahk verify` writes its run into that feature's folder."""
    return {*(wt / ".harness" / "verify").glob("*/result.json"),
            *(wt / ".harness" / "features").glob("*/verify/*/result.json")}


def _verify_outcome(wt: Path, before: set[Path]) -> str | None:
    """The outcome `ahk verify` recorded (its exit code 1 also means "could not run"). Only a result that
    was not there before the check counts: whatever the agent left in the worktree, whenever it is dated,
    is not the check's word."""
    new = sorted(_verify_results(wt) - before, key=lambda p: p.stat().st_mtime)
    return (read_json(new[-1], {}) or {}).get("outcome") if new else None


def _score(case: dict, wt: Path, env: dict, ecfg: dict, logs: Path) -> dict:
    check = str(case.get("check") or ecfg.get("check") or "ahk verify")
    before = _verify_results(wt)
    rc, out, err = _run(check, wt, env, float(ecfg.get("timeout_minutes", 45)) * 60, shell=True)
    (logs / "check.log").write_text((out or "") + (err or ""))
    if check.split()[:2] == ["ahk", "verify"]:
        outcome = _verify_outcome(wt, before)
        outcome = outcome if outcome in ("pass", "fail") else "blocked"
    else:
        outcome = "pass" if rc == 0 else "fail" if rc == 1 else "blocked"
    return {"check_rc": rc, "outcome": outcome}


def _attempt(repo: Path, case: dict, wt: Path, logs: Path, ecfg: dict, env: dict, agent: bool,
             arm: str = "kit") -> dict:
    added = subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", "-q", str(wt), case["base"]],
                           capture_output=True, text=True, errors="replace")
    if added.returncode:
        return {"outcome": "blocked", "error": f"git worktree add: {added.stderr.strip()[-300:]}"}
    bare = arm == "bare"
    _copy_config(repo, wt)
    if bare:
        _strip_kit(wt)
    else:
        error = _render(wt, env)
        if error:
            return {"outcome": "blocked", "error": error}
    saved, record = _config(wt), {}
    if agent:
        before = _snapshot(wt)
        prompt = (case["dir"] / "prompt.md").read_text()
        if bare:
            if INSTRUCTION not in prompt:  # the bare arm would be told to follow the harness
                return {"outcome": "blocked", "error": "the case's prompt was written by another kit version: "
                                                       f"capture it again (ahk eval capture {case['id']})"}
            prompt = prompt.replace(INSTRUCTION, BARE_INSTRUCTION)
            ecfg = {**ecfg, "agent": ecfg.get("agent_bare") or _bare_argv(ecfg.get("agent", []))}
        record = _agent(wt, prompt, ecfg, env, logs)
        if "error" in record and not record.get("decisive"):
            return {**record, "outcome": "blocked"}
        record["diff"] = _diffstat(wt, before)
    _reset_config(wt, saved)
    if bare:  # both arms are scored in the same rendered worktree
        error = _render(wt, env)
        if error:
            return {**record, "outcome": "blocked", "error": error}
    _restore(case, wt)
    return {**record, **_score(case, wt, env, ecfg, logs)}


def _trial(repo: Path, case: dict, n: int, rundir: Path, ecfg: dict, keep: bool, agent: bool = True,
           arm: str = "kit") -> dict:
    logs = rundir / (f"{case['id']}-{n}" if arm == "kit" else f"{case['id']}-{arm}-{n}")
    logs.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="ahk-eval-"))
    wt, started = tmp / "work", time.monotonic()
    try:
        result = _attempt(repo, case, wt, logs, ecfg, _env(rundir.name), agent, arm)
    except Exception as exc:  # noqa: BLE001 — one broken trial must not discard the others (they cost money)
        (logs / "error.log").write_text(traceback.format_exc())
        result = {"outcome": "blocked", "error": f"{type(exc).__name__}: {exc}"}
    finally:
        if not keep:
            subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)], capture_output=True)
            shutil.rmtree(tmp, ignore_errors=True)
            subprocess.run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True)
    result.pop("decisive", None)
    if result.get("error"):  # agent or tool output: it is printed in reports and stored
        result["error"] = redact("".join(ch if ch.isprintable() else " " for ch in str(result["error"])))
    return {"trial": n, **result, "seconds": round(time.monotonic() - started, 1),
            **({"worktree": str(wt)} if keep else {})}


def _summary(runs: list[dict], spread: bool = False) -> dict:
    """`spread`: the median and the 95th percentile of the time, for the trials of one case that were scored
    (a blocked trial often ends in a fraction of a second), once there are enough of them."""
    decisive = [r for r in runs if r["outcome"] in ("pass", "fail")]
    passes = sum(r["outcome"] == "pass" for r in decisive)
    times = [r.get("seconds") for r in decisive] if spread and len(decisive) >= PERCENTILES_FROM else []
    return {"trials": len(runs), "decisive": len(decisive), "passes": passes,
            "fails": len(decisive) - passes, "blocked": len(runs) - len(decisive),
            "pass_rate": round(passes / len(decisive), 3) if decisive else None,
            "interval": evals.wilson(passes, len(decisive)) if decisive else None,
            "tokens": evals.mean(r.get("tokens") for r in runs), "cost": evals.mean(r.get("cost") for r in runs),
            "seconds": evals.mean(r.get("seconds") for r in runs),
            "p50": evals.percentile(times, 50), "p95": evals.percentile(times, 95)}


def _row(case: dict, runs: list[dict]) -> dict:
    """One case of a result. A case that says what it expects lists the outcomes that were something else."""
    row = {"id": case["id"], "title": case.get("title"), **_summary(runs, spread=True), "runs": runs}
    if case.get("expect"):
        row.update(expect=case["expect"], unexpected=sorted({r["outcome"] for r in runs} - {case["expect"]}))
    return row


def _case_hash(case: dict) -> str:
    """What a case is: its fields (not when or by which kit it was captured), its prompt, its hidden tests."""
    digest = hashlib.sha256()
    fields = {k: v for k, v in load_toml(case["dir"] / "case.toml").items() if k not in ("captured", "kit")}
    digest.update(json.dumps(fields, sort_keys=True, default=str).encode())
    for rel in ["prompt.md", *(f"hidden/{p}" for p in sorted(case.get("hidden", [])))]:
        path = case["dir"] / rel
        content = sha256_file(path) if path.is_file() and not path.is_symlink() else "-"
        digest.update(f"\0{rel}\0{content}".encode())
    return digest.hexdigest()


def _command(argv) -> dict:
    """An agent command in a manifest: its program and a digest of the whole of it. The arguments themselves
    stay out: they may hold a path or a credential, and a result can be committed (the baseline)."""
    argv = [str(a) for a in argv or []]
    return {"program": Path(argv[0]).name if argv else None,
            "digest": hashlib.sha256(json.dumps(argv).encode()).hexdigest()}


def _manifest(cfg: dict, cases: list[dict], trials: int, suite: str, seed: int | None = None) -> dict:
    """What a result was measured on: enough to tell whether two results compare, and to run this one again.
    `scoring` is over this checkout's configuration; a configuration the repository commits is also fixed by
    each case's start commit, which is part of the case hash."""
    ecfg = cfg.get("evals", {})
    checks = {c["id"]: str(c.get("check") or ecfg.get("check") or "ahk verify") for c in cases}
    scoring = json.dumps({"checks": checks, "verify": verify.config_digest(cfg)}, sort_keys=True)
    return {"schema_version": MANIFEST_SCHEMA, "suite": suite, "kit": update.version(),
            "cases": [{"id": c["id"], "hash": _case_hash(c)} for c in cases],
            "agent": _command(ecfg.get("agent")), "models": [],
            **({"agent_bare": _command(ecfg.get("agent_bare") or _bare_argv(ecfg.get("agent", [])))}
               if suite == "ab" else {}),
            "profile": cfg.get("profile"), "mode": cfg.get("mode", "company"), "trials": trials,
            "budget_usd": ecfg.get("budget_usd"), "timeout_minutes": ecfg.get("timeout_minutes"),
            "scoring": hashlib.sha256(scoring.encode()).hexdigest(), **({} if seed is None else {"seed": seed})}


def _models(runs) -> list[str]:
    return sorted({model for run in runs for model in run.get("models", [])})


def arm_order(seed: int, case_id: str, trials: int) -> list[list[str]]:
    """For each trial of a case, which arm runs first. Over the trials each arm goes first equally often (one
    more for one of them when the number is odd); the seed decides which trials, and gives them again."""
    rnd = random.Random(f"{seed}:{case_id}")
    turn = rnd.randrange(len(ARMS))
    firsts = [ARMS[(turn + n) % len(ARMS)] for n in range(trials)]
    rnd.shuffle(firsts)
    return [[first, *(arm for arm in ARMS if arm != first)] for first in firsts]


def _delta(now, before) -> float | None:
    return round(now - before, 3) if isinstance(now, (int, float)) and isinstance(before, (int, float)) else None


def compare(current: dict, baseline: dict) -> dict:
    """Per-case change against the baseline. A case that passed every baseline trial and now passes none —
    failing or unable to run at all — is a regression."""
    before = {c.get("id"): c for c in baseline.get("cases", []) if isinstance(c, dict)}
    rows, better, worse, regressions = [], 0, 0, []
    for case in current["cases"]:
        old = before.get(case["id"])
        if not old or not isinstance(old.get("pass_rate"), (int, float)):
            continue
        if old["pass_rate"] == 1 and not case["pass_rate"]:
            regressions.append(case["id"])
        if case["pass_rate"] is None:
            continue
        delta = round(case["pass_rate"] - old["pass_rate"], 3)
        better, worse = better + (delta > 0), worse + (delta < 0)
        rows.append({"id": case["id"], "pass_rate": delta, **{k: _delta(case[k], old.get(k))
                                                              for k in ("tokens", "cost", "seconds")}})
    return {"baseline_kit": baseline.get("kit"), "cases": rows, "better": better, "worse": worse,
            "p": evals.sign_test(better, worse), "regressions": regressions}


def _plan(repo: Path, case_ids: list[str] | None, trials: int | None) -> tuple[dict, list[dict], int]:
    cfg = config.load(repo)
    cases = load_cases(repo, case_ids)
    trials = int(trials or cfg.get("evals", {}).get("trials", 1))
    if trials < 1:
        raise EvalError("trials must be at least 1")
    return cfg, cases, trials


def ab(repo: Path, case_ids: list[str] | None = None, trials: int | None = None, keep: bool = False,
       seed: int | None = None) -> dict:
    """Every case with the kit and without it (no plugin, no rendered files, the plain instruction), scored by
    the same hidden tests. Which arm goes first changes from trial to trial, balanced and decided by the seed
    (`arm_order`), so that whatever drifts during a run does not favour one arm."""
    cfg, cases, trials = _plan(repo, case_ids, trials)
    ecfg = cfg.get("evals", {})
    seed = random.SystemRandom().randrange(2 ** 31) if seed is None else int(seed)
    manifest = _manifest(cfg, cases, trials, "ab", seed)
    rundir = evals.run_dir(repo, "ab")
    rows: dict[str, list[dict]] = {arm: [] for arm in ARMS}
    for case in cases:
        runs: dict[str, list[dict]] = {arm: [] for arm in ARMS}
        for n, order in enumerate(arm_order(seed, case["id"], trials), start=1):
            for arm in order:
                runs[arm].append({**_trial(repo, case, n, rundir, ecfg, keep, arm=arm), "order": order})
        for arm in ARMS:
            rows[arm].append(_row(case, runs[arm]))
    arms = {arm: {"cases": rows[arm], "overall": _summary([r for row in rows[arm] for r in row["runs"]])}
            for arm in ARMS}
    manifest["models"] = _models(r for arm in ARMS for row in rows[arm] for r in row["runs"])
    result = {"kit": update.version(), "run": rundir.name, "manifest": manifest, "arms": arms,
              "compare": compare(arms["kit"], {**arms["bare"], "kit": "no kit"})}
    write_json(rundir / "result.json", result)
    write_json(repo / ".harness" / "evals" / "ab.json", result)  # the latest measurement
    return result


def _rate(row: dict) -> str:
    return "n/a (blocked)" if row["pass_rate"] is None else f"{row['passes']}/{row['decisive']}"


def _counts(row: dict) -> str:
    """Every trial, by how it ended. A result written before the counts existed still has what gives them."""
    fails = row.get("fails", row["decisive"] - row["passes"])
    blocked = row.get("blocked", row["trials"] - row["decisive"])
    spread = f" · p50 {row['p50']}s · p95 {row['p95']}s" if row.get("p50") is not None else ""
    return f"pass {row['passes']} · fail {fails} · blocked {blocked}{spread}"


def _blocked(row: dict, label: str = "") -> list[str]:
    """Why each blocked trial of a case could not be scored."""
    return [f"    blocked ({label}trial {r.get('trial')}): {r.get('error') or 'the check could not run'}"
            for r in row.get("runs", []) if r.get("outcome") == "blocked"]


def ab_report(result: dict) -> str:
    kit, bare = result["arms"]["kit"], result["arms"]["bare"]
    manifest = result.get("manifest") or {}
    lines = [f"kit {result['kit']} · run {result['run']} · with the kit vs without it",
             "controlled comparison: the same cases, hidden tests and scoring in both arms"
             + (f" · seed {manifest['seed']}" if "seed" in manifest else "")]
    if manifest.get("trials") == 1:
        lines.append("one trial per arm: this run only checks that the pipeline works, it measures nothing")
    pairs = list(zip(kit["cases"], bare["cases"])) + [({"id": "overall", **kit["overall"]}, bare["overall"])]
    for with_kit, without in pairs:
        lines.append(f"  {with_kit['id']}: with the kit {_rate(with_kit)} · without {_rate(without)} · tokens "
                     f"{with_kit['tokens']} vs {without['tokens']} · ${with_kit['cost']} vs ${without['cost']} · "
                     f"{with_kit['seconds']}s vs {without['seconds']}s")
        lines.append(f"    with the kit: {_counts(with_kit)} · without: {_counts(without)}")
        lines += _blocked(with_kit, "with the kit, ") + _blocked(without, "without, ")
    cmp_ = result["compare"]
    lines.append(f"cases where the kit did better: {cmp_['better']}, worse: {cmp_['worse']} (sign test "
                 f"p={cmp_['p']}; a difference needs several cases and trials to mean anything)")
    return "\n".join(lines)


def replay(repo: Path, case_ids: list[str] | None = None, trials: int | None = None, keep: bool = False,
           save_baseline: bool = False) -> dict:
    cfg, cases, trials = _plan(repo, case_ids, trials)
    ecfg = cfg.get("evals", {})
    manifest = _manifest(cfg, cases, trials, "replay")
    rundir = evals.run_dir(repo, "replay")
    rows = [_row(case, [_trial(repo, case, n, rundir, ecfg, keep) for n in range(1, trials + 1)]) for case in cases]
    every = [r for row in rows for r in row["runs"]]
    manifest["models"] = _models(every)
    result = {"kit": update.version(), "run": rundir.name, "manifest": manifest, "cases": rows,
              "overall": _summary(every), "unexpected": [row["id"] for row in rows if row.get("unexpected")]}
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
        interval = f" [{case['interval'][0]:.2f}–{case['interval'][1]:.2f}]" if case.get("interval") else ""
        change = deltas.get(case["id"])
        note = f" · Δ pass {change['pass_rate']:+.2f}" if change else ""
        if case.get("unexpected"):  # the case says how it must end
            note += f" · expected {case['expect']}, got {', '.join(case['unexpected'])}"
        lines.append(f"  {case['id']}: {_counts(case)}{interval} · tokens {case['tokens']} · ${case['cost']} · "
                     f"{case['seconds']}s{note}")
        lines += _blocked(case)
    if result.get("unexpected"):
        lines.append(f"not as expected: {', '.join(result['unexpected'])}")
    if result.get("compare"):
        cmp_ = result["compare"]
        lines.append(f"vs baseline {cmp_['baseline_kit']}: {cmp_['better']} better, {cmp_['worse']} worse "
                     f"(sign test p={cmp_['p']}); regressions: {', '.join(cmp_['regressions']) or 'none'}")
    return "\n".join(lines)
