"""Pinned optional components (core/versions.toml): compare each pin with its registry's newest release.

Only releases at least `min_age_days` old are proposed: a freshly published package is the usual supply-chain
risk. Kev's weights tag is tied to the model weights and stays a manual bump.
"""
from __future__ import annotations

import datetime as _dt
import http.client
import json
import re
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .util import http_open, kit_root

REGISTRY = {"npm": "https://registry.npmjs.org", "pypi": "https://pypi.org/pypi", "github": "https://api.github.com"}
SOURCES = {"rag": ("version", "npm", "mcp-local-rag"), "graph": ("version", "pypi", "graphifyy"),
           "kev": ("tag", "github", "jaredpalmer/kev")}
MIN_AGE_DAYS = 7


def versions_path() -> Path:
    return kit_root() / "core" / "versions.toml"


def _json(url: str) -> object:
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "ai-harness-kit"})
    return json.loads(http_open(req, timeout=20)[0])


def _when(stamp: str) -> _dt.datetime:
    when = _dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    return when if when.tzinfo else when.replace(tzinfo=_dt.timezone.utc)


PRERELEASE = re.compile(r"-|(a|b|rc|dev|alpha|beta)\d*$", re.I)


def releases(kind: str, package: str) -> list[tuple[str, _dt.datetime]]:
    """Stable releases with their publish time, newest first (pre-releases, drafts and yanked files skipped)."""
    found: list[tuple[str, _dt.datetime]] = []
    if kind == "npm":
        doc = _json(f"{REGISTRY['npm']}/{urllib.parse.quote(package, safe='@')}")
        found = [(v, _when(t)) for v, t in doc["time"].items()
                 if v not in ("created", "modified") and not PRERELEASE.search(v)]
    elif kind == "pypi":
        doc = _json(f"{REGISTRY['pypi']}/{urllib.parse.quote(package)}/json")
        for version, files in doc["releases"].items():
            usable = [f for f in files if not f.get("yanked")]
            if usable and not PRERELEASE.search(version):
                found.append((version, min(_when(f["upload_time_iso_8601"]) for f in usable)))
    else:
        doc = _json(f"{REGISTRY['github']}/repos/{package}/releases?per_page=30")
        found = [(r["tag_name"], _when(r["published_at"])) for r in doc
                 if not r.get("draft") and not r.get("prerelease") and r.get("published_at")]
    return sorted(found, key=lambda x: x[1], reverse=True)


def check(path: Path | None = None, min_age_days: int = MIN_AGE_DAYS, now: _dt.datetime | None = None) -> list[dict]:
    """Per component: the newest stable release, and the newest one old enough to propose."""
    pins = tomllib.loads((path or versions_path()).read_text())
    now = now or _dt.datetime.now(_dt.timezone.utc)
    rows = []
    for name, (key, kind, package) in SOURCES.items():
        row = {"name": name, "key": key, "package": package, "pinned": str(pins.get(name, {}).get(key, ""))}
        try:
            found = releases(kind, package)
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError, KeyError, IndexError,
                TypeError, AttributeError) as exc:
            rows.append({**row, "newest": "", "proposed": "", "age_days": None, "status": f"error: {exc}"})
            continue
        if not found:
            rows.append({**row, "newest": "", "proposed": "", "age_days": None, "status": "error: no stable release"})
            continue
        pinned_at = next((t for v, t in found if v == row["pinned"]), None)
        aged = next(((v, t) for v, t in found if (now - t).days >= min_age_days), None)
        newer = aged is not None and aged[0] != row["pinned"] and (pinned_at is None or aged[1] > pinned_at)
        status = "update" if newer else ("current" if found[0][0] == row["pinned"] else "too new")
        rows.append({**row, "newest": found[0][0], "proposed": aged[0] if newer else row["pinned"],
                     "age_days": (now - found[0][1]).days, "status": status})
    return rows


def write(path: Path | None, rows) -> list[str]:
    """Set the proposed pins in place: only the quoted value changes, comments and layout stay."""
    path = path or versions_path()
    text, changed = path.read_text(), []
    for row in (r for r in rows if r["status"] == "update"):
        pattern = re.compile(rf'(^\[{re.escape(row["name"])}\][^\[]*?^{re.escape(row["key"])}\s*=\s*")([^"]*)(")',
                             re.M | re.S)
        text, count = pattern.subn(lambda m, v=row["proposed"]: m.group(1) + v + m.group(3), text, count=1)
        if count:
            changed.append(f'{row["name"]}.{row["key"]}: {row["pinned"]} → {row["proposed"]}')
    path.write_text(text)
    return changed


def report(rows: list[dict], min_age_days: int = MIN_AGE_DAYS) -> str:
    lines = ["| component | package | pinned | proposed | newest (age in days) | status |", "|---|---|---|---|---|---|"]
    lines += [f"| {r['name']} | {r['package']} | {r['pinned']} | {r['proposed'] or '-'} | "
              f"{r['newest'] or '-'} ({'-' if r['age_days'] is None else r['age_days']}) | {r['status']} |" for r in rows]
    lines += ["", f"Releases younger than {min_age_days} days are not proposed. Before merging a bump, run the eval "
                  "set (`ahk eval run`) as `core/versions.toml` asks."]
    return "\n".join(lines)
