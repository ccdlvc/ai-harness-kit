"""Feature checkpoint: stage records with checksums, stale propagation, questions, next action."""
from __future__ import annotations

import contextlib
import os
import re
import shlex
import tempfile
import threading
from pathlib import Path

from . import checks, config, events, projects, stages as stages_mod
from . import judge as judge_mod
from .judge import ledger
from .judge.kev import JudgeUnavailable
from .util import git, kit_root, now_iso, read_json, safe_id, sha256_file, sha256_text, write_json

try:
    import fcntl
except ImportError:  # no file locks here: writers are not serialized, as for the ledger
    fcntl = None

OK_VERDICTS = {"approve", "auto-approve"}
_HELD = threading.local()  # lock files this thread holds, so a writer can call another writer


class FeatureError(Exception):
    pass


class Conflict(FeatureError):
    """The feature changed under a command that had already read it: nothing was written, run it again."""


class NeedsConfirmation(FeatureError):
    def __init__(self, stage: str, items: list[dict]):
        self.items = items
        lines = "\n".join(f"  - {i['check']} (judge: {i.get('verdict')})" for i in items)
        super().__init__(f"stage {stage}: the judge could not approve these checks:\n{lines}\n"
                         "Review them, then re-run with --confirm to record your approval.")


def feature_dir(repo: Path, fid: str) -> Path:
    try:
        return repo / ".harness" / "features" / safe_id(fid, "feature id")
    except ValueError as exc:
        raise FeatureError(str(exc)) from exc


def state_path(repo: Path, fid: str) -> Path:
    return feature_dir(repo, fid) / "state.json"


def load(repo: Path, fid: str) -> dict:
    state = read_json(state_path(repo, fid))
    if state is None:
        raise FeatureError(f"feature {fid} not found; run: ahk feature-init {fid}")
    for stage in stages_mod.load(config.load(repo)):  # stages added by overrides after feature-init
        state["stages"].setdefault(stage["id"], {"status": "pending"})
    return state


def save(repo: Path, state: dict) -> None:
    write_json(state_path(repo, state["id"]), state)


@contextlib.contextmanager
def locked(repo: Path, fid: str):
    """Hold the feature's lock: one writer of its state at a time, across processes and threads.

    Keep it short: read, modify, write. Nothing that waits (network, judge, test runs) belongs inside. The
    thread that holds it may take it again. A killed holder releases it; waiting has no timeout."""
    path = feature_dir(repo, fid) / "state.lock"
    held = _HELD.__dict__.setdefault("paths", set())
    if fcntl is None or str(path) in held or not path.parent.is_dir():
        yield
        return
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
        except OSError:  # a mount without lock support: go on unserialized, as where there is no fcntl
            yield
            return
        held.add(str(path))
        try:
            yield
        finally:
            held.discard(str(path))
            fcntl.flock(handle, fcntl.LOCK_UN)


def busy(repo: Path, fid: str) -> bool:
    """Whether another process or thread holds the feature's lock right now. Asked without waiting, and true
    only for this moment: a writer may take the lock right after. False where `locked` does not serialize (no
    fcntl, no feature directory, a mount without lock support) and when this thread itself holds the lock."""
    path = feature_dir(repo, fid) / "state.lock"
    if fcntl is None or str(path) in _HELD.__dict__.get("paths", ()) or not path.parent.is_dir():
        return False
    try:
        with path.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(handle, fcntl.LOCK_UN)
    except BlockingIOError:
        return True
    except OSError:  # the lock file cannot be opened, or the mount has no locks: `locked` goes on there too
        return False
    return False


def update(repo: Path, fid: str, change):
    """Apply `change(state)` to the state as it is now, under the feature's lock, and save it. Every writer
    goes through here (or holds `locked` itself), so two of them never overwrite each other."""
    with locked(repo, fid):
        state = load(repo, fid)
        result = change(state)
        save(repo, state)
        return result


def active(repo: Path) -> str | None:
    marker = repo / ".harness" / "active"
    return marker.read_text().strip() if marker.is_file() else None


