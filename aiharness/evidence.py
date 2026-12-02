"""Evidence the harness produced itself: signed, and bound to the working tree it saw.
Design: docs/superpowers/specs/2026-12-02-proof-over-claims-design.md §E1.

A record is only evidence when its HMAC verifies with the key in the user's harness home and its working
tree digest matches the current one. Hand-written, edited or invented files prove nothing. (An agent running
as the user could read the key and forge a record on purpose; this stops fabrication, not a determined
attacker.)
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path

from .util import git, harness_home, now_iso, read_json, worktree_digest, write_json

KINDS = ("redgreen", "mutation", "audit", "properties", "accepted")


def _key() -> bytes:
    path = harness_home() / "keys" / "evidence.key"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as handle:
                handle.write(secrets.token_hex(32))
        except FileExistsError:
            pass  # another process made it first
    return bytes.fromhex(path.read_text().strip())


def _canonical(data: dict) -> bytes:
    return json.dumps({k: v for k, v in data.items() if k != "mac"}, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str).encode()


def sign(data: dict) -> dict:
    return {**data, "mac": hmac.new(_key(), _canonical(data), hashlib.sha256).hexdigest()}


def valid(data: object) -> bool:
    if not isinstance(data, dict) or not isinstance(data.get("mac"), str):
        return False
    return hmac.compare_digest(data["mac"], hmac.new(_key(), _canonical(data), hashlib.sha256).hexdigest())


def folder(repo: Path, fid: str | None, kind: str) -> Path:
    from .feature import feature_dir  # feature imports checks, which imports this module
    return (feature_dir(repo, fid) if fid else repo / ".harness") / "evidence" / kind


def write(repo: Path, fid: str | None, kind: str, data: dict) -> Path:
    record = sign({"kind": kind, "at": now_iso(), "head": git(repo, "rev-parse", "HEAD"),
                   "worktree": worktree_digest(repo), **data})
    path = folder(repo, fid, kind) / f"{_dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.json"
    write_json(path, record)
    return path


def latest(repo: Path, fid: str | None, kind: str) -> tuple[dict | None, str]:
    """The newest signed record of `kind`, and why it does not count ("" when it is current)."""
    base = folder(repo, fid, kind)
    for path in sorted(base.glob("*.json"), reverse=True) if base.is_dir() else []:
        data = read_json(path, None)
        if not valid(data) or data.get("kind") != kind:
            continue
        if data.get("worktree") != worktree_digest(repo):
            return data, f"stale: the code changed since this {kind} evidence; run it again"
        return data, ""
    return None, f"no signed {kind} evidence yet"


def _accepted_path(repo: Path, fid: str) -> Path:
    return folder(repo, fid, "x").parent / "accepted.json"


def accepted(repo: Path, fid: str, scope: str) -> dict:
    """Findings a person accepted (by id, with a reason) in `scope`; an edited file accepts nothing."""
    data = read_json(_accepted_path(repo, fid), None)
    return dict(data.get(scope) or {}) if valid(data) else {}


def accept(repo: Path, fid: str, scope: str, ids: list[str], reason: str) -> None:
    data = read_json(_accepted_path(repo, fid), None)
    data = {k: v for k, v in data.items() if k != "mac"} if valid(data) else {}
    entries = dict(data.get(scope) or {})
    entries.update({i: {"reason": reason, "at": now_iso()} for i in ids})
    write_json(_accepted_path(repo, fid), sign({**data, scope: entries}))
