"""Spec-first test skeletons (design: docs/superpowers/specs/2026-12-02-spec-first-tests-design.md).

When a feature enters implementation, the harness writes, for every id its spec declares that no changed test
names yet, a failing skeleton: acceptance tests for `AC-n` (with the ticket's example), boundary and negative
tests for `EDGE-n`, contract and integration tests for `CT-n` (with the stack's tools for the boundary), and
property tests for `PROP-n` / `INV-n` in the stack's property-based library (Hypothesis, fast-check, jqwik,
testing/quick, proptest). One file per kind, in the module of the code the feature changes or cites. A
skeleton fails when run and holds no assertion, so it proves nothing until someone writes it: the gates read
the tests, never the scaffold. Formal properties go to the verify suite named formal instead.
"""
from __future__ import annotations

import os
import re
import textwrap
from collections import Counter
from pathlib import Path
from string import Template

from . import changes, config, declared, testaudit
from . import scaffold_templates as T
from .util import glob_match, repo_files

LANGS = ("python", "ts", "js", "java", "kotlin", "go", "rust")
EXTENSION = {".py": "python", ".ts": "ts", ".tsx": "ts", ".mts": "ts", ".js": "js", ".jsx": "js", ".mjs": "js",
             ".cjs": "js", ".java": "java", ".kt": "kotlin", ".go": "go", ".rs": "rust"}
KIND = {  # kind → (file stem, title, the spec it comes from, how to write it)
    "acceptance": ("acceptance", "Acceptance tests", "acceptance criteria",
                   "call the code as a user of the feature would, with the example's values, and check the "
                   "example's expected result: the harness checks that the test states it"),
    "edges": ("edges", "Boundary and negative tests", "edge cases",
              "give the boundary or invalid input and check the exact result, or the exact error"),
    "contract": ("contract", "Contract and integration tests", "contract",
                 "exercise the real boundary (the service, the database, the queue; no mock of what the contract "
                 "is about) and check what crosses it against the contract or schema"),
    "properties": ("properties", "Property tests", "properties",
                   "replace the failure with the property, checked for the generated inputs, and narrow the "
                   "generators to the real inputs (bounds, sizes, alphabets)"),
}
LIST = re.compile(r"\b(?:lists?|arrays?|items|collections?|sequences?|values|elements|entries|records|prices)\b", re.I)
TEXT = re.compile(r"\b(?:strings?|texts?|names?|currenc(?:y|ies)|codes?|words?|labels?|keys?|emails?)\b", re.I)
NEGATIVE = re.compile(r"\b(?:errors?|raises?|raised|throws?|thrown|reject(?:s|ed)?|invalid|fails?|failed|refuse[sd]?|"
                      r"den(?:y|ies|ied)|forbidden|unauthori[sz]ed|exceptions?|panics?|[45]\d\d)\b", re.I)
HINTS = ((r"round.?trip|decod|deserial|pars|invers", "round trip: decode(encode(x)) == x"),
         (r"idempot", "idempotent: f(f(x)) == f(x)"),
         (r"commut|any order|order does not matter", "order does not matter: f(a, b) == f(b, a)"),
         (r"associat|grouping", "grouping does not matter: f(f(a, b), c) == f(a, f(b, c))"),
         (r"monoton|never decreas|increas", "monotonic: a <= b implies f(a) <= f(b)"),
         (r"\bsum\b|total|conserv|balance|adds? up", "conservation: what goes in equals what comes out"),
         (r"never|always|at most|at least|bound|between|within|range|limit|negative",
          "bounds: the result stays inside its limits"),
         (r"same as|equivalent|reference|matches", "reference: f(x) equals a simple, obviously right version"))
HINT = "for every generated input, the statement holds"
LIBRARY = {"python": ("Hypothesis", "hypothesis", ("pyproject.toml", "setup.cfg", "setup.py", "requirements*.txt",
                                                   "Pipfile", "tox.ini"), "pip install hypothesis"),
           "ts": ("fast-check", "fast-check", ("package.json",), "npm install --save-dev fast-check"),
           "java": ("jqwik", "jqwik", ("pom.xml", "build.gradle", "build.gradle.kts"), "add net.jqwik:jqwik"),
           "go": ("testing/quick", None, ("go.mod",), ""),
           "rust": ("proptest", "proptest", ("Cargo.toml",), "cargo add --dev proptest")}
LIBRARY["js"], LIBRARY["kotlin"] = LIBRARY["ts"], LIBRARY["java"]
OPENAPI = ("**/openapi*.yaml", "**/openapi*.yml", "**/openapi*.json", "**/swagger*.yaml", "**/swagger*.yml",
           "**/swagger*.json")
