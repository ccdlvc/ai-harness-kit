"""Indie planning: the idea (lean canvas), the goal with its milestones, and progress toward the goal.

A feature is shipped when its `release` stage is recorded. The forecast is a Monte Carlo simulation over the
real daily throughput since the goal's start (every shipped feature counts); when the earliest open milestone
will not fit before its due date in 85% of simulated futures, the advice is to keep the features that do and
move the rest to the next milestone (features are in priority order).
"""
from __future__ import annotations

import datetime as _dt
import random
import re
import tomllib
from bisect import bisect_left
from itertools import accumulate
from pathlib import Path

from . import checks, feature
from .util import SAFE_ID, load_toml

IDEA_SECTIONS = ("Problem", "Target User", "Alternatives", "Unique Value", "MVP Scope", "Non-goals", "Goal",
                 "Riskiest Assumptions")
MVP_MAX = 5
RUNS, HORIZON, MIN_HISTORY = 1000, 365, 5  # simulated futures, days simulated, days of history needed
COMMENT = re.compile(r"<!--.*?-->", re.S)
BULLET = re.compile(r"^\s*[-*+]\s+\S", re.M)


def _is_date(value: object) -> bool:
    """A TOML date. A TOML datetime is a `date` subclass that cannot be compared with dates."""
    return type(value) is _dt.date


def idea_path(repo: Path) -> Path:
    return repo / ".harness" / "idea.md"


def goal_path(repo: Path) -> Path:
    return repo / ".harness" / "goal.toml"


def _idea_errors(repo: Path) -> list[str]:
    path = idea_path(repo)
    if not path.is_file():
        return ["missing .harness/idea.md (start with: ahk init --mode indie)"]
    secs = checks.sections(COMMENT.sub("", path.read_text()))
    errors = [f"idea: section '{name}' is empty" for name in IDEA_SECTIONS if not secs.get(name.lower(), "").strip()]
    mvp = len(BULLET.findall(secs.get("mvp scope", "")))
    if not 1 <= mvp <= MVP_MAX:
        errors.append(f"idea: MVP Scope needs 1–{MVP_MAX} bullet items, found {mvp}")
    return errors


def _goal_errors(goal: dict) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    g = goal.get("goal", {})
    if not isinstance(g, dict) or not isinstance(goal.get("milestones", []), list) or \
            not all(isinstance(m, dict) for m in goal.get("milestones", [])):
        return ["goal.toml: expected a [goal] table and [[milestones]] entries (see the template)"], []
    errors += [f"goal: {key} is empty" for key in ("outcome", "metric") if not str(g.get(key, "")).strip()]
    if not isinstance(g.get("target"), (int, float)) or isinstance(g.get("target"), bool) or g["target"] <= 0:
        errors.append("goal: target must be a number above 0")
    errors += [f"goal: {key} must be a date (YYYY-MM-DD, no time)" for key in ("deadline", "start")
               if not _is_date(g.get(key))]
    milestones = goal.get("milestones", [])
    if not milestones:
        errors.append("goal: add at least one [[milestones]] entry (M1 = the MVP)")
    seen_ids: set[str] = set()
    seen_features: set[str] = set()
    for i, m in enumerate(milestones):
        mid = str(m.get("id", f"#{i + 1}"))
        if mid in seen_ids:
            errors.append(f"goal: duplicate milestone id {mid}")
        seen_ids.add(mid)
        if not _is_date(m.get("due")):
            errors.append(f"goal: milestone {mid} needs a due date (YYYY-MM-DD, no time)")
        elif _is_date(g.get("deadline")) and m["due"] > g["deadline"]:
            warnings.append(f"goal: milestone {mid} is due after the goal deadline")
        features = m.get("features", [])
        if i == 0 and not 1 <= len(features) <= MVP_MAX:
            errors.append(f"goal: {mid} (the MVP) needs 1–{MVP_MAX} features, found {len(features)}")
        for fid in features:
            if not isinstance(fid, str) or not SAFE_ID.fullmatch(fid):
                errors.append(f"goal: milestone {mid} has an invalid feature id {fid!r}")
            elif fid in seen_features:
                errors.append(f"goal: feature {fid} is in more than one milestone")
            seen_features.add(fid)
    return errors, warnings