def set_active(repo: Path, fid: str) -> None:
    """Replace the marker in one step: a reader sees the old feature or the new one, never an empty file."""
    marker = repo / ".harness" / "active"
    marker.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=marker.parent, prefix=".active.")
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(fid + "\n")
        os.replace(tmp, marker)
    except OSError:
        Path(tmp).unlink(missing_ok=True)
        raise


def _small_template(fid: str, title: str, stage_list: list[dict]) -> str:
    parts = [f"# {fid} — {title}\n", "> One file, one section per stage. Replace each comment.\n"]
    for stage in stage_list:
        parts.append(f"## {stage['title']} [{stage['id']}]\n\n<!-- {stage['id']} -->\n")
    return "\n".join(parts)


def init_feature(repo: Path, fid: str, title: str | None = None, size: str | None = None,
                 sources: list[dict] | tuple = ()) -> dict:
    try:
        fdir = feature_dir(repo, fid)
    except ValueError as exc:
        raise FeatureError(str(exc)) from exc
    if state_path(repo, fid).exists():
        raise FeatureError(f"feature {fid} already exists; use: ahk resume {fid}")
    cfg = config.load(repo)
    size = size or cfg.get("features", {}).get("size", "standard")
    if size not in ("small", "standard"):
        raise FeatureError("size must be 'small' or 'standard'")
    stage_list = stages_mod.load(cfg)
    fdir.mkdir(parents=True, exist_ok=True)
    if size == "small":
        (fdir / "feature.md").write_text(_small_template(fid, title or fid, stage_list))
    state = {
        "id": fid, "title": title or fid, "size": size, "created": now_iso(),
        "head": None, "base": git(repo, "rev-parse", "HEAD"), "stage": stage_list[0]["id"],
        "stages": {s["id"]: {"status": "pending"} for s in stage_list},
        "questions": [], "intake": list(sources),
    }
    save(repo, state)
    from . import evidence  # evidence imports this module
    evidence.pin_base(repo, fid, state["base"])  # signed: editing state.json cannot move what a feature changed
    if state["base"]:
        state["base_pinned"] = True
        save(repo, state)
    set_active(repo, fid)
    events.emit(repo, "feature_init", feature=fid, size=size)
    projects.remember(repo)  # for `ahk monitor`
    return state


def artifact_path(repo: Path, state: dict, stage: dict) -> Path:
    fdir = feature_dir(repo, state["id"])
    return fdir / ("feature.md" if state["size"] == "small" else stage["artifact"])


def write_template(repo: Path, fid: str, sid: str) -> Path:
    """Create the stage artifact from its template (or from required sections) if missing."""
    state = load(repo, fid)
    stage = stages_mod.get(stages_mod.load(config.load(repo)), sid)
    path = artifact_path(repo, state, stage)
    if path.exists():
        return path
    tpl = kit_root() / "core" / "templates" / stage["artifact"]
    if tpl.is_file():
        text = tpl.read_text().replace("{{id}}", fid)
    else:
        body = "".join(f"## {s}\n\n<!-- -->\n\n" for s in stage.get("required_sections", []))
        text = f"# {stage['title']} — {fid}\n\n{body}"
    path.write_text(text)
    return path


def small_section(text: str, sid: str) -> str | None:
    match = re.search(rf"^## .*\[{re.escape(sid)}\]\s*$", text, re.M)
    if not match:
        return None
    rest = text[match.end():]
    nxt = re.search(r"^## ", rest, re.M)
    return rest[: nxt.start()] if nxt else rest


def _content(text: str) -> str:
    return re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()


def _digest(repo: Path, state: dict, entry: dict) -> str | None:
    path = repo / entry["path"]
    if entry.get("section"):
        if not path.is_file():
            return None
        section = small_section(path.read_text(), entry["section"])
        return sha256_text(section) if section is not None else None
    return sha256_file(path)


