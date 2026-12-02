"""Engineering skills from trusted public sources: find, pin, scan, adopt behind a gate, wire into Claude Code
and the layer agents, and keep honest over time. Design: docs/superpowers/specs/2026-12-02-skill-sourcing-design.md
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

from . import config, events, skillscan
from .judge import ledger
from .util import harness_home, load_toml, now_iso, read_json, similarity, today, toml_value, write_json

MARKER = ".ahk-managed"
REPO_URL = re.compile(r"^(https://[\w.-]+/[\w./~%+-]+|/[^\0\n]+)$")  # https remotes, or a local path
REF = re.compile(r"^\w[\w./-]{0,199}$")
NAME = re.compile(r"^\w[\w.-]{0,99}$")
GIT_ENV = {"GIT_TERMINAL_PROMPT": "0"}  # a missing or private repository fails instead of asking for a password


class SkillError(Exception):
    pass


def sources(cfg: dict) -> dict:
    """Trusted-only: the kit, an org pack or the user's override may name sources; a project may not."""
    found = (cfg.get("skills") or {}).get("sources") or {}
    return {n: s for n, s in found.items() if isinstance(s, dict) and s.get("enabled", True) is not False}


def _settings(cfg: dict) -> dict:
    return cfg.get("skills") or {}


def _cache(name: str) -> Path:
    return harness_home() / "cache" / "skills" / name


def _git(path: Path | None, *args: str, timeout: int = 300) -> subprocess.CompletedProcess:
    cmd = ["git", *(["-C", str(path)] if path else []), *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env={**os.environ, **GIT_ENV})


def _check(done: subprocess.CompletedProcess, what: str) -> str:
    if done.returncode:
        raise SkillError(f"{what}: {(done.stderr or done.stdout).strip()[-300:]}")
    return done.stdout.strip()


def fetch(name: str, src: dict) -> tuple[Path, str]:
    """Shallow, sparse checkout of a source at its ref, cached; returns (checkout, commit)."""
    repo, ref = str(src.get("repo", "")), str(src.get("ref", "main"))
    if not REPO_URL.match(repo) or not REF.match(ref) or not NAME.match(name):
        raise SkillError(f"source {name}: repo must be an https URL or a local path and ref a branch or tag")
    dest, paths = _cache(name), [str(p) for p in src.get("paths") or []]
    if (dest / ".git").is_dir() and _git(dest, "remote", "get-url", "origin").stdout.strip() == repo:
        _check(_git(dest, "fetch", "--quiet", "--depth", "1", "origin", ref), f"fetching {name}")
        _check(_git(dest, "checkout", "--quiet", "--force", "--detach", "FETCH_HEAD"), f"checking out {name}")
    else:
        shutil.rmtree(dest, ignore_errors=True)
        dest.parent.mkdir(parents=True, exist_ok=True)
        _check(_git(None, "clone", "--quiet", "--depth", "1", "--filter=blob:none", "--branch", ref,
                    *(["--sparse"] if paths else []), "--", repo, str(dest)), f"cloning {name}")
        if paths:
            _check(_git(dest, "sparse-checkout", "set", "--", *paths), f"limiting {name} to {paths}")
    return dest, _check(_git(dest, "rev-parse", "HEAD"), f"reading {name}")


