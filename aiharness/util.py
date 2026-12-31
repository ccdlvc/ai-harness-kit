"""Small stdlib helpers shared by every module."""
from __future__ import annotations

import datetime as _dt
import functools
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterable

SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")


def slugify(text: str, limit: int = 50, fallback: str = "") -> str:
    """ASCII file-name slug; accents are stripped (cùng → cung), not dropped with the letter."""
    ascii_text = unicodedata.normalize("NFKD", text.replace("đ", "d").replace("Đ", "D"))
    ascii_text = ascii_text.encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")[:limit].strip("-") or fallback


def kit_root() -> Path:
    return Path(__file__).resolve().parent.parent


def harness_home() -> Path:
    return Path(os.environ.get("AHK_HOME", Path.home() / ".ai-harness")).expanduser()


# git for a repository someone else may have made: a subfolder laid out as a bare repository is not taken for one,
# because its config could name commands for git to run (git >= 2.38; older versions ignore the setting)
GIT = ("git", "-c", "safe.bareRepository=explicit", "-c", "core.fsmonitor=false")  # a monitor is a program to run


def isolated_env() -> dict[str, str]:
    """The environment for a Python tool started in the opened repository: it and the Pythons it starts import
    nothing from the current directory."""
    return {**{k: v for k, v in os.environ.items() if k != "PYTHONPATH"}, "PYTHONSAFEPATH": "1"}


def npx_rag(version: str, *flags: str) -> list[str]:
    """The command line of mcp-local-rag. npx prefers a package in `node_modules`, and settings in `.npmrc`, of
    the project it runs in; `--prefix` makes that the harness home, never the opened repository."""
    return ["npx", "--prefix", str(harness_home().absolute() / "rag"), "-y", *flags, f"mcp-local-rag@{version}"]


def load_toml(path: Path) -> dict:
    if not path.is_file():
        return {}
    with path.open("rb") as handle:
        return tomllib.load(handle)


def deep_merge(*layers: dict) -> dict:
    """Merge tables recursively; later layers win; lists are replaced. Inputs are not mutated."""
    result: dict = {}
    for layer in layers:
        for key, value in layer.items():
            if isinstance(value, dict) and isinstance(result.get(key), dict):
                result[key] = deep_merge(result[key], value)
            elif isinstance(value, dict):
                result[key] = deep_merge(value)
            else:
                result[key] = list(value) if isinstance(value, list) else value
    return result


def sha256_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def today() -> _dt.date:
    return _dt.date.today()


def _run_git(repo: Path, args: tuple) -> tuple[int, str]:
    """git's exit code and stdout, decoded as UTF-8 without newline translation: a file in another encoding must
    not crash a gate, and a `\r` in a file name must not turn into a different name."""
    result = subprocess.run([*GIT, "-C", str(repo), *args], capture_output=True, check=False)
    return result.returncode, result.stdout.decode("utf-8", "replace")


def git(repo: Path, *args: str) -> str | None:
    code, out = _run_git(repo, args)
    return out.strip() if code == 0 else None


def git_out(repo: Path, *args: str, codes: tuple = (0,)) -> str | None:
    """git stdout as is (git() strips it, which corrupts patches); None unless the exit code is in `codes`."""
    code, out = _run_git(repo, args)
    return out if code in codes else None


def git_paths(repo: Path, command: str, *args: str) -> list[str] | None:
    """The file names a git command lists, as they are on disk: without -z git quotes and escapes a name that is not
    ASCII or holds a quote, and git() would strip a blank. None when git fails."""
    out = git_out(repo, command, "-z", *args)
    return None if out is None else [name for name in out.split("\0") if name]


def leaves_repo(repo: Path, path: Path) -> bool:
    """`path`, with every symlink on the way followed, is outside the repository, in a git folder or cannot be
    known (a link to itself)."""
    try:
        root, real = repo.resolve(), path.resolve()
        loop = real.is_symlink()
    except (OSError, RuntimeError):  # RuntimeError: a loop, before Python 3.13
        return True
    return loop or not real.is_relative_to(root) or ".git" in map(str.casefold, real.relative_to(root).parts)