def _rel(repo: Path, path: Path) -> str:
    path = path if path.is_absolute() else (repo / path)
    try:
        return str(path.resolve().relative_to(repo.resolve()))
    except ValueError as exc:
        raise FeatureError(f"{path} is outside the repository") from exc


def _mark_stale(repo: Path, state: dict, stage_list: list[dict]) -> list[str]:
    """In `state`: stages whose pinned files changed, and everything downstream, become stale."""
    changed = []
    for sid, rec in state["stages"].items():
        if rec.get("status") != "recorded":
            continue
        for entry in rec.get("artifacts", []) + rec.get("pins", []):
            if _digest(repo, state, entry) != entry.get("sha256"):
                changed.append(sid)
                break
    for sid in changed:
        state["stages"][sid]["status"] = "stale"
        for down in stages_mod.downstream(stage_list, sid):
            if state["stages"].get(down, {}).get("status") == "recorded":
                state["stages"][down]["status"] = "stale"
    return changed


def refresh(repo: Path, fid: str) -> list[str]:
    """Mark stages whose pinned files changed, and everything downstream, as stale."""
    stage_list = stages_mod.load(config.load(repo))
    with locked(repo, fid):  # comparing digests is local and quick; a writer waits rather than being overwritten
        state = load(repo, fid)
        changed = _mark_stale(repo, state, stage_list)
        if changed:
            save(repo, state)
    if changed:
        events.emit(repo, "stale", feature=fid, stages=changed)
    return changed


def _blocking_questions(state: dict, scope: set[str]) -> list[dict]:
    return [q for q in state["questions"]
            if q["status"] == "open" and not q.get("assumption") and scope & set(q.get("affects", []))]


def escalation(q: dict) -> str | None:
    """The reviewer whose repeated changes this question of review.py asks the user about."""
    found = re.match(r"\[review:([A-Za-z0-9._-]+)\]", str(q["text"]))
    return found[1] if found and q.get("owner") == "user" and "review" in q.get("affects", []) else None


def answer_command(fid: str, q: dict) -> str:
    role = escalation(q)
    if role:
        return f'ahk review decide {fid} {role} accept|rework --reason "<why>"'
    return f'ahk question resolve {fid} --qid {shlex.quote(str(q["id"]))} --text "<the answer>"'


def answer(repo: Path, fid: str, qid: str, text: str, assumed: bool = False) -> None:
    """`ahk question resolve | assume`. An escalated review is the user's decision: only the command the hooks
    ask about closes it."""
    question = _question(load(repo, fid), qid)
    if escalation(question):
        raise FeatureError(f"{qid} is the user's decision: {answer_command(fid, question)}")
    (assume if assumed else resolve)(repo, fid, qid, text)


def check_before(repo: Path, fid: str, target: str) -> list[str]:
    refresh(repo, fid)
    return _problems(load(repo, fid), stages_mod.load(config.load(repo)), target)


def _problems(state: dict, stage_list: list[dict], target: str) -> list[str]:
    """What stands in the way of `target` in this state."""
    problems = []
    for sid in stages_mod.upstream(stage_list, target):
        status = state["stages"].get(sid, {}).get("status", "pending")
        if status == "stale":
            problems.append(f"stage {sid} is stale (its sources changed); re-check it and record again")
        elif status != "recorded":
            problems.append(f"stage {sid} is not recorded")
    scope = set(stages_mod.upstream(stage_list, target)) | {target}
    for q in _blocking_questions(state, scope):
        problems.append(f"question {q['id']} (owner: {q['owner']}) blocks {target}: {q['text']}")
    return problems


JUDGE_CHARS = 6000


def _judge_text(text: str, wanted: list[str]) -> str:
    """The sections a check names (falls back to the whole artifact), capped for the judge."""
    secs = checks.sections(text)
    picked = [f"## {name}\n{secs[name.lower()]}" for name in wanted if name.lower() in secs]
    return ("\n".join(picked) if picked else text)[:JUDGE_CHARS]


