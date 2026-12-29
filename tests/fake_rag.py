"""A stand-in for `npx … mcp-local-rag`: the same command line, its own index file, controlled by env.

`install(bin_dir)` writes an `npx` wrapper that runs this script. The index lives in `<db-path>/fake-index.json`
and holds each synced file's path and text, so a renamed or deleted file keeps its old entry until the next
sync, as with the real one. Env (all optional): FAKE_RAG_LOG (a line per call: `sync <dir>` or `query`),
FAKE_RAG_SYNC_SLEEP / FAKE_RAG_QUERY_SLEEP (seconds, spent in a child process, as `npx` spends them in
`node`), FAKE_RAG_START_SLEEP (seconds before every call does anything: a slow process start),
FAKE_RAG_QUERY_EXIT / FAKE_RAG_SYNC_EXIT (exit code), FAKE_RAG_STARTED (a file touched when a sync starts;
when set, only the first sync sleeps), FAKE_RAG_DONE (a file the sleeping child writes when it was not stopped).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


def install(bin_dir: Path) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    npx = bin_dir / "npx"
    npx.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{Path(__file__).resolve()}" "$@"\n')
    npx.chmod(0o755)
    return npx


def _arg(args: list[str], name: str) -> str:
    return args[args.index(name) + 1]


def _sleep(env: str) -> None:
    seconds = float(os.environ.get(env) or 0)
    if seconds:
        done = os.environ.get("FAKE_RAG_DONE", "")
        code = f"import time,pathlib; time.sleep({seconds}); {done!r} and pathlib.Path({done!r}).write_text('done')"
        subprocess.run([sys.executable, "-c", code], check=False)


def main(args: list[str]) -> int:
    time.sleep(float(os.environ.get("FAKE_RAG_START_SLEEP") or 0))
    db = Path(_arg(args, "--db-path"))
    index_file = db / "fake-index.json"
    log = os.environ.get("FAKE_RAG_LOG")
    if "sync" in args:
        base = _arg(args, "--base-dir")
        if log:
            with open(log, "a") as f:
                f.write(f"sync {Path(base).name}\n")
        started = os.environ.get("FAKE_RAG_STARTED")
        first = not started or not Path(started).exists()
        if started:
            Path(started).write_text("started")
        if first:  # with FAKE_RAG_STARTED only the first sync is slow: a barrier for two processes
            _sleep("FAKE_RAG_SYNC_SLEEP")
        if int(os.environ.get("FAKE_RAG_SYNC_EXIT") or 0):
            print("fake rag: sync failed", file=sys.stderr)
            return int(os.environ["FAKE_RAG_SYNC_EXIT"])
        db.mkdir(parents=True, exist_ok=True)
        index = json.loads(index_file.read_text()) if index_file.exists() else {}
        index[base] = {str(p): p.read_text(errors="ignore") for p in sorted(Path(base).rglob("*.md"))}
        index_file.write_text(json.dumps(index))
        return 0
    query = args[args.index("query") + 1]
    if log:
        with open(log, "a") as f:
            f.write("query\n")
    _sleep("FAKE_RAG_QUERY_SLEEP")
    if int(os.environ.get("FAKE_RAG_QUERY_EXIT") or 0):
        print("fake rag: query failed", file=sys.stderr)
        return int(os.environ["FAKE_RAG_QUERY_EXIT"])
    scopes = [args[i + 1] for i, a in enumerate(args) if a == "--scope"]
    index = json.loads(index_file.read_text()) if index_file.exists() else {}
    terms = {w for w in query.lower().split() if len(w) > 2}
    rows = [{"filePath": path, "chunkIndex": 0, "text": text, "score": 0.9}
            for files in index.values() for path, text in files.items()
            if any(path.startswith(s) for s in scopes) and terms & set(text.lower().split())]
    print(json.dumps(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