def write_new(repo: Path, path: Path, text: str) -> None:
    """Add a document to the repository, never through a symlink out of it."""
    if leaves_repo(repo, path):
        raise ValueError(f"{path} would land outside the repository or in .git (a symlink); replace it with a real "
                         "file or folder")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def unsafe_link(repo: Path, name: str) -> Path | None:
    """The first symlink at or below `repo/name` that leads out of the repository, into a git folder, nowhere or
    to a folder elsewhere (a clone can commit one, and ahk would write through it), or a folder that cannot be
    read."""
    top = repo / name
    todo = [top]
    while todo:
        path = todo.pop()
        try:
            mode = os.lstat(path).st_mode  # Path.is_dir and the like hide a permission error from Python 3.14 on
            if stat.S_ISLNK(mode):
                real = path.resolve()
                # a folder inside `top` is checked on its own; one elsewhere could hold further links
                if leaves_repo(repo, path) or (
                        real.is_dir() and (path == top or not real.is_relative_to(top.resolve()))):
                    return path
            elif stat.S_ISDIR(mode):
                with os.scandir(path) as found:
                    todo += [Path(e.path) for e in found if e.is_symlink() or e.is_dir()]
        except FileNotFoundError:  # another ahk process cleaned it up meanwhile
            continue
        except (OSError, RuntimeError):  # unreadable, so what is in it cannot be known; or a loop (before Python 3.13)
            return path
    return None


class RefusedRepository(ValueError):
    def __init__(self, repo: Path, path: Path):
        super().__init__(f"{path} cannot be read, or is a symlink ahk will not write through (it leads out of the "
                         "repository or to another folder); replace it with a real file or folder")
        self.repo = repo


def repo_root(start: Path) -> Path:
    """The repository around `start`. Commands, hooks and MCP calls all begin here, so this is where one whose
    `.harness` has a symlink that ahk must not write through is refused, before anything is written."""
    top = git(start, "rev-parse", "--show-toplevel")
    repo = Path(top) if top else start.resolve()
    link = unsafe_link(repo, ".harness")
    if link:
        raise RefusedRepository(repo, link)
    return repo


def read_json(path: Path, default: Any = None) -> Any:
    if not path.is_file():
        return default
    return json.loads(path.read_text())


