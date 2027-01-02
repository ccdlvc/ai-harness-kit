"""What `ahk board` reads from a repository, what waits for the person there, and the decisions it makes
through the functions the CLI uses."""
from __future__ import annotations

import datetime as _dt
from collections import Counter
from pathlib import Path

from .. import events, feature, review
from ..judge import ledger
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
        why = ("not a feature state" if not (isinstance(state, dict) and isinstance(state.get("stages"), dict))
               else "questions is not a list" if not isinstance(state.get("questions") or [], list) else None)
        out.append((path.parent.name, None if why else state, f"unreadable state.json: {why}" if why else None))
    return out


def snapshot(repo: Path) -> dict:
    """The numbers and rows of the screens, the rows in the order they are drawn. A feature that cannot be read is
    a row with its error."""
    rows = []
    for fid, state, error in _states(repo):
        if state is None:
            rows.append({"id": fid, "title": None, "stage": None, "done": 0, "total": 0, "error": error})
            continue
        stages = state["stages"]
        rows.append({"id": fid, "title": state.get("title"), "stage": state.get("stage"), "total": len(stages),
                     "done": sum(1 for s in stages.values() if isinstance(s, dict) and s.get("status") == "recorded")})
    since = (_dt.datetime.fromisoformat(now_iso()) - WINDOW).isoformat()
    found = events.read(repo)
    real = [e for e in found if isinstance(e, dict) and isinstance(e.get("type"), str)]
    counts = Counter(e["type"] for e in real if str(e.get("at", "")) >= since)
    rows = sorted(rows, key=lambda r: (not r["stage"], str(r["stage"]), r["id"]))  # as drawn: by stage, unreadable last
    odd = len(found) - len(real)
    return {"name": repo.name, "features": rows, "events": dict(counts),
            "error": f"events.jsonl: {odd} line(s) are no event and were left out" if odd else None}


def _finding(found: object) -> list[str]:
    """One finding as a reviewer writes it ({severity, file, line, problem, fix}): what is wrong and where, then
    the fix on a line of its own. A finding in another shape is shown as it is."""
    if not isinstance(found, dict):
        return [str(found)]
    where = str(found.get("file") or "") + (f":{found['line']}" if found.get("file") and found.get("line") else "")
    head = " ".join(part for part in (str(found.get("severity") or ""), where) if part)
    lines = [f"{head}  {found.get('problem') or ''}".strip() or str(found)]
    return lines + ([f"  fix: {found['fix']}"] if found.get("fix") else [])


def _findings(repo: Path, fid: str, role: str) -> list[str]:
    try:
        data = read_json(feature.feature_dir(repo, fid) / "review" / f"{role}.json")
    except (OSError, ValueError, feature.FeatureError) as exc:
        return [f"findings cannot be read: {exc}"]
    found = data.get("findings") if isinstance(data, dict) else None
    return [line for f in found for line in _finding(f)] if isinstance(found, list) else []


def _refused(repo: Path) -> dict[tuple[str, str], dict]:
    """(feature, stage) → the judge's last refusal that still stands: the log is in the order things happened,
    and a stage of the feature recorded or gone stale since then makes the refusal one about another text."""
    asked: dict[tuple[str, str], dict] = {}
    for event in events.read(repo):
        if not isinstance(event, dict):
            continue  # `snapshot` says how many such lines there are
        kind, fid = event.get("type"), str(event.get("feature"))
        if kind == "confirmation_needed":
            asked = {**asked, (fid, str(event.get("stage"))): event}
        elif kind in ("stage_recorded", "stale"):
            asked = {key: old for key, old in asked.items() if key[0] != fid}
    return asked


def waiting(repo: Path, decide: bool = True) -> list[dict]:
    """Every decision that waits for the person, the oldest first. `decide=False` is another project: no keys."""
    asked = _refused(repo)
    items = []
    for fid, state, _ in _states(repo):
        if state is None:
            continue
        stage = str(state.get("stage"))
        current = state["stages"].get(stage)
        event = asked.get((fid, stage))
        if event and isinstance(current, dict) and current.get("status") != "recorded":
            checks = event.get("checks")
            items.append({"kind": "confirm", "feature": fid, "stage": stage, "role": None, "keys": "c",
                          "since": event.get("at"), "text": f"The judge did not approve {stage}",
                          "detail": [str(c) for c in checks] if isinstance(checks, list) else [],
                          "command": f"ahk record {fid} --stage {stage} --confirm"})
        for q in state.get("questions") or []:
            if not isinstance(q, dict) or q.get("status") != "open" or q.get("owner") != "user":
                continue
            q = {**q, "text": str(q.get("text") or "(a question without text)"), "id": q.get("id") or "<id>",
                 "affects": q["affects"] if isinstance(q.get("affects"), list) else []}  # what feature.py reads
            role = feature.escalation(q)
            items.append({"kind": "review" if role else "question", "feature": fid, "stage": stage, "role": role,
                          "keys": "ar" if role else "", "since": q.get("created"), "text": q["text"],
                          "detail": _findings(repo, fid, role) if role else [],
                          "command": feature.answer_command(fid, q)})
        if stage == "release":
            items.append({"kind": "release", "feature": fid, "stage": stage, "role": None, "keys": "", "since": None,
                          "text": "Every stage but release is recorded", "detail": [],
                          "command": f"ahk record {fid} --stage release"})
    if not decide:
        items = [{**item, "keys": ""} for item in items]
    return sorted(items, key=lambda item: str(item["since"] or "9"))


CHOICES = {"a": "accept", "r": "rework"}


def confirm_word(item: dict, key: str) -> str:
    """What the person types to go on. Accepting overrides a reviewer, so it takes the feature's id."""
    return item["feature"] if key == "a" else "y"


