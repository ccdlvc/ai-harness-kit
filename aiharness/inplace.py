"""Temporary in-place swaps of working-tree files (design: docs/superpowers/specs/2026-12-02-proof-over-claims-design.md §E3).

Red-green proofs and mutants change files where they are, so every stack's dependencies and build caches keep
working. Safety rules:

- one run at a time: `session()` holds a lock for a whole proof or mutation run; `ahk verify` refuses to run
  while it is held (`busy`);
- the journal and backups are written and fsynced before any file changes; a journal that cannot be read
  stops every later swap instead of being overwritten (its backups are the only copy of the originals);
- restores are atomic (temporary copy, then rename), run with SIGINT/SIGTERM blocked, entry by entry;
- a file whose backup is missing is never deleted; a file someone else changed during the swap is kept and
  its original saved beside it as `<file>.ahk-orig-<time>`;
- a journal counts only when this machine wrote it for this checkout (signed): a clone can commit one;
- journal entries are validated (paths inside the repository, backups inside the swap folder) before use;
- `recover`, run by every `ahk` command, finishes what an interrupted run left (kill -9, power loss).
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import threading
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from . import evidence


class SwapError(Exception):
    pass


_HELD = threading.local()       # this process holds the session lock (re-entrant within it)
_TICKS: dict[str, float] = {}   # last modification time given to each path
BROKEN = ("could not be restored", "backup is missing")


def _dir(repo: Path) -> Path:
    return repo / ".harness" / "tmp" / "inplace"


def _sha(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _current(path: Path) -> str | None:
    return _sha(path.read_bytes()) if path.is_file() and not path.is_symlink() else None


def _date(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0  # no file, no version to be newer than


def _touch(path: Path, before: float) -> None:
    """A fresh modification time, in full seconds newer than the clock, than the version it replaces (`before`,
    which another process may have dated ahead of the clock) and than the last one this file got: bytecode caches
    and mtime-based builds (Python .pyc, make, Maven, cargo) must see each swapped and each restored version
    as new, or a same-size mutant runs stale code, or a restored original keeps the mutant's build output."""
    key = str(path)
    tick = max(float(int(time.time())) + 1, float(int(before)) + 1, _TICKS.get(key, 0.0) + 1)
    _TICKS[key] = tick
    try:
        os.utime(path, (tick, tick))
    except OSError:
        pass  # a read-only or foreign file: content is right, only the build-cache hint is lost


def _reserved(parts: tuple[str, ...]) -> bool:
    """A git folder anywhere or the harness folder, in any letter case: macOS and Windows open `.GIT` as `.git`."""
    names = [p.casefold() for p in parts]
    return ".git" in names or names[0] == ".harness"


def _check_path(repo: Path, rel: object, existing: bool) -> Path:
    parts = PurePosixPath(str(rel)).parts
    path = repo / str(rel)
    if not isinstance(rel, str) or not parts or PurePosixPath(rel).is_absolute() or ".." in parts \
            or _reserved(parts) or not path.parent.resolve().is_relative_to(repo.resolve()) \
            or path.is_symlink() or (existing and path.exists() and not path.is_file()):
        raise SwapError(f"{rel}: not a regular file inside the repository")
    return path


def _safe(repo: Path, rel: str) -> Path:
    return _check_path(repo, rel, existing=True)


def _fsync_dir(folder: Path) -> None:
    try:
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _write_journal(repo: Path, entries: list[dict]) -> None:
    folder = _dir(repo)
    folder.mkdir(parents=True, exist_ok=True)
    journal = evidence.sign({"pid": os.getpid(), "repo": str(repo.resolve()), "entries": entries})
    tmp = folder / "journal.json.tmp"
    with tmp.open("w") as handle:
        handle.write(json.dumps(journal))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, folder / "journal.json")
    _fsync_dir(folder)


