"""Experience store (local-jev, design §4.2): evidence-backed lessons with pollution guards.

candidate (feature dir) → promote: evidence + judge + dedupe + least scope → verified (user dir)
→ used successfully N times → proven → proposed into <repo>/docs/experience via PR.
"""
from __future__ import annotations

import datetime as _dt
import re
import shutil
from pathlib import Path

from . import config, egress, events, feature, graph
from . import judge as judge_mod
from .judge.kev import JudgeUnavailable
from .knowledge import frontmatter
from .util import git, harness_home, jaccard, kit_root, load_toml, now_iso, safe_id, similarity, slugify, today

PROMOTE_CHECKS = ["Is this lesson reusable beyond the task where it was learned?",
                  "Is it specific and actionable?",
                  "Is it free of contradictions with official documentation?"]
CONTRADICTION = PROMOTE_CHECKS[2]
CONTRADICTION_NOTE = "contradicts official knowledge"


class ExperienceError(Exception):
    pass


def _defaults() -> dict:
    return load_toml(kit_root() / "core" / "defaults.toml").get("experience", {})


def personal_dir(scope: str) -> Path:
    if scope not in SCOPES:
        raise ExperienceError(f"reuse_scope must be one of {', '.join(SCOPES)}")
    return harness_home() / "experience" / scope


SCOPES = ("feature", "project", "stack", "org")
SHA = re.compile(r"^[0-9a-f]{7,40}$")


def write_record(directory: Path, meta: dict, notes: str) -> Path:
    safe_id(meta["id"], "experience id")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{meta['id']}.md"
    path.write_text(frontmatter.dump(meta, notes))
    return path


def read_record(path: Path) -> tuple[dict, str]:
    return frontmatter.parse(path.read_text())


def _key(meta: dict) -> str:
    return f"{meta.get('trigger', '')} {meta.get('root_cause', '')}"


def capture(repo: Path, fid: str, rec: dict, notes: str = "") -> Path:
    slug = slugify(rec.get("trigger", "lesson"), 40)
    if rec.get("reuse_scope", "project") not in SCOPES:
        raise ExperienceError(f"reuse_scope must be one of {', '.join(SCOPES)}")
    base = f"exp-{now_iso()[:19].replace('-', '').replace(':', '').replace('T', '-')}-{slug or 'lesson'}"
    cdir = feature.feature_dir(repo, fid) / "experience"
    rid = base
    n = 1
    while (cdir / f"{rid}.md").exists():  # never overwrite a candidate the user already filled in
        n += 1
        rid = f"{base}-{n}"
    meta = {"id": rid, "type": "episodic", "project": repo.name,
            "reuse_scope": "project", "confidence": "candidate", "status": "active", "evidence": [],
            "symbols": [], "use_count": 0, "wrong_count": 0, "created": str(today()),
            **{k: v for k, v in rec.items() if k != "id"}}
    path = write_record(feature.feature_dir(repo, fid) / "experience", meta, notes)
    events.emit(repo, "experience_candidate", feature=fid, id=meta["id"])
    return path


def _evidence_ok(repo: Path, fid: str, item: str) -> bool:
    if item.startswith("commit:"):
        sha = item.split(":", 1)[1]
        return bool(SHA.match(sha)) and git(repo, "cat-file", "-e", sha + "^{commit}") is not None
    if re.match(r"^https://", item):
        return True
    for base in (repo, feature.feature_dir(repo, fid)):
        path = (base / item).resolve()
        if path.is_relative_to(repo.resolve()) and path.exists():
            return True
    return False


def _all_records() -> list[tuple[Path, dict, str]]:
    root = harness_home() / "experience"
    out = []
    for path in sorted(root.glob("*/*.md")) if root.is_dir() else []:
        try:
            meta, body = read_record(path)
        except (ValueError, OSError):  # one corrupt file must not break recall for everything
            continue
        if isinstance(meta.get("id"), str):
            out.append((path, meta, body))
    return out


def _judge_ok(repo: Path, meta: dict, notes: str) -> tuple[bool, str]:
    cfg = config.load(repo)
    judge = judge_mod.get(cfg)
    to = getattr(judge, "provider", None)  # None: the judge runs on this machine
    cls = to and egress.denied(cfg, {"source": "experience", "meta": meta}, to)
    if cls:
        return False, f"classification {cls} may not be sent to judge provider {to}"
    try:
        result = judge.evaluate(frontmatter.dump(meta, notes), PROMOTE_CHECKS)
    except JudgeUnavailable:
        return False, "judge unavailable"
    failing = [c["check"] for c in result["checks"] if c["verdict"] not in ("approve", "auto-approve")]
    if CONTRADICTION in failing:
        return False, CONTRADICTION_NOTE
    return not failing, "; ".join(failing) or result["backend"]


