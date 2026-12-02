"""Property-test skeletons (design: docs/superpowers/specs/2026-12-02-proof-over-claims-design.md §E6).

`ahk tests scaffold` writes, for each property the feature declares (`- PROP-n:` / `- INV-n:`) that no test
names yet, a test in the stack's property-based library — Hypothesis, fast-check, jqwik, testing/quick,
proptest — with generators guessed from the statement and a hint for its kind (round trip, idempotence,
conservation, bounds…). A skeleton fails when run and holds no assertion, so it proves nothing until someone
writes the property: the gates read the tests, never the scaffold. Formal properties go to the verify suite
named formal instead.
"""
from __future__ import annotations

import os
import re
from collections import Counter
from pathlib import Path
from string import Template

from . import changes, config, properties, testaudit

LANGS = ("python", "ts", "js", "java", "kotlin", "go", "rust")
EXTENSION = {".py": "python", ".ts": "ts", ".tsx": "ts", ".mts": "ts", ".js": "js", ".jsx": "js", ".mjs": "js",
             ".cjs": "js", ".java": "java", ".kt": "kotlin", ".go": "go", ".rs": "rust"}
LIST = re.compile(r"\b(?:lists?|arrays?|items|collections?|sequences?|values|elements|entries|records|prices)\b", re.I)
TEXT = re.compile(r"\b(?:strings?|texts?|names?|currenc(?:y|ies)|codes?|words?|labels?|keys?|emails?)\b", re.I)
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
# per language: generator and parameter for (a list, a text, a number), and where the library is declared
GEN = {
    "python": (("st.lists(st.integers())", "values"), ("st.text()", "value"), ("st.integers()", "value")),
    "ts": (("fc.array(fc.integer())", "values"), ("fc.string()", "value"), ("fc.integer()", "value")),
    "java": (("", "@ForAll List<Integer> values"), ("", "@ForAll String value"), ("", "@ForAll int value")),
    "kotlin": (("", "@ForAll values: List<Int>"), ("", "@ForAll value: String"), ("", "@ForAll value: Int")),
    "go": (("", "values []int"), ("", "value string"), ("", "value int")),
    "rust": (("", "values in proptest::collection::vec(any::<i64>(), 0..50)"), ("", "value in any::<String>()"),
             ("", "value in any::<i64>()")),
}
GEN["js"] = GEN["ts"]
LIBRARY = {"python": ("Hypothesis", "hypothesis", ("pyproject.toml", "setup.cfg", "setup.py", "requirements*.txt",
                                                   "Pipfile", "tox.ini"), "pip install hypothesis"),
           "ts": ("fast-check", "fast-check", ("package.json",), "npm install --save-dev fast-check"),
           "java": ("jqwik", "jqwik", ("pom.xml", "build.gradle", "build.gradle.kts"), "add net.jqwik:jqwik"),
           "go": ("testing/quick", None, (), ""),
           "rust": ("proptest", "proptest", ("Cargo.toml",), "cargo add --dev proptest")}
LIBRARY["js"], LIBRARY["kotlin"] = LIBRARY["ts"], LIBRARY["java"]

