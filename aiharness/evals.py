"""Evaluation: productivity metrics from local logs, and a task regression set for harness changes."""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

from . import context, events
from .judge import ledger
from .util import harness_home, load_toml, read_json, read_jsonl, write_json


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
    }


def _dir(repo: Path) -> Path:
    return repo / ".harness" / "evals"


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