PACTS = ("**/pacts/*.json", "**/*pact*.json")
MIGRATIONS = ("**/migrations/**", "**/db/changelog/**", "**/*.sql")


class ScaffoldError(ValueError):
    pass


def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9]+", text)


def _pascal(words: list[str]) -> str:
    return "".join(w[:1].upper() + w[1:].lower() for w in words)


def _code_files(repo: Path, cfg: dict, fid: str, since: str) -> list[str]:
    """Production files in a supported language: the ones the feature changed, else the ones its design cites."""
    changed = [p for s, p in changes.changed(repo, since) if s != "D" and Path(p).suffix.lower() in EXTENSION
               and changes.is_production(cfg, p)]
    if changed:
        return changed
    from .claims import BARE, TICKED
    from .feature import feature_dir
    cited = []
    for doc in sorted(feature_dir(repo, fid).glob("*.md")):
        text = doc.read_text(errors="replace")
        cited += [m.group(1) for regex in (TICKED, BARE) for m in regex.finditer(text)]
    return [p for p in dict.fromkeys(cited) if Path(p).suffix.lower() in EXTENSION and (repo / p).is_file()
            and not changes.is_test(cfg, p)]


def _language(cfg: dict, code: list[str]) -> str:
    counts = Counter(EXTENSION[Path(p).suffix.lower()] for p in code)
    if counts:
        return counts.most_common(1)[0][0]
    named = {"python": "python", "typescript": "ts", "javascript": "js", "java": "java", "kotlin": "kotlin",
             "go": "go", "rust": "rust"}
    languages = [str(n) for n in (cfg.get("stack") or {}).get("languages", [])]
    for name in languages:
        if name.lower() in named:
            return named[name.lower()]
    if languages:
        raise ScaffoldError(f"no skeletons for {', '.join(languages)} yet: write the tests yourself, each naming its id "
                            "(AC-n, EDGE-n, CT-n, PROP-n) on or just above the test")
    raise ScaffoldError("cannot tell the feature's language: list it first in [stack] languages "
                        f"({', '.join(named)})")


def _declared_package(repo: Path, rel: str) -> str | None:
    found = re.search(r"^\s*package\s+([\w.]+)", (repo / rel).read_text(errors="replace"), re.M)
    return found.group(1).removesuffix("_test") if found else None


def _place(repo: Path, lang: str, code: list[str]) -> tuple[Path, str]:
    """The module the tests belong to — the nearest folder above the first file in this language holding the
    stack's build manifest (Go: the file's own folder) — and the package to declare (Java, Kotlin, Go)."""
    anchor = next((p for p in code if EXTENSION[Path(p).suffix.lower()] == lang), None)
    if lang == "go":
        folder = Path(anchor).parent if anchor else Path(".")
        sources = [anchor] if anchor else [p.name for p in sorted(repo.glob("*.go"))]
        return folder, next(filter(None, (_declared_package(repo, s) for s in sources)), "main")
    module = next((d for d in (Path(anchor).parents if anchor else ())
                   if any((repo / d / m).is_file() for m in LIBRARY[lang][2] if "*" not in m)), Path("."))
    package = (_declared_package(repo, anchor) if anchor and lang in ("java", "kotlin") else None) or "properties"
    return module, package


def _path(repo: Path, lang: str, kind: str, module: Path, package: str, slug: str, cls: str, n: int) -> str:
    stem, k = KIND[kind][0], ("" if n == 1 else f"_{n}")
    tests = next((d for d in ("tests", "test", "__tests__") if (repo / module / d).is_dir()), "tests")
    jvm = Path("src", "test", lang)
    if kind == "contract":  # an integration suite, when the module has one
        tests = next((f"{d}/integration" for d in ("tests", "test") if (repo / module / d / "integration").is_dir()),
                     tests)
        jvm = next((Path("src", d, lang) for d in ("integrationTest", "it") if (repo / module / "src" / d).is_dir()),
                   jvm)
    jvm = jvm.joinpath(*package.split("."))
    return str(module / {"python": f"{tests}/test_{slug}_{stem}{k}.py", "ts": f"{tests}/{slug}{k}.{stem}.test.ts",
                         "js": f"{tests}/{slug}{k}.{stem}.test.js", "java": str(jvm / f"{cls}Test.java"),
                         "kotlin": str(jvm / f"{cls}Test.kt"), "go": f"{slug}_{stem}{k}_test.go",
                         "rust": f"tests/{slug}_{stem}{k}.rs"}[lang])