def current(repo: Path) -> tuple[str | None, str | None]:
    """The active feature and its current stage, for ledger entries made outside a stage record."""
    fid = active(repo)
    try:
        return fid, (load(repo, fid).get("stage") if fid else None)
    except (FeatureError, ValueError):
        return fid, None


def _judge_checks(repo: Path, cfg: dict, fid: str, sid: str, text: str, items: list,
                  refs: list[str] | None = None) -> tuple[str, list[dict]]:
    """Each item is a question, or {q, sections} so a check reads only the sections it is about."""
    if not items:
        return "none", []
    groups: dict[tuple, list[str]] = {}
    for item in items:
        q, wanted = (item, ()) if isinstance(item, str) else (item["q"], tuple(item.get("sections", ())))
        groups.setdefault(wanted, []).append(q)
    judge = judge_mod.get(cfg)
    backend, failing = "none", []
    for wanted, questions in groups.items():
        part = _judge_text(text, list(wanted))
        try:
            result = judge.evaluate(part, questions)
        except JudgeUnavailable:
            result = judge_mod.none.NoneJudge().evaluate(part, questions)
        ledger.record(repo, feature=fid, stage=sid, kind="evaluate", task=f"exit checks for {sid}",
                      candidates=questions, result=result, context_refs=refs, profile=cfg.get("profile"))
        backend = result["backend"]
        failing += [{**c, "judged": part} for c in result["checks"] if c["verdict"] not in OK_VERDICTS]
    return backend, failing


VERDICT_RANK = {"reject": 0, "review": 1}


def _confirmed_path(fdir: Path, sid: str) -> Path:
    return fdir / "confirmed" / f"{sid}.json"


def _save_confirmation(fdir: Path, sid: str, failing: list[dict]) -> None:
    write_json(_confirmed_path(fdir, sid), {c["check"]: {"verdict": c["verdict"], "judged": c.get("judged", ""),
                                                         "at": now_iso()} for c in failing})


def confirmed_checks(repo: Path, fid: str, sid: str) -> list[str]:
    """The checks a person confirmed against the judge for the stage as it is recorded now ([] when the judge
    refused none, or an earlier confirmation was carried)."""
    entry = load(repo, fid)["stages"].get(sid)
    if not isinstance(entry, dict) or entry.get("user_confirmed") is not True:
        return []
    found = read_json(_confirmed_path(feature_dir(repo, fid), sid))
    return [str(check) for check in found] if isinstance(found, dict) else []


def _carry_confirmation(cfg: dict, fdir: Path, sid: str, failing: list[dict]) -> float | None:
    """Reuse an earlier human approval when every failing check was approved before, its verdict is
    no worse, and the text the judge read is nearly unchanged (a rename, a typo). Returns the lowest similarity."""
    from difflib import SequenceMatcher
    minimum = float(cfg.get("judge", {}).get("carry_min_similarity", 0.98))
    previous = read_json(_confirmed_path(fdir, sid)) or {}
    if minimum <= 0 or not previous:
        return None
    ratios = []
    for check in failing:
        prev = previous.get(check["check"])
        if not prev or VERDICT_RANK.get(check["verdict"], 0) < VERDICT_RANK.get(prev["verdict"], 0):
            return None
        ratios.append(SequenceMatcher(None, prev.get("judged", ""), check.get("judged", "")).ratio())
    return min(ratios) if ratios and min(ratios) >= minimum else None


