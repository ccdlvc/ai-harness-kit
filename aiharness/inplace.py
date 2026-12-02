"""Temporary in-place swaps of working-tree files (design: docs/superpowers/specs/2026-12-02-proof-over-claims-design.md §E3).

Red-green proofs and mutants change files where they are, so every stack's dependencies and build caches keep
working. Safety: one swap at a time (a lock), a journal and backups written before any file changes, restore
in `finally` (SIGTERM included), and `recover` — run by every `ahk` command — puts back what an interrupted
swap left (kill -9, power loss). A file someone else changed during the swap is never overwritten: its
original is saved beside it as `<file>.ahk-orig`.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import signal
import threading
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath


class SwapError(Exception):
    pass


_LAST_TICK = [0.0]


def _touch(path: Path) -> None:
    """A fresh modification time, a whole second after the previous one: build tools and bytecode caches that
    compare mtimes (Python .pyc, make, Maven, cargo) must see every swapped and every restored file as new —
    otherwise a same-size mutant runs stale code, or a restored original keeps the mutant's compiled output."""
    tick = max(float(int(time.time())) + 1, _LAST_TICK[0] + 1)
    _LAST_TICK[0] = tick
    os.utime(path, (tick, tick))


def _dir(repo: Path) -> Path:
    return repo / ".harness" / "tmp" / "inplace"


def _sha(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _current(path: Path) -> str | None:
    return _sha(path.read_bytes()) if path.is_file() and not path.is_symlink() else None


def _safe(repo: Path, rel: str) -> Path:
    parts = PurePosixPath(rel).parts
    path = repo / rel
    if not parts or PurePosixPath(rel).is_absolute() or ".." in parts or parts[0] == ".git" \
            or not path.parent.resolve().is_relative_to(repo.resolve()) or path.is_symlink() \
            or (path.exists() and not path.is_file()):
        raise SwapError(f"{rel}: not a regular file inside the repository")
    return path


def _write_journal(repo: Path, entries: list[dict]) -> None:
    folder = _dir(repo)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "journal.json.tmp"
    tmp.write_text(json.dumps({"pid": os.getpid(), "entries": entries}))
    os.replace(tmp, folder / "journal.json")


def _restore(repo: Path, entries: list[dict]) -> list[str]:
    """Put every original back; report files someone else changed meanwhile (kept, original saved beside)."""
    notes = []
    for entry in entries:
        path = repo / entry["path"]
        backup = _dir(repo) / entry["backup"] if entry.get("backup") else None
        now = _current(path)
        if now == entry["orig"]:
            continue  # never swapped, or already restored
        if now != entry["wrote"]:
            if backup and backup.is_file():
                shutil.copy2(backup, path.with_name(path.name + ".ahk-orig"))
            notes.append(f"{entry['path']} changed during the swap: kept as is"
                         + (f", original saved as {entry['path']}.ahk-orig" if backup else ""))
            continue
        if entry["existed"] and backup and backup.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup, path)
            _touch(path)
        else:
            path.unlink(missing_ok=True)
    return notes


def _cleanup(repo: Path) -> None:
    (_dir(repo) / "journal.json").unlink(missing_ok=True)
    shutil.rmtree(_dir(repo) / "files", ignore_errors=True)


@contextmanager
def _locked(repo: Path, wait: bool):
    _dir(repo).mkdir(parents=True, exist_ok=True)
    with (_dir(repo) / "lock").open("w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _recover_held(repo: Path) -> list[str]:
    """Restore what an interrupted swap left; the caller holds the lock."""
    if not (_dir(repo) / "journal.json").is_file():
        return []
    try:
        entries = json.loads((_dir(repo) / "journal.json").read_text())["entries"]
    except (OSError, ValueError, KeyError):
        return [f"unreadable swap journal in {_dir(repo)}: check the files it names by hand"]
    notes = _restore(repo, entries)
    _cleanup(repo)
    return ["restored files after an interrupted `ahk tests` run"] + notes


def recover(repo: Path) -> list[str]:
    """Restore what an interrupted swap left; [] when there is nothing to do or a swap is running now."""
    if not (_dir(repo) / "journal.json").is_file():
        return []
    with _locked(repo, wait=False) as mine:
        return _recover_held(repo) if mine else []


def _on_sigterm(signum, frame):
    raise KeyboardInterrupt("SIGTERM")


@contextmanager
def swapped(repo: Path, changes: dict[str, bytes | None]):
    """Within the block, each path holds the given bytes (None: absent); afterwards, what it held before."""
    with _locked(repo, wait=False) as mine:
        if not mine:
            raise SwapError("another `ahk tests` run is changing files in this repository; wait for it")
        notes = _recover_held(repo)
        entries, staged = [], []
        for index, (rel, data) in enumerate(sorted(changes.items())):
            path = _safe(repo, rel)
            entry = {"path": rel, "existed": path.is_file(), "backup": None, "orig": _current(path),
                     "wrote": _sha(data)}
            if entry["existed"]:
                backup = _dir(repo) / "files" / str(index)
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, backup)
                entry["backup"] = f"files/{index}"
            entries.append(entry)
            staged.append((path, data))
        _write_journal(repo, entries)  # before any file changes: a crash from here on is recoverable
        main = threading.current_thread() is threading.main_thread()
        previous = signal.signal(signal.SIGTERM, _on_sigterm) if main else None
        try:
            for path, data in staged:
                if data is None:
                    path.unlink(missing_ok=True)
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                    _touch(path)
            yield notes
        finally:
            notes.extend(_restore(repo, entries))
            _cleanup(repo)
            if main:
                signal.signal(signal.SIGTERM, previous)
