"""The `cross` scope (design §5): contracts of sibling repositories and a merged code graph."""
from __future__ import annotations

import datetime as _dt
import shutil
import subprocess
from pathlib import Path

from ..util import git, isolated_env, sha256_text
from . import frontmatter, scopes
from .redact import redact, sensitive_fields

CONTRACT_MAX = 1_000_000   # bytes; larger files are not contracts
MARKER = ".ahk-cross"      # marks folders this module owns (they are rebuilt on every run)


def cross_dir(cfg: dict) -> Path:
    org = cfg.get("org", "none")
    return scopes.scope_dir("cross", org) if org and org != "none" else scopes.scope_dir("cross")


def merged_graph(cfg: dict) -> Path:
    return cross_dir(cfg) / "merged-graph.json"


def _key(src: Path) -> str:
    """Folder name per repository: its name plus a hash of its path, so two `orders` repos never collide."""
    return f"{src.name}-{sha256_text(str(src.resolve()))[:8]}"


def _contracts(src: Path) -> list[Path]:
    """Contract files that really live inside the repository (no symlink escapes) and are reasonably sized."""
    folder = src / "docs" / "contracts"
    if not folder.is_dir():
        return []
    root = src.resolve()
    return [d for d in sorted(folder.glob("*.md"))
            if d.is_file() and d.resolve().is_relative_to(root) and d.stat().st_size <= CONTRACT_MAX]


def gather(repo: Path, cfg: dict) -> dict:
    """Copy `docs/contracts/*.md` of the repositories in user config `[cross] repos` and merge their graphs.
    Each repository's folder is rebuilt, and folders of repositories no longer listed are removed."""
    repos = [Path(r).expanduser() for r in cfg.get("_user", {}).get("cross", {}).get("repos", [])]
    repos = [r for r in repos if r.is_dir()]
    keep = {_key(r) for r in repos}
    base = cross_dir(cfg)
    for old in (d for d in base.iterdir() if d.is_dir() and (d / MARKER).exists()) if base.is_dir() else []:
        shutil.rmtree(old)  # stale or about to be rebuilt; only folders carrying our marker
    contracts, graphs = 0, [g for g in [repo / "graphify-out" / "graph.json"] if g.is_file()]
    for src in repos:
        head = git(src, "rev-parse", "HEAD") or "unknown"
        target = base / _key(src)
        target.mkdir(parents=True, exist_ok=True)
        (target / MARKER).write_text(str(src.resolve()) + "\n")
        for doc in _contracts(src):
            try:
                meta, body = frontmatter.parse(doc.read_text(errors="ignore"))
            except ValueError:
                meta, body = {}, doc.read_text(errors="ignore")
            meta = {**meta, "id": f"{src.name}-{doc.stem}", "scope": "cross", "source": str(doc),
                    "source_version": head, "last_synced_at": _dt.date.today().isoformat(),
                    "status": meta.get("status", "active")}
            (target / doc.name).write_text(frontmatter.dump(meta, redact(body, sensitive_fields(cfg))))
            contracts += 1
        if (src / "graphify-out" / "graph.json").is_file():
            graphs.append(src / "graphify-out" / "graph.json")
    if not shutil.which("graphify"):
        graph = "graphify not installed: graph merge skipped"
    elif len(graphs) < 2:
        graph = "fewer than two code graphs: merge skipped"
    else:
        merged_graph(cfg).parent.mkdir(parents=True, exist_ok=True)
        try:
            done = subprocess.run(["graphify", "merge-graphs", *map(str, graphs), "--out", str(merged_graph(cfg))],
                                  env=isolated_env(), capture_output=True, text=True, timeout=600)
            graph = f"merged {len(graphs)} code graphs" if done.returncode == 0 else f"graph merge failed: {done.stderr[-200:]}"
        except (subprocess.SubprocessError, OSError) as exc:
            graph = f"graph merge failed: {exc}"
    return {"contracts": contracts, "graph": graph, "repos": sorted(keep)}
