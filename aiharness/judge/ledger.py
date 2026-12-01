"""Decision ledger: every judge call and human decision, training-ready (design §4.1).

Stores references, never content: `context_refs` point at sources with revisions.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
from pathlib import Path

from ..knowledge import frontmatter, scopes
from ..knowledge.redact import redact, sensitive_fields
from ..util import append_jsonl, jaccard, now_iso, read_jsonl

try:
    import fcntl  # POSIX; on other platforms writes are atomic but not serialized
except ImportError:  # pragma: no cover
    fcntl = None

OK_VERDICTS = ("approve", "auto-approve")
REF = re.compile(r"^[\w.:/@#~+-]{1,200}$")   # a reference with a revision, never prose or content
CONTENT_KEYS = {"action", "chunk", "text"}     # judge results echo the input; the ledger keeps verdicts only


def path(repo: Path) -> Path:
    return repo / ".harness" / "ledger.jsonl"


@contextlib.contextmanager
def _locked(repo: Path):
    """Serialize appends (hooks, CLI, MCP) with label rewrites so no entry is lost and ids stay unique."""
    lock = path(repo).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as handle:
        if fcntl:
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl:
                fcntl.flock(handle, fcntl.LOCK_UN)


def _scrub(value, fields=()):
    """Drop echoed content and redact what is left (design §4.1: references, never content)."""
    if isinstance(value, dict):
        return {k: _scrub(v, fields) for k, v in value.items() if k not in CONTENT_KEYS}
    if isinstance(value, list):
        return [_scrub(v, fields) for v in value]
    return redact(value, fields) if isinstance(value, str) else value


def record(repo: Path, *, feature: str | None, stage: str | None, kind: str, task: str,
           candidates: list[str] | None = None, result: dict | None = None,
           human: dict | None = None, context_refs: list[str] | None = None,
           profile: str | None = None) -> dict:
    with _locked(repo):
        return _append(repo, feature, stage, kind, task, candidates, result, human, context_refs, profile)


def _append(repo, feature, stage, kind, task, candidates, result, human, context_refs, profile) -> dict:
    existing = [e for e in read_jsonl(path(repo)) if e.get("feature") == feature and e.get("stage") == stage]
    entry = {
        "id": f"{feature or '_'}/{stage or '_'}/{len(existing) + 1:03d}",  # "_": a leading "-" reads as a CLI flag
        "at": now_iso(),
        "repo": repo.name,
        "profile": profile,
        "feature": feature,
        "stage": stage,
        "kind": kind,
        "state": {"task": task[:500], "context_refs": [r for r in context_refs or [] if isinstance(r, str) and REF.match(r)]},
        "candidates": candidates or [],
        "jev": _scrub(result or {}),
        "human": _scrub(human or {}),
        "outcome": {"label": "unknown"},
    }
    append_jsonl(path(repo), entry)
    return entry


def read(repo: Path) -> list[dict]:
    return read_jsonl(path(repo))


def _write(repo: Path, entries: list[dict]) -> None:
    """Atomic rewrite; the caller holds _locked."""
    target = path(repo)
    tmp = target.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries))
    os.replace(tmp, target)


def _valid(entry: object) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("id"), str) and isinstance(entry.get("kind"), str) \
        and isinstance(entry.get("state"), dict)


def label_outcome(repo: Path, entry_id: str, label: str, evidence: str, fields=()) -> bool:
    """Label one entry good|bad|unknown and index it into the experience collection."""
    with _locked(repo):
        entries = read(repo)
        hit = [e for e in entries if _valid(e) and e["id"] == entry_id]
        for entry in hit:
            entry["outcome"] = {"label": label, "evidence": evidence, "at": now_iso()}
        if hit:
            _write(repo, entries)
    index(repo, hit, fields)
    return bool(hit)


def _shipped_label(entry: dict, overridden: set) -> str | None:
    """What shipping says about a decision. A failing judge verdict is `bad` only when a human overrode it at
    that stage; a catch the author then fixed held, so it is `good` like every other verdict and human call."""
    if entry.get("human"):
        return "good"
    jev = entry.get("jev") or {}
    if entry["kind"] not in ("evaluate", "rank", "decision") or jev.get("backend") in (None, "none"):
        return None  # gates and relevance checks say nothing about the shipped feature; no judge, no verdict
    failed = any(c.get("verdict") not in OK_VERDICTS for c in jev.get("checks", []) if isinstance(c, dict))
    return "bad" if failed and (entry.get("feature"), entry.get("stage")) in overridden else "good"


def close_feature(repo: Path, fid: str, evidence: str, fields=()) -> list[dict]:
    """The feature shipped: label its open decisions (design §4.1 outcome) and index them. Idempotent."""
    with _locked(repo):
        entries = read(repo)
        overridden = {(e.get("feature"), e.get("stage")) for e in entries
                      if _valid(e) and (e.get("human") or {}).get("override")}
        changed = []
        for entry in entries:
            if not _valid(entry) or entry.get("feature") != fid or \
                    (entry.get("outcome") or {}).get("label", "unknown") != "unknown":
                continue
            label = _shipped_label(entry, overridden)
            if label:
                entry["outcome"] = {"label": label, "evidence": evidence, "at": now_iso()}
                changed.append(entry)
        if changed:
            _write(repo, entries)
    index(repo, changed, fields)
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
    return [e for e in read(repo) if _valid(e) and (e.get("outcome") or {}).get("label", "unknown") != "unknown"]


def _choice(entry: dict) -> str:
    return str(entry.get("human", {}).get("choice") or (entry.get("jev") or {}).get("best") or "")


def decisions_dir(repo: Path) -> Path:
    return scopes.scope_dir("experience") / "decisions" / repo.name


def index(repo: Path, entries: list[dict] | None = None, fields=()) -> list[Path]:
    """Write labelled decisions as experience records (rag/experience/decisions/<repo>/). Search shows a repo
    only its own decisions; text is redacted again because human reasons are free text."""
    out = []
    for e in entries if entries is not None else export(repo):
        outcome = e.get("outcome", {})
        if outcome.get("label", "unknown") == "unknown":
            continue
        meta = {"id": f"decision-{repo.name}-{e['id'].replace('/', '__')}", "scope": "experience",
                "status": "active", "classification": "internal", "source": "ledger", "project": repo.name,
                "source_version": e["id"], "kind": e["kind"], "stage": e.get("stage") or "", "outcome": outcome["label"]}
        body = (f"# Decision: {e['state']['task']}\n\n- Kind: {e['kind']} · Stage: {e.get('stage') or '-'} · "
                f"Outcome: {outcome['label']} ({outcome.get('evidence', '')})\n"
                f"- Candidates: {', '.join(e.get('candidates', [])) or '-'}\n- Choice: {_choice(e) or '-'}\n"
                f"- Reason: {e.get('human', {}).get('reason') or '-'}\n")
        target = decisions_dir(repo) / f"{e['id'].replace('/', '__')}.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(frontmatter.dump(meta, redact(body, fields)))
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
