"""Decision ledger: every judge call and human decision, training-ready (design §4.1).

Stores references, never content: `context_refs` point at sources with revisions.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..knowledge import frontmatter, scopes
from ..knowledge.redact import redact, sensitive_fields
from ..util import append_jsonl, jaccard, now_iso, read_jsonl

OK_VERDICTS = ("approve", "auto-approve")


def path(repo: Path) -> Path:
    return repo / ".harness" / "ledger.jsonl"


def record(repo: Path, *, feature: str | None, stage: str | None, kind: str, task: str,
           candidates: list[str] | None = None, result: dict | None = None,
           human: dict | None = None, context_refs: list[str] | None = None,
           profile: str | None = None) -> dict:
    existing = [e for e in read_jsonl(path(repo)) if e.get("feature") == feature and e.get("stage") == stage]
    entry = {
        "id": f"{feature or '_'}/{stage or '_'}/{len(existing) + 1:03d}",  # "_": a leading "-" reads as a CLI flag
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


def _write(repo: Path, entries: list[dict]) -> None:
    path(repo).write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries))


def label_outcome(repo: Path, entry_id: str, label: str, evidence: str) -> bool:
    """Label one entry good|bad|unknown and index it into the experience collection."""
    entries = read(repo)
    hit = [e for e in entries if e["id"] == entry_id]
    for entry in hit:
        entry["outcome"] = {"label": label, "evidence": evidence, "at": now_iso()}
    if hit:
        _write(repo, entries)
        index(repo, hit)
    return bool(hit)


def _shipped_label(entry: dict) -> str | None:
    """What shipping says about a decision: human calls held; judge verdicts held unless a human overrode them."""
    if entry.get("human"):
        return "good"
    jev = entry.get("jev") or {}
    if entry["kind"] not in ("evaluate", "rank", "decision") or jev.get("backend") in (None, "none"):
        return None  # gates and relevance checks say nothing about the shipped feature; no judge, no verdict
    return "bad" if any(c.get("verdict") not in OK_VERDICTS for c in jev.get("checks", [])) else "good"


def close_feature(repo: Path, fid: str, evidence: str) -> list[dict]:
    """The feature shipped: label its open decisions (design §4.1 outcome) and index them."""
    entries = read(repo)
    changed = []
    for entry in entries:
        if entry.get("feature") != fid or entry.get("outcome", {}).get("label", "unknown") != "unknown":
            continue
        label = _shipped_label(entry)
        if label:
            entry["outcome"] = {"label": label, "evidence": evidence, "at": now_iso()}
            changed.append(entry)
    if changed:
        _write(repo, entries)
        index(repo, changed)
    return changed


def record_call(repo: Path, cfg: dict, *, kind: str, task: str, candidates: list[str], result: dict,
                refs: list[str] | tuple = (), feature: str | None = None, stage: str | None = None) -> dict:
    """A judge call made by the agent (MCP) or the CLI: redacted text, references instead of content."""
    fields = sensitive_fields(cfg)
    return record(repo, feature=feature, stage=stage, kind=kind, task=redact(task, fields),
                  candidates=[redact(c, fields) for c in candidates], result=result,
                  context_refs=[r for r in refs if isinstance(r, str)], profile=cfg.get("profile"))


def export(repo: Path) -> list[dict]:
    """Labelled entries: the phase-2 training data (already redacted, references only)."""
    return [e for e in read(repo) if e.get("outcome", {}).get("label", "unknown") != "unknown"]


def _choice(entry: dict) -> str:
    return str(entry.get("human", {}).get("choice") or (entry.get("jev") or {}).get("best") or "")


def decisions_dir(repo: Path) -> Path:
    return scopes.scope_dir("experience") / "decisions" / repo.name


def index(repo: Path, entries: list[dict] | None = None) -> list[Path]:
    """Write labelled decisions as experience records (rag/experience/decisions/<repo>/)."""
    out = []
    for e in entries if entries is not None else export(repo):
        outcome = e.get("outcome", {})
        if outcome.get("label", "unknown") == "unknown":
            continue
        meta = {"id": f"decision-{repo.name}-{e['id'].replace('/', '__')}", "scope": "experience",
                "status": "active", "authority": "official", "classification": "internal", "source": "ledger",
                "source_version": e["id"], "kind": e["kind"], "stage": e.get("stage") or "", "outcome": outcome["label"]}
        body = (f"# Decision: {e['state']['task']}\n\n- Kind: {e['kind']} · Stage: {e.get('stage') or '-'} · "
                f"Outcome: {outcome['label']} ({outcome.get('evidence', '')})\n"
                f"- Candidates: {', '.join(e.get('candidates', [])) or '-'}\n- Choice: {_choice(e) or '-'}\n"
                f"- Reason: {e.get('human', {}).get('reason') or '-'}\n")
        target = decisions_dir(repo) / f"{e['id'].replace('/', '__')}.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(frontmatter.dump(meta, body))
        out.append(target)
    return out


def precedents(repo: Path, task: str, cfg: dict) -> list[dict]:
    """Labelled rank/decision entries whose task resembles this one (design §4.1 phase 1)."""
    jcfg = cfg.get("judge", {})
    limit, minimum = int(jcfg.get("precedents", 3)), float(jcfg.get("precedent_similarity", 0.2))
    scored = [(jaccard(task, e["state"]["task"]), e) for e in export(repo) if e["kind"] in ("rank", "decision")]
    best = sorted((x for x in scored if x[0] >= minimum), key=lambda x: -x[0])[:limit]
    return [{"id": e["id"], "task": e["state"]["task"], "choice": _choice(e), "outcome": e["outcome"]["label"],
             "similarity": round(sim, 3)} for sim, e in best]


def precedent_text(found: list[dict]) -> str:
    if not found:
        return ""
    return "\nPrecedents: " + "; ".join(f'[{p["outcome"]}] chose "{p["choice"]}" for "{p["task"]}"' for p in found)
