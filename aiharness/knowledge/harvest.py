"""Knowledge harvest (release-stage exit check): list everything this feature taught us and route it.

Project items are written into the working tree (they ship with the PR); company items are
drafted under the feature's harvest/ directory and published to the user's own wiki page.
"""
from __future__ import annotations

import re
from pathlib import Path

from .. import checks, feature
from . import frontmatter
from ..util import harness_home, slugify, read_json, read_jsonl


def _slug(text: str) -> str:
    return slugify(text, 50, "item")


def _adr_path(repo: Path, fid: str, title: str) -> Path:
    adr = repo / "docs" / "adr"
    existing = sorted(adr.glob("*.md")) if adr.is_dir() else []
    for path in existing:
        if f"-{fid.lower()}-" in path.name:
            return path
    numbers = [int(m.group(1)) for p in existing if (m := re.match(r"(\d{4})-", p.name))]
    return adr / f"{(max(numbers) + 1) if numbers else 1:04d}-{fid.lower()}-{_slug(title)}.md"


def _write_adr(repo: Path, fid: str, text: str) -> Path:
    secs = checks.sections(text)
    decision = secs.get("decision", "").strip()
    first = re.sub(r"^\s*(?:[-*+]|\d+\.)\s+", "", decision.splitlines()[0]).rstrip(".") if decision else ""
    feature_title = feature.load(repo, fid).get("title", fid)
    title = feature_title if feature_title != fid else (first or fid)  # one ADR per feature, not per bullet
    path = _adr_path(repo, fid, title)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# ADR: {title}\n\n"
                        f"- Status: proposed\n- Source: feature {fid}\n\n"
                        f"## Context and options\n\n{secs.get('options', '').strip()}\n\n"
                        f"## Decision\n\n{decision}\n")
    return path


def _items(repo: Path, fid: str) -> list[str]:
    state = feature.load(repo, fid)
    fdir = feature.feature_dir(repo, fid)
    recorded = {sid for sid, r in state["stages"].items() if r.get("status") == "recorded"}
    items = []
    ts = fdir / "technical-solution.md"
    if "technical-solution" in recorded and ts.is_file():
        adr = _write_adr(repo, fid, ts.read_text())
        items.append(f"[project] {adr.relative_to(repo)} — from technical-solution")
    contract = fdir / "contract.md"
    if "contract" in recorded and contract.is_file():
        target = repo / "docs" / "contracts" / f"{fid}.md"
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(contract.read_text())
        items.append(f"[project] {target.relative_to(repo)} — from contract")
    for q in state["questions"]:
        if q["status"] == "open":
            items.append(f"[question] {q['id']} ({q['owner']}): {q['text']}")
    for entry in read_jsonl(repo / ".harness" / "context" / "log.jsonl"):
        if entry.get("feature") == fid and entry.get("kind") == "gap":
            items.append(f"[company] draft: knowledge gap — {entry.get('query')} "
                         f"(write harvest/company-{_slug(entry.get('query', ''))}.md, then: ahk knowledge publish {fid})")
    for cand in sorted((fdir / "experience").glob("*.md")) if (fdir / "experience").is_dir() else []:
        try:
            status = frontmatter.parse(cand.read_text())[0].get("status", "active")
        except ValueError:
            status = "active"  # unreadable front matter: still show it, the promote step will say why
        if status == "active":
            items.append(f"[experience] review candidate {cand.name} "
                         f"(ahk memory promote --id {fid} --name {cand.stem}; several --name at once)")
    proposals = read_json(harness_home() / "feedback" / "proposals.json", [])
    for p in proposals:
        if p.get("scope") == "project" and p.get("repo") == repo.name and p.get("status") == "open":
            items.append(f"[feedback] proposal {p['id']}: {p['summary']}")
    return list(dict.fromkeys(items))


def harvest(repo: Path, fid: str) -> Path:
    path = feature.feature_dir(repo, fid) / "knowledge-delta.md"
    previous = {}
    if path.is_file():
        for line in path.read_text().splitlines():
            m = re.match(r"^- \[(x|skip:[^\]]*)\] (.*)$", line)
            if m:
                previous[m.group(2)] = m.group(1)
    lines = [f"# Knowledge delta — {fid}", "",
             "Mark each item `[x]` when done, or `[skip: reason]`. The release stage records only",
             "when no `[ ]` item is left.", ""]
    items = _items(repo, fid)
    if not items:
        lines.append("- [skip: nothing new] no reusable knowledge from this feature")
    for item in items:
        lines.append(f"- [{previous.get(item, ' ')}] {item}")
    path.write_text("\n".join(lines) + "\n")
    return path