def write_json(path: Path, data: Any) -> None:
    """Atomic write so an interrupted run never leaves a half-written state file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w") as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n")
    os.replace(tmp, path)


def append_jsonl(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        handle.write(json.dumps(obj, ensure_ascii=False, default=str) + "\n")


def read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out = []
    for line in path.read_text().split("\n"):  # not splitlines(): U+2028 inside a JSON string is no line end
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # a torn last line from a crash must not break readers
    return out


def estimate_tokens(text: str) -> int:
    return len(text) // 4


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9_]{3,}", text.lower())}


def jaccard(a: str, b: str) -> float:
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


SUFFIXES = ("ations", "ation", "ments", "ment", "ingly", "ings", "ing", "edly", "ed")


def stem(word: str) -> str:
    """Light English stemming: refunds/refund, rounding/rounded, cancelled/cancellation/cancel fold together.
    Consistent rather than linguistically right; words in other languages pass through."""
    w = word.lower()
    if w.endswith(("ies", "ied")) and len(w) > 4:
        w = w[:-3] + "y"
    else:
        for suffix in SUFFIXES:
            if w.endswith(suffix) and len(w) - len(suffix) >= 3 and not (suffix == "ed" and w.endswith("eed")):
                w = w[: -len(suffix)]
                break
        else:
            if w.endswith(("sses", "xes", "zes", "ches", "shes")) and len(w) > 4:
                w = w[:-2]
            elif w.endswith("s") and not w.endswith(("ss", "us", "is")) and len(w) > 3:
                w = w[:-1]
    if len(w) > 3 and w[-1] == w[-2] and w[-1] not in "aeiouy":  # cancell → cancel, stopp → stop
        w = w[:-1]
    return w


def stem_words(text: str) -> set[str]:
    return {stem(w) for w in re.findall(r"\w{3,}", str(text).lower())}


def overlap(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def similarity(a: str, b: str) -> float:
    """Jaccard over stemmed words (any script). For ranking and de-duplication only: security-relevant
    comparisons (confirmation reuse, precedents) keep exact words (`jaccard`)."""
    return overlap(stem_words(a), stem_words(b))


@functools.lru_cache(maxsize=1024)
def _glob_regex(pattern: str) -> re.Pattern:
    """A '/**/' becomes "any text that ends with a slash": '*' and a look back, so fnmatch keeps the cost linear."""
    import fnmatch
    marked = re.sub(r"(\[!?\]?[^]]*\])|/(?:\*\*/)+", lambda m: m[1] or "/*\0", pattern)  # a [set] stays as it is
    return re.compile(fnmatch.translate(marked).replace("\0", "(?<=/)"))


def glob_match(rel: str, pattern: str) -> bool:
    """Glob where '*' may cross '/', and a '**/', leading or inside, also matches zero folders."""
    rel, pattern = (os.path.normcase(x).replace(os.sep, "/") for x in (rel, pattern))  # Windows, as fnmatch does
    return _glob_regex("/" + pattern).match("/" + rel) is not None


def repo_files(repo: Path, limit: int = 20000) -> list[str]:
    """Tracked + untracked (not ignored) files, falling back to a filesystem walk outside git."""
    names = git_paths(repo, "ls-files", "--cached", "--others", "--exclude-standard")
    if names is not None:
        return names[:limit]
    files = []
    for path in repo.rglob("*"):
        if path.is_file() and ".git" not in path.parts:
            files.append(str(path.relative_to(repo)))
            if len(files) >= limit:
                break
    return files


MAX_HTTP_BYTES = 5 * 2**20


REDIRECT_SAFE_HEADERS = {"accept", "accept-encoding", "content-type", "user-agent"}


@functools.cache
def _opener():
    """Built on first use: importing the kit must not load the network stack (see aiharness/__init__.py)."""
    class _StripAuthOnRedirect(urllib.request.HTTPRedirectHandler):
        """A redirect to another host or scheme keeps no header but the harmless ones: credentials come in many
        names (Authorization, DD-API-KEY, X-…-Token), so allow-list instead of deny-list."""

        def redirect_request(self, req, fp, code, msg, headers, newurl):
            new = super().redirect_request(req, fp, code, msg, headers, newurl)
            old, nxt = urllib.parse.urlparse(req.full_url), urllib.parse.urlparse(newurl)
            if new is not None and (nxt.netloc != old.netloc or nxt.scheme != old.scheme):
                for store in (new.headers, new.unredirected_hdrs):
                    for key in [k for k in store if k.lower() not in REDIRECT_SAFE_HEADERS]:
                        del store[key]
            return new

    return urllib.request.build_opener(_StripAuthOnRedirect)


def http_open(req, timeout: float = 30) -> tuple[bytes, dict]:
    """urlopen with a size cap and credential-stripping redirects."""
    with _opener().open(req, timeout=timeout) as resp:
        data = resp.read(MAX_HTTP_BYTES + 1)
        if len(data) > MAX_HTTP_BYTES:
            raise ValueError(f"response larger than {MAX_HTTP_BYTES} bytes")
        return data, dict(resp.headers)


def credential_host_ok(url: str, allowed_base: str) -> bool:
    """Credentials go only to the configured host, over https (plain http only for localhost)."""
    target, allowed = urllib.parse.urlparse(url), urllib.parse.urlparse(allowed_base or "")
    if not allowed.netloc or target.netloc != allowed.netloc:
        return False
    return target.scheme == "https" or target.hostname in ("127.0.0.1", "localhost")


# the harness's own files are not code: writing evidence, a stage record or a lock must not make evidence stale;
# only the configuration that changes how tests run or what reviews enforce is fingerprinted (HARNESS_INPUTS)
HARNESS_INPUTS = (".harness/harness.toml", ".harness/guardrails", ".harness/policy", ".harness/invariants.md")
# what tools write next to the code, ignored even where a repository forgot to: running the tests is not a change
NOISE = ("**/__pycache__/**", "**/*.pyc", "**/.pytest_cache/**", "**/.mypy_cache/**", "**/.ruff_cache/**",
         "**/.hypothesis/**", "**/node_modules/**", "**/.DS_Store", "**/.coverage", "**/.coverage.*",
         "**/coverage.xml", "**/coverage/**", "**/htmlcov/**", "**/lcov.info", "**/*.lcov", "**/.nyc_output/**",
         "**/junit*.xml", "**/TEST-*.xml", "**/test-results/**", "**/test-reports/**", "**/*.ahk-orig-*",
         "**/.*.ahk-restore")
CODE_PATHS = ["--", ".", ":(exclude).harness", *[f":(exclude,glob){p}" for p in NOISE]]


_told: set[str] = set()


def _same(a: str | Path, b: str | Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _empty(folder: Path) -> bool:
    try:
        return not os.listdir(folder)
    except OSError:  # cannot be read, so what is in it is not known
        return False


def _unknown_tree(repo: Path, error: str) -> str:
    """The answer when git cannot tell what the files hold: never the same twice, so no evidence counts as current.
    Without a repository there is nothing to repair, and it stays the same."""
    folders = (repo.absolute(), *repo.absolute().parents)
    if not any(os.path.lexists(folder / ".git") for folder in folders) and git(repo, "rev-parse", "--git-dir") is None:
        return f"unreadable:{sha256_text(error)}"
    line = next(iter(error.strip().splitlines()), "unknown error")
    if line not in _told:
        _told.add(line)
        print(f"ahk: git cannot read the files of {repo}, so no evidence counts as current: {line}", file=sys.stderr)
    return f"unreadable:{os.urandom(16).hex()}"


def _content_tree(repo: Path, depth: int = 0, files: dict[str, str] | None = None) -> str:
    """The git tree id of the working tree as it is now — tracked and untracked files, not ignored ones, not the
    harness's own state, not tool noise — through a throwaway index: the same content gives the same id
    whether or not it was committed. Submodules and nested repositories add their own content tree."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    top = (git_out(repo, "rev-parse", "--show-toplevel") or "").removesuffix("\n")
    if top and not any(_same(top, folder) for folder in (repo.resolve(), *repo.resolve().parents)):
        return _unknown_tree(repo, f"core.worktree points to {top}")
    with tempfile.TemporaryDirectory() as tmp:
        index = Path(tmp) / "index"
        real = git(repo, "rev-parse", "--path-format=absolute", "--git-path", "index") or \
            str(repo / (git(repo, "rev-parse", "--git-path", "index") or ".git/index"))
        if real and Path(real).is_file():
            shutil.copy2(real, index)  # with its time: git tells by it which files to compare by content
        env["GIT_INDEX_FILE"] = str(index)
        objects = git(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects")
        if objects:  # new blobs and trees go to the throwaway folder; existing ones are read from the repository
            (Path(tmp) / "objects").mkdir()
            env["GIT_OBJECT_DIRECTORY"] = str(Path(tmp) / "objects")
            env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = objects
        # bytes: a file name can hold any of them. Every file counts as it is on disk, so git is told to forget which
        # ones not to look at: outside a sparse checkout, or marked assume-unchanged or skip-worktree.
        run = lambda *args, stdin=None: subprocess.run([*GIT, "-c", "core.sparseCheckout=false", "-C", str(repo), *args],
                                                       env=env, capture_output=True, input=stdin)
        flagged: dict[str, list[bytes]] = {"--no-assume-unchanged": [], "--no-skip-worktree": []}
        for tag, _, name in (line.partition(b" ") for line in run("ls-files", "-v", "-z").stdout.split(b"\0")):
            if tag.islower():
                flagged["--no-assume-unchanged"].append(name)
            if tag.upper() == b"S":
                flagged["--no-skip-worktree"].append(name)
        steps = [run("update-index", option, "-z", "--stdin", stdin=b"\0".join(names))
                 for option, names in flagged.items() if names]
        steps.append(run("add", "-A", "--ignore-errors", *CODE_PATHS))
        # tracked harness state and tool noise leave the tree too: committing them changes no code
        run("rm", "-r", "--cached", "--quiet", "--ignore-unmatch", "--", ".harness",
            *[f":(glob){p}" for p in NOISE])
        tree = run("write-tree")
        # what git could not read is part of the answer, next to what it could
        failed = b"".join(s.stderr for s in (*steps, tree) if s.returncode).decode(errors="replace")
        if tree.returncode or any(s.returncode not in (0, 1) for s in steps):  # 1: single files were left out
            return _unknown_tree(repo, failed)
        nested = [f"unreadable:{sha256_text(failed)}"] if failed else []
        if depth < 2:
            for line in run("ls-files", "-s", "-z").stdout.split(b"\0"):
                meta, _, name = line.partition(b"\t")
                meta, path = meta.decode(), name.decode(errors="replace")
                if files is not None and path:
                    files[path] = meta
                folder = repo / os.fsdecode(name)
                # an empty folder is a submodule not checked out: its commit id is in the tree already
                if meta.startswith("160000") and folder.is_dir() and not _empty(folder):
                    nested.append(f"{path}:{_content_tree(folder, depth + 1)}")
                    if files is not None:
                        files[path] = nested[-1]
        return tree.stdout.decode().strip() + ("\n" + "\n".join(nested) if nested else "")


def worktree_digest(repo: Path) -> str:
    """Fingerprint of the code as it is now (content, not commits) and of the harness configuration that shapes
    test runs and reviews, to tell whether evidence (a verification run, a proof, an approval) is still current."""
    return worktree_state(repo)[0]


def worktree_state(repo: Path) -> tuple[str, dict[str, str]]:
    """worktree_digest() and what it is made of, file by file (path → content id): two of these taken at
    different moments name the files that changed in between."""
    files: dict[str, str] = {}
    tree = _content_tree(repo, files=files)
    inputs = [f"{p.relative_to(repo)}:{sha256_file(p)}" for name in HARNESS_INPUTS
              for p in sorted([repo / name] if (repo / name).is_file() else (repo / name).rglob("*"))
              if p.is_file()]
    files.update(entry.rsplit(":", 1) for entry in inputs)
    return sha256_text(tree + "\n" + "\n".join(inputs))[:16], files


def safe_id(value: str, what: str = "id") -> str:
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        raise ValueError(f"invalid {what}: {value!r} (letters, digits, . _ - only)")
    return value


def plain_name(value: str, what: str) -> str:
    """One file or folder name, in any script: never a path that leads elsewhere."""
    if not isinstance(value, str) or value.casefold() in ("", ".", "..", ".git") or re.search(r"[/\\\0]", value):
        raise ValueError(f"invalid {what}: {value!r} (a name, not a path)")
    return value


def toml_value(value: Any) -> str:
    """A TOML literal for a str, bool, number or list of those (enough for the files the kit writes)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    text = "".join("\ufffd" if 0xD800 <= ord(c) <= 0xDFFF else c for c in str(value))  # TOML: no lone surrogates
    # JSON string escapes are valid TOML basic strings, except that TOML also forbids a raw DEL
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


def in_eval() -> bool:
    """True inside `ahk eval replay`: synthetic runs must not register projects or teach the kit."""
    return bool(os.environ.get("AHK_EVAL"))


def first(items: Iterable, default: Any = None) -> Any:
    return next(iter(items), default)