def record(repo: Path, fid: str, sid: str, artifacts: list[str] | None = None,
           pins: list[str] | tuple = (), confirm: bool = False) -> dict:
    cfg = config.load(repo)
    stage_list = stages_mod.load(cfg)
    stage = stages_mod.get(stage_list, sid)
    problems = [p for p in check_before(repo, fid, sid)]
    if problems:
        raise FeatureError(f"cannot record {sid}:\n  " + "\n  ".join(problems))
    state = load(repo, fid)
    fdir = feature_dir(repo, fid)
    main = artifact_path(repo, state, stage)
    if not main.is_file():
        raise FeatureError(f"artifact missing: {main} (create it with: ahk artifact {fid} {shlex.quote(sid)})")
    if state["size"] == "small":
        text = small_section(main.read_text(), sid) or ""
        if not _content(text):
            raise FeatureError(f"section [{sid}] in {main.name} is empty")
        art_entries = [{"path": _rel(repo, main), "section": sid, "sha256": sha256_text(text)}]
    else:
        text = main.read_text()
        missing = checks.missing_sections(text, stage.get("required_sections", []))
        if missing:
            raise FeatureError(f"{main.name} is missing sections: {', '.join(missing)}")
        art_entries = [{"path": _rel(repo, main), "sha256": sha256_file(main)}]
    for extra in list(artifacts or []) + list(pins):
        if not (repo / _rel(repo, Path(extra))).is_file():
            raise FeatureError(f"file not found: {extra}")
    for extra in artifacts or []:
        path = Path(extra)
        art_entries.append({"path": _rel(repo, path), "sha256": sha256_file(repo / _rel(repo, path))})
    judged = [(a["path"], a["sha256"]) for a in art_entries] + _snapshots(repo, state, sid)
    ctx = {"text": text, "feature_dir": fdir, "repo": repo, "stage": sid}
    failed = [msg for name in stage.get("exit", {}).get("checks", []) for ok, msg in [checks.run(name, ctx)] if not ok]
    if failed:
        raise FeatureError(f"exit checks failed for {sid}:\n  " + "\n  ".join(failed))
    refs = [f"{path}@{(digest or '')[:12]}" for path, digest in judged]
    backend, failing = _judge_checks(repo, cfg, fid, sid, text, stage.get("exit", {}).get("judge", []), refs)
    carried = None
    if failing and not confirm:
        carried = _carry_confirmation(cfg, fdir, sid, failing)
        if carried is None:  # on disk, so `ahk board` can list what waits for the person
            events.emit(repo, "confirmation_needed", feature=fid, stage=sid, checks=[i["check"] for i in failing])
            raise NeedsConfirmation(sid, failing)
    if failing:
        reason = f"earlier confirmation carried (similarity {carried:.3f})" if carried is not None else "confirmed by user"
        ledger.record(repo, feature=fid, stage=sid, kind="evaluate", task=f"user confirmation for {sid}",
                      human={"choice": "approve", "override": backend != "none", "reason": reason})
        if carried is None:
            _save_confirmation(fdir, sid, failing)
    pin_entries = [{"path": _rel(repo, Path(p)), "sha256": sha256_file(repo / _rel(repo, Path(p)))} for p in pins]
    with locked(repo, fid):  # everything above ran without the lock: the feature may have moved on meanwhile
        state = load(repo, fid)
        gone_stale = _mark_stale(repo, state, stage_list)  # in memory: a conflict writes nothing
        moved = _problems(state, stage_list, sid)
        now = _inputs(repo, state, stage, sid, artifacts)
        moved += [f"{path} changed" for path, digest in judged if (path, digest) not in now]
        moved += [f"{path} was added" for path, _ in now if path not in {p for p, _ in judged}]
        if moved:
            raise Conflict(f"conflict: {sid} changed while it was being recorded ({'; '.join(moved)}); "
                           "run the command again")
        pin_entries += [{"path": s["snapshot"], "sha256": sha256_file(repo / s["snapshot"])}
                        for s in state.get("intake", []) if s.get("stage") == sid and s.get("snapshot")]
        state["stages"][sid] = {"status": "recorded", "recorded_at": now_iso(), "artifacts": art_entries,
                                "pins": pin_entries, "judge": backend,
                                "user_confirmed": "carried" if carried is not None else bool(failing)}
        nxt = next((s["id"] for s in stage_list if state["stages"][s["id"]]["status"] != "recorded"), None)
        state["stage"] = nxt or "done"
        save(repo, state)
    if gone_stale:  # a later stage whose sources changed during the wait
        events.emit(repo, "stale", feature=fid, stages=gone_stale)
    events.emit(repo, "stage_recorded", feature=fid, stage=sid, judge=backend)
    if nxt is None:
        events.emit(repo, "feature_done", feature=fid)
        _close(repo, fid, fdir)
    elif stages_mod.get(stage_list, nxt).get("task_type") == "implement":
        state["skeletons"] = _skeletons(repo, fid)  # reported by the caller, not saved
    return state


