"""Review signals (design §6, §4.2–4.3, §5.1): which reviewers a feature's diff needs and why, review rounds
and the escalation to the user after two, learning from resolved findings, and doc drift.

Reviewer agents write `review/<role>.json` ({"verdict": "approve|changes_requested", "findings": [...]});
`sync` snapshots every change into `review/history/<role>-NNN.json`, which is how rounds are counted.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import config, events, experience, feature, feedback, graph
from .judge import ledger
from .knowledge import scopes
from .knowledge.redact import sensitive_fields
from .util import SAFE_ID, git, git_out, git_paths, glob_match, now_iso, read_json, safe_id, worktree_digest, write_json

SERIOUS = ("blocker", "major")
UNTRACKED_MAX = 200_000    # bytes read from each new file when looking for sensitive fields
ADDED_MAX = 2_000_000      # characters of added text scanned in total
ESCALATE_AFTER = 2         # rounds of changes_requested before the user decides
GENERIC_STEMS = {"index", "main", "util", "utils", "test", "tests", "init", "config", "readme", "base", "common",
                 "helper", "helpers", "types", "constants", "model", "models", "app", "core", "setup"}
PATHS = ("--", ".", ":(exclude).harness")


def _ancestor(repo: Path, commit: str) -> bool:
    return git_out(repo, "merge-base", "--is-ancestor", commit, "HEAD") is not None


def _base(repo: Path, state: dict) -> str | None:
    """The commit the feature started from; None when it cannot be trusted (the review then fails closed).
    The signed record made at feature start wins over state.json, which a process could edit."""
    from . import evidence
    pinned = evidence.pinned_base(repo, state.get("id", "")) if state.get("id") else None
    if pinned is None and state.get("id") and (state.get("base_pinned")
                                               or evidence._signed_file(repo, state["id"], "base.json").exists()):
        return None  # the signed base is missing or does not verify: never fall back to the editable state
    base = pinned or state.get("base")
    if isinstance(base, str) and re.fullmatch(r"[0-9a-f]{7,40}", base) and _ancestor(repo, base):
        return base
    head = git(repo, "rev-parse", "HEAD")
    for ref in ("main", "master", "origin/main", "origin/master"):  # features started before `base` existed
        found = git(repo, "merge-base", "HEAD", ref)
        if found and found != head:  # on the main branch itself the merge-base says nothing
            return found
    return None


def _untracked(repo: Path) -> list[str]:
    return [f for f in git_paths(repo, "ls-files", "--others", "--exclude-standard") or []
            if not f.startswith(".harness/")]


def _diff(repo: Path, state: dict) -> tuple[list[str], str, bool]:
    """Files changed since the feature's base (renames as delete + add, new and staged files included, outside
    .harness/), the added text, and whether the base was known."""
    if git(repo, "rev-parse", "--verify", "HEAD") is None:  # no commit yet: everything staged or new is the diff
        names = git_paths(repo, "diff", "--cached", "--no-renames", "--name-only", *PATHS) or []
        patch, known = git_out(repo, "diff", "--cached", "--no-renames", *PATHS) or "", True
    else:
        base = _base(repo, state)
        known = base is not None
        names = git_paths(repo, "diff", "--no-renames", "--name-only", base or "HEAD", *PATHS) or []
        patch = git_out(repo, "diff", "--no-renames", base or "HEAD", *PATHS) or ""
    untracked = _untracked(repo)
    added = [line[1:] for line in patch.splitlines() if line.startswith("+") and not line.startswith("+++")]
    for name in untracked:
        try:
            with (repo / name).open("rb") as handle:
                added.append(handle.read(UNTRACKED_MAX).decode(errors="ignore"))
        except OSError:
            continue
    return sorted({*names, *untracked}), "\n".join(added)[:ADDED_MAX], known


def _mentions(field: str, text: str) -> bool:
    """nationalId matches `nationalId`, `NATIONALID` and `customerNationalId`."""
    camel = field[:1].upper() + field[1:]
    return bool(re.search(rf"(?i)\b{re.escape(field)}\b", text) or re.search(rf"{re.escape(camel)}(?![a-z])", text))


def _fires(path: str, globs: list[str]) -> bool:
    return any(glob_match(path.lower(), g) for g in globs)


def required(repo: Path, fid: str, cfg: dict | None = None, diff: tuple | None = None) -> list[dict]:
    """[{role, why}]: code-reviewer always, stack reviewers unless turned off, triggered roles with the reason.
    A trigger fires on a changed path, or on a path one code-graph link from a changed file (when a graph exists).
    When the feature's base cannot be trusted every role is required (fail closed)."""
    cfg = cfg or config.load(repo)
    files, added, known = diff or _diff(repo, feature.load(repo, fid))
    out = [{"role": "code-reviewer", "why": "always"}]
    if cfg.get("review", {}).get("stack_reviewers", True):
        out += [{"role": name, "why": "stack reviewer"} for name in cfg.get("reviewers", {}) if SAFE_ID.fullmatch(name)]
    triggers = cfg.get("review", {}).get("triggers", {})
    near = [(other, f) for f in files for other in sorted(graph.linked_files(repo, f))]
    for role, spec in cfg.get("roles", {}).items():
        if not SAFE_ID.fullmatch(role):
            continue
        why = [] if known else ["diff base unknown: review everything"]
        for name in spec.get("trigger", []):
            globs = [g.lower() for g in triggers.get(name, [])]
            hit = next((f for f in files if _fires(f, globs)), None)
            if hit:
                why.append(f"{name}: {hit}")
                continue
            via = next((pair for pair in near if _fires(pair[0], globs)), None)
            if via:  # the diff misses the trigger paths, but code on them calls or is called by what changed
                why.append(f"{name}: {via[0]} (code graph: linked to {via[1]})")
        if role == "security-reviewer":
            if cfg.get("compliance", {}).get("sensitive_domain"):
                why.insert(0, "the org marks the domain sensitive")
            found = [f for f in sensitive_fields(cfg) if _mentions(f, added)]
            if found:
                why.append(f"sensitive data: {', '.join(found[:3])}")
        if why:
            out.append({"role": role, "why": "; ".join(why)})
    return out


