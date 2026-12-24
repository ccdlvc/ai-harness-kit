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


def _inside(repo: Path, d: Path) -> bool:
    try:
        return d.is_dir() and d.resolve().is_relative_to(repo.resolve())
    except (OSError, ValueError):  # no usable path, such as a name that is too long
        return False


def project_sources(repo: Path, cfg: dict) -> list[Path]:
    """`knowledge.docs` comes from the untrusted project config: entries resolving outside the repo are ignored."""
    docs = cfg.get("knowledge", {}).get("docs", ["docs/"])
    return [repo / d for d in docs if _inside(repo, repo / d)]


def trusted_scopes(path: str, repo: Path) -> list[str]:
    """Scopes whose base really holds the file (symlinks resolved), so a document cannot choose its own floor:
    the project scope is the repository itself, the others are directories under the harness home. A file can
    sit in several (a KB nested in another); every floor then applies. Empty means unknown: withheld."""
    real = Path(path).resolve()
    found = [s for s in SCOPES if s != "project" and real.is_relative_to(scope_dir(s).resolve())]
    return found + (["project"] if real.is_relative_to(repo.resolve()) else [])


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
            if _inside(repo, exp) and exp not in out:
                out.append(exp)
        elif scope in ("company", "cross") and org != "none":
            out.append(scope_dir(scope, org))
        else:
            out.append(scope_dir(scope))
    return [d for d in out if d.exists()]


def all_base_dirs() -> list[str]:
    return [str(scope_dir(s)) for s in SCOPES if s != "project"] + [str(scope_dir("project"))]
