"""Decision ledger: every judge call and human decision, training-ready (design §4.1).

Stores references, never content: `context_refs` point at sources with revisions.
"""
from __future__ import annotations

from pathlib import Path

from ..util import append_jsonl, now_iso, read_jsonl


def path(repo: Path) -> Path:
    return repo / ".harness" / "ledger.jsonl"


def record(repo: Path, *, feature: str | None, stage: str | None, kind: str, task: str,
           candidates: list[str] | None = None, result: dict | None = None,
           human: dict | None = None, context_refs: list[str] | None = None,
           profile: str | None = None) -> dict:
    existing = [e for e in read_jsonl(path(repo)) if e.get("feature") == feature and e.get("stage") == stage]
    entry = {
        "id": f"{feature or '-'}/{stage or '-'}/{len(existing) + 1:03d}",
        "at": now_iso(),
        "repo": repo.name,
        "profile": profile,
        "feature": feature,
        "stage": stage,
        "kind": kind,
        "state": {"task": task[:500], "context_refs": context_refs or []},
        "candidates": candidates or [],
        "jev": result or {},
        "human": human or {},
        "outcome": {"label": "unknown"},
    }
    append_jsonl(path(repo), entry)
    return entry


def read(repo: Path) -> list[dict]:
    return read_jsonl(path(repo))


def label_outcome(repo: Path, entry_id: str, label: str, evidence: str) -> bool:
    """Rewrite the ledger with an outcome label (good|bad|unknown) for one entry."""
    entries = read(repo)
    hit = False
    for entry in entries:
        if entry["id"] == entry_id:
            entry["outcome"] = {"label": label, "evidence": evidence, "at": now_iso()}
            hit = True
    if hit:
        target = path(repo)
        target.write_text("".join(__import__("json").dumps(e, ensure_ascii=False) + "\n" for e in entries))
    return hit
