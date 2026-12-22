"""Stack decision for a new project (both modes): the profile catalog the harness-init skill reasons over, the
decision file it writes (.harness/stack.toml), its check, and acceptance into an ADR, a greenfield
harness proposal and a ledger entry.
"""
from __future__ import annotations

import datetime as _dt
import re
import tomllib
from pathlib import Path

from . import config, init
from .judge import ledger
from .util import kit_root, leaves_repo, load_toml

PLATFORMS = ("backend", "web", "mobile", "desktop", "cli", "library", "data")


class StackError(Exception):
    pass


def decision_path(repo: Path) -> Path:
    """The decision record; outside _proposal so it survives `ahk init --accept`."""
    return repo / ".harness" / "stack.toml"


def _profiles(cfg: dict) -> dict[str, dict]:
    found = {n: load_toml(kit_root() / "profiles" / n / "profile.toml") for n in init.profile_names()}
    for org in cfg.get("_user", {}).get("orgs", {}).values():  # org packs may ship more stacks
        base = Path(org).expanduser() / "profiles"
        for path in sorted(base.glob("*/profile.toml")) if base.is_dir() else []:
            found.setdefault(path.parent.name, load_toml(path))
    return found


def catalog(repo: Path) -> dict:
    cfg = config.load(repo)
    profiles = [{"name": name, "description": p.get("description", ""),
                 "languages": p.get("stack", {}).get("languages", []), "choose": p.get("choose", {})}
                for name, p in _profiles(cfg).items()]
    return {"mode": cfg.get("mode", "company"), "profiles": profiles, "radar": cfg.get("stack_radar", {})}


def catalog_text(cat: dict) -> str:
    lines = [f"Mode: {cat['mode']}"]
    for p in cat["profiles"]:
        c = p["choose"]
        lines.append(f"- {p['name']} [{', '.join(c.get('platforms', []))}] — {p['description']}")
        lines.append(f"  good for: {'; '.join(c.get('good_for', []))}")
        lines.append(f"  avoid when: {'; '.join(c.get('avoid_when', []))}")
        if c.get("bootstrap"):
            lines.append(f"  bootstrap: {c['bootstrap']}")
    radar = cat.get("radar") or {}
    if radar:
        lines.append("Org tech radar: " + " · ".join(f"{ring}: {', '.join(radar.get(ring, [])) or '-'}"
                                                     for ring in ("adopt", "trial", "hold")))
    return "\n".join(lines)


def check(repo: Path) -> tuple[list[str], list[str], dict]:
    try:
        d = load_toml(decision_path(repo))
    except tomllib.TOMLDecodeError as exc:
        return [f"stack.toml: {exc}"], [], {}
    if not d:
        return ["missing .harness/stack.toml (the harness-init skill writes it with you)"], [], {}
    shape = _shape_errors(d)
    if shape:
        return shape, [], d
    known = _profiles(config.load(repo))
    profiles = d["profiles"]
    errors = [] if profiles else ["stack: list at least one profile (ahk stack catalog)"]
    errors += [f"stack: unknown profile {p!r} (ahk stack catalog)" for p in profiles if p not in known]
    if not d["rationale"]["drivers"]:
        errors.append("stack: rationale.drivers must say what drove the choice")
    warnings = [] if any(o.get("verdict") == "rejected" for o in d.get("options", [])) else \
        ["stack: no rejected alternative recorded; say what else was considered"]
    radar_errors, radar_warnings = _radar(config.load(repo).get("stack_radar", {}), d)
    return errors + radar_errors, warnings + radar_warnings, d


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _shape_errors(d: dict) -> list[str]:
    errors = [] if _strings(d.get("profiles")) else ["stack: profiles must be a list of profile names"]
    if not isinstance(d.get("choices", {}), dict):
        errors.append("stack: [choices] must be a table (area = choice)")
    if not (isinstance(d.get("options", []), list) and all(isinstance(o, dict) for o in d.get("options", []))):
        errors.append("stack: options must be [[options]] tables (name, verdict, reason)")
    rationale = d.get("rationale")
    if not (isinstance(rationale, dict) and _strings(rationale.get("drivers"))):
        errors.append("stack: rationale.drivers must be a list of what drove the choice")
    return errors


