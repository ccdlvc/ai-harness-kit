"""`ahk tests scaffold`: a failing property-test skeleton for each declared property no test names yet."""
import io
import os
import subprocess
import sys
from contextlib import redirect_stdout

from helpers import KIT
from test_properties import PropertiesCase
from aiharness import cli, properties, scaffold, testaudit

SHIMS = KIT / "tests" / "shims"  # a tiny stand-in for Hypothesis (the kit's tests have no dependencies)


class ScaffoldCase(PropertiesCase):
    def run_unit(self):
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(SHIMS), str(KIT / "tests"), str(self.repo)])}
        return subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
                              cwd=self.repo, env=env, capture_output=True, text=True)


class PythonScaffoldTest(ScaffoldCase):
    def test_a_skeleton_per_property_that_fails_until_written(self):
        self.declare("- PROP-1: add(a, b) == add(b, a) for all integers",
                     "- PROP-2: adding zero changes nothing",
                     "- INV-1: the ledger never goes negative (formal)")
        result = scaffold.scaffold(self.repo, "F1")
        self.assertEqual(result["path"], "tests/test_f1_properties.py")
        self.assertEqual(result["ids"], ["PROP-1", "PROP-2"])
        self.assertIn("INV-1", result["skipped"])
        text = (self.repo / result["path"]).read_text()
        compile(text, result["path"], "exec")
        for expected in ("from hypothesis import given", "@given(", "# PROP-1", "# PROP-2",
                         'raise NotImplementedError("PROP-1 is not written yet")'):
            self.assertIn(expected, text)
        self.assertNotIn("INV-1", text)
        done = self.run_unit()
        self.assertNotEqual(done.returncode, 0, done.stderr)
        self.assertIn("PROP-1 is not written yet", done.stderr)
        ok, why = properties.check(self.repo, "F1")                          # a skeleton proves nothing
        self.assertFalse(ok)
        self.assertIn("checks nothing yet", why)
        self.assertIn("no-assertion", {f["rule"] for f in testaudit.audit(self.repo, "F1")})

    def test_written_properties_pass_and_a_rerun_adds_only_new_ids(self):
        self.declare("- PROP-1: add(a, b) == add(b, a) for all integers")
        path = self.repo / scaffold.scaffold(self.repo, "F1")["path"]
        path.write_text(path.read_text().replace(
            'raise NotImplementedError("PROP-1 is not written yet")', "self.assertEqual(add(a, a), a + a)")
            .replace("import unittest\n", "import unittest\n\nfrom calc import add\n")
            .replace("(self, value)", "(self, a)"))
        done = self.run_unit()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(properties.check(self.repo, "F1")[0], properties.check(self.repo, "F1")[1])
        again = scaffold.scaffold(self.repo, "F1")
        self.assertEqual((again["ids"], again["path"]), ([], None))
        self.declare("- PROP-1: add(a, b) == add(b, a) for all integers", "- PROP-2: add(a, 0) == a")
        more = scaffold.scaffold(self.repo, "F1")
        self.assertEqual((more["ids"], more["path"]), (["PROP-2"], "tests/test_f1_properties_2.py"))
        self.assertIn("class F1Properties2(", (self.repo / more["path"]).read_text())

    def test_dry_run_writes_nothing_and_no_properties_means_nothing_to_do(self):
        self.assertEqual(scaffold.scaffold(self.repo, "F1")["ids"], [])
        self.declare("- PROP-1: add(a, b) == add(b, a) for all integers")
        result = scaffold.scaffold(self.repo, "F1", dry_run=True)
        self.assertIn("@given(", result["text"])
        self.assertFalse((self.repo / result["path"]).exists())

    def test_it_never_writes_outside_the_repository(self):
        self.declare("- PROP-1: add(a, b) == add(b, a) for all integers")
        outside = self.tmp / "outside"
        outside.mkdir()
        (self.repo / "tests").rename(self.repo / "tests-real")
        (self.repo / "tests").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(scaffold.ScaffoldError):
            scaffold.scaffold(self.repo, "F1")
        self.assertEqual(list(outside.iterdir()), [])
        (self.repo / "tests").unlink()
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "test_f1_properties.py").symlink_to(outside / "planted.py")   # dangling link
        result = scaffold.scaffold(self.repo, "F1")
        self.assertEqual(result["path"], "tests/test_f1_properties_2.py")
        self.assertFalse((outside / "planted.py").exists())

    def test_the_cli_writes_and_reports(self):
        self.declare("- PROP-1: add(a, b) == add(b, a) for all integers")
        cwd = os.getcwd()
        os.chdir(self.repo)
        try:
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(["tests", "scaffold", "F1"]), 0, out.getvalue())
        finally:
            os.chdir(cwd)
        self.assertIn("tests/test_f1_properties.py", out.getvalue())
        self.assertIn("PROP-1", out.getvalue())
        self.assertIn("hypothesis", out.getvalue())                         # not in the project's dependencies


