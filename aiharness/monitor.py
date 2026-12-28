"""`ahk monitor`: one local page over every harness project on this machine — flow, status, goals, ledger
outcomes and token usage (from Claude Code transcripts). Read-only, served on 127.0.0.1 only.
"""
from __future__ import annotations

import bisect
import datetime as _dt
import json
import os
import re
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from . import config, events, feature, plan, projects, usage
from .judge import ledger
from .util import SAFE_ID, kit_root, read_json, read_jsonl

remember = projects.remember
EVENT_WINDOW = _dt.timedelta(days=7)
SUMMARY_TTL = 10.0  # seconds a computed summary is reused by the server (tabs poll every 30 s)
WATCHED_EVENTS = ("verify_failed", "verify_blocked", "gate_ask", "gate_block", "review_changes_requested",
                  "review_escalated", "feature_done", "stage_recorded", "close_failed")
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
           "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                                      "connect-src 'self'; img-src 'self' data:; base-uri 'none'; "
                                      "form-action 'none'; frame-ancestors 'none'"}


def _real(path: str) -> str:
    return os.path.realpath(path)


_when = usage._when


def _owner(git_file: Path) -> Path | None:
    """The repository a `.git` file points into: `<owner>/.git/modules/…` for a submodule,
    `<owner>/.git/worktrees/…` for a linked worktree."""
    try:
        text = git_file.read_text(errors="replace").strip()
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    parts = Path(os.path.normpath(git_file.parent / text[len("gitdir:"):].strip())).parts
    return next((Path(*parts[:i]) for i in range(1, len(parts) - 1)
                 if parts[i] == ".git" and parts[i + 1] in ("modules", "worktrees")), None)


def _repo_of(cwd: str) -> str:
    """The repository a working directory belongs to: the nearest ancestor holding `.git` or a harness
    config, never the home directory or above. Submodules and linked worktrees (whose `.git` is a file
    pointing into another repository) belong to that repository, as do agent worktrees in .claude/worktrees."""
    path = Path(cwd)
    parts = path.parts
    for i in range(len(parts) - 1):
        if parts[i] == ".claude" and parts[i + 1] == "worktrees":
            path = Path(*parts[:i])
            break
    home = Path.home()
    for candidate in [path, *path.parents]:
        if candidate == home or candidate == candidate.parent:
            break
        git = candidate / ".git"
        if git.is_file():
            owner = _owner(git)
            return _repo_of(str(owner)) if owner and owner != candidate else str(candidate)
        if git.is_dir() or (candidate / ".harness" / "harness.toml").is_file():
            return str(candidate)
    return cwd


def _root_of(cwd: str, roots: dict[str, str], seen: dict[str, str]) -> str:
    """A registered project holding this directory (longest prefix), else its repository."""
    if cwd not in seen:
        real = _real(cwd)
        best = max((r for r in roots if real == r or real.startswith(r + os.sep)), key=len, default=None)
        seen[cwd] = roots[best] if best else _repo_of(cwd)
    return seen[cwd]


def projects_and_messages() -> tuple[list[dict], dict[str, list[dict]]]:
    messages = usage.collect()
    roots = {_real(str(p)): str(p) for p in projects.known()}
    grouped: dict[str, list[dict]] = {}
    seen: dict[str, str] = {}
    for m in messages:
        if m["cwd"]:
            grouped.setdefault(_root_of(m["cwd"], roots, seen), []).append(m)
    paths = dict.fromkeys([*roots.values(), *grouped])
    found = [{"path": p, "name": Path(p).name or p, "harness": (Path(p) / ".harness" / "harness.toml").is_file()}
             for p in paths]
    return found, grouped


def projects_list() -> list[dict]:
    return projects_and_messages()[0]


