"""Engineering skills from trusted public sources: find, pin, scan, adopt behind a gate, wire into Claude Code
and the layer agents, and keep honest over time. Design: docs/superpowers/specs/2026-12-02-skill-sourcing-design.md

Trust anchors: sources come from trusted configuration only; proposals live in the user's harness home (a
cloned repository cannot ship one); adopt and render scan again whatever a file says; values read from the
repository's lock are validated before they reach git or the filesystem.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path, PurePosixPath

from . import config, events, skillscan
from .judge import ledger
from .skillscan import MARKER
from .util import harness_home, load_toml, now_iso, read_json, sha256_text, similarity, today, toml_value, write_json

REPO_URL = re.compile(r"(https://[\w.-]+/[\w./~%+-]+|/[^\0\n]+)")  # https remotes, or a local path
REF = re.compile(r"\w[\w./-]{0,199}")
NAME = re.compile(r"\w[\w.-]{0,99}")
COMMIT = re.compile(r"[0-9a-f]{40,64}")
DIGEST = re.compile(r"[0-9a-f]{64}")
GIT_CONFIG = ["-c", "core.hooksPath=/dev/null", "-c", "protocol.ext.allow=never", "-c", "filter.lfs.smudge=",
              "-c", "filter.lfs.process=", "-c", "filter.lfs.required=false"]


class SkillError(Exception):
    pass


def _name(value: str) -> str:
    if not isinstance(value, str) or not NAME.fullmatch(value) or value in (".", ".."):
        raise SkillError(f"not a skill name: {value!r}")
    return value


def _rel_path(value: str) -> bool:
    parts = PurePosixPath(str(value)).parts
    return bool(parts) and not str(value).startswith(("-", "/")) and ".." not in parts \
        and bool(re.fullmatch(r"[\w./-]+", str(value)))


def sources(cfg: dict) -> dict:
    """Trusted-only: the kit, an org pack or the user's override may name sources; a project may not."""
    found = (cfg.get("skills") or {}).get("sources") or {}
    return {n: s for n, s in found.items() if isinstance(s, dict) and s.get("enabled", True) is not False}


def _settings(cfg: dict) -> dict:
    return cfg.get("skills") or {}


def _cache(name: str) -> Path:
    return harness_home() / "cache" / "skills" / name


def _git(path: Path | None, *args: str, timeout: int = 300) -> subprocess.CompletedProcess:
    """git with none of the caller's GIT_* environment (a hook's GIT_DIR must not redirect us), no prompts,
    https or local transports only, no hooks and no LFS downloads."""
    keep = ("GIT_SSL_CAINFO", "GIT_SSL_CAPATH")  # corporate CA bundles
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k in keep}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="https:file", GIT_LFS_SKIP_SMUDGE="1")
    cmd = ["git", *GIT_CONFIG, *(["-C", str(path)] if path else []), *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)


def _check(done: subprocess.CompletedProcess, what: str) -> str:
    if done.returncode:
        raise SkillError(f"{what}: {(done.stderr or done.stdout).strip()[-300:]}")
    return done.stdout.strip()


