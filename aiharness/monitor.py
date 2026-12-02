"""`ahk monitor`: one local page over every harness project on this machine — flow, status, goals, ledger
outcomes and token usage (from Claude Code transcripts). Read-only, served on 127.0.0.1 only.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import config, events, feature, plan, projects, usage
from .judge import ledger
from .util import kit_root, read_json

remember = projects.remember
EVENT_WINDOW = _dt.timedelta(days=7)
WATCHED_EVENTS = ("verify_failed", "verify_blocked", "gate_ask", "gate_block", "review_changes_requested",
                  "review_escalated", "feature_done", "stage_recorded", "close_failed")


def _real(path: str) -> str:
    return os.path.realpath(path)


def _when(stamp: str) -> _dt.datetime | None:
    try:
        when = _dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=_dt.timezone.utc)


def _repo_of(cwd: str) -> str:
    """The repository a working directory belongs to: agents `cd` into subdirectories and worktrees, so take
    the outermost ancestor holding `.git` or `.harness` (submodules fold into their parent), never climbing
    to or above the home directory; worktrees under `.claude/worktrees/` belong to the repository above."""
    path = Path(cwd)
    if ".claude" in path.parts and "worktrees" in path.parts:
        path = Path(*path.parts[: path.parts.index(".claude")])
    home, found = Path.home(), None
    for candidate in [path, *path.parents]:
        if candidate == home or candidate == candidate.parent:
            break
        if (candidate / ".git").exists() or (candidate / ".harness" / "harness.toml").is_file():
            found = candidate
    return str(found) if found else cwd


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
    """Tokens per (feature, stage): a message belongs to the first stage recorded at or after it; later
    messages belong to the active feature's current stage (an approximation)."""
    records = sorted((w, e.get("feature", "-"), e.get("stage", "-")) for e in events.read(repo)
                     if e.get("type") == "stage_recorded" and (w := _when(e.get("at", ""))))
    fid, stage = feature.current(repo)
    out: dict[tuple[str, str], dict] = {}
    for m in messages:
        at = _when(m["at"])
        key = next(((f, s) for w, f, s in records if at and w >= at), (fid or "-", stage or "-"))
        bucket = out.setdefault(key, {k: 0 for k in usage.FIELDS})
        for k in usage.FIELDS:
            bucket[k] += m[k]
    return out


def _features(repo: Path) -> list[dict]:
    rows = []
    for state_file in sorted((repo / ".harness" / "features").glob("*/state.json")):
        state = read_json(state_file)
        if not isinstance(state, dict):
            continue
        stages = state.get("stages", {})
        runs = sorted((state_file.parent / "verify").glob("*/result.json"))
        verdict = (read_json(runs[-1]) or {}).get("outcome") if runs else None
        rows.append({"id": state.get("id"), "title": state.get("title"), "stage": state.get("stage"),
                     "size": state.get("size"), "total": len(stages),
                     "done": sum(1 for s in stages.values() if isinstance(s, dict) and s.get("status") == "recorded"),
                     "open_questions": sum(1 for q in state.get("questions", []) if q.get("status") == "open"),
                     "verify": verdict, "created": state.get("created")})
    return rows


def _flow(repo: Path) -> dict:
    try:
        cfg = config.load(repo)
    except config.ConfigError as exc:
        return {"error": str(exc)}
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


def summary() -> dict:
    found, grouped = projects_and_messages()
    prices = (config.load_user().get("monitor", {}) or {}).get("prices", {})
    out = []
    for p in found:
        msgs = grouped.get(p["path"], [])
        row = {**p, "tokens": usage.aggregate(msgs, prices)}
        if p["harness"]:
            repo = Path(p["path"])
            row.update(_flow(repo))
            row["by_stage"] = sorted(({"feature": f, "stage": s, **t} for (f, s), t in attribute(repo, msgs).items()),
                                     key=lambda r: -sum(r[k] for k in usage.FIELDS))
        out.append(row)
    out.sort(key=lambda r: r["tokens"]["last"] or "", reverse=True)
    return {"generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(), "projects": out}


def _page(data: dict | None = None) -> str:
    html = (kit_root() / "core" / "templates" / "monitor.html").read_text()
    embedded = "null" if data is None else json.dumps(data).replace("</", "<\\/")  # no early </script>
    return html.replace("/*AHK_DATA*/null", embedded)


class _Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: str, kind: str = "application/json") -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802 — http.server API
        port = self.server.server_address[1]
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return self._send(403, json.dumps({"error": "local requests only"}))  # DNS rebinding
        url = urlparse(self.path)
        if url.path == "/":
            return self._send(200, _page(), "text/html")
        if url.path == "/api/summary":
            return self._send(200, json.dumps(summary()))
        if url.path == "/api/project":
            rows = summary()["projects"]
            try:
                return self._send(200, json.dumps(rows[int(parse_qs(url.query).get("id", ["-1"])[0])]))
            except (ValueError, IndexError):
                return self._send(404, json.dumps({"error": "unknown project"}))
        return self._send(404, json.dumps({"error": "not found"}))

    def log_message(self, *args):  # quiet
        pass


def make_server(port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), _Handler)


def serve(port: int = 8765, open_browser: bool = True) -> None:
    server = make_server(port)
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


def snapshot(path: Path) -> Path:
    path.write_text(_page(summary()))
    return path