def check(repo: Path) -> tuple[list[str], list[str]]:
    errors = _idea_errors(repo)
    try:
        goal = load_toml(goal_path(repo))
    except tomllib.TOMLDecodeError as exc:
        return errors + [f"goal.toml: {exc}"], []
    if not goal:
        return errors + ["missing .harness/goal.toml (start with: ahk init --mode indie)"], []
    goal_errors, warnings = _goal_errors(goal)
    return errors + goal_errors, warnings


def _shipped_on(repo: Path, fid: object) -> _dt.date | None:
    if not isinstance(fid, str) or not SAFE_ID.fullmatch(fid):
        return None
    try:
        release = feature.load(repo, fid)["stages"].get("release", {})
        if release.get("status") != "recorded":
            return None
        return _dt.date.fromisoformat(str(release.get("recorded_at", ""))[:10])
    except (feature.FeatureError, ValueError, KeyError, TypeError, AttributeError, OSError):
        return None


def _history(repo: Path, start: _dt.date, today: _dt.date) -> list[int]:
    """Features shipped per day from the plan's start to today, in a milestone or not: the real pace."""
    root = repo / ".harness" / "features"
    counts = [0] * max(0, (today - start).days + 1)
    for day in (_shipped_on(repo, d.name) for d in root.iterdir() if d.is_dir()) if root.is_dir() else ():
        if day and start <= day <= today:
            counts[(day - start).days] += 1
    return counts


def _percentile(values: list, q: float):
    ordered = sorted(values, key=lambda v: float("inf") if v is None else v)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def forecast(history: list[int], remaining: int, due_in: int, goal_remaining: int, deadline_in: int,
             seed: str) -> dict | None:
    """Bootstrap the daily throughput: each simulated day draws a past day. Probability the milestone ships by
    its due date, the dates it ships by in 50% and 85% of futures (days from today; None = beyond a year),
    how many of its features ship by the due date in 85% of futures, and the probability the whole goal ships
    by the deadline. Seeded, so the same day gives the same answer."""
    if len(history) < MIN_HISTORY or not sum(history) or due_in <= 0:  # due today: nothing left to forecast
        return None
    rng = random.Random(seed)
    horizon = min(3 * HORIZON, max(HORIZON, due_in, deadline_in))
    finish, by_due, goal_ok = [], [], 0
    for _ in range(RUNS):
        shipped = list(accumulate(rng.choices(history, k=horizon)))
        finish.append(bisect_left(shipped, remaining) + 1 if shipped[-1] >= remaining else None)
        by_due.append(shipped[min(due_in, horizon) - 1])
        goal_ok += deadline_in > 0 and shipped[min(deadline_in, horizon) - 1] >= goal_remaining
    return {"days": len(history), "shipped": sum(history), "on_time": round(sum(1 for d in finish if d is not None and d <= due_in) / RUNS, 3),
            "p50": _percentile(finish, 0.5), "p85": _percentile(finish, 0.85),
            "fits85": min(remaining, _percentile(by_due, 0.15)), "goal": round(goal_ok / RUNS, 3)}


def progress(repo: Path, today: _dt.date | None = None) -> dict | None:
    """None until a valid goal is set. Runs in `ahk status` and the session-start hook, so it never raises:
    a malformed goal.toml shows nothing here, and `ahk plan check` reports what is wrong."""
    try:
        return _progress(repo, today or _dt.date.today())
    except Exception:  # noqa: BLE001 — see docstring; plan check is where errors are reported
        return None