def _read_journal(repo: Path) -> list[dict]:
    """Validated journal entries; SwapError when the journal cannot be trusted (left in place for a person)."""
    path = _dir(repo) / "journal.json"
    try:
        journal = json.loads(path.read_text())
        entries = journal["entries"]
        if not evidence.valid(journal) or journal.get("repo") != str(repo.resolve()):
            raise ValueError("not written by ahk on this machine for this checkout")
        if not isinstance(entries, list):
            raise ValueError("entries is not a list")
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("existed"), bool) \
                    or not all(isinstance(entry.get(k), (str, type(None))) for k in ("orig", "wrote", "backup")) \
                    or (entry.get("backup") is not None and not re.fullmatch(r"files/\d+", entry["backup"])) \
                    or not all(_plain_dir(d) for d in entry.get("made_dirs") or []):
                raise ValueError("malformed entry")
            _check_path(repo, entry.get("path"), existing=False)
    except (OSError, ValueError, KeyError, TypeError, SwapError, evidence.EvidenceError) as exc:
        raise SwapError(f"the swap journal {path} cannot be trusted ({exc}); after an interrupted `ahk tests` run its "
                        f"backups in {_dir(repo) / 'files'} hold the original files, but they may also come from the "
                        "repository: compare each with git before restoring it by hand, then delete the journal") from exc
    return entries


def _plain_dir(value: object) -> bool:
    parts = PurePosixPath(str(value)).parts
    return isinstance(value, str) and bool(parts) and not PurePosixPath(value).is_absolute() and ".." not in parts \
        and not _reserved(parts)


def _replace_with(path: Path, backup: Path) -> None:
    """Atomic restore: a temporary copy beside the file (mode and times kept), then a rename."""
    tmp = path.with_name(f".{path.name}.ahk-restore")
    shutil.copy2(backup, tmp)
    os.replace(tmp, path)


def _restore(repo: Path, entries: list[dict]) -> list[str]:
    """Put every original back, entry by entry; never delete a file whose backup is missing; report files
    someone else changed meanwhile (kept, original saved beside)."""
    notes = []
    for entry in entries:
        rel = entry["path"]
        try:
            path = repo / rel
            backup = _dir(repo) / entry["backup"] if entry.get("backup") else None
            now = _current(path)
            if now == entry["orig"]:
                continue  # never swapped, or already restored
            if now != entry["wrote"]:
                if backup and backup.is_file():
                    keep = path.with_name(f"{path.name}.ahk-orig-{time.strftime('%Y%m%d-%H%M%S')}")
                    shutil.copy2(backup, keep)
                    notes.append(f"{rel} changed during the swap: kept as is, original saved as "
                                 f"{keep.relative_to(repo)}")
                else:
                    notes.append(f"{rel} changed during the swap: kept as is")
                continue
            if entry["existed"]:
                if not (backup and backup.is_file()):
                    notes.append(f"{rel}: its backup is missing; left as is — check it against git")
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                before = max(_date(path), _date(backup))  # a deleted file: later than its original
                _replace_with(path, backup)
                _touch(path, before)
            else:
                path.unlink(missing_ok=True)
                for folder in entry.get("made_dirs") or []:
                    try:
                        (repo / folder).rmdir()  # only the empty folders the swap made
                    except OSError:
                        pass
        except OSError as exc:
            notes.append(f"{rel}: could not be restored ({exc}); its original is in {_dir(repo) / 'files'}")
    return notes


def _cleanup(repo: Path) -> None:
    (_dir(repo) / "journal.json").unlink(missing_ok=True)
    shutil.rmtree(_dir(repo) / "files", ignore_errors=True)


def _finish(repo: Path, entries: list[dict]) -> list[str]:
    notes = _restore(repo, entries)
    if not any(marker in n for n in notes for marker in BROKEN):
        _cleanup(repo)  # keep journal and backups while anything could not be put back
    return notes