def attribute(repo: Path, messages: list[dict]) -> dict[tuple[str, str], dict]:
    """Tokens per (feature, stage), an approximation: a message belongs to the first stage recorded at or
    after it, if that feature existed by then; after the last record, to the active feature's current stage.
    Everything else — work before a feature existed, or outside any — is ("", "")."""
    log = events.read(repo)
    records = sorted(((w, str(e.get("feature") or "-"), str(e.get("stage") or "-")) for e in log
                      if e.get("type") == "stage_recorded" and (w := _when(e.get("at", "")))), key=lambda r: r[0])
    created: dict[str, _dt.datetime] = {}
    for e in log:
        if e.get("type") == "feature_init" and (w := _when(e.get("at", ""))):
            created.setdefault(str(e.get("feature")), w)
    times = [r[0] for r in records]
    active, current = feature.current(repo)
    out: dict[tuple[str, str], dict] = {}
    for m in messages:
        at, key = _when(m["at"]), ("", "")
        if at:
            i = bisect.bisect_left(times, at)
            fid, stage = records[i][1:] if i < len(records) else (active, current)
            if fid and (fid not in created or at >= created[fid]):
                key = (fid, stage or "-")
        bucket = out.setdefault(key, {k: 0 for k in usage.FIELDS})
        for k in usage.FIELDS:
            bucket[k] += m[k]
    return out


def _feature_row(state_file: Path) -> dict:
    state = read_json(state_file)
    if not isinstance(state, dict):
        raise ValueError("state is not a JSON object")
    stages = state.get("stages") if isinstance(state.get("stages"), dict) else {}
    questions = state.get("questions") if isinstance(state.get("questions"), list) else []
    from .verify import latest_signed  # only a result this harness signed tells the status
    result = latest_signed(state_file.parents[3], state_file.parent.name)
    return {"id": state.get("id"), "title": state.get("title"), "stage": state.get("stage"),
            "size": state.get("size"), "total": len(stages),
            "done": sum(1 for s in stages.values() if isinstance(s, dict) and s.get("status") == "recorded"),
            "open_questions": sum(1 for q in questions if isinstance(q, dict) and q.get("status") == "open"),
            "verify": result.get("outcome") if isinstance(result, dict) else None, "created": state.get("created")}


def _features(repo: Path) -> list[dict]:
    rows = []
    for state_file in sorted((repo / ".harness" / "features").glob("*/state.json")):
        try:
            rows.append(_feature_row(state_file))
        except (OSError, ValueError) as exc:
            rows.append({"id": state_file.parent.name, "title": None, "stage": None, "total": 0, "done": 0,
                         "open_questions": 0, "verify": None, "error": f"unreadable state.json: {exc}"})
    return rows


def _flow(repo: Path) -> dict:
    try:
        cfg = config.load(repo)
    except (config.ConfigError, OSError, ValueError) as exc:
        return {"error": f"harness config: {exc}"}
    since = _dt.datetime.now(_dt.timezone.utc) - EVENT_WINDOW
    counts: dict[str, int] = {}
    for e in events.read(repo):
        when = _when(e.get("at", ""))
        if e.get("type") in WATCHED_EVENTS and when and when >= since:
            counts[e["type"]] = counts.get(e["type"], 0) + 1
    outcomes: dict[str, int] = {}
    for e in ledger.read(repo):
        label = (e.get("outcome") or {}).get("label", "unknown") if isinstance(e, dict) else "unknown"
        outcomes[label] = outcomes.get(label, 0) + 1
    progress = plan.progress(repo)
    return {"mode": cfg.get("mode", "company"), "profile": cfg.get("profile"), "features": _features(repo),
            "goal": plan.progress_text(progress) if progress else None, "events": counts, "ledger": outcomes}


def _gates(repo: Path) -> dict:
    """Ledger entries by kind; gate decisions (allow / ask_user / block) in total and per local day; and which
    gated actions stopped for a person (from events, which name the action — the ledger keeps references only)."""
    kinds: dict[str, int] = {}
    decisions = {"allow": 0, "ask_user": 0, "block": 0}
    days: dict[str, dict[str, int]] = {}
    for e in ledger.read(repo):
        if not isinstance(e, dict):
            continue
        kind = str(e.get("kind") or "unknown")
        kinds[kind] = kinds.get(kind, 0) + 1
        decision = (e.get("jev") or {}).get("decision") if isinstance(e.get("jev"), dict) else None
        if kind != "gate" or decision not in decisions:
            continue
        decisions[decision] += 1
        day = usage.local_day(str(e.get("at", "")))
        if day:
            days.setdefault(day, dict.fromkeys(decisions, 0))[decision] += 1
    actions: dict[str, int] = {}
    for e in events.read(repo):
        if e.get("type") in ("gate_ask", "gate_block"):
            name = str(e.get("action_name") or "unknown")
            actions[name] = actions.get(name, 0) + 1
    return {"kinds": kinds, "decisions": decisions, "days": dict(sorted(days.items())), "actions": actions}