def fetch(name: str, src: dict) -> tuple[Path, str]:
    """Shallow, sparse, clean checkout of a source at its ref, cached; returns (checkout, commit)."""
    repo, ref = str(src.get("repo", "")), str(src.get("ref", "main"))
    paths = [str(p) for p in src.get("paths") or []]
    if not REPO_URL.fullmatch(repo) or not REF.fullmatch(ref) or not NAME.fullmatch(name) \
            or not all(_rel_path(p) for p in paths):
        raise SkillError(f"source {name}: repo must be an https URL or a local path, ref a branch or tag")
    dest = _cache(name)
    if (dest / ".git").is_dir() and _git(dest, "remote", "get-url", "origin").stdout.strip() == repo:
        _check(_git(dest, "fetch", "--quiet", "--depth", "1", "origin", ref), f"fetching {name}")
        _check(_git(dest, "checkout", "--quiet", "--force", "--detach", "FETCH_HEAD"), f"checking out {name}")
    else:
        shutil.rmtree(dest, ignore_errors=True)
        dest.parent.mkdir(parents=True, exist_ok=True)
        _check(_git(None, "clone", "--quiet", "--depth", "1", "--filter=blob:none", "--branch", ref,
                    *(["--sparse"] if paths else []), "--", repo, str(dest)), f"cloning {name}")
    if paths:  # every time: the configured folders may have changed since the cache was made
        _check(_git(dest, "sparse-checkout", "set", "--", *paths), f"limiting {name} to {paths}")
    elif (dest / ".git" / "info" / "sparse-checkout").is_file():
        _git(dest, "sparse-checkout", "disable")
    _check(_git(dest, "clean", "-fdxq"), f"cleaning {name}")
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
    """Every skill folder (one holding a regular SKILL.md file); same-named skills are all listed."""
    found = []
    for base in [root / p for p in paths] if paths else [root]:
        for skill_md in sorted(base.rglob("SKILL.md")) if base.is_dir() else []:
            folder = skill_md.parent
            if not skill_md.is_file() or skill_md.is_symlink() or ".git" in folder.relative_to(root).parts:
                continue
            try:
                meta = _meta(skill_md.read_text(errors="replace"))
            except OSError:
                continue
            name = str(meta.get("name") or folder.name)
            if not NAME.fullmatch(name) or name in (".", ".."):
                continue
            found.append({"name": name, "description": str(meta.get("description", ""))[:400], "folder": folder,
                          "path": folder.relative_to(root).as_posix(),
                          "license": skillscan.license_of(meta.get("license"), folder, root),
                          "declared": meta.get("license")})
    return found


def _mode(executable: bool) -> str:
    return "x" if executable else "-"


def digest(folder: Path) -> str:
    """sha256 over each file's relative path, executable bit and content, in path order (symlinks by target);
    the kit's own marker file is not part of a skill."""
    h = hashlib.sha256()
    files = [p for p in folder.rglob("*")
             if (p.is_file() or p.is_symlink()) and p.relative_to(folder).as_posix() != MARKER]
    for path in sorted(files, key=lambda p: p.relative_to(folder).as_posix()):
        rel = path.relative_to(folder).as_posix()
        data = os.readlink(path).encode() if path.is_symlink() else path.read_bytes()
        executable = not path.is_symlink() and bool(path.stat().st_mode & 0o111)
        h.update(f"{rel}\0{_mode(executable)}\0{hashlib.sha256(data).hexdigest()}\n".encode())
    return h.hexdigest()


# --- lock ---------------------------------------------------------------------------------------------------

def _lock_path(repo: Path) -> Path:
    return repo / ".harness" / "skills.lock"


def _valid(entry: object) -> bool:
    return isinstance(entry, dict) and bool(NAME.fullmatch(str(entry.get("name", "")))) \
        and entry.get("name") not in (".", "..") and bool(COMMIT.fullmatch(str(entry.get("commit", "")))) \
        and _rel_path(str(entry.get("path", ""))) and bool(DIGEST.fullmatch(str(entry.get("digest", ""))))


def _raw_lock(repo: Path) -> list:
    return load_toml(_lock_path(repo)).get("skill", [])


def lock(repo: Path) -> list[dict]:
    """Valid entries only: the lock is committed, so every value is checked before git or a path sees it."""
    return [e for e in _raw_lock(repo) if _valid(e)]


def _write_lock(repo: Path, entries: list[dict]) -> None:
    blocks = ["[[skill]]\n" + "".join(f"{k} = {toml_value(v)}\n" for k, v in e.items()) for e in entries]
    header = "# Adopted skills (ahk skills): pinned commit, content digest, accepted scan findings.\n\n"
    _lock_path(repo).write_text(header + "\n".join(blocks))


def _proposals(repo: Path) -> Path:
    """Outside the repository, in the user's own harness home: a cloned repository cannot ship a proposal."""
    return harness_home() / "proposals" / "skills" / sha256_text(os.path.realpath(repo))[:16]


def _layers(repo: Path, cfg: dict, layers: list[str]) -> list[str]:
    from .init import active_layers
    known = set(active_layers(repo, cfg))
    unknown = [layer for layer in layers if layer not in known]
    if unknown:
        raise SkillError(f"unknown layer(s): {', '.join(unknown)} (layers: {', '.join(sorted(known)) or 'none'})")
    return list(dict.fromkeys(layers))


