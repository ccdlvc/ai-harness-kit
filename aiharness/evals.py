"""Evaluation: productivity metrics from local logs, a task regression set, offline retrieval metrics, and
the statistics shared with the golden-feature replay (replay.py)."""
from __future__ import annotations

import datetime as _dt
import math
import subprocess
import time
from collections import Counter
from pathlib import Path

from . import config, context, egress, events
from .judge import ledger
from .util import (deep_merge, harness_home, kit_root, load_toml, read_json, read_jsonl, sha256_text, toml_value,
                   write_json)

Z95 = 1.96
METRICS = ("hit_rate", "recall", "mrr")


def metrics(repo: Path) -> dict:
    log = events.read(repo)
    first_verify: dict = {}
    for e in log:
        if e["type"].startswith("verify_") and e.get("feature") not in first_verify:
            first_verify[e.get("feature")] = e["type"] == "verify_pass"
    entries = ledger.read(repo)
    corrections = [e for e in read_jsonl(harness_home() / "feedback" / "events.jsonl") if e.get("repo") == repo.name]
    return {
        "features_done": sum(1 for e in log if e["type"] == "feature_done"),
        "stages_recorded": sum(1 for e in log if e["type"] == "stage_recorded"),
        "first_pass_verify_rate": round(sum(first_verify.values()) / len(first_verify), 3) if first_verify else None,
        "judge_overrides": sum(1 for e in entries if e.get("human", {}).get("override")),
        "developer_corrections": len(corrections),
        "retrieval_precision": context.precision(repo),
        "experience_promoted": sum(1 for e in log if e["type"] in ("experience_promoted", "experience_merged")),
        "review_changes_requested": sum(1 for e in log if e["type"] == "review_changes_requested"),
        "stale_events": sum(1 for e in log if e["type"] == "stale"),
        "context_shares": learned_shares(repo),
    }


def learned_shares(repo: Path) -> dict | None:
    """Per task type, the source shares the context log has moved away from the recipe (None: none yet)."""
    cfg = config.load(repo)
    learned = {}
    for ttype, recipe in load_toml(kit_root() / "core" / "context.toml").get("recipes", {}).items():
        shares = deep_merge(recipe, cfg.get("context", {}).get("recipes", {}).get(ttype, {}))["shares"]
        moved = context.learned_shares(repo, ttype, shares, cfg)
        if any(abs(float(moved[k]) - float(shares[k])) >= 0.05 for k in context.ADAPTIVE if k in shares):
            learned[ttype] = {k: {"recipe": shares[k], "learned": round(float(moved[k]), 1)}
                              for k in context.ADAPTIVE if k in shares}
    return learned or None


def _dir(repo: Path) -> Path:
    return repo / ".harness" / "evals"


def run_dir(repo: Path, suite: str) -> Path:
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    return _dir(repo) / "runs" / f"{stamp}-{suite}"


def run(repo: Path, tasks_file: Path | None = None, timeout: int = 1800) -> dict:
    tasks = load_toml(tasks_file or _dir(repo) / "tasks.toml").get("tasks", [])
    baseline = read_json(_dir(repo) / "baseline.json", {})
    results = []
    for task in tasks:
        t0 = time.time()
        try:
            proc = subprocess.run(task["command"], shell=True, cwd=repo, capture_output=True, text=True, timeout=timeout)
            passed = proc.returncode == 0 and task.get("expect", "") in proc.stdout
        except subprocess.TimeoutExpired:
            passed = False
        results.append({"id": task["id"], "passed": passed, "seconds": round(time.time() - t0, 1)})
    regressions = [r["id"] for r in results if baseline.get(r["id"]) is True and not r["passed"]]
    result = {"tasks": results, "regressions": regressions,
              "pass_rate": round(sum(r["passed"] for r in results) / len(results), 3) if results else None}
    write_json(_dir(repo) / "last.json", result)
    return result


def save_baseline(repo: Path, result: dict) -> None:
    write_json(_dir(repo) / "baseline.json", {r["id"]: r["passed"] for r in result["tasks"]})