def _meta(text: str) -> dict:
    """name, description and license from YAML front matter, folded and continued values included."""
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    meta, key = {}, None
    for line in text[3:end if end != -1 else len(text)].splitlines():
        match = re.match(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$", line)
        if match and not line[:1].isspace():
            key, value = match.group(1), match.group(2).strip()
            meta[key] = "" if value in (">", "|", ">-", "|-", ">+", "|+") else value.strip("'\"")
        elif key and line[:1].isspace():
            meta[key] = f"{meta[key]} {line.strip()}".strip()
    return meta


def _skills_in(root: Path, paths: list[str]) -> list[dict]:
    found, seen = [], set()
    for base in [root / p for p in paths] if paths else [root]:
        for skill_md in sorted(base.rglob("SKILL.md")) if base.is_dir() else []:
            folder = skill_md.parent
            if ".git" in folder.relative_to(root).parts or skill_md.is_symlink():
                continue
            meta = _meta(skill_md.read_text(errors="replace"))
            name = str(meta.get("name") or folder.name)
            if not NAME.match(name) or name in seen:
                continue
            seen.add(name)
            found.append({"name": name, "description": str(meta.get("description", ""))[:400], "folder": folder,
                          "path": folder.relative_to(root).as_posix(),
                          "license": skillscan.license_of(meta.get("license"), folder, root),
                          "declared": meta.get("license")})
    return found


def digest(folder: Path) -> str:
    """sha256 over the sorted relative paths and contents of every file (symlinks by their target text)."""
    h = hashlib.sha256()
    files = [p for p in folder.rglob("*") if p.is_file() or p.is_symlink()]
    for path in sorted(files, key=lambda p: p.relative_to(folder).as_posix()):  # same order as the upstream check
        rel = path.relative_to(folder).as_posix()
        if rel == MARKER:
            continue
        data = os.readlink(path).encode() if path.is_symlink() else path.read_bytes()
        h.update(f"{rel}\0{hashlib.sha256(data).hexdigest()}\n".encode())
    return h.hexdigest()


# --- lock ---------------------------------------------------------------------------------------------------

def _lock_path(repo: Path) -> Path:
    return repo / ".harness" / "skills.lock"


def lock(repo: Path) -> list[dict]:
    entries = load_toml(_lock_path(repo)).get("skill", [])
    return [e for e in entries if isinstance(e, dict) and NAME.match(str(e.get("name", "")))]


def _write_lock(repo: Path, entries: list[dict]) -> None:
    blocks = ["[[skill]]\n" + "".join(f"{k} = {toml_value(v)}\n" for k, v in e.items()) for e in entries]
    header = "# Adopted skills (ahk skills): pinned commit, content digest, accepted scan findings.\n\n"
    _lock_path(repo).write_text(header + "\n".join(blocks))


def _proposals(repo: Path) -> Path:
    return repo / ".harness" / "proposals" / "skills"


def _layers(repo: Path, cfg: dict, layers: list[str]) -> list[str]:
    from .init import active_layers
    known = set(active_layers(repo, cfg))
    unknown = [layer for layer in layers if layer not in known]
    if unknown:
        raise SkillError(f"unknown layer(s): {', '.join(unknown)} (layers: {', '.join(sorted(known)) or 'none'})")
    return list(dict.fromkeys(layers))


# --- commands -----------------------------------------------------------------------------------------------

def search(repo: Path, query: str, source: str | None = None, offline: bool = False, top: int = 10) -> dict:
    cfg = config.load(repo)
    known = sources(cfg)
    if source and source not in known:
        raise SkillError(f"unknown source {source}; sources: {', '.join(known) or 'none'}")
    adopted = {e["name"] for e in lock(repo)}
    results, errors = [], {}
    for name, src in known.items():
        if source and name != source:
            continue
        root = _cache(name)
        if not offline:
            try:
                root, _ = fetch(name, src)
            except (SkillError, subprocess.TimeoutExpired, OSError) as exc:
                errors[name] = str(exc)
        for skill in _skills_in(root, src.get("paths") or []) if root.is_dir() else []:
            score = similarity(query, f"{skill['name']} {skill['name']} {skill['description']}")
            if score > 0 or query.lower() in skill["name"].lower():
                results.append({"source": name, "name": skill["name"], "description": skill["description"],
                                "license": skill["license"] or skill["declared"] or "unknown",
                                "adopted": skill["name"] in adopted, "score": round(score, 3)})
    results.sort(key=lambda r: (-r["score"], r["source"], r["name"]))
    return {"results": results[:top], "errors": errors}


def _stage(repo: Path, cfg: dict, source: str, skill: dict, commit: str, layers: list[str]) -> dict:
    """Copy a skill into the proposals folder, scan it, and record what was scanned."""
    settings = _settings(cfg)
    target = _proposals(repo) / skill["name"]
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(skill["folder"], target, symlinks=True)  # never follow a link out of the source
    findings = skillscan.scan(target, int(settings.get("max_files", 200)), int(settings.get("max_bytes", 1_000_000)))
    allowed = [str(x) for x in settings.get("licenses", [])]
    if skill["license"] not in allowed:
        what = f"license {skill['license'] or skill['declared'] or 'not found'} is not in [skills] licenses"
        findings.append({**skillscan._finding("license", skillscan.BLOCK, "SKILL.md"), "why": what})
    src = sources(cfg)[source]
    proposal = {"name": skill["name"], "source": source, "repo": src["repo"], "commit": commit,
                "path": skill["path"], "license": skill["license"] or skill["declared"] or "unknown",
                "digest": digest(target), "layers": layers, "findings": findings, "proposed": now_iso()}
    write_json(_proposals(repo) / f"{skill['name']}.json", proposal)
    return proposal


def add(repo: Path, ref: str, layers: list[str] | None = None, offline: bool = False) -> dict:
    """Propose `<source>/<skill>` as of the source's current commit, scanned; adopting is a separate step."""
    cfg = config.load(repo)
    source, _, name = ref.partition("/")
    known = sources(cfg)
    if source not in known or not name:
        raise SkillError(f"use <source>/<skill>; sources: {', '.join(known) or 'none'}")
    layers = _layers(repo, cfg, layers or [])
    root, commit = (_cache(source), None) if offline else fetch(source, known[source])
    if commit is None:
        commit = _check(_git(root, "rev-parse", "HEAD"), f"reading the cached {source} (fetch it first)")
    skill = next((s for s in _skills_in(root, known[source].get("paths") or []) if s["name"] == name), None)
    if not skill:
        raise SkillError(f"no skill {name} in {source}: ahk skills search {name} --source {source}")
    return _stage(repo, cfg, source, skill, commit, layers)


def adopt(repo: Path, name: str, accept: list[str] | None = None) -> Path:
    """The gate: no fatal finding, every blocking finding accepted by id or rule, content as scanned."""
    accept = list(accept or [])
    proposal = read_json(_proposals(repo) / f"{name}.json", None)
    folder = _proposals(repo) / name
    if not isinstance(proposal, dict) or not folder.is_dir():
        raise SkillError(f"no proposal for {name}: ahk skills add <source>/{name}")
    if digest(folder) != proposal["digest"]:
        raise SkillError(f"{name} changed since it was scanned: run ahk skills add again")
    findings = proposal.get("findings", [])
    fatal = [f for f in findings if f["level"] == skillscan.FATAL]
    if fatal:
        raise SkillError(f"{name} cannot be adopted: " + "; ".join(f"{f['id']} ({f['why']})" for f in fatal))
    unknown = [a for a in accept if a not in {f["id"] for f in findings} | {f["rule"] for f in findings}]
    if unknown:
        raise SkillError(f"--accept names no finding of {name}: {', '.join(unknown)}")
    open_ = [f for f in findings if f["id"] not in accept and f["rule"] not in accept]
    if open_:
        lines = "\n".join(f"  {f['id']}: {f['why']}" + (f" — {f['excerpt']}" if f.get("excerpt") else "")
                          for f in open_)
        raise SkillError(f"{name} has findings to review; accept each with --accept <id> or --accept <rule>:\n{lines}")
    accepted = [f["id"] for f in findings]
    target = repo / ".harness" / "skills" / name
    shutil.rmtree(target, ignore_errors=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(folder, target, symlinks=True)
    entry = {"name": name, "source": proposal["source"], "repo": proposal["repo"], "commit": proposal["commit"],
             "path": proposal["path"], "license": proposal["license"], "digest": proposal["digest"],
             "layers": proposal.get("layers", []), "accepted": accepted, "adopted": str(today())}
    _write_lock(repo, [e for e in lock(repo) if e["name"] != name] + [entry])
    ledger.record(repo, feature=None, stage="skills", kind="decision",
                  task=f"adopt skill {proposal['source']}/{name}@{proposal['commit'][:12]}",
                  candidates=["adopt", "reject"], human={"choice": "adopt", "accepted": accepted,
                                                         "license": proposal["license"]})
    events.emit(repo, "skill_adopted", name=name, source=proposal["source"], commit=proposal["commit"])
    shutil.rmtree(folder, ignore_errors=True)
    (_proposals(repo) / f"{name}.json").unlink(missing_ok=True)
    return target


def retire(repo: Path, name: str, reason: str) -> None:
    entries = lock(repo)
    if not any(e["name"] == name for e in entries):
        raise SkillError(f"{name} is not adopted")
    if not reason.strip():
        raise SkillError("say why: --reason …")
    shutil.rmtree(repo / ".harness" / "skills" / name, ignore_errors=True)
    rendered = repo / ".claude" / "skills" / name
    if (rendered / MARKER).is_file():
        shutil.rmtree(rendered, ignore_errors=True)
    _write_lock(repo, [e for e in entries if e["name"] != name])
    ledger.record(repo, feature=None, stage="skills", kind="decision", task=f"retire skill {name}",
                  candidates=["retire", "keep"], human={"choice": "retire", "reason": reason[:300]})
    events.emit(repo, "skill_retired", name=name)


def _upstream_digest(cache: Path, commit: str, path: str) -> str | None:
    """The digest of `path` as the source published it at `commit` (fetched when the cache lacks it)."""
    if _git(cache, "cat-file", "-e", f"{commit}^{{commit}}").returncode:
        if _git(cache, "fetch", "--quiet", "--depth", "1", "origin", commit).returncode:
            return None
    listing = _git(cache, "ls-tree", "-r", "-z", "--full-tree", commit, "--", path).stdout
    h = hashlib.sha256()
    for entry in sorted(filter(None, listing.split("\0")), key=lambda e: e.split("\t", 1)[1]):
        meta, _, file = entry.partition("\t")
        blob = subprocess.run(["git", "-C", str(cache), "cat-file", "blob", meta.split()[2]],
                              capture_output=True, check=True).stdout
        rel = file[len(path) + 1:] if path else file
        h.update(f"{rel}\0{hashlib.sha256(blob).hexdigest()}\n".encode())
    return h.hexdigest()


def verify(repo: Path, upstream: bool = False) -> list[dict]:
    """Problems with adopted skills: changed since adoption, new findings under today's rules, and (upstream)
    content that is not what the source published at the pinned commit."""
    cfg = config.load(repo)
    problems = []
    for entry in lock(repo):
        name, folder = entry["name"], repo / ".harness" / "skills" / entry["name"]
        if not folder.is_dir():
            problems.append({"name": name, "problem": "missing from .harness/skills"})
            continue
        if digest(folder) != entry.get("digest"):
            problems.append({"name": name, "problem": "changed since adoption: re-adopt it or restore it"})
        accepted = set(entry.get("accepted", []))
        fresh = [f["id"] for f in skillscan.scan(folder) if f["id"] not in accepted and f["rule"] not in accepted]
        if fresh:
            problems.append({"name": name, "problem": f"findings not accepted at adoption: {', '.join(fresh)}"})
        if upstream:
            src = sources(cfg).get(entry.get("source"))
            if not src:
                problems.append({"name": name, "problem": f"source {entry.get('source')} is no longer configured"})
                continue
            try:
                cache, _ = fetch(entry["source"], src)
                published = _upstream_digest(cache, entry["commit"], entry["path"])
            except (SkillError, subprocess.SubprocessError, OSError) as exc:
                problems.append({"name": name, "problem": f"could not reach the source: {exc}"})
                continue
            if published != entry.get("digest"):
                problems.append({"name": name, "problem": f"not what the source published at {entry['commit'][:12]}"})
    return problems


def update(repo: Path, name: str | None = None) -> list[dict]:
    """Stage a new version of each adopted skill whose source changed it; adopting it again is the only way in."""
    cfg = config.load(repo)
    staged = []
    for entry in lock(repo):
        if name and entry["name"] != name:
            continue
        src = sources(cfg).get(entry.get("source"))
        if not src:
            continue
        root, commit = fetch(entry["source"], src)
        if commit == entry.get("commit"):
            continue
        skill = next((s for s in _skills_in(root, src.get("paths") or []) if s["path"] == entry.get("path")), None)
        if skill and digest(skill["folder"]) != entry.get("digest"):
            staged.append(_stage(repo, cfg, entry["source"], skill, commit, entry.get("layers", [])))
    return staged


def _installed(name: str) -> bool:
    home = Path.home() / ".claude"
    return (home / "skills" / name / "SKILL.md").is_file() or \
        any(home.glob(f"plugins/cache/*/*/*/skills/{name}/SKILL.md"))


def status(repo: Path) -> dict:
    cfg = config.load(repo)
    entries = lock(repo)
    adopted = [{"name": e["name"], "source": e.get("source"), "commit": str(e.get("commit", ""))[:12],
                "layers": e.get("layers") or ["all"], "license": e.get("license"),
                "intact": (repo / ".harness" / "skills" / e["name"]).is_dir()
                and digest(repo / ".harness" / "skills" / e["name"]) == e.get("digest")} for e in entries]
    names = {e["name"] for e in entries}
    cached = {s["name"]: name for name, src in sources(cfg).items() if _cache(name).is_dir()
              for s in _skills_in(_cache(name), src.get("paths") or [])}
    suggested = [{"name": n, "state": "adopted" if n in names else "installed on this machine" if _installed(n)
                  else f"adoptable: ahk skills add {cached[n]}/{n}" if n in cached
                  else f"not in cached sources: ahk skills search {n}"}
                 for n in (cfg.get("stack") or {}).get("skills", [])]
    return {"adopted": adopted, "suggested": suggested}


# --- wiring (ahk render) ------------------------------------------------------------------------------------

def for_layer(repo: Path, layer: str) -> list[str]:
    """Adopted skills a layer agent should use: those mapped to it, and those mapped to no layer."""
    return [e["name"] for e in lock(repo) if not e.get("layers") or layer in e.get("layers", [])]


def sync(repo: Path, dry_run: bool = False) -> list[tuple[Path, str]]:
    """Copy adopted, intact skills to .claude/skills/ and prune copies the kit made that are no longer adopted.
    A skill changed since adoption keeps its last good copy; a skill the kit did not make is never touched."""
    root, out, keep = repo / ".claude" / "skills", [], set()
    for entry in lock(repo):
        name = entry["name"]
        src, dst = repo / ".harness" / "skills" / name, root / name
        keep.add(name)
        if not src.is_dir():
            out.append((dst, "skipped (missing from .harness/skills: ahk skills retire or adopt it again)"))
        elif digest(src) != entry.get("digest"):
            out.append((dst, "skipped (changed since adoption: ahk skills verify)"))
        elif dst.exists() and not (dst / MARKER).is_file():
            out.append((dst, "kept (not managed by the kit)"))
        elif dst.is_dir() and digest(dst) == entry.get("digest"):
            out.append((dst, "unchanged"))
        else:
            if not dry_run:
                shutil.rmtree(dst, ignore_errors=True)
                shutil.copytree(src, dst, symlinks=True)
                (dst / MARKER).write_text("generated by ahk render from .harness/skills; edit there\n")
            out.append((dst, "written"))
    for stale in sorted(root.iterdir()) if root.is_dir() else []:
        if stale.name not in keep and (stale / MARKER).is_file():
            if not dry_run:
                shutil.rmtree(stale, ignore_errors=True)
            out.append((stale, "removed (no longer adopted)"))
    return out