def _inside(repo: Path, path: Path) -> bool:
    return path.resolve().is_relative_to(repo.resolve())


def _replace_dir(repo: Path, src: Path, dst: Path) -> None:
    """Copy a skill folder to dst inside the repository, never through a symlink."""
    if dst.is_symlink() or not _inside(repo, dst.parent):  # resolve() follows symlinked parents
        raise SkillError(f"{dst} is a symlink or leaves the repository: refusing to write there")
    if dst.exists():
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, symlinks=True)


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
            score = 0.6 * similarity(query, skill["name"]) + 0.4 * similarity(query, f"{skill['name']} "
                                                                                 f"{skill['description']}")
            if score > 0 or query.lower() in skill["name"].lower():
                results.append({"source": name, "name": skill["name"], "path": skill["path"],
                                "description": skill["description"],
                                "license": skill["license"] or skill["declared"] or "unknown",
                                "adopted": skill["name"] in adopted, "score": round(score, 3)})
    results.sort(key=lambda r: (-r["score"], r["source"], r["name"]))
    return {"results": results[:top], "errors": errors}


def _findings(cfg: dict, folder: Path, license_: str | None, declared: str | None = None) -> list[dict]:
    settings = _settings(cfg)
    found = skillscan.scan(folder, int(settings.get("max_files", 200)), int(settings.get("max_bytes", 1_000_000)))
    if license_ not in [str(x) for x in settings.get("licenses", [])]:
        what = f"license {license_ or declared or 'not found'} is not in [skills] licenses"
        found.append({**skillscan._finding("license", skillscan.BLOCK, "SKILL.md"), "why": what})
    return found


