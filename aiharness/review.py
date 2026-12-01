"""Review signals (design §6, §4.2–4.3, §5.1): which reviewers a feature's diff needs and why, review rounds
and the escalation to the user after two, learning from resolved findings, and doc drift.

Reviewer agents write `review/<role>.json` ({"verdict": "approve|changes_requested", "findings": [...]});
`sync` snapshots every change into `review/history/<role>-NNN.json`, which is how rounds are counted.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import config, events, experience, feature, feedback
from .judge import ledger
from .knowledge import scopes
from .knowledge.redact import sensitive_fields
from .util import git, git_out, glob_match, now_iso, read_json, write_json

SERIOUS = ("blocker", "major")
UNTRACKED_MAX = 200_000  # characters read from each new file when looking for sensitive fields
ESCALATE_AFTER = 2       # rounds of changes_requested before the user decides


def _base(repo: Path, state: dict) -> str:
    base = state.get("base")
    if base and git(repo, "cat-file", "-e", f"{base}^{{commit}}") is not None:
        return base
    for ref in ("main", "master", "origin/main", "origin/master"):  # features started before `base` existed
        found = git(repo, "merge-base", "HEAD", ref)
        if found:
            return found
    return "HEAD"


def _diff(repo: Path, state: dict) -> tuple[list[str], str]:
    """Changed files since the feature's base (tracked and new, outside .harness/) and the added text."""
    base = _base(repo, state)
    tracked = (git_out(repo, "diff", "--name-only", base, "--", ".", ":(exclude).harness") or "").splitlines()
    untracked = [f for f in (git_out(repo, "ls-files", "--others", "--exclude-standard") or "").splitlines()
                 if f and not f.startswith(".harness/")]
    patch = git_out(repo, "diff", base, "--", ".", ":(exclude).harness") or ""
    added = [line[1:] for line in patch.splitlines() if line.startswith("+") and not line.startswith("+++")]
    for name in untracked:
        try:
            added.append((repo / name).read_text(errors="ignore")[:UNTRACKED_MAX])
        except OSError:
            continue
    return sorted({f for f in tracked + untracked if f}), "\n".join(added)


def required(repo: Path, fid: str, cfg: dict | None = None) -> list[dict]:
    """[{role, why}]: code-reviewer always, stack reviewers unless turned off, triggered roles with the reason."""
    cfg = cfg or config.load(repo)
    files, added = _diff(repo, feature.load(repo, fid))
    out = [{"role": "code-reviewer", "why": "always"}]
    if cfg.get("review", {}).get("stack_reviewers", True):
        out += [{"role": name, "why": "stack reviewer"} for name in cfg.get("reviewers", {})]
    triggers = cfg.get("review", {}).get("triggers", {})
    for role, spec in cfg.get("roles", {}).items():
        why = []
        for name in spec.get("trigger", []):
            hit = next((f for f in files if any(glob_match(f.lower(), g.lower()) for g in triggers.get(name, []))), None)
            if hit:
                why.append(f"{name}: {hit}")
        if role == "security-reviewer":
            if cfg.get("compliance", {}).get("sensitive_domain"):
                why.insert(0, "the org marks the domain sensitive")
            found = [f for f in sensitive_fields(cfg) if re.search(rf"\b{re.escape(f)}\b", added)]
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


def _marker(role: str) -> str:
    return f"[review:{role}]"


def _escalate(repo: Path, fid: str, role: str, rounds: int) -> None:
    state = feature.load(repo, fid)
    if any(q["status"] == "open" and q["text"].startswith(_marker(role)) for q in state.get("questions", [])):
        return
    feature.add_question(repo, fid, f"{_marker(role)} {role} requested changes {rounds} times; decide with "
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
    """Snapshot changed verdicts; emit review_changes_requested; escalate after two rounds; learn from fixes."""
    fdir = feature.feature_dir(repo, fid)
    rdir = fdir / "review"
    for vfile in sorted(rdir.glob("*.json")) if rdir.is_dir() else []:
        data = read_json(vfile)
        snaps = _snapshots(fdir, vfile.stem)
        last = read_json(snaps[-1]) if snaps else None
        if not isinstance(data, dict) or data == last:
            continue
        snap = _history(fdir) / f"{vfile.stem}-{len(snaps) + 1:03d}.json"
        write_json(snap, data)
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
    if choice not in ("accept", "rework"):
        raise ValueError("choice must be accept or rework")
    if not reason.strip():
        raise ValueError("--reason is required: it is recorded with the decision")
    fdir = feature.feature_dir(repo, fid)
    vfile = fdir / "review" / f"{role}.json"
    current = read_json(vfile)
    if not isinstance(current, dict):
        raise ValueError(f"no verdict from {role} in {vfile.parent}")
    if choice == "accept":
        write_json(vfile, {**current, "verdict": "approve", "decided_by": "user", "reason": reason, "decided_at": now_iso()})
    ledger.record(repo, feature=fid, stage="review", kind="decision", task=f"review escalation: {role}",
                  candidates=["accept", "rework"], human={"choice": choice, "override": choice == "accept", "reason": reason})
    for q in feature.load(repo, fid).get("questions", []):
        if q["status"] == "open" and q["text"].startswith(_marker(role)):
            feature.resolve(repo, fid, q["id"], f"{choice}: {reason}")
    sync(repo, fid)


def doc_drift(repo: Path, cfg: dict, files: list[str]) -> list[dict]:
    """Docs that mention a changed file's name but were not changed with it (ADRs are history, skipped)."""
    stems = {Path(f).stem for f in files if not f.endswith(".md") and len(Path(f).stem) >= 4}
    changed = set(files)
    out = []
    for base in scopes.project_sources(repo, cfg):
        for doc in sorted(base.rglob("*.md")):
            rel = doc.relative_to(repo).as_posix()
            if rel in changed or "/adr/" in f"/{rel}":
                continue
            text = doc.read_text(errors="ignore")
            hits = sorted(s for s in stems if re.search(rf"\b{re.escape(s)}\b", text))
            if hits:
                out.append({"doc": rel, "mentions": hits})
    return out


def status(repo: Path, fid: str) -> dict:
    sync(repo, fid)
    cfg = config.load(repo)
    fdir = feature.feature_dir(repo, fid)
    need = required(repo, fid, cfg)
    names = {r["role"] for r in need}

    def verdict(role: str) -> str:
        data = read_json(fdir / "review" / f"{role}.json")
        return data.get("verdict", "missing") if isinstance(data, dict) else "missing"

    extra = sorted(p.stem for p in (fdir / "review").glob("*.json")) if (fdir / "review").is_dir() else []
    files, _ = _diff(repo, feature.load(repo, fid))
    return {"required": [{**r, "verdict": verdict(r["role"]), "rounds": _rounds(fdir, r["role"])} for r in need],
            "extra": [{"role": e, "verdict": verdict(e)} for e in extra if e not in names],
            "drift": doc_drift(repo, cfg, files)}