def decide(repo: Path, item: dict, key: str, reason: str) -> str:
    """One decision of the person, through the function the CLI calls. Returns the line to show. A feature
    another command is writing is not decided: the screen does not wait for it."""
    if key not in item["keys"]:
        raise ValueError(f"{item['kind']} of {item['feature']} offers no {key!r}")
    fid = item["feature"]
    if feature.busy(repo, fid):
        return f"{fid} is being written by another command: nothing was decided. Press the key again in a moment."
    if key == "c":
        return _confirm(repo, fid, item["stage"])
    return _review(repo, fid, item["role"], CHOICES[key], reason)


def _recorded(repo: Path, fid: str, stage: str) -> bool:
    try:
        return read_json(feature.state_path(repo, fid))["stages"][stage]["status"] == "recorded"
    except Exception:  # a state that cannot be read says nothing
        return False


def _confirm(repo: Path, fid: str, stage: str) -> str:
    """Records the stage with the person's yes. A fault of `feature.record` after it saved the stage (its
    events come after the save) is not "not done": the state says what happened. The state before is read
    outside the feature's lock, unlike in `_review`: `feature.record` asks the judge, which must not wait
    under the lock. A stage another command records in that moment is named as recorded here."""
    before = _recorded(repo, fid, stage)
    try:
        feature.record(repo, fid, stage, confirm=True)  # asks the judge again: its doubts may be others now
    except Exception as exc:
        if before or not _recorded(repo, fid, stage):
            raise  # the screen says "not done" with these words
        return f"recorded {stage}, but then: {exc}"
    return _confirmed(repo, fid, stage)


def _decided(repo: Path, fid: str, role: str) -> tuple | None:
    """What `review.decide` writes, as it stands now, in the order it writes it: the verdict, the ledger (its
    size), the escalation questions still open. None when that cannot be read."""
    try:
        verdict = feature.feature_dir(repo, fid) / "review" / f"{role}.json"
        asked = [q.get("id") for q in read_json(feature.state_path(repo, fid)).get("questions") or []
                 if isinstance(q, dict) and q.get("status") == "open" and feature.escalation(q) == role]
        log = ledger.path(repo)
        return verdict.read_bytes() if verdict.is_file() else None, log.stat().st_size if log.exists() else 0, asked
    except Exception:
        return None


def _review(repo: Path, fid: str, role: str, choice: str, reason: str) -> str:
    """Accepts the reviewer's findings or sends the work back. After a fault the line says what is on disk:
    verdict and ledger as before is "not done" (a round counted on the way is no decision); the question closed
    is the decision recorded (only the round's bookkeeping is left); anything between is a decision that is half written, which the person has to look at. Before,
    decision and after are read under the feature's lock (`review.decide` takes it again), so that what
    another terminal decides meanwhile is not taken for this decision."""
    with feature.locked(repo, fid):
        before = _decided(repo, fid, role)
        try:
            review.decide(repo, fid, role, choice, reason)
        except Exception as exc:
            after = _decided(repo, fid, role)
            if before is not None and after is not None and after[:2] == before[:2]:
                raise  # the screen says "not done" with these words
            if before and after and before[2] and not after[2]:
                return f"{choice} recorded for {role} of {fid}, but then: {exc}"
            return f"{choice} may have been recorded for {role} of {fid}, but then: {exc}\ncheck: ahk review status {fid}"
    return f"{choice} recorded for {role} of {fid}"


def _confirmed(repo: Path, fid: str, stage: str) -> str:
    """What to say once the stage is recorded. A fault from here on is about the words, not the decision."""
    try:
        checks = feature.confirmed_checks(repo, fid, stage)
        after = feature.next_action(repo, fid)
    except Exception as exc:  # recorded is recorded: the screen must not say "not done"
        return f"recorded {stage}. What was confirmed and what is next could not be read: {exc}"
    what = ([f"You confirmed {len(checks)} check(s) the judge did not approve:"] + [f"- {c}" for c in checks]
            if checks else ["The judge was asked again and refused no check: nothing was confirmed.",
                            "What it said: .harness/ledger.jsonl"])
    return "\n".join([f"recorded {stage}. Next: {after}"] + what)


def _row(name: str, check) -> tuple[str, bool, str]:
    try:
        ok, why = check()
    except Exception as exc:  # a screen that looks at broken evidence shows the fault, it does not die of it
        return name, False, f"cannot be read: {exc}"
    return name, bool(ok), str(why)


READ_ONLY = " (read only: no round is recorded, that is ahk review status)"


def _reviews(repo: Path, fid: str) -> tuple[bool, str]:
    """The gate's own answer, asked without writing: a screen that looks records no round and raises no event."""
    from .. import checks
    ok, why = checks.reviewers_approve(repo, fid, record=False)
    return ok, why + READ_ONLY


def _gate(repo: Path, fid: str, check: str) -> tuple[bool, str]:
    """What the harness's own gate says: the check a stage is recorded with, asked the same way."""
    from .. import checks
    return checks.run(check, {"repo": repo, "feature_dir": feature.feature_dir(repo, fid)})


def evidence(repo: Path, fid: str) -> list[tuple[str, bool, str]]:
    from .. import mutation, redgreen, spectests
    return [_row("RED → GREEN", lambda: redgreen.verdict(repo, fid)), _row("review", lambda: _reviews(repo, fid)),
            _row("verify", lambda: _gate(repo, fid, "verification_passed")), _row("mutation", lambda: mutation.verdict(repo, fid)),
            _row("AC tests", lambda: spectests.acceptance_examples_tested(repo, fid))]