HEAD = {
    "python": '''"""Property tests for $fid, scaffolded by `ahk tests scaffold $fid`.

Each test fails until someone writes it: import the code under test, replace the raise with the property
checked for the generated inputs, and narrow the generators to the real inputs (bounds, sizes, alphabets).
"""
import unittest

from hypothesis import given, strategies as st


class $cls(unittest.TestCase):
''',
    "ts": '''// Property tests for $fid, scaffolded by `ahk tests scaffold $fid`.
// Each test fails until someone writes it: import the code under test, replace the throw with
// fc.assert(fc.property(<generators>, (<inputs>) => <the property>)) and narrow the generators to the real inputs.
import fc from "fast-check";
$runner
describe("$fid properties", () => {
''',
    "java": '''package $pkg;

// Property tests for $fid, scaffolded by `ahk tests scaffold $fid`.
// Each property fails until someone writes it: import the code under test, replace the throw with assertions
// on the generated inputs, and narrow the generators (@IntRange, @Size, @StringLength…) to the real inputs.

import java.util.List;

import net.jqwik.api.ForAll;
import net.jqwik.api.Property;

class $cls {
''',
    "kotlin": '''package $pkg

// Property tests for $fid, scaffolded by `ahk tests scaffold $fid`.
// Each property fails until someone writes it: import the code under test, replace the TODO with assertions
// on the generated inputs, and narrow the generators (@IntRange, @Size, @StringLength…) to the real inputs.

import net.jqwik.api.ForAll
import net.jqwik.api.Property

class $cls {
''',
    "go": '''package $pkg

// Property tests for $fid, scaffolded by `ahk tests scaffold $fid`.
// Each test fails until someone writes it: replace the panic with
//   if err := quick.Check(func(<inputs>) bool { return <the property> }, nil); err != nil { t.Error(err) }
// and narrow the inputs to the real ones (testing/quick is in the standard library; pgregory.net/rapid shrinks).

import (
	"testing"
	"testing/quick"
)

var _ = quick.Check
''',
    "rust": '''// Property tests for $fid, scaffolded by `ahk tests scaffold $fid`.
// Each property fails until someone writes it: bring the code under test into scope (use your_crate::…),
// replace the panic with prop_assert!/prop_assert_eq! on the generated inputs, and narrow the strategies.

use proptest::prelude::*;

proptest! {
''',
}
TEST = {
    "python": '''
    @given($gen)
    def test_$snake(self, $param):  # $ident
        # $ident: $statement
        # how: $hint
        raise NotImplementedError("$ident is not written yet")
''',
    "ts": '''
  it("$ident $words", () => {
    // $ident: $statement
    // how: $hint
    // fc.assert(fc.property($gen, ($param) => <the property>));
    throw new Error("$ident is not written yet");
  });
''',
    "java": '''
    @Property
    void $camel($param) { // $ident
        // $ident: $statement
        // how: $hint
        throw new UnsupportedOperationException("$ident is not written yet");
    }
''',
    "kotlin": '''
    @Property
    fun $camel($param) { // $ident
        // $ident: $statement
        // how: $hint
        TODO("$ident is not written yet")
    }
''',
    "go": '''
func Test$feature$pascal(t *testing.T) { // $ident
	// $ident: $statement
	// how: $hint
	// if err := quick.Check(func($param) bool { return <the property> }, nil); err != nil { t.Error(err) }
	panic("$ident is not written yet")
}
''',
    "rust": '''
    #[test]
    fn $snake($param) { // $ident
        // $ident: $statement
        // how: $hint
        // prop_assert!(<the property>);
        panic!("$ident is not written yet");
    }
''',
}
HEAD["js"], TEST["js"] = HEAD["ts"], TEST["ts"]
TAIL = {"python": "", "ts": "});\n", "js": "});\n", "java": "}\n", "kotlin": "}\n", "go": "", "rust": "}\n"}


class ScaffoldError(ValueError):
    pass


def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9]+", text)


def _pascal(words: list[str]) -> str:
    return "".join(w[:1].upper() + w[1:].lower() for w in words)


def _language(repo: Path, cfg: dict, since: str, lang: str | None) -> str:
    if lang:
        if lang not in LANGS:
            raise ScaffoldError(f"unknown language {lang!r}: one of {', '.join(LANGS)}")
        return lang
    counts = Counter(EXTENSION[Path(p).suffix.lower()] for s, p in changes.changed(repo, since)
                     if s != "D" and Path(p).suffix.lower() in EXTENSION and not changes.is_test(cfg, p))
    if counts:
        return counts.most_common(1)[0][0]
    named = {"python": "python", "typescript": "ts", "javascript": "js", "java": "java", "kotlin": "kotlin",
             "go": "go", "rust": "rust"}
    for name in (cfg.get("stack") or {}).get("languages", []):
        if str(name).lower() in named:
            return named[str(name).lower()]
    raise ScaffoldError(f"cannot tell the feature's language: say it with --lang {'|'.join(LANGS)}")


def _declared_package(repo: Path, rel: str) -> str | None:
    found = re.search(r"^\s*package\s+([\w.]+)", (repo / rel).read_text(errors="replace"), re.M)
    return found.group(1).removesuffix("_test") if found else None


def _place(repo: Path, cfg: dict, since: str, lang: str) -> tuple[Path, str]:
    """Where this language's tests belong: the module of the first production file in it the feature changed
    (the nearest folder above holding the stack's build manifest; for Go, the file's own folder), and the
    package to declare (Java, Kotlin, Go)."""
    anchor = next((p for s, p in changes.changed(repo, since) if s != "D" and not changes.is_test(cfg, p)
                   and EXTENSION.get(Path(p).suffix.lower()) == lang), None)
    if lang == "go":
        folder = Path(anchor).parent if anchor else Path(".")
        sources = [anchor] if anchor else [p.name for p in sorted(repo.glob("*.go"))]
        return folder, next(filter(None, (_declared_package(repo, s) for s in sources)), "main")
    module = next((d for d in (Path(anchor).parents if anchor else ())
                   if any((repo / d / m).is_file() for m in LIBRARY[lang][2] if "*" not in m)), Path("."))
    package = (_declared_package(repo, anchor) if anchor and lang in ("java", "kotlin") else None) or "properties"
    return module, package