# --- statistics ---------------------------------------------------------------------------------------------

def wilson(successes: int, trials: int, z: float = Z95) -> tuple[float, float]:
    """95% Wilson score interval for a pass rate: honest at the small trial counts agent runs afford."""
    if not trials:
        return (0.0, 1.0)
    p = successes / trials
    denom = 1 + z * z / trials
    centre = (p + z * z / (2 * trials)) / denom
    half = z * math.sqrt(p * (1 - p) / trials + z * z / (4 * trials * trials)) / denom
    return (round(max(0.0, centre - half), 3), round(min(1.0, centre + half), 3))


def sign_test(better: int, worse: int) -> float:
    """Two-sided p-value that `better` vs `worse` cases (ties dropped) is only noise."""
    n = better + worse
    if not n:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(min(better, worse) + 1)) / 2 ** n
    return float(f"{min(1.0, 2 * tail):.4g}")  # significant digits: a tiny p-value never reads as 0


def percentile(values, q: float) -> float | None:
    """Nearest-rank percentile: a value that was measured, never an interpolation between two runs."""
    values = sorted(v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool))
    return values[max(0, math.ceil(q / 100 * len(values)) - 1)] if values else None


def mean(values) -> float | None:
    values = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return round(sum(values) / len(values), 3) if values else None


# --- retrieval ----------------------------------------------------------------------------------------------

def _retrieval_file(repo: Path) -> Path:
    return _dir(repo) / "retrieval.toml"


def _matches(expected: str, item: dict) -> bool:
    """An expectation names an item id, or a document path (whole, or its trailing path segments)."""
    path = str(item.get("ref") or "").split("#", 1)[0]
    return expected in (item["id"], item.get("ref")) or bool(path) and (path == expected or path.endswith("/" + expected))


def _score(repo: Path, case: dict) -> dict:
    """One run of a case: its scores, the time of the prepare and of expanding what it expected, the engine."""
    t0 = time.monotonic()
    pack = context.prepare(repo, case["query"], stage=case.get("stage"), task_type_=case.get("task_type"),
                           record=False)
    prepared = time.monotonic() - t0
    expect = [str(e) for e in case.get("expect", [])]
    ranks = [next((i + 1 for i, item in enumerate(pack["items"]) if _matches(e, item)), None) for e in expect]
    found = [r for r in ranks if r]
    cfg = config.load(repo)
    t0 = time.monotonic()  # what expand does once it has the entry: the guard again, with the current rules
    egress.guard(repo, cfg, [pack["items"][r - 1] for r in found], log=False)
    retrieval_ = pack.get("retrieval") or {}
    return {"id": case.get("id") or sha256_text(case["query"])[:8], "hit": bool(found),
            "recall": round(len(found) / len(expect), 3) if expect else None,
            "rr": round(1 / min(found), 3) if found else 0.0, "tokens": pack["tokens"],
            "seconds": prepared, "expand_seconds": time.monotonic() - t0,
            "engine": retrieval_.get("engine"), "fallback": retrieval_.get("fallback")}


def _case(repo: Path, case: dict, runs: int) -> tuple[dict, list[dict]]:
    """A case run `runs` times: its row (scores averaged over the runs, time percentiles) and the runs."""
    done = [_score(repo, case) for _ in range(runs)]
    row = {**done[0], **{k: mean(float(r[k]) for r in done) for k in ("hit", "rr", "tokens")},
           "recall": mean(r["recall"] for r in done) if done[0]["recall"] is not None else None,
           "runs": runs, "prepare_p50": _p(done, "seconds", 50), "prepare_p95": _p(done, "seconds", 95)}
    for key in ("seconds", "expand_seconds", "engine", "fallback"):
        row.pop(key)
    return row, done


def _p(runs: list[dict], key: str, q: float) -> float | None:
    value = percentile([r[key] for r in runs], q)
    return round(value, 4) if value is not None else None


