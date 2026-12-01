"""The `cross` scope (design §5): contracts of sibling repositories and a merged code graph."""
from __future__ import annotations

import datetime as _dt
import shutil
import subprocess
from pathlib import Path

from ..util import git
from . import frontmatter, scopes
from .redact import redact, sensitive_fields


def cross_dir(cfg: dict) -> Path:
    org = cfg.get("org", "none")
    return scopes.scope_dir("cross", org) if org and org != "none" else scopes.scope_dir("cross")


def merged_graph(cfg: dict) -> Path:
    return cross_dir(cfg) / "merged-graph.json"


def gather(repo: Path, cfg: dict) -> dict:
    """Copy `docs/contracts/*.md` of the repositories in user config `[cross] repos` and merge their graphs."""
    repos = [Path(r).expanduser() for r in cfg.get("_user", {}).get("cross", {}).get("repos", [])]
    contracts, graphs = 0, [g for g in [repo / "graphify-out" / "graph.json"] if g.is_file()]
    for src in (r for r in repos if r.is_dir()):
        head = git(src, "rev-parse", "HEAD") or "unknown"
        folder = src / "docs" / "contracts"
        for doc in sorted(folder.glob("*.md")) if folder.is_dir() else []:
            try:
                meta, body = frontmatter.parse(doc.read_text(errors="ignore"))
            except ValueError:
                meta, body = {}, doc.read_text(errors="ignore")
            meta = {**meta, "id": f"{src.name}-{doc.stem}", "scope": "cross", "source": str(doc),
                    "source_version": head, "last_synced_at": _dt.date.today().isoformat(),
                    "status": meta.get("status", "active")}
            out = cross_dir(cfg) / src.name / doc.name
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(frontmatter.dump(meta, redact(body, sensitive_fields(cfg))))
            contracts += 1
        if (src / "graphify-out" / "graph.json").is_file():
            graphs.append(src / "graphify-out" / "graph.json")
    if not shutil.which("graphify"):
        graph = "graphify not installed: graph merge skipped"
    elif len(graphs) < 2:
        graph = "fewer than two code graphs: merge skipped"
    else:
        merged_graph(cfg).parent.mkdir(parents=True, exist_ok=True)
        done = subprocess.run(["graphify", "merge-graphs", *map(str, graphs), "--out", str(merged_graph(cfg))],
                              capture_output=True, text=True, timeout=600)
        graph = f"merged {len(graphs)} code graphs" if done.returncode == 0 else f"graph merge failed: {done.stderr[-200:]}"
    return {"contracts": contracts, "graph": graph}
