"""Experience store (local-jev, design §4.2): evidence-backed lessons with pollution guards.

candidate (feature dir) → promote: evidence + judge + dedupe + least scope → verified (user dir)
→ used successfully N times → proven → proposed into <repo>/docs/experience via PR.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from . import config, events, feature, graph
from . import judge as judge_mod
from .judge.kev import JudgeUnavailable
from .knowledge import frontmatter
from .util import git, harness_home, jaccard, kit_root, load_toml, today

PROMOTE_CHECKS = ["Is this lesson reusable beyond the task where it was learned?",
                  "Is it specific and actionable?",
                  "Is it free of contradictions with official documentation?"]


class ExperienceError(Exception):
    pass


def _defaults() -> dict:
    return load_toml(kit_root() / "core" / "defaults.toml").get("experience", {})


def personal_dir(scope: str) -> Path:
    return harness_home() / "experience" / scope


def write_record(directory: Path, meta: dict, notes: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{meta['id']}.md"
    path.write_text(frontmatter.dump(meta, notes))
    return path


def read_record(path: Path) -> tuple[dict, str]:
    return frontmatter.parse(path.read_text())


def _key(meta: dict) -> str:
    return f"{meta.get('trigger', '')} {meta.get('root_cause', '')}"


def capture(repo: Path, fid: str, rec: dict, notes: str = "") -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", rec.get("trigger", "lesson").lower()).strip("-")[:40]
    meta = {"id": f"exp-{today():%Y%m%d}-{slug}", "type": "episodic", "project": repo.name,
            "reuse_scope": "project", "confidence": "candidate", "status": "active", "evidence": [],
            "symbols": [], "use_count": 0, "wrong_count": 0, "created": str(today()), **rec}
    path = write_record(feature.feature_dir(repo, fid) / "experience", meta, notes)
    events.emit(repo, "experience_candidate", feature=fid, id=meta["id"])
    return path


def _evidence_ok(repo: Path, fid: str, item: str) -> bool:
    if item.startswith("commit:"):
        return git(repo, "cat-file", "-e", item.split(":", 1)[1] + "^{commit}") is not None
    if re.match(r"^https?://", item):
        return True
    return (repo / item).exists() or (feature.feature_dir(repo, fid) / item).exists()


def _all_records() -> list[tuple[Path, dict, str]]:
    root = harness_home() / "experience"
    out = []
    for path in sorted(root.glob("*/*.md")) if root.is_dir() else []:
        meta, body = read_record(path)
        out.append((path, meta, body))
    return out


def _judge_ok(repo: Path, text: str) -> tuple[bool, str]:
    judge = judge_mod.get(config.load(repo))
    try:
        result = judge.evaluate(text, PROMOTE_CHECKS)
    except JudgeUnavailable:
        return False, "judge unavailable"
    failing = [c["check"] for c in result["checks"] if c["verdict"] not in ("approve", "auto-approve")]
    return not failing, "; ".join(failing) or result["backend"]


def promote(repo: Path, fid: str, name: str, approve: bool = False) -> Path:
    cand = feature.feature_dir(repo, fid) / "experience" / f"{name}.md"
    if not cand.is_file():
        raise ExperienceError(f"candidate {name} not found in {cand.parent}")
    meta, notes = read_record(cand)
    evidence = meta.get("evidence", [])
    bad = [e for e in evidence if not _evidence_ok(repo, fid, e)]
    if not evidence or bad:
        raise ExperienceError("no evidence, no memory: attach a passing test result, commit or incident link"
                              + (f" (unverifiable: {', '.join(bad)})" if bad else ""))
    ok, why = _judge_ok(repo, frontmatter.dump(meta, notes))
    if not ok and not approve:
        raise ExperienceError(f"judge did not approve ({why}); review it and re-run with --approve")
    sim = _defaults().get("dedupe_similarity", 0.6)
    records = [r for r in _all_records() if r[1].get("status", "active") == "active"]
    if meta.get("reuse_scope") in ("stack", "org"):
        projects = {r[1].get("project") for r in records if jaccard(_key(r[1]), _key(meta)) >= sim}
        if len(projects | {meta.get("project")}) < 2:
            meta["reuse_scope"] = "project"
            meta["scope_note"] = "seen in one project only; widen after it recurs elsewhere"
    for path, other, body in records:
        if jaccard(_key(other), _key(meta)) >= sim and other.get("type") == meta.get("type"):
            other["evidence"] = list(dict.fromkeys(other.get("evidence", []) + evidence))
            path.write_text(frontmatter.dump(other, body))
            cand.unlink()
            events.emit(repo, "experience_merged", feature=fid, id=other["id"])
            return path
    meta.update(confidence="verified", promoted=str(today()), last_used=str(today()))
    out = write_record(personal_dir(meta["reuse_scope"]), meta, notes)
    cand.unlink()
    events.emit(repo, "experience_promoted", feature=fid, id=meta["id"])
    return out


def _find(rid: str) -> tuple[Path, dict, str]:
    for path, meta, body in _all_records():
        if meta.get("id") == rid:
            return path, meta, body
    raise ExperienceError(f"experience {rid} not found")


def mark(rid: str, outcome: str) -> dict:
    path, meta, body = _find(rid)
    if outcome == "used_ok":
        meta["use_count"] = meta.get("use_count", 0) + 1
        meta["last_used"] = str(today())
        if meta["use_count"] >= _defaults().get("proven_uses", 2):
            meta["confidence"] = "proven"
    elif outcome == "wrong":
        meta["wrong_count"] = meta.get("wrong_count", 0) + 1
        if meta["wrong_count"] >= 2:
            meta["status"] = "archived"
    else:
        raise ExperienceError("outcome must be used_ok or wrong")
    path.write_text(frontmatter.dump(meta, body))
    return meta


def _visible(repo: Path, meta: dict) -> bool:
    if meta.get("status", "active") != "active":
        return False
    if meta.get("reuse_scope") == "project" and meta.get("project") != repo.name:
        return False
    symbols = meta.get("symbols", [])
    if symbols and all(graph.symbol_exists(repo, s) is False for s in symbols):
        return False  # every anchored symbol is gone from the code graph → stale
    return True


def recall(repo: Path, query: str, top: int = 5) -> list[dict]:
    seen: dict[str, tuple[Path, dict, str]] = {}
    for path, meta, body in _all_records():
        seen.setdefault(meta.get("id"), (path, meta, body))
    shared = repo / "docs" / "experience"
    for path in sorted(shared.glob("*.md")) if shared.is_dir() else []:
        meta, body = read_record(path)
        seen.setdefault(meta.get("id"), (path, meta, body))
    hits = []
    for path, meta, body in seen.values():
        if not _visible(repo, meta):
            continue
        text = " ".join(str(meta.get(k, "")) for k in ("trigger", "root_cause", "resolution", "domain"))
        score = jaccard(query, text)
        if score > 0:
            hits.append({"id": meta["id"], "path": str(path), "meta": meta, "score": round(score, 3),
                         "summary": f"{meta.get('trigger')} → {meta.get('resolution')}",
                         "full": frontmatter.dump(meta, body)})
    return sorted(hits, key=lambda h: -h["score"])[:top]


def decay(repo: Path) -> list[str]:
    days = _defaults().get("decay_days", 180)
    archived = []
    for path, meta, body in _all_records():
        if meta.get("status", "active") != "active":
            continue
        last = meta.get("last_used") or meta.get("created")
        too_old = last and (today() - __import__("datetime").date.fromisoformat(str(last)[:10])).days > days
        symbols = meta.get("symbols", [])
        gone = symbols and meta.get("project") == repo.name and all(
            graph.symbol_exists(repo, s) is False for s in symbols)
        if too_old or gone:
            meta["status"] = "archived"
            path.write_text(frontmatter.dump(meta, body))
            archived.append(meta["id"])
    return archived


def propose_proven(repo: Path) -> list[Path]:
    """Copy proven project experience into <repo>/docs/experience/ for the team (ships via PR)."""
    out = []
    for path, meta, _ in _all_records():
        if (meta.get("confidence") == "proven" and meta.get("project") == repo.name
                and meta.get("reuse_scope") == "project" and meta.get("status", "active") == "active"):
            target = repo / "docs" / "experience" / path.name
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
                out.append(target)
    return out
