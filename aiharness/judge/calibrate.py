"""Judge calibration from the labelled ledger (design: docs/superpowers/specs/2026-12-02-algorithm-upgrades-design.md
§D2). Reports how well a judge's probabilities match what happened and suggests thresholds; never writes
configuration."""
from __future__ import annotations

import math
from pathlib import Path

from .. import config
from . import ledger

TARGETS = {"review": 0.5, "keep": 0.85, "auto": 0.95}  # calibrated rate a band's threshold must reach
MIN_LABELLED = 30        # fewer labelled decisions: report, suggest nothing
MIN_SUPPORT = 10         # decisions at or above a suggested threshold
MIN_WRONG_TO_LOWER = 5   # wrong passes are only labelled by hand: lowering needs real evidence
BINS = 10


def _number(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1 else None


def pairs(entries: list[dict]) -> dict[str, list[tuple[float, int, int]]]:
    """(probability, held, wrong) per backend: whether what the probability asserts was true, and whether the
    judge's verdict on it was wrong. A rank call is wrong when its entry is labelled bad. In an evaluate entry
    labelled bad, the failing checks were wrong (a person overrode the catch: the check held); with no failing
    check, the passing ones were wrong (a bad pass). A failing check in a good entry is a correct catch."""
    out: dict[str, list[tuple[float, int, int]]] = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("jev"), dict):
            continue
        label, jev = (entry.get("outcome") or {}).get("label"), entry["jev"]
        backend = jev.get("backend")
        if label not in ("good", "bad") or backend in (None, "none"):
            continue
        right = label == "good"
        if entry.get("kind") == "evaluate":
            checks = [c for c in jev.get("checks") or [] if isinstance(c, dict) and _number(c.get("yes")) is not None]
            any_failed = any(c.get("verdict") not in ledger.OK_VERDICTS for c in checks)
            for check in checks:
                passed = check.get("verdict") in ledger.OK_VERDICTS
                wrong = not right and (not passed if any_failed else passed)
                out.setdefault(str(backend), []).append((_number(check["yes"]), int(passed != wrong), int(wrong)))
        elif entry.get("kind") == "rank":
            p = _number(jev.get("best_probability"))
            if p is not None:
                out.setdefault(str(backend), []).append((p, int(right), int(not right)))
    return out


def isotonic(points: list[tuple[float, int]]) -> list[tuple[float, float]]:
    """Pool-adjacent-violators: the non-decreasing fit of `held` on probability, one value per distinct p."""
    groups: dict[float, list[float]] = {}
    for p, held in points:
        groups.setdefault(p, [0.0, 0.0])
        groups[p][0] += held
        groups[p][1] += 1
    blocks: list[list] = []  # [probabilities, sum, count]
    for p in sorted(groups):
        blocks.append([[p], *groups[p]])
        while len(blocks) > 1 and blocks[-2][1] / blocks[-2][2] > blocks[-1][1] / blocks[-1][2]:
            ps, total, count = blocks.pop()
            blocks[-1][0] += ps
            blocks[-1][1] += total
            blocks[-1][2] += count
    return [(p, round(total / count, 4)) for ps, total, count in blocks for p in ps]


def reliability(points: list[tuple[float, int]]) -> tuple[list[dict], float, float]:
    """10 equal-width bins, expected calibration error, Brier score."""
    bins: list[list[tuple[float, int]]] = [[] for _ in range(BINS)]
    for p, held in points:
        bins[min(BINS - 1, int(p * BINS))].append((p, held))
    rows, ece = [], 0.0
    for i, members in enumerate(bins):
        if not members:
            continue
        mean_p = sum(p for p, _ in members) / len(members)
        rate = sum(h for _, h in members) / len(members)
        ece += len(members) / len(points) * abs(mean_p - rate)
        rows.append({"bin": f"{i / BINS:.1f}–{(i + 1) / BINS:.1f}", "n": len(members),
                     "mean_p": round(mean_p, 3), "held": round(rate, 3)})
    brier = sum((p - held) ** 2 for p, held in points) / len(points)
    return rows, round(ece, 4), round(brier, 4)


def _ceil2(value: float) -> float:
    """Round a threshold up to 2 decimals, so it never lets in probabilities below what the data supports."""
    return math.ceil(round(value * 100, 6)) / 100


def _threshold(fit: list[tuple[float, float]], points: list[tuple[float, int]], target: float) -> float | None:
    above = [p for p, rate in fit if rate >= target]
    if not above:
        return None
    lowest = min(above)
    return lowest if sum(1 for p, _ in points if p >= lowest) >= MIN_SUPPORT else None


def _suggest(labelled: list[tuple[float, int, int]], current: dict) -> tuple[dict, list[str]]:
    points, wrong = [(p, held) for p, held, _ in labelled], sum(w for _, _, w in labelled)
    fit = isotonic(points)
    suggested, notes = {}, []
    for band, target in TARGETS.items():
        now = float(current.get(band, 0))
        found = _threshold(fit, points, target)
        if found is None:
            suggested[band] = now
            notes.append(f"{band}: too few decisions reach a {target:.0%} rate; kept at {now}")
        elif found < now and wrong < MIN_WRONG_TO_LOWER:
            suggested[band] = now
            notes.append(f"{band}: the data would lower it to {found:.2f}, but only {wrong} wrong decision(s) are "
                         f"labelled (need {MIN_WRONG_TO_LOWER}); kept at {now}")
        else:
            suggested[band] = _ceil2(found)
    suggested["keep"] = max(suggested["keep"], suggested["review"])  # bands stay ordered
    suggested["auto"] = max(suggested["auto"], suggested["keep"])
    return suggested, notes


def report(repo: Path, backend: str | None = None) -> dict:
    thresholds = config.load(repo).get("judge", {}).get("thresholds", {})
    out = {}
    for name, labelled in sorted(pairs(ledger.read(repo)).items()):
        if backend and name != backend:
            continue
        points = [(p, held) for p, held, _ in labelled]
        rows, ece, brier = reliability(points)
        current = {k: thresholds.get(name, {}).get(k) for k in TARGETS}
        result = {"labelled": len(points), "wrong": sum(w for _, _, w in labelled), "ece": ece,
                  "brier": brier, "bins": rows, "current": current, "suggested": None, "notes": []}
        if len(points) < MIN_LABELLED:
            result["notes"] = [f"{len(points)} labelled decisions; at least {MIN_LABELLED} are needed to suggest "
                               "thresholds — label shipped decisions with `ahk ledger label`"]
        elif all(isinstance(v, (int, float)) for v in current.values()):
            result["suggested"], result["notes"] = _suggest(labelled, current)
        out[name] = result
    return out


def render(found: dict) -> str:
    if not found:
        return ("No labelled judge decisions yet: decisions are labelled when a feature ships, or by hand with "
                "`ahk ledger label <entry> good|bad --evidence …`.")
    lines = []
    for name, r in found.items():
        lines.append(f"{name}: {r['labelled']} labelled decisions, {r['wrong']} wrong · ECE {r['ece']} · "
                     f"Brier {r['brier']}")
        for row in r["bins"]:
            lines.append(f"  p {row['bin']}: n={row['n']} mean p {row['mean_p']} · held {row['held']}")
        lines.extend(f"  note: {note}" for note in r["notes"])
        if r["suggested"]:
            lines.append("  suggested (apply by hand in your org pack or ~/.ai-harness/config.toml):")
            lines.append(f"  [judge.thresholds.{name}]")
            lines.extend(f"  {band} = {r['suggested'][band]}   # now {r['current'][band]}" for band in TARGETS)
    return "\n".join(lines)