def _inputs(repo: Path, state: dict, stage: dict, sid: str, artifacts: list[str] | None) -> list[tuple]:
    """(path, digest) of what a record of this stage rests on: its artifact (the section, for a small
    feature), the extra artifacts, and the intake snapshots of the stage."""
    main = artifact_path(repo, state, stage)
    entry = {"path": _rel(repo, main), **({"section": sid} if state["size"] == "small" else {})}
    found = [(entry["path"], _digest(repo, state, entry))]
    found += [(_rel(repo, Path(extra)), sha256_file(repo / _rel(repo, Path(extra)))) for extra in artifacts or []]
    return found + _snapshots(repo, state, sid)


def _snapshots(repo: Path, state: dict, sid: str) -> list[tuple]:
    return [(s["snapshot"], sha256_file(repo / s["snapshot"]))
            for s in state.get("intake", []) if s.get("stage") == sid and s.get("snapshot")]


def _skeletons(repo: Path, fid: str) -> list[dict]:
    """Spec-first tests: entering implementation writes a failing skeleton for every declared id (AC, EDGE, CT,
    PROP, INV) no test names yet. A problem is reported, never a reason to refuse the record."""
    from . import scaffold
    try:
        return scaffold.generate(repo, fid)
    except Exception as exc:  # noqa: BLE001 — the stage is recorded already; say what went wrong instead
        return [{"error": str(exc) if isinstance(exc, (scaffold.ScaffoldError, FeatureError, OSError))
                 else f"{type(exc).__name__}: {exc}"}]


def _close(repo: Path, fid: str, fdir: Path) -> None:
    """Shipped: its decisions get outcome labels, its unproven experience candidates expire. The stage is
    already saved, so a failure here is reported as an event, never raised; both steps are idempotent."""
    from . import experience  # experience imports this module
    from .knowledge.redact import sensitive_fields
    try:
        from . import verify
        last = verify.latest_signed(repo, fid)
        shipped = last.get("started", "") if last and last.get("outcome") == "pass" else ""
        evidence = f"shipped:{fid}@{now_iso()[:10]}" + (f" verify {shipped}" if shipped else "")
        ledger.close_feature(repo, fid, evidence, sensitive_fields(config.load(repo)))
        experience.expire_candidates(repo, fid)
    except Exception as exc:  # noqa: BLE001 — see docstring
        events.emit(repo, "close_failed", feature=fid, error=str(exc)[:200])


def add_question(repo: Path, fid: str, text: str, owner: str = "product", affects: list[str] | None = None) -> str:
    def add(state: dict) -> str:
        qid = f"Q{len(state['questions']) + 1}"  # numbered under the lock: two adds never share an id
        state["questions"].append({"id": qid, "text": text, "owner": owner, "affects": affects or [],
                                   "status": "open", "created": now_iso()})
        return qid
    qid = update(repo, fid, add)
    events.emit(repo, "question_added", feature=fid, question=qid, owner=owner)
    return qid


def _question(state: dict, qid: str) -> dict:
    for q in state["questions"]:
        if q["id"] == qid:
            return q
    raise FeatureError(f"question {qid} not found")


def assume(repo: Path, fid: str, qid: str, assumption: str) -> None:
    update(repo, fid, lambda state: _question(state, qid).update(assumption=assumption))


def resolve(repo: Path, fid: str, qid: str, answer: str) -> None:
    update(repo, fid, lambda state: _question(state, qid).update(status="resolved", answer=answer, resolved=now_iso()))


STATUS_SCHEMA = 1