def _context(repo: Path) -> dict:
    """What context packs saved: each pack injects ~60-token pointers where the agent would otherwise have read
    the bodies; bodies expanded on demand are paid back. Only packs that logged `full_tokens` are measured.
    A lower bound: a body is a chunk or a graph answer, not the whole file the agent would have opened."""
    out = {"packs": 0, "measured": 0, "expands": 0, "pointer_tokens": 0, "body_tokens": 0, "expanded_tokens": 0}
    days: dict[str, dict[str, int]] = {}
    blank = lambda: {"body": 0, "pointer": 0, "expanded": 0}
    for e in read_jsonl(repo / ".harness" / "context" / "log.jsonl"):
        kind, day = e.get("kind"), usage.local_day(str(e.get("at", "")))
        if kind == "pack":
            out["packs"] += 1
            body, used = e.get("full_tokens"), e.get("tokens")
            if isinstance(body, int) and isinstance(used, int):
                out["measured"] += 1
                out["body_tokens"] += body
                out["pointer_tokens"] += used
                if day:
                    bucket = days.setdefault(day, blank())
                    bucket["body"] += body
                    bucket["pointer"] += used
        elif kind == "expand":
            out["expands"] += 1
            spent = e.get("tokens") if isinstance(e.get("tokens"), int) else 0
            out["expanded_tokens"] += spent
            if day:
                days.setdefault(day, blank())["expanded"] += spent
    return {**out, "days": dict(sorted(days.items()))}


def _prices() -> dict:
    try:
        prices = (config.load_user().get("monitor") or {}).get("prices") or {}
    except (config.ConfigError, OSError, ValueError, AttributeError):
        return {}
    return prices if isinstance(prices, dict) else {}


def _row(p: dict, msgs: list[dict], prices: dict) -> dict:
    row = {**p, "tokens": usage.aggregate(msgs, prices)}
    if p["harness"]:
        repo = Path(p["path"])
        row.update(_flow(repo), gates=_gates(repo), context=_context(repo))
        row["by_stage"] = sorted(({"feature": f, "stage": s, **t} for (f, s), t in attribute(repo, msgs).items()),
                                 key=lambda r: -sum(r[k] for k in usage.FIELDS))
    return row


def summary() -> dict:
    found, grouped = projects_and_messages()
    prices = _prices()
    out = []
    for p in found:
        msgs = grouped.get(p["path"], [])
        try:
            out.append(_row(p, msgs, prices))
        except Exception as exc:  # noqa: BLE001 — one unreadable project must not blank the page; its row says why
            out.append({**p, "tokens": usage.aggregate(msgs), "error": f"{type(exc).__name__}: {exc}"})
    out.sort(key=lambda r: r["tokens"]["last"] or "", reverse=True)
    return {"generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(), "projects": out}


def _page(data: dict | None = None) -> str:
    html = (kit_root() / "core" / "templates" / "monitor.html").read_text()
    # no "<" at all in the embedded JSON: neither </script> nor <!-- can change how the page parses
    embedded = "null" if data is None else json.dumps(data).replace("<", "\\u003c")
    return html.replace("/*AHK_DATA*/null", embedded)


class _Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: str, kind: str = "application/json") -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for name, value in HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _route(self) -> None:
        port = self.server.server_address[1]
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return self._send(403, json.dumps({"error": "local requests only"}))  # DNS rebinding
        path = urlparse(self.path).path
        if path == "/":
            return self._send(200, _page(), "text/html")
        if path == "/api/summary":
            return self._send(200, self.server.summary_json())
        return self._send(404, json.dumps({"error": "not found"}))

    def do_GET(self):  # noqa: N802 — http.server API
        try:
            self._route()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:  # noqa: BLE001 — answer; the trace goes to the terminal, never to the page
            traceback.print_exc()
            self._send(500, json.dumps({"error": "internal error, see the terminal running ahk monitor"}))

    def log_message(self, *args):  # quiet
        pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int):
        super().__init__(("127.0.0.1", port), _Handler)
        self._lock = threading.Lock()
        self._cached: tuple[float, str | None] = (0.0, None)

    def summary_json(self) -> str:
        """One computation at a time, reused for SUMMARY_TTL seconds."""
        with self._lock:
            made, body = self._cached
            if body is None or time.monotonic() - made > SUMMARY_TTL:
                body = json.dumps(summary())
                self._cached = (time.monotonic(), body)
            return body