class LanguagesTest(ScaffoldCase):
    WRITTEN = {
        "ts": "fc.assert(fc.property(fc.array(fc.integer()), (values) => values.length >= 0));",
        "js": "fc.assert(fc.property(fc.array(fc.integer()), (values) => values.length >= 0));",
        "java": "assertTrue(values.size() >= 0);",
        "kotlin": "assertTrue(values.size >= 0)",
        "go": "if err := quick.Check(func(values []int) bool { return len(values) >= 0 }, nil); err != nil { t.Error(err) }",
        "rust": "prop_assert!(values.len() >= 0);",
    }
    EXPECT = {
        "ts": ("tests/f1.properties.test.ts", 'import fc from "fast-check";', 'throw new Error("PROP-1 is not written yet");'),
        "js": ("tests/f1.properties.test.js", 'import fc from "fast-check";', 'throw new Error("PROP-1 is not written yet");'),
        "java": ("src/test/java/properties/F1PropertiesTest.java", "import net.jqwik.api.Property;",
                 'throw new UnsupportedOperationException("PROP-1 is not written yet");'),
        "kotlin": ("src/test/kotlin/properties/F1PropertiesTest.kt", "import net.jqwik.api.Property",
                   'TODO("PROP-1 is not written yet")'),
        "go": ("f1_properties_test.go", '"testing/quick"', 'panic("PROP-1 is not written yet")'),
        "rust": ("tests/f1_properties.rs", "use proptest::prelude::*;", 'panic!("PROP-1 is not written yet");'),
    }

    def test_each_stack_gets_its_library_and_a_skeleton_that_counts_for_nothing(self):
        self.declare("- PROP-1: the total of the prices list equals their sum")
        for lang, (path, library, failing) in self.EXPECT.items():
            with self.subTest(lang=lang):
                result = scaffold.scaffold(self.repo, "F1", lang=lang)
                self.assertEqual(result["path"], path)
                text = (self.repo / path).read_text()
                self.assertIn(library, text)
                self.assertIn(failing, text)
                self.assertIn("PROP-1", text)
                self.assertNotIn("PROP-1", testaudit.tagged(self.repo, "F1", properties.IDS))   # checks nothing
                (self.repo / path).write_text(text.replace(failing, self.WRITTEN[lang]))         # written now
                self.assertIn("PROP-1", testaudit.tagged(self.repo, "F1", properties.IDS, need=properties.PBT))
                (self.repo / path).unlink()

    def test_the_language_comes_from_the_changed_code_then_the_stack(self):
        self.declare("- PROP-1: add(a, b) == add(b, a) for all integers")
        self.assertEqual(scaffold.scaffold(self.repo, "F1", dry_run=True)["lang"], "python")   # calc.py changed
        (self.repo / "calc.py").write_text("def add(a, b):\n    raise NotImplementedError\n")
        cfg = self.repo / ".harness" / "harness.toml"
        cfg.write_text(cfg.read_text() + '[stack]\nlanguages = ["Markdown", "Go"]\n')
        self.assertEqual(scaffold.scaffold(self.repo, "F1", dry_run=True)["lang"], "go")
        cfg.write_text(cfg.read_text().replace('"Markdown", "Go"', '"Markdown"'))
        with self.assertRaises(scaffold.ScaffoldError):
            scaffold.scaffold(self.repo, "F1", dry_run=True)
        with self.assertRaises(scaffold.ScaffoldError):
            scaffold.scaffold(self.repo, "F1", lang="cobol", dry_run=True)

    def test_hints_never_hold_a_property_that_is_always_true(self):
        self.declare("- PROP-1: the total of the prices list equals their sum")
        for lang in ("ts", "go", "rust"):
            text = scaffold.scaffold(self.repo, "F1", lang=lang, dry_run=True)["text"]
            self.assertIn("<the property>", text)
            self.assertNotRegex(text, r"=>\s*true|return true")

    def test_skeletons_land_in_the_module_and_package_of_the_changed_code(self):
        self.declare("- PROP-1: add(a, b) == add(b, a) for all integers")
        (self.repo / "calc.py").write_text("def add(a, b):\n    raise NotImplementedError\n")   # back to the base
        self.write("services/api/build.gradle.kts", "plugins { kotlin(\"jvm\") }\n")
        self.write("services/api/src/main/kotlin/com/example/calc/Calc.kt", "package com.example.calc\n\nfun add(a: Int, b: Int) = a + b\n")
        self.write("services/legacy/pom.xml", "<project/>\n")
        self.write("services/legacy/src/main/java/com/example/old/Old.java", "package com.example.old;\n\nclass Old {}\n")
        self.write("crates/calc/Cargo.toml", "[package]\nname = \"calc\"\n")
        self.write("crates/calc/src/lib.rs", "pub fn add(a: i64, b: i64) -> i64 { a + b }\n")
        self.write("services/py/pyproject.toml", "[project]\nname = \"py\"\n")
        self.write("services/py/src/py/calc.py", "def add(a, b):\n    return a + b\n")
        self.write("web/package.json", '{"devDependencies": {"vitest": "1", "fast-check": "3"}}\n')
        self.write("web/src/calc.ts", "export const add = (a: number, b: number) => a + b;\n")
        expect = {"kotlin": ("services/api/src/test/kotlin/com/example/calc/F1PropertiesTest.kt", "package com.example.calc\n"),
                  "java": ("services/legacy/src/test/java/com/example/old/F1PropertiesTest.java", "package com.example.old;\n"),
                  "rust": ("crates/calc/tests/f1_properties.rs", "// Property tests for F1"),
                  "python": ("services/py/tests/test_f1_properties.py", '"""Property tests for F1'),
                  "ts": ("web/tests/f1.properties.test.ts", "// Property tests for F1")}
        for lang, (path, start) in expect.items():
            with self.subTest(lang=lang):
                result = scaffold.scaffold(self.repo, "F1", lang=lang, dry_run=True)
                self.assertEqual(result["path"], path)
                self.assertTrue(result["text"].startswith(start), result["text"][:80])
        result = scaffold.scaffold(self.repo, "F1", lang="ts", dry_run=True)
        self.assertIn('import { describe, it } from "vitest";', result["text"])
        self.assertEqual(result["notes"], [])                                # fast-check is in web/package.json

    def test_statements_cannot_break_the_build_and_go_names_carry_the_feature(self):
        self.declare("- PROP-1: paths like C:\\users\\x keep their drive letter")
        self.assertIn("C:\\\\users", scaffold.scaffold(self.repo, "F1", lang="java", dry_run=True)["text"])
        self.assertIn("func TestF1Prop1Paths", scaffold.scaffold(self.repo, "F1", lang="go", dry_run=True)["text"])

    def test_a_dangling_tests_link_is_reported_not_a_traceback(self):
        self.declare("- PROP-1: add(a, b) == add(b, a) for all integers")
        (self.repo / "tests").rename(self.repo / "tests-real")
        (self.repo / "tests").symlink_to(self.tmp / "missing")
        with self.assertRaises(scaffold.ScaffoldError):
            scaffold.scaffold(self.repo, "F1")

    def test_go_uses_the_package_of_the_changed_code(self):
        self.declare("- PROP-1: add(a, b) == add(b, a) for all integers")
        self.write("pkg/calc/calc.go", "package calc\n\nfunc Add(a, b int) int { return a + b }\n")
        result = scaffold.scaffold(self.repo, "F1", dry_run=True)
        self.assertEqual((result["lang"], result["path"]), ("python", "tests/test_f1_properties.py"))
        result = scaffold.scaffold(self.repo, "F1", lang="go", dry_run=True)
        self.assertEqual(result["path"], "pkg/calc/f1_properties_test.go")
        self.assertTrue(result["text"].startswith("package calc\n"))