def _stage(repo: Path, cfg: dict, source: str, skill: dict, commit: str, layers: list[str]) -> dict:
    """Copy a skill into the user's proposals folder, scan it, and record what was scanned."""
    target = _proposals(repo) / skill["name"]
    shutil.rmtree(target, ignore_errors=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(skill["folder"], target, symlinks=True)  # never follow a link out of the source
    findings = _findings(cfg, target, skill["license"], skill["declared"])
    src = sources(cfg)[source]
    proposal = {"name": skill["name"], "source": source, "repo": src["repo"], "commit": commit,
                "path": skill["path"], "license": skill["license"] or skill["declared"] or "unknown",
                "license_ok": bool(skill["license"]), "digest": digest(target), "layers": layers,
                "findings": findings, "proposed": now_iso()}
    write_json(_proposals(repo) / f"{skill['name']}.json", proposal)
    return proposal


def add(repo: Path, ref: str, layers: list[str] | None = None, offline: bool = False) -> dict:
    """Propose `<source>/<skill>` (or `<source>/<path/to/skill>`) as of the source's current commit, scanned;
    adopting is a separate step."""
    cfg = config.load(repo)
    source, _, wanted = ref.partition("/")
    known = sources(cfg)
    if source not in known or not wanted:
        raise SkillError(f"use <source>/<skill>; sources: {', '.join(known) or 'none'}")
    layers = _layers(repo, cfg, layers or [])
    if offline:
        root = _cache(source)
        commit = _check(_git(root, "rev-parse", "HEAD"), f"reading the cached {source} (fetch it first)")
        if _git(root, "status", "--porcelain").stdout.strip():
            raise SkillError(f"the cached {source} was modified: run without --offline to refresh it")
    else:
        root, commit = fetch(source, known[source])
    found = _skills_in(root, known[source].get("paths") or [])
    matches = [s for s in found if (s["path"] == wanted if "/" in wanted else s["name"] == wanted)]
    if not matches:
        raise SkillError(f"no skill {wanted} in {source}: ahk skills search {wanted} --source {source}")
    if len(matches) > 1:
        raise SkillError(f"{len(matches)} skills in {source} are named {wanted}: "
                         + ", ".join(m["path"] for m in matches) + f" — add one by path: {source}/<path>")
    return _stage(repo, cfg, source, matches[0], commit, layers)


def adopt(repo: Path, name: str, accept: list[str] | None = None) -> Path:
    """The gate. The proposal is a pointer: the folder is scanned again here, and every blocking finding must
    be accepted by id or rule; fatal findings cannot be."""
    name, accept = _name(name), list(accept or [])
    cfg = config.load(repo)
    proposal = read_json(_proposals(repo) / f"{name}.json", None)
    folder = _proposals(repo) / name
    if not isinstance(proposal, dict) or not folder.is_dir() or proposal.get("name") != name:
        raise SkillError(f"no proposal for {name}: ahk skills add <source>/{name}")
    if proposal.get("source") not in sources(cfg) or not COMMIT.fullmatch(str(proposal.get("commit", ""))) \
            or not _rel_path(str(proposal.get("path", ""))):
        raise SkillError(f"the proposal for {name} does not name a configured source and commit: add it again")
    if digest(folder) != proposal.get("digest"):
        raise SkillError(f"{name} changed since it was scanned: run ahk skills add again")
    license_ = proposal.get("license") if proposal.get("license_ok") else None
    findings = _findings(cfg, folder, license_, proposal.get("license"))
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
    _replace_dir(repo, folder, repo / ".harness" / "skills" / name)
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
    return repo / ".harness" / "skills" / name


def retire(repo: Path, name: str, reason: str) -> None:
    name, entries = _name(name), lock(repo)
    if not any(e["name"] == name for e in entries):
        raise SkillError(f"{name} is not adopted")
    if not reason.strip():
        raise SkillError("say why: --reason …")
    rendered = repo / ".claude" / "skills" / name
    for folder, ours in ((repo / ".harness" / "skills" / name, True), (rendered, (rendered / MARKER).is_file())):
        if ours and folder.is_dir() and not folder.is_symlink() and _inside(repo, folder):
            shutil.rmtree(folder)
    _write_lock(repo, [e for e in entries if e["name"] != name])
    ledger.record(repo, feature=None, stage="skills", kind="decision", task=f"retire skill {name}",
                  candidates=["retire", "keep"], human={"choice": "retire", "reason": reason[:300]})
    events.emit(repo, "skill_retired", name=name)


def _upstream_digest(cache: Path, commit: str, path: str) -> str | None:
    """The digest of `path` as the source published it at `commit` (fetched when the cache lacks it)."""
    if not COMMIT.fullmatch(commit) or not _rel_path(path):
        return None
    if _git(cache, "cat-file", "-e", f"{commit}^{{commit}}").returncode:
        if _git(cache, "fetch", "--quiet", "--depth", "1", "origin", commit).returncode:
            return None
    listing = _git(cache, "ls-tree", "-r", "-z", "--full-tree", commit, "--", path).stdout
    prefix = "" if path in ("", ".") else path.rstrip("/") + "/"
    records = []
    for entry in filter(None, listing.split("\0")):
        meta, _, file = entry.partition("\t")
        mode, _, sha = meta.split()
        rel = file[len(prefix):]
        if rel == MARKER:
            continue
        blob = subprocess.run(["git", "-C", str(cache), "cat-file", "blob", sha], capture_output=True,
                              check=True).stdout
        records.append(f"{rel}\0{_mode(mode == '100755')}\0{hashlib.sha256(blob).hexdigest()}\n")
    h = hashlib.sha256()
    for record in sorted(records):
        h.update(record.encode())
    return h.hexdigest()


def verify(repo: Path, upstream: bool = False) -> list[dict]:
    """Problems with adopted skills: invalid lock entries, changes since adoption, findings under today's
    rules that were not accepted, and (upstream) content that is not what the source published."""
    cfg = config.load(repo)
    problems = [{"name": str(e.get("name", "?")) if isinstance(e, dict) else "?",
                 "problem": "invalid lock entry (name, commit, path or digest): fix or retire it"}
                for e in _raw_lock(repo) if not _valid(e)]
    for entry in lock(repo):
        name, folder = entry["name"], repo / ".harness" / "skills" / entry["name"]
        if not folder.is_dir():
            problems.append({"name": name, "problem": "missing from .harness/skills"})
            continue
        if digest(folder) != entry.get("digest"):
            problems.append({"name": name, "problem": "changed since adoption: re-adopt it or restore it"})
        open_ = _unaccepted(cfg, folder, entry)
        if open_:
            problems.append({"name": name, "problem": f"findings not accepted at adoption: {', '.join(open_)}"})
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


def _unaccepted(cfg: dict, folder: Path, entry: dict) -> list[str]:
    """Findings of today's scan the lock does not record as accepted; fatal ones count whatever it says."""
    accepted = set(entry.get("accepted") or [])
    settings = _settings(cfg)
    found = skillscan.scan(folder, int(settings.get("max_files", 200)), int(settings.get("max_bytes", 1_000_000)))
    return [f["id"] for f in found if f["level"] == skillscan.FATAL
            or (f["id"] not in accepted and f["rule"] not in accepted)]


def update(repo: Path, name: str | None = None) -> list[dict]:
    """Stage a new version of each adopted skill whose source changed it; adopting it again is the only way in.
    A source that cannot be reached is reported for that skill and the others still update."""
    cfg = config.load(repo)
    name = _name(name) if name else None
    staged = []
    for entry in lock(repo):
        if name and entry["name"] != name:
            continue
        src = sources(cfg).get(entry.get("source"))
        if not src:
            staged.append({"name": entry["name"], "error": f"source {entry.get('source')} is not configured"})
            continue
        try:
            root, commit = fetch(entry["source"], src)
        except (SkillError, subprocess.SubprocessError, OSError) as exc:
            staged.append({"name": entry["name"], "error": str(exc)})
            continue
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
                 for n in (cfg.get("stack") or {}).get("skills", []) if isinstance(n, str) and NAME.fullmatch(n)]
    return {"adopted": adopted, "suggested": suggested}