def _progress(repo: Path, today: _dt.date) -> dict | None:
    goal = load_toml(goal_path(repo))
    if _goal_errors(goal)[0] if goal else True:
        return None
    g = goal["goal"]
    if not str(g.get("outcome", "")).strip():
        return None
    milestones = []
    for m in goal.get("milestones", []):
        features = [f for f in m.get("features", []) if isinstance(f, str) and SAFE_ID.fullmatch(f)]
        done = [f for f in features if _shipped_on(repo, f)]
        milestones.append({"id": m.get("id"), "title": m.get("title", ""), "due": m.get("due"), "done": done,
                           "remaining": [f for f in features if f not in done]})
    history = _history(repo, g["start"], today)
    shipped = sum(history)
    velocity = shipped / max(1, (today - g["start"]).days) if shipped else None
    current = next((m for m in milestones if m["remaining"]), None)
    overdue = bool(current and current["due"] < today)
    outlook, advice = None, None
    if current and not overdue:
        outlook = forecast(history, len(current["remaining"]), (current["due"] - today).days,
                           sum(len(m["remaining"]) for m in milestones), (g["deadline"] - today).days,
                           seed=f"{g['start']}|{today}|{current['id']}|{len(current['remaining'])}|{shipped}")
    if outlook:
        for key in ("p50", "p85"):
            outlook[key] = today + _dt.timedelta(days=outlook[key]) if outlook[key] is not None else None
        fits = outlook["fits85"]
        if fits < len(current["remaining"]):
            later = milestones[milestones.index(current) + 1:]
            advice = {"milestone": current["id"], "keep": current["remaining"][:fits],
                      "move": current["remaining"][fits:], "to": later[0]["id"] if later else "a new milestone"}
    return {"goal": g, "today": today, "days_left": (g["deadline"] - today).days, "milestones": milestones,
            "velocity": velocity, "forecast": outlook, "current": current, "advice": advice, "overdue": overdue}


def goal_line(p: dict) -> str:
    g = p["goal"]
    line = (f"Goal: {g.get('outcome')} — {g.get('metric')} ≥ {g.get('target')} by {g['deadline']} "
            f"({p['days_left']} days left)")
    cur = p["current"]
    if cur:
        line += f"; {cur['id']} {cur['title']}: {len(cur['done'])}/{len(cur['done']) + len(cur['remaining'])} shipped"
    return line


def progress_text(p: dict) -> str:
    lines = [goal_line(p)]
    for m in p["milestones"]:
        total = len(m["done"]) + len(m["remaining"])
        if not total:
            lines.append(f"{m['id']} {m['title']} (due {m['due']}): no features listed")
            continue
        nxt = f" — next: {m['remaining'][0]}" if m["remaining"] else " — done"
        lines.append(f"{m['id']} {m['title']} (due {m['due']}): {len(m['done'])}/{total} shipped{nxt}")
    if p["velocity"] is None:
        lines.append("Velocity: no feature shipped yet")
    else:
        lines.append(f"Velocity: {p['velocity']:.2f} features/day")
    f, cur = p.get("forecast"), p["current"]
    if f:
        by = f["p85"].isoformat() if f["p85"] else "beyond a year"
        lines.append(f"Forecast ({f['days']} days, {f['shipped']} shipped): {cur['id']} on time {f['on_time']:.0%} · "
                     f"85% by {by} · goal {f['goal']:.0%}")
    elif p["velocity"] is not None and cur and not p["overdue"]:
        lines.append(f"Forecast: too early to forecast (fewer than {MIN_HISTORY} days of history)")
    a = p["advice"]
    if a:
        lines.append(f"At risk: in 85% of simulated futures only {len(a['keep'])} of {len(a['keep']) + len(a['move'])} "
                     f"remaining features ship before {a['milestone']} is due; move {', '.join(a['move'])} to {a['to']}")
    elif p["overdue"]:
        cur = p["current"]
        lines.append(f"Overdue: {cur['id']} was due {cur['due']} with {len(cur['remaining'])} features left; "
                     "re-plan: move features to a later milestone or set a new due date")
    return "\n".join(lines)