def _features_dir(repo: Path, cfg: dict, module: Path) -> str | None:
    """The folder holding most of the module's Cucumber .feature files, when its tests are written that way."""
    prefix = "" if str(module) == "." else f"{module}/"
    found = [str(Path(f).parent) for f in repo_files(repo)
             if f.endswith(".feature") and f.startswith(prefix) and changes.is_test(cfg, f)]
    return Counter(found).most_common(1)[0][0] if found else None


def _contract_hints(repo: Path, lang: str) -> list[str]:
    files = repo_files(repo)
    schema, pact, db = T.CONTRACT_TOOLS[lang]
    hints = []
    spec = next((f for f in files if any(glob_match(f, g) for g in OPENAPI)), None)
    if spec:
        name = " ".join(spec.splitlines())  # the hint is a comment: a line break in the name would end it
        hints.append(f"validate requests and responses against {name} ({schema})")
    if any(glob_match(f, g) for f in files for g in PACTS):
        hints.append(f"verify the provider against the pacts ({pact})")
    if any(glob_match(f, g) for f in files for g in MIGRATIONS):
        hints.append(f"run against a real database with the migrations applied ({db})")
    return hints + ["no mock of what the contract is about: that is the boundary under test"]


def _notes(kind: str, lang: str, ident: str, statement: str, extra: dict) -> list[str]:
    notes = [f"{ident}: {statement}"]
    if kind == "acceptance" and extra["examples"].get(ident):
        notes.append(f"example: {extra['examples'][ident]}")
    elif kind == "edges":
        notes.append(f"negative case, check the error: {T.NEGATIVE[lang]}" if NEGATIVE.search(statement)
                     else "boundary case: check the exact result")
    elif kind == "contract":
        notes += extra["contract"]
    elif kind == "properties":
        notes.append("how: " + next((h for pattern, h in HINTS if re.search(pattern, statement, re.I)), HINT))
        if lang in T.PROPERTY_SHAPE:
            notes.append(Template(T.PROPERTY_SHAPE[lang]).substitute(extra["gen"]))
    return notes


def _scenario(kind: str, ident: str, statement: str, extra: dict) -> str:
    words = [w.lower() for w in _words(statement) if len(w) > 1][:5]
    notes = _notes(kind, "python", ident, statement, extra)
    if kind == "edges" and NEGATIVE.search(statement):
        notes[-1] = "negative case: Then the exact error"
    return Template(T.GHERKIN_TEST).substitute(ident=ident, words=" ".join(words),
                                               notes="".join(f"{T.GHERKIN_NOTES}{n}\n" for n in notes))


def _test(kind: str, lang: str, feature: str, ident: str, statement: str, extra: dict) -> str:
    words = [w.lower() for w in _words(statement) if len(w) > 1][:5]
    shape = 0 if LIST.search(statement) else 1 if TEXT.search(statement) else 2
    gen, param = T.GEN[lang][shape]
    extra = {**extra, "gen": {"gen": gen, "param": param}}
    snake = "_".join([ident.lower().replace("-", "_"), *words])
    plain = kind != "properties"
    prefix = (T.PLAIN_NOTES if plain else T.PROPERTY_NOTES)[lang]
    notes = _notes(kind, lang, ident, statement, extra)
    if lang == "java":  # javac reads \u escapes even in comments
        notes = [n.replace("\\", "\\\\") for n in notes]
    return Template((T.PLAIN_TEST if plain else T.PROPERTY_TEST)[lang]).substitute(
        ident=ident, gen=gen, param=param, words=" ".join(words), snake=snake, feature=feature,
        pascal=_pascal(_words(ident) + words), camel=snake.split("_")[0] + _pascal(snake.split("_")[1:]),
        notes="".join(f"{prefix}{n}\n" for n in notes))


def _header(lang: str, kind: str, fid: str) -> str:
    _, title, source, how = KIND[kind]
    body = textwrap.wrap(f"Written by the harness from the feature's {source} when {fid} entered implementation. "
                         f"Each test fails until someone writes it: {how}.", 108)
    if lang == "python":
        return '"""' + f"{title} for {fid}.\n\n" + "\n".join(body) + '\n"""'
    mark = "#" if lang == "gherkin" else "//"
    return "\n".join(f"{mark} {line}" for line in [f"{title} for {fid}.", *body])


