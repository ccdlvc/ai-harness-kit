"""Stack decision for a new project (both modes): the profile catalog the harness-init skill reasons over, the
decision file it writes (.harness/_proposal/stack.toml), its check, and acceptance into an ADR, a greenfield
harness proposal and a ledger entry.
"""
from __future__ import annotations

from pathlib import Path

from . import config, init
from .util import kit_root, load_toml

PLATFORMS = ("backend", "web", "mobile", "desktop", "cli", "library", "data")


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
