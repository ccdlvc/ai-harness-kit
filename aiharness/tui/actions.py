"""What `ahk board` reads from a repository, what waits for the person there, and the decisions it makes
through the functions the CLI uses."""
from __future__ import annotations

import datetime as _dt
from collections import Counter
from pathlib import Path

from .. import events, feature, review
from ..util import now_iso, read_json

WINDOW = _dt.timedelta(days=7)


def _states(repo: Path) -> list[tuple[str, dict | None, str | None]]:
    """(feature id, its state or None, why it could not be read) for every feature of the repository."""
    out = []
    for path in sorted((repo / ".harness" / "features").glob("*/state.json")):
        try:
            state = read_json(path)
        except (OSError, ValueError) as exc:
            out.append((path.parent.name, None, f"unreadable state.json: {exc}"))
            continue
        ok = isinstance(state, dict) and isinstance(state.get("stages"), dict)
        out.append((path.parent.name, state if ok else None, None if ok else "unreadable state.json: not a feature state"))
    return out


def snapshot(repo: Path) -> dict:
    """The numbers and rows of the screens. A feature that cannot be read is a row with its error."""
    rows = []
    for fid, state, error in _states(repo):
        if state is None:
            rows.append({"id": fid, "title": None, "stage": None, "done": 0, "total": 0, "error": error})
            continue
        stages = state["stages"]
        rows.append({"id": fid, "title": state.get("title"), "stage": state.get("stage"), "total": len(stages),
                     "done": sum(1 for s in stages.values() if isinstance(s, dict) and s.get("status") == "recorded")})
    since = (_dt.datetime.fromisoformat(now_iso()) - WINDOW).isoformat()
    counts = Counter(e.get("type") for e in events.read(repo) if str(e.get("at", "")) >= since)
    return {"name": repo.name, "features": rows, "events": dict(counts), "error": None}


def _findings(repo: Path, fid: str, role: str) -> list[str]:
    try:
        data = read_json(feature.feature_dir(repo, fid) / "review" / f"{role}.json")
    except (OSError, ValueError):
        return []
    found = data.get("findings") if isinstance(data, dict) else None
    return [str(f.get("summary") or f.get("message") or f) for f in found] if isinstance(found, list) else []


def waiting(repo: Path, decide: bool = True) -> list[dict]:
    """Every decision that waits for the person, the oldest first. `decide=False` is another project: no keys."""
    asked: dict[tuple[str, str], dict] = {}
    for event in events.read(repo):
        if event.get("type") == "confirmation_needed":
            asked[(str(event.get("feature")), str(event.get("stage")))] = event
    items = []
    for fid, state, _ in _states(repo):
        if state is None:
            continue
        stage = str(state.get("stage"))
        current = state["stages"].get(stage)
        event = asked.get((fid, stage))
        if event and isinstance(current, dict) and current.get("status") != "recorded":
            items.append({"kind": "confirm", "feature": fid, "stage": stage, "role": None, "keys": "c",
                          "since": event.get("at"), "text": f"The judge did not approve {stage}",
                          "detail": [str(c) for c in event.get("checks", [])],
                          "command": f"ahk record {fid} --stage {stage} --confirm"})
        for q in state.get("questions") or []:
            if not isinstance(q, dict) or q.get("status") != "open" or q.get("owner") != "user":
                continue
            role = feature.escalation(q)
            items.append({"kind": "review" if role else "question", "feature": fid, "stage": stage, "role": role,
                          "keys": "ar" if role else "", "since": q.get("created"), "text": str(q.get("text")),
                          "detail": _findings(repo, fid, role) if role else [],
                          "command": feature.answer_command(fid, q)})
        if stage == "release":
            items.append({"kind": "release", "feature": fid, "stage": stage, "role": None, "keys": "", "since": None,
                          "text": "Every stage but release is recorded", "detail": [],
                          "command": f"ahk record {fid} --stage release"})
    if not decide:
        items = [{**item, "keys": ""} for item in items]
    return sorted(items, key=lambda item: str(item["since"] or "9"))