def promote(repo: Path, fid: str, name: str, approve: bool = False) -> Path:
    safe_id(name, "candidate name")
    cand = feature.feature_dir(repo, fid) / "experience" / f"{name}.md"
    if not cand.is_file():
        raise ExperienceError(f"candidate {name} not found in {cand.parent}")
    try:
        meta, notes = read_record(cand)
    except ValueError as exc:
        raise ExperienceError(f"candidate {name} has unreadable front matter: {exc}") from exc
    safe_id(str(meta.get("id", "")), "experience id")
    if meta.get("status", "active") == "expired":
        raise ExperienceError(f"candidate {name} expired when the feature shipped (no evidence or unfilled); "
                              "capture it again with evidence")
    if meta.get("reuse_scope", "project") not in SCOPES:
        raise ExperienceError(f"reuse_scope must be one of {', '.join(SCOPES)}")
    evidence = meta.get("evidence", [])
    bad = [e for e in evidence if not _evidence_ok(repo, fid, e)]
    if not evidence or bad:
        raise ExperienceError("no evidence, no memory: attach a passing test result, commit or incident link"
                              + (f" (unverifiable: {', '.join(bad)})" if bad else ""))
    ok, why = _judge_ok(repo, meta, notes)
    if not ok and not approve:
        if why == CONTRADICTION_NOTE:  # design §4.2: a contradiction becomes an owner question, not a memory
            feature.add_question(repo, fid, f"Experience {name} contradicts official knowledge: which one is "
                                            "right? Fix the documentation or drop the lesson.", owner="architect")
        raise ExperienceError(f"judge did not approve ({why}); review it and re-run with --approve")
    sim = _defaults().get("dedupe_similarity", 0.6)
    records = [r for r in _all_records() if r[1].get("status", "active") == "active"]
    if meta.get("reuse_scope") in ("stack", "org"):
        projects = {r[1].get("project") for r in records if _same_lesson(r[1], meta, sim)}
        if len(projects | {meta.get("project")}) < 2:
            meta["reuse_scope"] = "project"
            meta["scope_note"] = "seen in one project only; widen after it recurs elsewhere"
    for path, other, body in records:
        if _same_lesson(other, meta, sim) and other.get("type") == meta.get("type"):
            other["evidence"] = list(dict.fromkeys(other.get("evidence", []) + evidence))
            other.update(use_count=int(other.get("use_count", 0)) + 1, last_used=str(today()))  # same lesson again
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
        try:
            meta, body = read_record(path)
        except (ValueError, OSError):
            continue
        if isinstance(meta.get("id"), str):
            seen.setdefault(meta.get("id"), (path, meta, body))
    hits = []
    for path, meta, body in seen.values():
        if not _visible(repo, meta):
            continue
        text = " ".join(str(meta.get(k, "")) for k in ("trigger", "root_cause", "resolution", "domain"))
        close = similarity(query, text)
        if close > 0:
            uses, wrong = _count(meta.get("use_count")), _count(meta.get("wrong_count"))
            # past outcomes as a Beta posterior: a lesson that was wrong ranks below an untested one,
            # repeated successes help with diminishing returns
            hits.append({"id": meta["id"], "path": str(path), "meta": meta,
                         "score": round(close * (0.5 + (1 + uses) / (2 + uses + wrong)), 3),
                         "summary": f"{meta.get('trigger')} → {meta.get('resolution')} ({_trust(meta, uses)})",
                         "full": frontmatter.dump(meta, body)})
    return sorted(hits, key=lambda h: -h["score"])[:top]


def _same_lesson(a: dict, b: dict, threshold: float) -> bool:
    """Merging discards the new lesson's wording, so it needs the same words: exact-word Jaccard, not the
    stemmed similarity recall uses ("invalidation after deploy" must not absorb "invalidations before")."""
    return jaccard(_key(a), _key(b)) >= threshold


def _count(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _trust(meta: dict, uses: int) -> str:
    """How much to trust a lesson: confidence, evidence and how recently it helped (design §4.2 retrieval)."""
    try:
        age = f"{max(0, (today() - _dt.date.fromisoformat(str(meta.get('last_used'))[:10])).days)} days ago"
    except ValueError:
        age = "never used"
    return f"{meta.get('confidence', 'candidate')}, {len(meta.get('evidence', []))} evidence, used {uses}×, {age}"


PLACEHOLDER = "fill in:"  # left by automatic capture until a person writes the lesson


def expire_candidates(repo: Path, fid: str) -> list[str]:
    """When the feature closes, candidates without machine-checkable evidence, or still holding the capture
    placeholders, expire (pollution guard 1)."""
    expired = []
    for path in sorted((feature.feature_dir(repo, fid) / "experience").glob("*.md")):
        try:
            meta, notes = read_record(path)
        except (ValueError, OSError):
            continue
        evidence = meta.get("evidence", [])
        proven = isinstance(evidence, list) and evidence and all(isinstance(e, str) and _evidence_ok(repo, fid, e)
                                                                 for e in evidence)
        unfilled = any(PLACEHOLDER in str(meta.get(k, "")) for k in ("trigger", "root_cause", "resolution"))
        if meta.get("status", "active") == "active" and (not proven or unfilled):
            meta["status"] = "expired"
            path.write_text(frontmatter.dump(meta, notes))
            expired.append(path.stem)
    return expired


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