# --- wiring (ahk render) ------------------------------------------------------------------------------------

def for_layer(repo: Path, layer: str) -> list[str]:
    """Adopted skills a layer agent should use: those mapped to it, and those mapped to no layer."""
    return [e["name"] for e in lock(repo) if not e.get("layers") or layer in e.get("layers", [])]


def sync(repo: Path, dry_run: bool = False) -> list[tuple[Path, str]]:
    """Copy adopted, intact skills to .claude/skills/ and prune copies the kit made that are no longer adopted.
    Each skill is scanned again: fatal findings, or findings the lock does not record as accepted, keep it out.
    A skill changed since adoption keeps its last good copy; a folder the kit did not make is never touched."""
    cfg = config.load(repo)
    root, out, keep = repo / ".claude" / "skills", [], set()
    if root.is_symlink() or (root.exists() and not _inside(repo, root)) \
            or ((repo / ".claude").exists() and not _inside(repo, repo / ".claude")):
        return [(root, "skipped (.claude/skills is a symlink or leaves the repository)")]
    for entry in lock(repo):
        name = entry["name"]
        src, dst = repo / ".harness" / "skills" / name, root / name
        keep.add(name)
        if not src.is_dir() or src.is_symlink() or not _inside(repo, src):
            out.append((dst, "skipped (missing from .harness/skills: ahk skills retire or adopt it again)"))
        elif digest(src) != entry.get("digest"):
            out.append((dst, "skipped (changed since adoption: ahk skills verify)"))
        elif (open_ := _unaccepted(cfg, src, entry)):
            out.append((dst, f"skipped (findings not accepted: {', '.join(open_[:5])})"))
        elif dst.is_symlink() or (dst.exists() and not (dst / MARKER).is_file()):
            out.append((dst, "kept (not managed by the kit)"))
        elif dst.is_dir() and digest(dst) == entry.get("digest"):
            out.append((dst, "unchanged"))
        else:
            if not dry_run:
                _replace_dir(repo, src, dst)
                (dst / MARKER).write_text("generated by ahk render from .harness/skills; edit there\n")
            out.append((dst, "written"))
    for stale in sorted(root.iterdir()) if root.is_dir() else []:
        if stale.name not in keep and not stale.is_symlink() and (stale / MARKER).is_file():
            if not dry_run:
                shutil.rmtree(stale)
            out.append((stale, "removed (no longer adopted)"))
    return out