def status(repo: Path, fid: str) -> dict:
    """Where a feature stands, as data: `ahk status --json` prints it, the text table is built from it.

    `stage` is the first stage, in the configured order, that is not recorded. `state` describes that stage:
    `blocked` (an open question without an assumption blocks it), `stale`, `in_progress`, or `done` when
    there is none. `blockers` lists those questions and every stale stage."""
    refresh(repo, fid)
    state = load(repo, fid)
    cfg = config.load(repo)
    stage_list = stages_mod.load(cfg)  # disabled stages are hidden
    rows = [{"id": s["id"], "status": state["stages"][s["id"]]["status"],
             **({"judge": state["stages"][s["id"]]["judge"]} if state["stages"][s["id"]].get("judge") else {})}
            for s in stage_list]
    stage = next((s for s in stage_list if state["stages"][s["id"]]["status"] != "recorded"), None)
    blockers = [{"code": "stage_stale", "stage": s["id"], "owner": (s.get("roles") or [None])[0],
                 "text": f"stage {s['id']} is stale (its sources changed); re-check it and record again",
                 "action": f"ahk record {fid} --stage {shlex.quote(s['id'])}"}
                for s in stage_list if state["stages"][s["id"]]["status"] == "stale"]
    asked = []
    if stage:
        scope = set(stages_mod.upstream(stage_list, stage["id"])) | {stage["id"]}
        asked = [{"code": "question_open", "stage": stage["id"], "owner": q["owner"], "id": q["id"], "text": q["text"],
                  "action": answer_command(fid, q)}
                 for q in _blocking_questions(state, scope)]
    if not stage:
        kind = "done"
        nxt = {"stage": None, "title": None, "verb": None, "artifact": None, "roles": [], "command": None}
    else:
        stale = state["stages"][stage["id"]]["status"] == "stale"
        kind = "blocked" if asked else "stale" if stale else "in_progress"
        nxt = {"stage": stage["id"], "title": stage["title"],
               "verb": "re-check" if stale else ("import" if stage.get("intake") else "produce"),
               "artifact": str(artifact_path(repo, state, stage).relative_to(repo)), "roles": stage.get("roles", []),
               "command": asked[0]["action"] if asked else f"ahk record {fid} --stage {shlex.quote(stage['id'])}"}
    return {"schema_version": STATUS_SCHEMA, "state": kind,
            "feature": {"id": state["id"], "title": state["title"], "size": state["size"],
                        "mode": cfg.get("mode", "company")},
            "stage": stage["id"] if stage else None, "stages": rows, "blockers": asked + blockers,
            "questions": [q for q in state["questions"] if q["status"] == "open"], "next": nxt}


def _next_text(fid: str, nxt: dict) -> str:
    if not nxt["stage"]:
        return "all stages recorded — feature done"
    return (f"{nxt['stage']} ({nxt['title']}): {nxt['verb']} {nxt['artifact']} — roles: {', '.join(nxt['roles'])}; "
            f"then: ahk record {fid} --stage {shlex.quote(nxt['stage'])}")


def next_action(repo: Path, fid: str) -> str:
    return _next_text(fid, status(repo, fid)["next"])


def status_text(repo: Path, fid: str, report: dict | None = None) -> str:
    report = report or status(repo, fid)
    marks = {"recorded": "✔", "stale": "!", "pending": "·"}
    about = report["feature"]
    lines = [f"{about['id']} — {about['title']} (size: {about['size']})"]
    for row in report["stages"]:
        extra = f"  judge={row['judge']}" if row.get("judge") else ""
        lines.append(f"  {marks.get(row['status'], '?')} {row['id']:<20} {row['status']}{extra}")
    for q in report["questions"]:
        tag = f" [assumed: {q['assumption']}]" if q.get("assumption") else ""
        lines.append(f"  ? {q['id']} ({q['owner']} → {', '.join(q['affects'])}): {q['text']}{tag}")
    lines.append(f"Next: {_next_text(about['id'], report['next'])}")
    return "\n".join(lines)
