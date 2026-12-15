"""Knowledge search over scopes: mcp-local-rag when installed, a built-in keyword engine otherwise.

Every hit passes the same filters: status and freshness; `search_guarded` adds the egress guard. Then the
judge verifies relevance; without a judge at most three hits survive, marked unverified. A hit's scope is the
directory it was found in, never the document's own claim, because the egress floor depends on it.
"""
from __future__ import annotations

import datetime as _dt
import json
import math
import re
import shutil
import subprocess
from pathlib import Path

from .. import egress
from .. import judge as judge_mod
from ..judge.kev import JudgeUnavailable
from ..util import harness_home, sha256_text, words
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


def _rag_cli(query: str, dirs: list[Path], top: int, cfg: dict) -> list[dict] | None:
    db = harness_home() / "rag" / "lancedb"
    if not shutil.which("npx") or not db.exists():
        return None
    version = cfg.get("knowledge", {}).get("rag_version", "0.23.3")
    # --prefer-offline: the version is pinned and installed by `ahk install rag`, so the registry is not asked
    # on every query (measured: 0.3-10 s per call, with stalls up to the timeout)
    cmd = ["npx", "-y", "--prefer-offline", f"mcp-local-rag@{version}", "--db-path", str(db),
           "--cache-dir", str(harness_home() / "cache" / "models"), "query", query.lstrip("-") or "?"]
    for d in dirs:
        cmd += ["--scope", str(d.resolve())]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=True).stdout
        raw = json.loads(out)
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError):
        return None
    return _rows_to_hits(raw.get("results", raw) if isinstance(raw, dict) else raw, top)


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


def search(repo: Path, cfg: dict, query: str, scope_list: list[str], top: int = 8,
           engine: str = "auto") -> list[dict]:
    dirs = scopes.dirs_for(scope_list, repo, cfg)
    hits = None if engine == "builtin" else _rag_cli(query, dirs, top * 2, cfg)
    if hits is None:
        hits = _builtin(query, dirs, top * 2)
    kept = [h for h in hits if h.get("meta", {}).get("status", "active") not in DROP_STATUS
            and not _foreign_decision(h["path"], repo)]
    return [_annotate(h, cfg, scopes.trusted_scopes(h["path"], repo)) for h in kept][:top]


def _foreign_decision(path: str, repo: Path) -> bool:
    """Ledger decisions of other repositories share the experience directory; each repo sees only its own."""
    decisions = (scopes.scope_dir("experience") / "decisions").resolve()
    real = Path(path).resolve()
    return real.is_relative_to(decisions) and not real.is_relative_to(decisions / repo.name)


def search_guarded(repo: Path, cfg: dict, query: str, scope_list: list[str], top: int = 8,
                   engine: str = "auto") -> tuple[list[dict], list[dict]]:
    """Search, then the egress guard: run it before verify, because the llm judge is an egress too."""
    found = egress.guard(repo, cfg, [{**h, "source": "rag"} for h in search(repo, cfg, query, scope_list, top, engine)])
    return [h for h in found if not h.get("withheld")], [h for h in found if h.get("withheld")]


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
