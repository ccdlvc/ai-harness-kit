"""Feedback engine (design §4.3): detect corrections, classify, cluster, propose promotions.

AI proposes; the user decides. Proposals never edit protected files: accepted ones are written
as drafts under .harness/proposals/ for the user to apply.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .util import (append_jsonl, git, harness_home, in_eval, now_iso, read_json, read_jsonl, sha256_text, similarity,
                   write_json)

CORRECTION = re.compile(
    r"\b(don'?t|do not|never|stop|avoid|instead of|rather than|not like that|wrong)\b|"
    r"\buse\b.+\binstead\b|"
    r"(không (dùng|được|nên)|đừng|thay vì|sai rồi|không phải)", re.I)
PROCESS = re.compile(r"\b(first|then|before you|after you|steps?|always run|workflow)\b|(trước khi|sau khi|các bước)", re.I)
DOMAIN = re.compile(r"\b(business|customer|policy|regulation|must be paid|tax|refund rule)\b|(nghiệp vụ|khách hàng)", re.I)
CODE_CONSTRUCT = re.compile(r"@\w+|\binject(ion)?\b|\bimport\b|\bannotation\b|\bfield\b|\bnull\b|\blog(ging)?\b|"
                            r"\bexception\b|\bcatch\b|\b[A-Z][a-z]+[A-Z]\w*\b")


def _dir() -> Path:
    return harness_home() / "feedback"


def is_correction(text: str) -> bool:
    return bool(CORRECTION.search(text))


def classify(text: str) -> str:
    if DOMAIN.search(text):
        return "domain_fact"
    if PROCESS.search(text) and not CORRECTION.search(text):
        return "process"
    if CORRECTION.search(text):
        return "convention"
    return "one_off"


def capture(repo: Path, kind: str, text: str, file: str | None = None, repo_name: str | None = None) -> dict:
    from .knowledge.redact import redact
    if in_eval():  # a replayed run's prompts and reviews are synthetic: nothing to learn from
        return {}
    event = {"at": now_iso(), "repo": repo_name or repo.name, "kind": kind, "text": redact(text)[:500],
             "class": classify(text), "file": file}
    append_jsonl(_dir() / "events.jsonl", event)
    return event


def _clusters(events: list[dict]) -> list[list[dict]]:
    clusters: list[list[dict]] = []
    for event in events:
        for cluster in clusters:
            if cluster[0]["class"] == event["class"] and similarity(cluster[0]["text"], event["text"]) >= 0.5:
                cluster.append(event)
                break
        else:
            clusters.append([event])
    return clusters


def build_proposals(cfg: dict) -> list[dict]:
    fb = cfg.get("feedback", {})
    rule_n, cross_n, skill_n = fb.get("rule_threshold", 3), fb.get("cross_project_threshold", 2), fb.get("skill_threshold", 3)
    existing = {p["id"]: p for p in read_json(_dir() / "proposals.json", [])}
    events = [e for e in read_jsonl(_dir() / "events.jsonl") if e["class"] in ("convention", "process")]
    out = []
    for cluster in _clusters(events):
        rep = cluster[0]
        repos = sorted({e["repo"] for e in cluster})
        kind = "rule" if rep["class"] == "convention" else "skill"
        enough = (len(cluster) >= rule_n or len(repos) >= cross_n) if kind == "rule" else len(cluster) >= skill_n
        if not enough:
            continue
        pid = "fb-" + sha256_text(rep["class"] + rep["text"])[:8]
        proposal = {
            "id": pid, "kind": kind, "level": "L3" if kind == "rule" else "L2",
            "scope": "stack" if len(repos) >= cross_n else "project", "repo": repos[0] if len(repos) == 1 else None,
            "repos": repos, "summary": rep["text"][:200], "count": len(cluster),
            "evidence": [f"{e['at']} {e['kind']} {e['repo']}" for e in cluster[:10]],
            "guardrail_candidate": kind == "rule" and bool(CODE_CONSTRUCT.search(rep["text"])),
            "status": existing.get(pid, {}).get("status", "open"),
        }
        out.append(proposal)
    merged = {**existing, **{p["id"]: p for p in out}}
    write_json(_dir() / "proposals.json", list(merged.values()))
    return out


def digest(scope: str | None = None) -> str:
    props = [p for p in read_json(_dir() / "proposals.json", []) if p["status"] == "open"
             and (scope is None or p["scope"] == scope or (scope == "stack" and p["scope"] == "org"))]
    if not props:
        return "No open proposals."
    lines = ["Open proposals (accept: ahk feedback decide <id> accept | reject):"]
    for p in sorted(props, key=lambda p: -p["count"]):
        guard = f" → L4 guardrail: ahk guardrail new <id> --from {p['id']}" if p.get("guardrail_candidate") else ""
        lines.append(f"- {p['id']} [{p['level']} {p['kind']}, {p['scope']}, ×{p['count']}]{guard}: {p['summary']}")
    return "\n".join(lines)


def decide(repo: Path, pid: str, decision: str) -> Path | None:
    props = read_json(_dir() / "proposals.json", [])
    hit = next((p for p in props if p["id"] == pid), None)
    if hit is None:
        raise KeyError(f"proposal {pid} not found")
    hit["status"] = "accepted" if decision == "accept" else "rejected"
    write_json(_dir() / "proposals.json", props)
    if hit["status"] != "accepted":
        return None
    target = {"rule": ".harness/invariants.md (project) or the stack conventions",
              "skill": "a new skill under .harness/skills/"}[hit["kind"]]
    lines = [f"# Proposal {pid} — {hit['kind']} ({hit['scope']})", "", f"Apply to: {target}", "",
             f"Rule / procedure: {hit['summary']}", "", "Evidence:", *[f"- {e}" for e in hit["evidence"]]]
    if hit.get("guardrail_candidate"):
        lines += ["", "## L4 guardrail", "Encode the rule as a machine check run by `ahk verify`:",
                  f"- `ahk guardrail new <id> --from {pid}` drafts it; fill a regex with good and bad fixtures, or",
                  "  `engine = \"command\"` for an ast-grep / Semgrep / ArchUnit check (exit 1 = violations)",
                  "- `ahk guardrail adopt <id>` (the user approves; `--baseline` accepts legacy violations)"]
    path = repo / ".harness" / "proposals" / f"{pid}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return path


def note_agent_edit(repo: Path, file: str, new_text: str) -> None:
    snippet = next((l.strip() for l in new_text.splitlines() if len(l.strip()) >= 8), "")
    if snippet:
        append_jsonl(repo / ".harness" / "context" / "agent_edits.jsonl",
                     {"at": now_iso(), "file": file, "snippet": snippet[:200], "scanned": False})


def scan_rework(repo: Path) -> list[str]:
    """Agent-written lines that are gone from the committed file = human rework (high-confidence L0)."""
    log_path = repo / ".harness" / "context" / "agent_edits.jsonl"
    edits = read_jsonl(log_path)
    if not edits:  # nothing was edited: no log to rewrite, and its folder may not exist yet
        return []
    reworked = []
    for edit in edits:
        if edit.get("scanned"):
            continue
        dirty = git(repo, "status", "--porcelain", "--", edit["file"])
        committed = git(repo, "show", f"HEAD:{edit['file']}")
        if committed is None or dirty:
            continue  # not committed yet, or still being edited: judge it later
        edit["scanned"] = True
        current = (repo / edit["file"]).read_text(errors="ignore") if (repo / edit["file"]).is_file() else ""
        if edit["snippet"] not in committed and edit["snippet"] not in current:
            reworked.append(edit["file"])
            capture(repo, "rework", f"agent change rewritten by user in {edit['file']}: {edit['snippet']}",
                    file=edit["file"])
    tmp = log_path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(e) + "\n" for e in edits))
    tmp.replace(log_path)
    return list(dict.fromkeys(reworked))