def _history(fdir: Path) -> Path:
    return fdir / "review" / "history"


def _snapshots(fdir: Path, role: str) -> list[Path]:
    pattern = re.compile(rf"^{re.escape(role)}-(\d{{3}})\.json$")
    found = [p for p in _history(fdir).glob(f"{role}-*.json") if pattern.match(p.name)] \
        if _history(fdir).is_dir() else []
    return sorted(found, key=lambda p: int(pattern.match(p.name).group(1)))


def _rounds(fdir: Path, role: str) -> int:
    return sum(1 for p in _snapshots(fdir, role) if (read_json(p) or {}).get("verdict") == "changes_requested")


def _key(data: dict) -> str:
    """What makes a new round: the verdict and the findings, not timestamps or rewording around them."""
    return json.dumps({"verdict": data.get("verdict"), "findings": data.get("findings", [])}, sort_keys=True)


def _snapshot(fdir: Path, role: str, data: dict) -> Path:
    """Write the next numbered snapshot; exclusive create, so concurrent syncs never overwrite each other."""
    _history(fdir).mkdir(parents=True, exist_ok=True)
    n = len(_snapshots(fdir, role)) + 1
    while True:
        path = _history(fdir) / f"{role}-{n:03d}.json"
        try:
            with path.open("x") as handle:
                handle.write(json.dumps(data, indent=2, ensure_ascii=False))
            return path
        except FileExistsError:
            n += 1


def _escalate(repo: Path, fid: str, role: str, rounds: int) -> None:
    state = feature.load(repo, fid)
    if any(q["status"] == "open" and not q.get("assumption") and feature.escalation(q) == role for q in state.get("questions", [])):
        return
    feature.add_question(repo, fid, f"[review:{role}] {role} requested changes {rounds} times; decide with "
                                    f"`ahk review decide {fid} {role} accept|rework --reason <why>`",
                         owner="user", affects=["review"])
    events.emit(repo, "review_escalated", feature=fid, role=role, rounds=rounds)


def _learn(repo: Path, fid: str, role: str, before: Path, after: Path) -> None:
    """changes_requested → approve: the findings were fixed. One experience candidate, one feedback event each."""
    findings = [f for f in (read_json(before) or {}).get("findings", [])
                if isinstance(f, dict) and f.get("severity") in SERIOUS and f.get("problem")]
    if not findings:
        return
    fdir = feature.feature_dir(repo, fid)
    first = findings[0]
    experience.capture(repo, fid, {
        "type": "episodic", "trigger": f"{role}: {first['problem']}"[:200], "root_cause": str(first["problem"]),
        "resolution": str(first.get("fix") or "fixed before review approval"), "symbols": [], "reuse_scope": "project",
        "evidence": [str(before.relative_to(fdir)), str(after.relative_to(fdir))]})
    for f in findings:
        feedback.capture(repo, "review_finding", f"{f['problem']} — {f.get('fix', '')}", file=f.get("file"))


def sync(repo: Path, fid: str) -> None:
    """Snapshot changed verdicts; emit review_changes_requested; escalate after two rounds; learn from fixes.
    Under the feature's lock: a verdict that several processes see at once is one snapshot and one round."""
    tree = worktree_digest(repo)  # git, so before the lock
    with feature.locked(repo, fid):
        _sync(repo, fid, tree)