def _recover_held(repo: Path) -> list[str]:
    if not (_dir(repo) / "journal.json").is_file():
        return []
    entries = _read_journal(repo)  # SwapError when it cannot be trusted: nothing is touched
    return ["restored files after an interrupted `ahk tests` run"] + _finish(repo, entries)


@contextmanager
def _lock(repo: Path, wait: bool):
    _dir(repo).mkdir(parents=True, exist_ok=True)
    with (_dir(repo) / "lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _holding(repo: Path) -> bool:
    return getattr(_HELD, "repo", None) == str(repo)


def busy(repo: Path) -> bool:
    """Another process is running a proof or mutation session in this repository."""
    if _holding(repo) or not _dir(repo).is_dir():
        return False
    with _lock(repo, wait=False) as mine:
        return not mine


def recover(repo: Path) -> list[str]:
    """Finish what an interrupted run left; [] when there is nothing to do or a run is going on now."""
    if not (_dir(repo) / "journal.json").is_file() or _holding(repo):
        return []
    with _lock(repo, wait=False) as mine:
        return _recover_held(repo) if mine else []


@contextmanager
def session(repo: Path):
    """Hold the lock for a whole proof or mutation run (re-entrant within this process)."""
    if _holding(repo):
        yield []
        return
    with _lock(repo, wait=False) as mine:
        if not mine:
            raise SwapError("another `ahk tests` run is changing files in this repository; wait for it")
        notes = _recover_held(repo)
        _HELD.repo = str(repo)
        try:
            yield notes
        finally:
            _HELD.repo = None


def _on_sigterm(signum, frame):
    raise KeyboardInterrupt("SIGTERM")


@contextmanager
def _signals_blocked(main: bool):
    if not main:
        yield
        return
    old = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old)  # a pending Ctrl+C is delivered now, after the restore


@contextmanager
def swapped(repo: Path, changes: dict[str, bytes | None], modes: dict[str, int] | None = None):
    """Within the block, each path holds the given bytes (None: absent); afterwards, what it held before.
    Yields a list of notes (conflicts, recovered leftovers) that grows when the block ends."""
    with session(repo) as notes:
        if (_dir(repo) / "journal.json").is_file():
            notes.extend(_recover_held(repo))
        if (_dir(repo) / "journal.json").is_file():
            raise SwapError("an earlier swap could not be fully undone: " + "; ".join(notes[-3:])
                            + f" — fix those files, then delete {_dir(repo) / 'journal.json'}")
        entries, staged = [], []
        for index, (rel, data) in enumerate(sorted(changes.items())):
            path = _check_path(repo, rel, existing=True)
            made, parent = [], path.parent
            while not parent.exists() and parent != repo:
                made.append(str(parent.relative_to(repo)))
                parent = parent.parent
            entry = {"path": rel, "existed": path.is_file(), "backup": None, "orig": _current(path),
                     "wrote": _sha(data), "made_dirs": made}
            if entry["existed"]:
                backup = _dir(repo) / "files" / str(index)
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, backup)
                with backup.open("rb") as handle:
                    os.fsync(handle.fileno())
                entry["backup"] = f"files/{index}"
            entries.append(entry)
            staged.append((rel, path, data))
        if (_dir(repo) / "files").is_dir():
            _fsync_dir(_dir(repo) / "files")
        _write_journal(repo, entries)  # from here on a crash is recoverable
        main = threading.current_thread() is threading.main_thread()
        previous = signal.signal(signal.SIGTERM, _on_sigterm) if main else None
        try:
            for rel, path, data in staged:
                if data is None:
                    path.unlink(missing_ok=True)
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    before = _date(path)
                    path.write_bytes(data)
                    if (modes or {}).get(rel):
                        os.chmod(path, modes[rel])
                    _touch(path, before)
            yield notes
        finally:
            with _signals_blocked(main):
                notes.extend(_finish(repo, entries))
                if main:
                    signal.signal(signal.SIGTERM, previous if previous is not None else signal.SIG_DFL)