def _library_notes(repo: Path, lang: str, module: Path) -> list[str]:
    name, needle, manifests, install = LIBRARY[lang]
    found = [m for folder in {module, Path(".")} for pattern in manifests for m in (repo / folder).glob(pattern)
             if m.is_file()]
    if needle and not any(needle in m.read_text(errors="replace").lower() for m in found):
        return [f"{name} is not among the project's dependencies: {install}"]
    return []


def _write(repo: Path, path: str, text: str) -> None:
    """Create the file inside the repository: never through a link, never over a file."""
    target = repo / path
    nearest = next(d for d in (target.parent, *target.parent.parents) if d.exists())
    if not nearest.resolve().is_relative_to(repo.resolve()):
        raise ScaffoldError(f"{path} would land outside the repository (a symlinked folder)")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("x") as out:
            out.write(text)
    except OSError as exc:
        raise ScaffoldError(f"cannot write {path}: {exc}") from exc


def _todo(repo: Path, fid: str) -> tuple[dict, dict]:
    """Per kind: the declared ids still without a test that names them, and the ones left out (with why)."""
    todo, skipped = {}, {}
    for kind in KIND:
        found = declared.definitions(repo, fid, kind)
        named = testaudit.tagged(repo, fid, declared.ids_of(kind), asserted=False)
        skipped[kind] = {i: f"already named by a test: {', '.join(named[i])}" for i in found if i in named}
        if kind == "properties":
            skipped[kind] |= {i: "formal: proved by the verify suite named formal" for i, s in found.items()
                              if "(formal)" in s.lower() and i not in skipped[kind]}
        todo[kind] = {i: s for i, s in found.items() if i not in skipped[kind]}
    return todo, skipped


def generate(repo: Path, fid: str) -> list[dict]:
    """Write one file of failing skeletons per kind for the declared ids no changed test names yet. One result
    per kind with ids: {kind, path (None when nothing was left to write), ids, skipped, notes}."""
    todo, skipped = _todo(repo, fid)
    results = [{"kind": k, "path": None, "ids": [], "skipped": skipped[k], "notes": []}
               for k in KIND if skipped[k] and not todo[k]]
    if not any(todo.values()):
        return results
    cfg = config.load(repo)
    code = _code_files(repo, cfg, fid, changes.base(repo, fid))
    lang = _language(cfg, code)
    module, package = _place(repo, lang, code)
    feature, slug = _pascal(_words(fid)), "_".join(_words(fid)).lower() or "feature"
    feature = feature if feature[:1].isalpha() else f"Feature{feature}"
    manifest = repo / module / "package.json"
    runner = 'import { describe, it } from "vitest";\n' if lang in ("ts", "js") and manifest.is_file() \
        and "vitest" in manifest.read_text(errors="replace") else ""
    extra = {"examples": declared.examples(repo, fid),
             "contract": _contract_hints(repo, lang) if todo["contract"] else []}
    features = _features_dir(repo, cfg, module)
    for kind in (k for k in KIND if todo[k]):
        plain, n = kind != "properties", 1
        gherkin = features is not None and kind in ("acceptance", "edges")
        name = (lambda k: f"{feature}{_pascal([KIND[kind][0]])}{'' if k == 1 else k}")
        where = (lambda k: f"{features}/{slug}_{KIND[kind][0]}{'' if k == 1 else f'_{k}'}.feature") if gherkin else \
            (lambda k: _path(repo, lang, kind, module, package, slug, name(k), k))
        while os.path.lexists(repo / where(n)):
            n += 1
        path = where(n)
        if gherkin:
            text = Template(T.GHERKIN_HEAD).substitute(header=_header("gherkin", kind, fid), fid=fid,
                                                       stem=KIND[kind][0])
            text += "".join(_scenario(kind, i, s, extra) for i, s in todo[kind].items())
        else:
            text = Template((T.PLAIN_HEAD if plain else T.PROPERTY_HEAD)[lang]).substitute(
                header=_header(lang, kind, fid), cls=name(n) if lang == "python" else f"{name(n)}Test", pkg=package,
                runner=runner, fid=fid, stem=KIND[kind][0])
            text += "".join(_test(kind, lang, feature, i, s, extra) for i, s in todo[kind].items())
            text += (T.PLAIN_TAIL if plain else T.PROPERTY_TAIL)[lang]
        notes = [] if plain else _library_notes(repo, lang, module)
        if not changes.is_test(cfg, path):
            notes.append(f"{path} does not match [tests] globs: the gates will not read it")
        _write(repo, path, text)
        results.append({"kind": kind, "path": path, "ids": list(todo[kind]), "skipped": skipped[kind],
                        "notes": notes, "lang": lang})
    return results
