"""Knowledge scopes are directories, so the RAG engine's path-prefix filter selects them."""
from __future__ import annotations

from pathlib import Path

from ..util import harness_home

SCOPES = ("company", "project", "cross", "engineering", "experience")


def rag_root() -> Path:
    return harness_home() / "rag"


def scope_dir(scope: str, name: str | None = None) -> Path:
    if scope not in SCOPES:
        raise ValueError(f"unknown scope {scope!r}; one of {', '.join(SCOPES)}")
    base = rag_root() / scope
    return base / name if name else base


def project_sources(repo: Path, cfg: dict) -> list[Path]:
    docs = cfg.get("knowledge", {}).get("docs", ["docs/"])
    return [repo / d for d in docs if (repo / d).is_dir()]


def link_project(repo: Path, cfg: dict) -> list[Path]:
    """Expose the repo's docs under rag/project/<repo>/ via symlinks (no copies to drift)."""
    target = scope_dir("project", repo.name)
    target.mkdir(parents=True, exist_ok=True)
    made = []
    for src in project_sources(repo, cfg):
        link = target / src.name
        if link.is_symlink() or link.exists():
            continue
        link.symlink_to(src.resolve(), target_is_directory=True)
        made.append(link)
    return made


def dirs_for(scopes: list[str], repo: Path, cfg: dict) -> list[Path]:
    out: list[Path] = []
    org = cfg.get("org", "none")
    for scope in scopes:
        if scope == "project":
            out.extend(project_sources(repo, cfg))
            exp = repo / "docs" / "experience"
            if exp.is_dir() and exp not in out:
                out.append(exp)
        elif scope in ("company", "cross") and org != "none":
            out.append(scope_dir(scope, org))
        else:
            out.append(scope_dir(scope))
    return [d for d in out if d.exists()]


def all_base_dirs() -> list[str]:
    return [str(scope_dir(s)) for s in SCOPES if s != "project"] + [str(scope_dir("project"))]