def _sync(repo: Path, fid: str, tree: str | None) -> None:
    fdir = feature.feature_dir(repo, fid)
    rdir = fdir / "review"
    for vfile in sorted(rdir.glob("*.json")) if rdir.is_dir() else []:
        if not SAFE_ID.fullmatch(vfile.stem):
            continue
        data = read_json(vfile)
        snaps = _snapshots(fdir, vfile.stem)
        last = read_json(snaps[-1]) if snaps else None
        if not isinstance(data, dict):
            continue
        if isinstance(last, dict) and _key(data) == _key(last):
            # the same approval written again after the code changed: the reviewer looked again
            again = data.get("verdict") == "approve" and vfile.stat().st_mtime > snaps[-1].stat().st_mtime \
                and last.get("_digest") != tree
            if again:
                _snapshot(fdir, vfile.stem, {**data, "_digest": tree})
            continue
        snap = _snapshot(fdir, vfile.stem, {**data, "_digest": tree})
        if data.get("verdict") == "changes_requested":
            rounds = _rounds(fdir, vfile.stem)
            events.emit(repo, "review_changes_requested", feature=fid, role=vfile.stem, round=rounds)
            if rounds >= ESCALATE_AFTER:
                _escalate(repo, fid, vfile.stem, rounds)
        elif (data.get("verdict") == "approve" and isinstance(last, dict)
              and last.get("verdict") == "changes_requested" and data.get("decided_by") != "user"):
            _learn(repo, fid, vfile.stem, snaps[-1], snap)


def decide(repo: Path, fid: str, role: str, choice: str, reason: str) -> None:
    """After an escalation the user decides: accept the reviewer's open findings or send the work back."""
    safe_id(role, "reviewer role")
    if choice not in ("accept", "rework"):
        raise ValueError("choice must be accept or rework")
    if not reason.strip():
        raise ValueError("--reason is required: it is recorded with the decision")
    tree = worktree_digest(repo)  # git, so before the lock
    with feature.locked(repo, fid):
        _decide(repo, fid, role, choice, reason, tree)


def _decide(repo: Path, fid: str, role: str, choice: str, reason: str, tree: str | None) -> None:
    _sync(repo, fid, tree)  # count a verdict nobody looked at yet: the question of that round must exist to be closed here
    fdir = feature.feature_dir(repo, fid)
    vfile = fdir / "review" / f"{role}.json"
    current = read_json(vfile)
    if not isinstance(current, dict):
        raise ValueError(f"no verdict from {role} in {vfile.parent}")
    asked = [q for q in feature.load(repo, fid).get("questions", [])
             if q["status"] == "open" and feature.escalation(q) == role]
    approved = current.get("verdict") == "approve"  # after an escalation: only the user's question is left to close
    if current.get("verdict") != "changes_requested" and not (approved and asked and choice == "accept"):
        raise ValueError(f"nothing to {'send back' if asked else 'decide'}: {role} says {current.get('verdict')!r}")
    if choice == "accept" and not approved:  # signed and bound: a hand-written "decided_by": "user" proves nothing
        from . import evidence
        write_json(vfile, evidence.sign({**{k: v for k, v in current.items() if k != "mac"}, "verdict": "approve",
                                         "decided_by": "user", "feature": fid, "role": role,
                                         "repo": evidence.repo_id(repo), "reason": reason, "decided_at": now_iso()}))
    ledger.record(repo, feature=fid, stage="review", kind="decision", task=f"review escalation: {role}",
                  candidates=["accept", "rework"], human={"choice": choice, "override": choice == "accept" and not approved, "reason": reason})
    for q in asked:
        feature.resolve(repo, fid, q["id"], f"{choice}: {reason}")
    _sync(repo, fid, tree)


def doc_drift(repo: Path, cfg: dict, files: list[str]) -> list[dict]:
    """Docs that mention a changed file's name but were not changed with it. ADRs are history and generic
    names (util, main, index…) say nothing, so both are skipped."""
    stems = {Path(f).stem for f in files if not f.endswith(".md") and len(Path(f).stem) >= 4
             and Path(f).stem.lower() not in GENERIC_STEMS}
    if not stems:
        return []
    pattern = re.compile(r"\b(" + "|".join(sorted(map(re.escape, stems), key=len, reverse=True)) + r")\b")
    changed = set(files)
    out = []
    for base in scopes.project_sources(repo, cfg):
        for doc in sorted(base.rglob("*.md")):
            rel = doc.relative_to(repo).as_posix()
            if rel in changed or "/adr/" in f"/{rel}/":
                continue
            hits = sorted(set(pattern.findall(doc.read_text(errors="ignore"))))
            if hits:
                out.append({"doc": rel, "mentions": hits})
    return out


def status(repo: Path, fid: str, record: bool = True) -> dict:
    """`record=False` only reads: no snapshot, no round, no event (a screen that looks)."""
    if record:
        sync(repo, fid)
    cfg = config.load(repo)
    fdir = feature.feature_dir(repo, fid)
    diff = _diff(repo, feature.load(repo, fid))
    need = required(repo, fid, cfg, diff)
    names = {r["role"] for r in need}

    def verdict(role: str) -> str:
        data = read_json(fdir / "review" / f"{role}.json")
        return data.get("verdict", "missing") if isinstance(data, dict) else "missing"

    extra = sorted(p.stem for p in (fdir / "review").glob("*.json")
                   if SAFE_ID.fullmatch(p.stem)) if (fdir / "review").is_dir() else []
    return {"required": [{**r, "verdict": verdict(r["role"]), "rounds": _rounds(fdir, r["role"])} for r in need],
            "extra": [{"role": e, "verdict": verdict(e)} for e in extra if e not in names],
            "drift": doc_drift(repo, cfg, diff[0])}