def make_server(port: int) -> _Server:
    return _Server(port)


def serve(port: int = 8765, open_browser: bool = True) -> None:
    try:
        server = make_server(port)
    except OSError as exc:
        raise SystemExit(f"ahk monitor: cannot listen on 127.0.0.1:{port} ({exc.strerror}); try --port {port + 1}")
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"ahk monitor: {url} (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


TOOL_NAME = re.compile(r"[A-Za-z][A-Za-z0-9]{0,39}")          # one word, as built-in tools are; MCP tools are not
MODEL_NAME = re.compile(r"(?:(?:us|eu|apac|global|us-gov|jp|au)\.)?(?:anthropic\.)?claude-"   # a cloud's published prefix
                        r"(?:(?:\d{1,2}(?:-\d{1,2}){0,2}-)?(?:opus|sonnet|haiku|fable|mythos|instant)"
                        r"(?:-\d{1,8}(?:\.\d{1,2})?){0,4}"
                        r"|\d{1,2}(?:\.\d{1,2})?)"                                     # claude-2.1
                        r"(?:@\d{8}|-v\d{1,2}(?::\d{1,2})?)?", re.ASCII)             # a cloud's version suffix
SIZES = ("small", "standard")


def _named(rows: dict, known: re.Pattern, rest) -> dict:
    """Rows whose name the transcript chose are summed under a fixed name: a name can hold a path or what
    someone typed in a config."""
    out: dict[str, dict] = {}
    for name, row in rows.items():
        key = name if known.fullmatch(name) else rest(name)
        seen = out.setdefault(key, dict.fromkeys(row, 0))
        for k, v in row.items():
            seen[k] += v
    return dict(sorted(out.items()))


def support(repo: Path) -> dict:
    """What someone helping with this repository may see: numbers, one-word tool names, published model ids,
    and feature ids and stages as the harness bounds them. No prompt, file content, title or path."""
    from .update import version
    real = _real(str(repo))
    msgs = [m for path, found in projects_and_messages()[1].items() if _real(path) == real for m in found]
    tokens = usage.aggregate(msgs)
    return {"ahk": version(), "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
            "tokens": {**{k: tokens[k] for k in ("total", "sessions", "messages", "last")},
                       "models": _named(tokens["models"], MODEL_NAME, lambda _: "other")},
            "tools": _named(tokens["tools"], TOOL_NAME, lambda n: "mcp" if n.startswith("mcp__") else "other"),
            "features": [_support_row(f) for f in _features(repo)]}


def _support_row(f: dict) -> dict:
    """state.json is a file a person can edit: a field that is not what the harness writes is left out."""
    safe = lambda v: v if isinstance(v, str) and SAFE_ID.fullmatch(v) else None
    return {"id": safe(f.get("id")), "stage": safe(f.get("stage")),
            "size": f.get("size") if f.get("size") in SIZES else None,
            **{k: f.get(k) if type(f.get(k)) is int else 0 for k in ("done", "total", "open_questions")},
            "verify": safe(f.get("verify"))}


def snapshot(path: Path) -> Path:
    path.write_text(_page(summary()))
    return path