def retrieval(repo: Path, save_baseline: bool = False, runs: int = 1) -> dict:
    """Offline retrieval metrics over .harness/evals/retrieval.toml, compared with the saved baseline; each
    case runs `runs` times, for the time percentiles and how often each engine answered."""
    cases = load_toml(_retrieval_file(repo)).get("case", [])
    rows, done = [], []
    for case in cases:
        try:
            row, case_runs = _case(repo, case, max(1, runs))
        except (KeyError, ValueError, TypeError) as exc:  # a malformed case is reported, not fatal
            rows.append({"id": case.get("id", "?"), "error": f"{type(exc).__name__}: {exc}"})
            continue
        rows.append(row)
        done += case_runs
    scored = [r for r in rows if r.get("recall") is not None]
    result = {"cases": rows, "metrics": {
        "cases": len(scored), "hit_rate": mean(float(r["hit"]) for r in scored),
        "recall": mean(r["recall"] for r in scored), "mrr": mean(r["rr"] for r in scored),
        "tokens": mean(r.get("tokens") for r in rows), "runs": max(1, runs),
        "prepare_p50": _p(done, "seconds", 50), "prepare_p95": _p(done, "seconds", 95),
        "expand_p50": _p(done, "expand_seconds", 50), "expand_p95": _p(done, "expand_seconds", 95),
        "engines": dict(Counter(r["engine"] for r in done if r["engine"])),
        "fallbacks": dict(Counter(r["fallback"] for r in done if r["fallback"]))}}
    baseline_file = _dir(repo) / "baseline-retrieval.json"
    baseline = read_json(baseline_file, None)
    tolerance = float(config.load(repo).get("evals", {}).get("retrieval_tolerance", 0.02))
    before = (baseline.get("metrics") or {}) if isinstance(baseline, dict) else {}
    result["regressions"] = [k for k in METRICS if isinstance(before.get(k), (int, float))   # nothing scored = lost
                             and (result["metrics"][k] is None or result["metrics"][k] < before[k] - tolerance)]
    write_json(run_dir(repo, "retrieval") / "result.json", result)
    if save_baseline:
        write_json(baseline_file, {"metrics": result["metrics"], "cases": rows})
    return result


def _packs_with_expansions(log: list[dict]) -> list[dict]:
    packs: list[dict] = []
    named: dict[str, dict] = {}  # an expansion counts for the pack it names, else for the last one
    for e in log:
        if e.get("kind") == "pack":
            packs.append({"query": str(e.get("query") or ""), "stage": e.get("stage"), "task_type": e.get("task_type"),
                          "injected": set(e.get("injected") or []), "expect": []})
            if e.get("pack"):
                named[str(e["pack"])] = packs[-1]
        elif e.get("kind") == "expand" and packs:
            pack = named.get(str(e.get("pack")), packs[-1])
            if e.get("id") in pack["injected"] and e["id"] not in pack["expect"]:
                pack["expect"].append(e["id"])
    return [p for p in packs if p["expect"] and p["query"]]


def mine(repo: Path) -> list[dict]:
    """Append retrieval cases from the context log: a pack whose items were then expanded."""
    path = _retrieval_file(repo)
    known = {c.get("query") for c in load_toml(path).get("case", [])}
    added = []
    for pack in _packs_with_expansions(read_jsonl(repo / ".harness" / "context" / "log.jsonl")):
        if pack["query"] in known:
            continue
        known.add(pack["query"])
        added.append({"id": f"mined-{sha256_text(pack['query'])[:8]}", "query": pack["query"],
                      **{k: pack[k] for k in ("stage", "task_type") if pack[k]}, "expect": pack["expect"]})
    if added:
        path.parent.mkdir(parents=True, exist_ok=True)
        text = path.read_text() if path.exists() else ""
        blocks = ["[[case]]\n" + "".join(f"{k} = {toml_value(v)}\n" for k, v in c.items()) for c in added]
        path.write_text(text + ("\n" if text and not text.endswith("\n\n") else "") + "\n".join(blocks))
    return added
