"""Evidence the harness produced itself: signed, and bound to the feature, the repository and the working tree
it saw. Design: docs/superpowers/specs/2026-12-02-proof-over-claims-design.md §E1.

A record is only evidence when its HMAC verifies with the key in the user's harness home, it names this
feature and this repository, and its working tree digest matches the current one. Hand-written, edited,
copied or invented files prove nothing. (An agent running as the user could read the key and forge a record
on purpose; this stops fabrication, not a determined attacker.)
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
from pathlib import Path

from .util import git, harness_home, now_iso, read_json, sha256_text, worktree_digest, write_json


class EvidenceError(Exception):
    pass


def _key() -> bytes:
    path = harness_home() / "keys" / "evidence.key"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".evidence.key.")
        try:
            with os.fdopen(fd, "w") as handle:  # mkstemp makes it 0600
                handle.write(secrets.token_hex(32))
            os.link(tmp, path)  # atomic and exclusive: a racing process reads a whole key or makes its own first
        except FileExistsError:
            pass
        finally:
            os.unlink(tmp)
    text = path.read_text().strip()
    if not re.fullmatch(r"[0-9a-f]{64}", text):
        raise EvidenceError(f"the evidence key {path} is damaged: delete it to make a new one (earlier evidence "
                            "then stops counting and has to be produced again)")
    return bytes.fromhex(text)


def _canonical(data: dict) -> bytes:
    return json.dumps({k: v for k, v in data.items() if k != "mac"}, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str).encode()


def sign(data: dict) -> dict:
    return {**data, "mac": hmac.new(_key(), _canonical(data), hashlib.sha256).hexdigest()}


def valid(data: object) -> bool:
    if not isinstance(data, dict) or not isinstance(data.get("mac"), str):
        return False
    return hmac.compare_digest(data["mac"], hmac.new(_key(), _canonical(data), hashlib.sha256).hexdigest())


def repo_id(repo: Path) -> str:
    return sha256_text(os.path.realpath(repo))[:16]


def bound(data: object, repo: Path, fid: str | None) -> bool:
    """Signed, and about this repository and this feature (a record copied from elsewhere does not count)."""
    return valid(data) and data.get("repo") == repo_id(repo) and data.get("feature") == fid


def folder(repo: Path, fid: str | None, kind: str) -> Path:
    from .feature import feature_dir  # feature imports checks, which imports this module
    return (feature_dir(repo, fid) if fid else repo / ".harness") / "evidence" / kind


def write(repo: Path, fid: str | None, kind: str, data: dict) -> Path:
    record = sign({"kind": kind, "feature": fid, "repo": repo_id(repo), "at": now_iso(),
                   "head": git(repo, "rev-parse", "HEAD"), "worktree": worktree_digest(repo), **data})
    path = folder(repo, fid, kind) / f"{_dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.json"
    write_json(path, record)
    return path


def latest(repo: Path, fid: str | None, kind: str) -> tuple[dict | None, str]:
    """The newest signed record of `kind` for this feature, and why it does not count ("" when it is current)."""
    base = folder(repo, fid, kind)
    for path in sorted(base.glob("*.json"), reverse=True) if base.is_dir() else []:
        data = read_json(path, None)
        if not bound(data, repo, fid) or data.get("kind") != kind:
            continue
        if data.get("worktree") != worktree_digest(repo):
            return data, f"stale: the code changed since this {kind} evidence; run it again"
        return data, ""
    return None, f"no signed {kind} evidence yet"


def _signed_file(repo: Path, fid: str, name: str) -> Path:
    return folder(repo, fid, "x").parent / name


def pin_base(repo: Path, fid: str, base: str | None) -> None:
    """Record the commit a feature starts from, signed: editing state.json cannot move it later."""
    if base:
        write_json(_signed_file(repo, fid, "base.json"),
                   sign({"feature": fid, "repo": repo_id(repo), "base": base, "at": now_iso()}))


def pinned_base(repo: Path, fid: str) -> str | None:
    data = read_json(_signed_file(repo, fid, "base.json"), None)
    return data.get("base") if bound(data, repo, fid) else None


def accepted(repo: Path, fid: str, scope: str) -> dict:
    """Findings a person accepted (by id, with a reason) in `scope`; an edited or copied file accepts nothing."""
    data = read_json(_signed_file(repo, fid, "accepted.json"), None)
    return dict(data.get(scope) or {}) if bound(data, repo, fid) else {}


def accept(repo: Path, fid: str, scope: str, ids: list[str], reason: str) -> None:
    path = _signed_file(repo, fid, "accepted.json")
    data = read_json(path, None)
    data = {k: v for k, v in data.items() if k != "mac"} if bound(data, repo, fid) else {}
    entries = dict(data.get(scope) or {})
    entries.update({i: {"reason": reason, "at": now_iso()} for i in ids})
    write_json(path, sign({**data, "feature": fid, "repo": repo_id(repo), scope: entries}))
