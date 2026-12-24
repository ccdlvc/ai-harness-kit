"""Knowledge search over scopes: mcp-local-rag when installed, a built-in keyword engine otherwise.

Every hit passes the same filters: status and freshness; `search_guarded` adds the egress guard. Then the
judge verifies relevance; without a judge at most three hits survive, marked unverified. A hit's scope is the
directory it was found in, never the document's own claim, because the egress floor depends on it.
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import json
import math
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path

from .. import egress
from .. import judge as judge_mod
from ..judge.kev import JudgeUnavailable
from ..util import harness_home, in_eval, npx_rag, read_json, sha256_text, words, write_json
from . import frontmatter, scopes

DROP_STATUS = {"deprecated", "archived"}
NO_JUDGE_CAP = 3


def _chunks(path: Path) -> list[dict]:
    try:
        meta, body = frontmatter.parse(path.read_text(errors="ignore"))
    except Exception:
        return []
    parts = re.split(r"(?m)^(?=#{1,3} )", body)
    out = []
    for i, part in enumerate(p for p in parts if p.strip()):
        title = part.splitlines()[0].lstrip("# ").strip()
        out.append({"path": str(path), "chunk": i, "title": title, "text": part.strip()[:4000], "meta": meta})
    return out


def _builtin(query: str, dirs: list[Path], top: int) -> list[dict]:
    q = words(query)
    if not q:
        return []
    docs = [c for d in dirs for p in d.rglob("*.md") if p.is_file() for c in _chunks(p)]
    if not docs:
        return []
    df = {w: sum(1 for c in docs if w in words(c["text"])) for w in q}
    n = len(docs)
    scored = []
    for chunk in docs:
        cw = re.findall(r"[a-z0-9_]{3,}", chunk["text"].lower())
        if not cw:
            continue
        score = sum(cw.count(w) / (cw.count(w) + 1.2) * math.log(1 + n / (df[w] or n)) for w in q if df[w])
        if score > 0:
            scored.append({**chunk, "score": round(score, 4)})
    return sorted(scored, key=lambda c: -c["score"])[:top]


def _rag_cmd(cfg: dict) -> list[str] | None:
    """The pinned mcp-local-rag command line, or None without npx."""
    if not shutil.which("npx"):
        return None
    version = cfg.get("knowledge", {}).get("rag_version", "0.23.3")
    # --prefer-offline: the version is pinned and installed by `ahk install rag`, so the registry is not asked
    # on every call (measured: 0.3-10 s per call, with stalls up to the timeout)
    home = harness_home().absolute()  # `_run` starts it in another directory
    return [*npx_rag(version, "--prefer-offline"), "--db-path", str(home / "rag" / "lancedb"),
            "--cache-dir", str(home / "cache" / "models")]


RETRY_AFTER = 600  # seconds before a directory whose sync failed is tried again, unless its files change
QUERY_BUDGET = 10  # seconds a search may spend on the RAG, sync and query together ([knowledge] query_budget_seconds)
MAX_BUDGET = 120  # its ceiling: the project config is untrusted and must not remove the limit
INDEX_TIMEOUT = 1800  # seconds per directory for `ahk knowledge index`, which has no budget


def _budget(cfg: dict) -> float:
    value = cfg.get("knowledge", {}).get("query_budget_seconds", QUERY_BUDGET)
    valid = isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
    return float(min(value, MAX_BUDGET)) if valid else QUERY_BUDGET


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (AttributeError, OSError):  # no process groups (Windows), or already gone
        proc.kill()


@contextlib.contextmanager
def _stopped_with_us(proc: subprocess.Popen):
    """SIGTERM of this process stops the group of `proc` first, then takes its usual course."""
    previous = signal.getsignal(signal.SIGTERM) or signal.SIG_DFL
    if previous == signal.SIG_IGN or threading.current_thread() is not threading.main_thread():  # only it sets handlers
        yield
        return

    def stop(*_):
        _kill_group(proc)
        signal.signal(signal.SIGTERM, previous)
        os.kill(os.getpid(), signal.SIGTERM)
    signal.signal(signal.SIGTERM, stop)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def _run(argv: list[str], timeout: float) -> subprocess.CompletedProcess:
    """subprocess.run in its own process group: on a timeout or an interrupt (Ctrl-C does not reach another
    session) the whole group is stopped, because `npx` starts `node`, which would go on syncing (and writing
    the index) after `npx` itself was killed. It runs in the RAG's own folder: npx and the RAG take
    settings and defaults from the current directory, which may be a cloned repository."""
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          cwd=harness_home() / "rag", start_new_session=True) as proc, _stopped_with_us(proc):
        try:
            out, err = proc.communicate(timeout=max(timeout, 0.01))
        except BaseException:
            _kill_group(proc)
            proc.communicate()
            raise
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


@contextlib.contextmanager
def _sync_lock(wait: bool):
    """Yields True while this process holds the RAG sync lock, False when another one does (wait=False).
    Without fcntl (Windows) or file locks there is no lock and it yields True."""
    try:
        import fcntl
        path = harness_home() / "rag" / "sync.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(path, "a")
    except (ImportError, OSError):
        yield True
        return
    with handle:  # the lock goes with the handle
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            held = True
        except BlockingIOError:
            held = False
        except OSError:  # a file system without locks: go on unlocked, as without fcntl
            held = True
        yield held


def _signature(d: Path) -> str:
    """Digest of every file's path, change time and size below `d`: differs after any add, edit, rename or
    delete worth a sync."""
    rows = []
    for p in d.rglob("*"):
        try:
            if p.is_file():
                st = p.stat()
                rows.append(f"{p.relative_to(d)}\0{st.st_mtime_ns}\0{st.st_size}")
        except OSError:
            continue
    return sha256_text("\n".join(sorted(rows)))


def index_state() -> dict:
    """Per directory: {"sig", "error", "at", "ready", "stopped"} from its last sync: `ready` when a sync ever
    finished, `stopped` when the last one hit the query budget. Unreadable state counts as none."""
    try:
        state = read_json(harness_home() / "rag" / "indexed.json", {})
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in state.items() if isinstance(v, dict)} if isinstance(state, dict) else {}


def _ready(entry: dict) -> bool:
    """The index holds this directory. Records of earlier versions have no `ready`: their error decides."""
    return bool(entry) and bool(entry.get("ready", not entry.get("error")))


def _sync(base: list[str], dirs: list[Path], force: bool, deadline: float | None = None) -> tuple[list[str], bool]:
    """Bring the index in line with each directory whose files changed since its last sync (all, with
    `force`). Call it holding the sync lock: it reads, changes and writes `indexed.json`. A failure is recorded
    with the directory, shown by `ahk doctor`, and retried after RETRY_AFTER or when the files change again.
    With a `deadline` (time.monotonic) a sync that reaches it is stopped and recorded as failed. Returns what
    went wrong, and whether the deadline stopped it."""
    seen, errors = index_state(), []
    for d in dict.fromkeys(str(d.resolve()) for d in dirs):
        sig, last = _signature(Path(d)), seen.get(d, {})
        if not force and last.get("sig") == sig and (not last.get("error") or time.time() - last.get("at", 0) < RETRY_AFTER):
            continue
        timeout = INDEX_TIMEOUT if deadline is None else deadline - time.monotonic()
        if timeout <= 0:  # not started, so not a failure of this directory: the next search syncs it
            return errors, True
        error, stopped = None, False
        try:  # one root per run: a sync prunes only below its own root
            done = _run(base + ["sync", "--base-dir", d, d], timeout)
            if done.returncode:
                error = (done.stderr or done.stdout).strip()[-400:] or f"exit {done.returncode}"
        except subprocess.TimeoutExpired as exc:
            stopped = deadline is not None
            error = "sync stopped at the query budget; run: ahk knowledge index" if stopped else str(exc)
        except (subprocess.SubprocessError, OSError) as exc:
            error = str(exc)
        if error:
            errors.append(f"indexing {d} failed: {error}")
        seen[d] = {"sig": sig, "error": error, "at": time.time(), "ready": not error or _ready(last), "stopped": stopped}
        try:
            write_json(harness_home() / "rag" / "indexed.json", seen)
        except OSError as exc:  # the index itself is fine; only the next search syncs again
            errors.append(f"cannot record the sync of {d}: {exc}")
        if stopped:
            return errors, True
    return errors, False


def index(repo: Path, cfg: dict) -> str:
    """Fill or refresh the RAG index from every scope directory. Searches keep it current on their own; this
    is for the first index of a large tree, or to see why indexing fails."""
    base = _rag_cmd(cfg)
    if base is None or not (harness_home() / "rag" / ".installed").exists():
        return "local RAG is not installed (ahk install rag): search uses the built-in keyword engine, no index needed"
    dirs = scopes.dirs_for(list(scopes.SCOPES), repo, cfg)
    with _sync_lock(wait=True):  # waits for a search's sync to finish
        errors, _ = _sync(base, dirs, force=True)
    if errors:
        raise ValueError("; ".join(errors))
    return f"indexed {len(dirs)} directories: " + ", ".join(str(d.resolve()) for d in dirs)


def _rag_cli(query: str, dirs: list[Path], top: int, cfg: dict) -> tuple[list[dict] | None, str | None]:
    """(hits, None) from the RAG, or (None, why the keyword engine has to answer), within the query budget."""
    cmd, rag = _rag_cmd(cfg), harness_home() / "rag"
    if cmd is None or not ((rag / "lancedb").exists() or (rag / ".installed").exists()):
        return None, "not_installed"
    deadline = time.monotonic() + _budget(cfg)
    if not in_eval():  # a replay never changes shared state
        # A repository root as a docs directory (`knowledge.docs = ["."]`, from the untrusted project config)
        # is left to an explicit `ahk knowledge index`: every git operation would start a sync of the whole tree.
        # A sync that does not fit the budget is stopped; `ahk doctor` shows it, `ahk knowledge index` finishes it.
        syncable = [d for d in dirs if not (d / ".git").exists()]
        with _sync_lock(wait=False) as mine:
            if mine and _sync(cmd, syncable, force=False, deadline=deadline)[1]:
                return None, "sync_timeout"
            state = index_state()
        known = [state.get(str(d.resolve()), {}) for d in syncable]
        if not mine and not all(map(_ready, known)):
            return None, "sync_busy"  # another process is syncing; this directory has no index yet
        # an earlier sync failed and is not retried yet: the RAG would answer without this directory
        missing = [e for e in known if e and not _ready(e)]
        if missing:
            return None, "sync_timeout" if any(e.get("stopped") for e in missing) else "sync_error"
    cmd = cmd + ["query", query.lstrip("-") or "?"]
    for d in dirs:
        cmd += ["--scope", str(d.resolve())]
    try:
        done = _run(cmd, deadline - time.monotonic())
    except subprocess.TimeoutExpired:
        return None, "query_timeout"
    except (subprocess.SubprocessError, OSError):
        return None, "query_error"
    try:
        raw = json.loads(done.stdout) if not done.returncode else None
    except json.JSONDecodeError:
        raw = None
    if not isinstance(raw, (dict, list)):
        return None, "query_error"
    return _rows_to_hits(raw.get("results", raw) if isinstance(raw, dict) else raw, top), None


def _rows_to_hits(rows: list, top: int) -> list[dict]:
    hits = []
    for row in rows[:top]:
        path = row.get("filePath") or row.get("file_path") or row.get("source") or ""
        try:
            meta = frontmatter.parse(Path(path).read_text(errors="ignore"))[0]
        except (OSError, ValueError):
            continue  # moved or deleted since indexing: status and classification unknown, so fail closed
        text = row.get("text") or row.get("content") or row.get("chunk") or ""
        score = row.get("score", 1 - float(row.get("distance", 0.5)))
        hits.append({"path": path, "chunk": row.get("chunkIndex", 0), "title": Path(path).stem,
                     "text": text, "meta": meta, "score": score})
    return hits


def _annotate(hit: dict, cfg: dict, found: list[str]) -> dict:
    meta = hit.get("meta", {})
    scope = found[0] if found else "unknown"
    fresh = cfg.get("knowledge", {}).get("freshness_days", {}).get(scope)
    synced = meta.get("last_synced_at")
    stale = False
    if fresh and synced:
        day = synced if isinstance(synced, _dt.date) else _dt.date.fromisoformat(str(synced)[:10])
        stale = (_dt.date.today() - day).days > fresh
    hid = meta.get("id") or f"{Path(hit['path']).stem}#{hit.get('chunk', 0)}"
    return {**hit, "id": hid, "scope": scope, "scopes": found, "stale_source": stale,
            "unverified_source": meta.get("authority") == "proposed",
            "ref": f"{hit['path']}#{hit.get('chunk', 0)}", "digest": sha256_text(hit["text"])[:12]}


def find(repo: Path, cfg: dict, query: str, scope_list: list[str], top: int = 8,
         engine: str = "auto") -> tuple[list[dict], dict]:
    """Hits, and {"engine": "rag" | "keyword", "fallback": None | why the keyword engine answered}."""
    dirs = scopes.dirs_for(scope_list, repo, cfg)
    hits, why = (None, "requested") if engine == "builtin" else _rag_cli(query, dirs, top * 2, cfg)
    if hits is None:
        hits = _builtin(query, dirs, top * 2)
    kept = [h for h in hits if h.get("meta", {}).get("status", "active") not in DROP_STATUS
            and not _foreign_decision(h["path"], repo)]
    info = {"engine": "keyword" if why else "rag", "fallback": why}
    return [_annotate(h, cfg, scopes.trusted_scopes(h["path"], repo)) for h in kept][:top], info


def search(repo: Path, cfg: dict, query: str, scope_list: list[str], top: int = 8,
           engine: str = "auto") -> list[dict]:
    return find(repo, cfg, query, scope_list, top, engine)[0]


def _foreign_decision(path: str, repo: Path) -> bool:
    """Ledger decisions of other repositories share the experience directory; each repo sees only its own."""
    decisions = (scopes.scope_dir("experience") / "decisions").resolve()
    real = Path(path).resolve()
    return real.is_relative_to(decisions) and not real.is_relative_to(decisions / repo.name)


def search_guarded(repo: Path, cfg: dict, query: str, scope_list: list[str], top: int = 8,
                   engine: str = "auto") -> tuple[list[dict], list[dict], dict]:
    """Search, then the egress guard: run it before verify, because the llm judge is an egress too.
    Returns kept hits, withheld placeholders and which engine answered (see `find`)."""
    hits, info = find(repo, cfg, query, scope_list, top, engine)
    found = egress.guard(repo, cfg, [{**h, "source": "rag"} for h in hits])
    return [h for h in found if not h.get("withheld")], [h for h in found if h.get("withheld")], info


def verify(cfg: dict, task: str, hits: list[dict], use_judge: bool = True) -> list[dict]:
    if not hits:
        return []
    judge = judge_mod.get(cfg) if use_judge else judge_mod.none.NoneJudge()
    to = getattr(judge, "provider", None)  # None: the judge runs on this machine
    sendable = [to is None or egress.denied(cfg, h, to) is None for h in hits]
    texts = [h["text"] for h, ok in zip(hits, sendable) if ok]
    try:
        result = judge.verify(task, texts) if texts else {"backend": "none", "results": []}
    except (JudgeUnavailable, KeyError, ValueError):
        result = judge_mod.none.NoneJudge().verify(task, texts)
    judged = iter(result["results"])
    out, unjudged = [], 0
    for hit, ok in zip(hits, sendable):
        res = next(judged) if ok else {"verdict": "unverified", "relevance": None}  # kept here, unjudged
        if res["verdict"] == "unverified":
            unjudged += 1
            if unjudged > NO_JUDGE_CAP:  # whatever no judge looked at: at most three
                continue
        if res["verdict"] in ("keep", "unverified"):
            out.append({**hit, "verdict": res["verdict"], "relevance": res.get("relevance")})
    return out