def _on(entry: str, terms: list[str]) -> bool:
    """Whole-word, case-insensitive: 'Go' matches 'Go 1.23' but not 'Google' or 'MongoDB'."""
    pattern = re.compile(rf"(?<!\w){re.escape(entry)}(?!\w)", re.I)
    return any(pattern.search(t) for t in terms)


def _radar(radar: dict, d: dict) -> tuple[list[str], list[str]]:
    """The org tech radar (trusted-only): hold needs an override_reason, trial is a warning."""
    terms = [*d.get("profiles", []), *(str(v) for v in d.get("choices", {}).values())]
    reason = d.get("rationale", {}).get("override_reason")
    errors, warnings = [], []
    for entry in (e for e in radar.get("hold", []) if _on(e, terms)):
        if reason:
            warnings.append(f"stack: {entry} is on the org radar's hold list; override: {reason}")
        else:
            errors.append(f"stack: {entry} is on the org radar's hold list; choose another or set "
                          "rationale.override_reason")
    warnings += [f"stack: {e} is on trial in the org radar; expect extra review" for e in radar.get("trial", [])
                 if _on(e, terms)]
    return errors, warnings


def _adr_path(repo: Path) -> Path:
    adr = repo / "docs" / "adr"
    existing = sorted(adr.glob("*-tech-stack.md")) if adr.is_dir() else []
    if existing:
        return existing[0]  # re-accepting a revised decision rewrites the same record
    numbers = [int(m.group(1)) for p in (adr.glob("*.md") if adr.is_dir() else [])
               if (m := re.match(r"(\d{4})-", p.name))]
    return adr / f"{(max(numbers) + 1) if numbers else 1:04d}-tech-stack.md"


def _adr(d: dict, mode: str, bootstrap: list[tuple[str, str]]) -> str:
    profiles = d["profiles"]
    rows = "\n".join(f"| {k} | {v} |" for k, v in d.get("choices", {}).items()) or "| - | - |"
    options = "\n".join(f"| {o.get('name', '')} | {o.get('verdict', '')} | {o.get('reason', '')} |"
                         for o in d.get("options", [])) or "| - | - | - |"
    boot = "\n".join(f"- {p}: `{cmd}`" for p, cmd in bootstrap) or "- none: create the project in the IDE"
    reason = d["rationale"].get("override_reason")
    override = f"\n- Radar override: {reason}" if reason else ""
    return (f"# ADR: Tech stack\n\n- Status: accepted\n- Date: {_dt.date.today()}\n- Mode: {mode}\n\n"
            "## Context\n\n" + "\n".join(f"- {x}" for x in d["rationale"]["drivers"]) + "\n\n"
            f"## Decision\n\nStack profiles: {', '.join(profiles)} (primary: {profiles[0]}).\n\n"
            f"| Area | Choice |\n|---|---|\n{rows}\n\n"
            f"## Alternatives considered\n\n| Option | Verdict | Reason |\n|---|---|---|\n{options}\n\n"
            f"## Consequences\n\n- Bootstrap:\n{boot}{override}\n")


def accept(repo: Path) -> dict:
    """ADR + greenfield harness proposal + ledger decision; returns the bootstrap commands to run (gated)."""
    errors, warnings, d = check(repo)
    if errors:
        raise StackError("; ".join(errors))
    cfg = config.load(repo)
    mode = cfg.get("mode", "company")
    known = _profiles(cfg)
    bootstrap = [(p, known[p].get("choose", {}).get("bootstrap", "")) for p in d["profiles"]]
    bootstrap = [(p, cmd) for p, cmd in bootstrap if cmd]
    adr = _adr_path(repo)
    if leaves_repo(repo, adr):
        raise StackError(f"{adr} would land outside the repository (a symlinked folder)")
    proposal = init.propose(repo, d["profiles"], mode=mode, greenfield=True)  # before the ADR: it can still fail
    adr.parent.mkdir(parents=True, exist_ok=True)
    adr.write_text(_adr(d, mode, bootstrap))
    choice = " + ".join(d["profiles"])
    ledger.record(repo, feature=None, stage="stack", kind="decision", task=f"tech stack for {repo.name} ({mode})",
                  candidates=[choice] + [o.get("name", "") for o in d.get("options", [])],
                  human={"choice": choice, "choices": d.get("choices", {}),
                         "reason": "; ".join(d["rationale"]["drivers"])}, profile=d["profiles"][0])
    return {"adr": adr, "proposal": proposal, "bootstrap": bootstrap, "warnings": warnings}