def _path(repo: Path, lang: str, module: Path, package: str, slug: str, cls: str, n: int) -> str:
    k = "" if n == 1 else f"_{n}"
    tests = next((d for d in ("tests", "test", "__tests__") if (repo / module / d).is_dir()), "tests")
    jvm = Path("src", "test", lang, *package.split("."))
    return str(module / {"python": f"{tests}/test_{slug}_properties{k}.py",
                         "ts": f"{tests}/{slug}{k}.properties.test.ts", "js": f"{tests}/{slug}{k}.properties.test.js",
                         "java": str(jvm / f"{cls}Test.java"), "kotlin": str(jvm / f"{cls}Test.kt"),
                         "go": f"{slug}_properties{k}_test.go", "rust": f"tests/{slug}_properties{k}.rs"}[lang])


def _test(lang: str, feature: str, ident: str, statement: str) -> str:
    words = [w.lower() for w in _words(statement) if len(w) > 1][:5]
    shape = 0 if LIST.search(statement) else 1 if TEXT.search(statement) else 2
    gen, param = GEN[lang][shape]
    hint = next((h for pattern, h in HINTS if re.search(pattern, statement, re.I)), HINT)
    snake = "_".join([ident.lower().replace("-", "_"), *words])
    if lang == "java":  # javac reads \u escapes even in comments
        statement = statement.replace("\\", "\\\\")
    return Template(TEST[lang]).substitute(
        ident=ident, statement=statement, hint=hint, gen=gen, param=param, words=" ".join(words), snake=snake,
        feature=feature, pascal=_pascal(_words(ident) + words),
        camel=snake.split("_")[0] + _pascal(snake.split("_")[1:]))


def _notes(repo: Path, cfg: dict, lang: str, module: Path, path: str) -> list[str]:
    name, needle, manifests, install = LIBRARY[lang]
    notes = []
    declared = [m for folder in {module, Path(".")} for pattern in manifests for m in (repo / folder).glob(pattern)
                if m.is_file()]
    if needle and not any(needle in m.read_text(errors="replace").lower() for m in declared):
        notes.append(f"{name} is not among the project's dependencies: {install}")
    if not changes.is_test(cfg, path):
        notes.append(f"{path} does not match [tests] globs: the gates will not read it")
    return notes


def scaffold(repo: Path, fid: str, lang: str | None = None, dry_run: bool = False) -> dict:
    """Write (unless `dry_run`) one file of failing skeletons for the declared properties no test names yet."""
    cfg = config.load(repo)
    since = changes.base(repo, fid)
    declared = properties.definitions(repo, fid)
    named = testaudit.tagged(repo, fid, properties.IDS, asserted=False)
    skipped = {i: "formal: prove it in the verify suite named formal, in a specification that names it"
               for i, statement in declared.items() if "(formal)" in statement.lower()}
    skipped |= {i: f"already named by a test: {', '.join(named[i])}" for i in declared if i in named and i not in skipped}
    todo = {i: statement for i, statement in declared.items() if i not in skipped}
    result = {"ids": list(todo), "skipped": skipped, "path": None, "lang": None, "library": None, "notes": [],
              "text": ""}
    if not todo:
        return result
    lang = _language(repo, cfg, since, lang)
    module, package = _place(repo, cfg, since, lang)
    base, slug = _pascal(_words(fid)), "_".join(_words(fid)).lower() or "feature"
    base = base if base[:1].isalpha() else f"Feature{base}"
    n = 1
    while os.path.lexists(repo / _path(repo, lang, module, package, slug, f"{base}Properties{'' if n == 1 else n}", n)):
        n += 1
    cls = f"{base}Properties{'' if n == 1 else n}"
    path = _path(repo, lang, module, package, slug, cls, n)
    manifest = repo / module / "package.json"
    runner = 'import { describe, it } from "vitest";\n' if lang in ("ts", "js") and manifest.is_file() \
        and "vitest" in manifest.read_text(errors="replace") else ""
    text = Template(HEAD[lang]).substitute(fid=fid, cls=cls if lang == "python" else f"{cls}Test", pkg=package,
                                           runner=runner)
    text += "".join(_test(lang, base, i, statement) for i, statement in todo.items()) + TAIL[lang]
    result.update(path=path, lang=lang, library=LIBRARY[lang][0], notes=_notes(repo, cfg, lang, module, path),
                  text=text)
    if not dry_run:
        _write(repo, path, text)
    return result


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
