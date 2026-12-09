"""Spec-first test skeletons: written for every declared id when a feature enters implementation."""
import io
import os
import subprocess
import sys
from contextlib import redirect_stdout

from helpers import KIT
from test_properties import PropertiesCase
from aiharness import checks, cli, declared, feature, properties, scaffold, testaudit

SHIMS = KIT / "tests" / "shims"  # a tiny stand-in for Hypothesis (the kit's tests have no dependencies)
BASE_CALC = "def add(a, b):\n    raise NotImplementedError\n"


class ScaffoldCase(PropertiesCase):
    def spec(self, acs=(), examples=(), edges=(), cts=(), props=(), interfaces="none"):
        """A small feature's story and contract sections (only what recording pins counts)."""
        (self.fdir / "feature.md").write_text("\n".join(
            ["## Stories [story]", "### Acceptance Criteria", *acs, "### Examples", *examples,
             "## Contract [contract]", "### Interfaces", interfaces, "### Edge Cases", *edges,
             "### Contract Tests", *cts, "### Properties", *props]) + "\n")

    def use(self, language):
        (self.repo / "calc.py").write_text(BASE_CALC)          # no changed code: the stack decides
        cfg = self.repo / ".harness" / "harness.toml"
        cfg.write_text(cfg.read_text().split("[stack]")[0] + f'[stack]\nlanguages = ["Markdown", "{language}"]\n')

    def gate(self, name):
        return checks.run(name, {"repo": self.repo, "feature_dir": self.fdir, "text": ""})

    def run_unit(self):
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(SHIMS), str(KIT / "tests"), str(self.repo)])}
        return subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
                              cwd=self.repo, env=env, capture_output=True, text=True)


class PythonSkeletonsTest(ScaffoldCase):
    def test_one_failing_file_per_kind_that_counts_for_nothing(self):
        self.spec(acs=["- AC-1: adding two numbers gives their sum"], examples=["AC-1: 2 and 3 → 5"],
                  edges=["- EDGE-1: add(0, 0) → 0", "| EDGE-2 | add(None, 1) | raises TypeError |"],
                  cts=["- CT-1: the calculator service answers POST /add with the sum"],
                  props=["- PROP-1: add(a, b) == add(b, a) for all integers", "- INV-1: never negative (formal)"])
        results = {r["kind"]: r for r in scaffold.generate(self.repo, "F1")}
        self.assertEqual({k: (r["path"], r["ids"]) for k, r in results.items()}, {
            "acceptance": ("tests/test_f1_acceptance.py", ["AC-1"]),
            "edges": ("tests/test_f1_edges.py", ["EDGE-1", "EDGE-2"]),
            "contract": ("tests/test_f1_contract.py", ["CT-1"]),
            "properties": ("tests/test_f1_properties.py", ["PROP-1"])})
        self.assertIn("INV-1", results["properties"]["skipped"])
        text = {k: (self.repo / r["path"]).read_text() for k, r in results.items()}
        for kind, body in text.items():
            compile(body, kind, "exec")
        self.assertIn("# example: 2 and 3 → 5", text["acceptance"])
        self.assertIn("with self.assertRaises(<Error>)", text["edges"])          # EDGE-2 is a negative case
        self.assertIn("no mock of what the contract is about", text["contract"])
        self.assertIn("@given(", text["properties"])
        done = self.run_unit()
        self.assertNotEqual(done.returncode, 0)
        for ident in ("AC-1", "EDGE-1", "EDGE-2", "CT-1", "PROP-1"):
            self.assertIn(f"{ident} is not written yet", done.stderr)
        for gate in ("tests_added_for_each_ac", "edges_tested", "contracts_tested", "properties_tested", "tests_honest"):
            self.assertFalse(self.gate(gate)[0], gate)
        self.assertIn("checks nothing yet", self.gate("edges_tested")[1])
        self.assertIn("skeleton", {f["rule"] for f in testaudit.audit(self.repo, "F1")})

    def test_written_tests_pass_and_a_new_id_gets_its_own_file(self):
        self.declare("- PROP-1: add(a, b) == add(b, a) for all integers")
        path = self.repo / scaffold.generate(self.repo, "F1")[0]["path"]
        path.write_text(path.read_text().replace(
            'raise NotImplementedError("PROP-1 is not written yet")', "self.assertEqual(add(a, a), a + a)")
            .replace("import unittest\n", "import unittest\n\nfrom calc import add\n", 1)
            .replace("(self, value)", "(self, a)"))
        done = self.run_unit()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(properties.check(self.repo, "F1")[0], properties.check(self.repo, "F1")[1])
        self.assertEqual([r["path"] for r in scaffold.generate(self.repo, "F1")], [None])   # nothing left
        self.declare("- PROP-1: add(a, b) == add(b, a) for all integers", "- PROP-2: add(a, 0) == a")
        [more] = [r for r in scaffold.generate(self.repo, "F1") if r["path"]]
        self.assertEqual((more["ids"], more["path"]), (["PROP-2"], "tests/test_f1_properties_2.py"))
        self.assertIn("class F1Properties2(", (self.repo / more["path"]).read_text())

    def test_nothing_declared_nothing_written(self):
        self.assertEqual(scaffold.generate(self.repo, "F1"), [])
        self.assertEqual(sorted(p.name for p in (self.repo / "tests").iterdir()), ["__init__.py"])

    def test_declarations_read_lists_and_table_rows(self):
        self.spec(acs=["- AC-1: adds"], edges=["| EDGE-1 | prices | [] | 0 |", "|---|---|---|---|",
                                               "- **EDGE-2**: a negative price → ValueError"])
        self.assertEqual(declared.definitions(self.repo, "F1", "edges"),
                         {"EDGE-1": "prices | [] | 0", "EDGE-2": "a negative price → ValueError"})
        self.assertEqual(declared.definitions(self.repo, "F1", "acceptance"), {"AC-1": "adds"})

    def test_it_never_writes_outside_the_repository(self):
        self.declare("- PROP-1: add(a, b) == add(b, a) for all integers")
        outside = self.tmp / "outside"
        outside.mkdir()
        (self.repo / "tests").rename(self.repo / "tests-real")
        (self.repo / "tests").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(scaffold.ScaffoldError):
            scaffold.generate(self.repo, "F1")
        self.assertEqual(list(outside.iterdir()), [])
        (self.repo / "tests").unlink()
        (self.repo / "tests").symlink_to(self.tmp / "missing")                  # a dangling link
        with self.assertRaises(scaffold.ScaffoldError):
            scaffold.generate(self.repo, "F1")
        (self.repo / "tests").unlink()
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "test_f1_properties.py").symlink_to(outside / "planted.py")
        [result] = scaffold.generate(self.repo, "F1")
        self.assertEqual(result["path"], "tests/test_f1_properties_2.py")
        self.assertFalse((outside / "planted.py").exists())


class EnteringImplementationTest(ScaffoldCase):
    def record_contract(self):
        state = feature.load(self.repo, "F1")
        stages = list(state["stages"])
        for sid in stages[:stages.index("contract")]:
            state["stages"][sid] = {"status": "recorded", "artifacts": [], "pins": []}
        feature.save(self.repo, state)
        cwd = os.getcwd()
        os.chdir(self.repo)
        try:
            with redirect_stdout(io.StringIO()) as out:
                code = cli.main(["record", "F1", "--stage", "contract", "--confirm"])
        finally:
            os.chdir(cwd)
        return code, out.getvalue()

    def test_recording_the_last_design_stage_writes_the_skeletons(self):
        self.spec(acs=["- AC-1: adding two numbers gives their sum"], examples=["AC-1: 2 and 3 → 5"],
                  edges=["- EDGE-1: add(a=0, b=0) → 0"], props=["- PROP-1: add(a, b) == add(b, a)"],
                  interfaces="`add(a: int, b: int) -> int`")
        code, out = self.record_contract()
        self.assertEqual(code, 0, out)
        self.assertIn("spec-first tests written", out)
        for path in ("tests/test_f1_acceptance.py", "tests/test_f1_edges.py", "tests/test_f1_properties.py"):
            self.assertIn(path, out)
            self.assertTrue((self.repo / path).is_file(), path)

    def test_record_without_a_stage_records_the_current_one(self):
        self.spec(acs=["- AC-1: adds"], examples=["AC-1: 2 and 3 → 5"], edges=["- EDGE-1: `a` = 0, `b` = 0 → 0"],
                  interfaces="`add(a: int, b: int) -> int`")
        state = feature.load(self.repo, "F1")
        stages = list(state["stages"])
        for sid in stages[:stages.index("contract")]:
            state["stages"][sid] = {"status": "recorded", "artifacts": [], "pins": []}
        state["stage"] = "contract"
        feature.save(self.repo, state)
        cwd = os.getcwd()
        os.chdir(self.repo)
        try:
            with redirect_stdout(io.StringIO()) as out:
                code = cli.main(["record", "--confirm"])
        finally:
            os.chdir(cwd)
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("recording contract, the current stage of F1", out.getvalue())
        self.assertEqual(feature.load(self.repo, "F1")["stages"]["contract"]["status"], "recorded")

    def test_a_contract_with_happy_paths_only_is_refused(self):
        self.spec(acs=["- AC-1: adds"], examples=["AC-1: 2 and 3 → 5"], edges=["- EDGE-1: a = 0 → the other number"],
                  interfaces="`add(a: int, b: int) -> int`")
        code, out = self.record_contract()
        self.assertEqual(code, 1, out)
        self.assertIn("add(b): try 0, negative", out)
        self.assertFalse((self.repo / "tests" / "test_f1_acceptance.py").exists())

    def test_a_skeleton_problem_never_blocks_the_record(self):
        self.spec(acs=["- AC-1: adds"], examples=["AC-1: 2 and 3 → 5"])
        (self.repo / "calc.py").write_text(BASE_CALC)                          # no language to go on
        code, out = self.record_contract()
        self.assertEqual(code, 0, out)
        self.assertIn("warning: no test skeletons written: cannot tell the feature's language", out)

    def test_a_stack_without_templates_is_told_to_write_the_tests(self):
        self.spec(acs=["- AC-1: adds"], examples=["AC-1: 2 and 3 → 5"])
        self.use("C#")
        code, out = self.record_contract()
        self.assertEqual(code, 0, out)
        self.assertIn("no skeletons for Markdown, C# yet: write the tests yourself", out)


class LanguagesTest(ScaffoldCase):
    PROPERTY = {  # language → (path, library, failure, a written property)
        "TypeScript": ("tests/f1.properties.test.ts", 'import fc from "fast-check";',
                       'throw new Error("PROP-1 is not written yet");',
                       "fc.assert(fc.property(fc.array(fc.integer()), (values) => values.length >= 0));"),
        "JavaScript": ("tests/f1.properties.test.js", 'import fc from "fast-check";',
                       'throw new Error("PROP-1 is not written yet");',
                       "fc.assert(fc.property(fc.array(fc.integer()), (values) => values.length >= 0));"),
        "Java": ("src/test/java/properties/F1PropertiesTest.java", "import net.jqwik.api.Property;",
                 'throw new UnsupportedOperationException("PROP-1 is not written yet");',
                 "assertTrue(values.size() >= 0);"),
        "Kotlin": ("src/test/kotlin/properties/F1PropertiesTest.kt", "import net.jqwik.api.Property",
                   'TODO("PROP-1 is not written yet")', "assertTrue(values.size >= 0)"),
        "Go": ("f1_properties_test.go", '"testing/quick"', 'panic("PROP-1 is not written yet")',
               "if err := quick.Check(func(values []int) bool { return len(values) >= 0 }, nil); err != nil { t.Error(err) }"),
        "Rust": ("tests/f1_properties.rs", "use proptest::prelude::*;", 'panic!("PROP-1 is not written yet");',
                 "prop_assert!(values.len() >= 0);"),
    }
    ACCEPTANCE = {  # language → (path, a marker, failure, a written test)
        "TypeScript": ("tests/f1.acceptance.test.ts", 'describe("F1 acceptance"',
                       'throw new Error("AC-1 is not written yet");', "expect(total([2, 3])).toBe(5);"),
        "Java": ("src/test/java/properties/F1AcceptanceTest.java", "import org.junit.jupiter.api.Test;",
                 'throw new UnsupportedOperationException("AC-1 is not written yet");', "assertEquals(5, total(2, 3));"),
        "Kotlin": ("src/test/kotlin/properties/F1AcceptanceTest.kt", "import org.junit.jupiter.api.Test",
                   'TODO("AC-1 is not written yet")', "assertEquals(5, total(2, 3))"),
        "Go": ("f1_acceptance_test.go", 'import "testing"', 'panic("AC-1 is not written yet")',
               'if total(2, 3) != 5 { t.Error("not 5") }'),
        "Rust": ("tests/f1_acceptance.rs", "#[test]", 'panic!("AC-1 is not written yet");', "assert_eq!(total(2, 3), 5);"),
    }

    def check_kind(self, table, pattern, need=None):
        for language, (path, marker, failing, written) in table.items():
            with self.subTest(language=language):
                self.use(language)
                [result] = [r for r in scaffold.generate(self.repo, "F1") if r["path"]]
                self.assertEqual(result["path"], path)
                text = (self.repo / path).read_text()
                for expected in (marker, failing):
                    self.assertIn(expected, text)
                self.assertNotIn(result["ids"][0], testaudit.tagged(self.repo, "F1", pattern))    # checks nothing
                (self.repo / path).write_text(text.replace(failing, written))                      # written now
                self.assertIn(result["ids"][0], testaudit.tagged(self.repo, "F1", pattern, need=need))
                (self.repo / path).unlink()

    def test_property_skeletons_in_each_stack_library(self):
        self.declare("- PROP-1: the total of the prices list equals their sum")
        self.check_kind(self.PROPERTY, properties.IDS, need=properties.PBT)

    def test_plain_skeletons_in_each_stack(self):
        self.spec(acs=["- AC-1: the total is the sum of the prices"], examples=["AC-1: 2 and 3 → 5"])
        self.check_kind(self.ACCEPTANCE, declared.ids_of("acceptance"))

    def test_hints_never_hold_a_property_that_is_always_true(self):
        self.declare("- PROP-1: the total of the prices list equals their sum")
        for language in ("TypeScript", "Go", "Rust"):
            self.use(language)
            [result] = scaffold.generate(self.repo, "F1")
            text = (self.repo / result["path"]).read_text()
            self.assertIn("<the property>", text)
            self.assertNotRegex(text, r"=>\s*true|return true")
            (self.repo / result["path"]).unlink()

    def test_the_language_comes_from_changed_then_cited_code_then_the_stack(self):
        self.declare("- PROP-1: add(a, b) == add(b, a) for all integers")
        self.assertEqual(scaffold.generate(self.repo, "F1")[0]["lang"], "python")   # calc.py changed
        (self.repo / "tests" / "test_f1_properties.py").unlink()
        (self.repo / "calc.py").write_text(BASE_CALC)
        self.write("pkg/calc/calc.go", "package calc\n\nfunc Add(a, b int) int { return a + b }\n")
        self.commit_all("go code")
        text = (self.fdir / "feature.md").read_text()
        (self.fdir / "feature.md").write_text(text + "## Impact [impact]\n`pkg/calc/calc.go`: Add\n")
        [result] = scaffold.generate(self.repo, "F1")
        self.assertEqual((result["lang"], result["path"]), ("go", "pkg/calc/f1_properties_test.go"))
        self.assertTrue((self.repo / result["path"]).read_text().startswith("package calc\n"))

    def test_skeletons_land_in_the_module_and_package_of_the_changed_code(self):
        self.spec(cts=["- CT-1: POST /receipts answers 201 with a body valid against the schema"])
        (self.repo / "calc.py").write_text(BASE_CALC)
        self.write("services/api/build.gradle.kts", "plugins { kotlin(\"jvm\") }\n")
        self.write("services/api/src/main/kotlin/com/example/calc/Calc.kt", "package com.example.calc\n\nfun add(a: Int, b: Int) = a + b\n")
        self.write("services/api/src/integrationTest/kotlin/.keep", "")
        self.write("services/api/openapi.yaml", "openapi: 3.0.0\n")
        [result] = scaffold.generate(self.repo, "F1")
        self.assertEqual(result["path"],
                         "services/api/src/integrationTest/kotlin/com/example/calc/F1ContractTest.kt")
        text = (self.repo / result["path"]).read_text()
        self.assertTrue(text.startswith("package com.example.calc\n"))
        self.assertIn("services/api/openapi.yaml (swagger-request-validator or RestAssured)", text)

    def test_a_cucumber_repository_gets_scenarios_for_acceptance_and_edges(self):
        self.spec(acs=["- AC-1: the total is the sum of the prices"], examples=["AC-1: 250 and 750 → 1000"],
                  edges=["- EDGE-1: a negative price → INVALID_PRICE"], props=["- PROP-1: totals add up"])
        self.use("Java")
        self.write("src/test/resources/features/existing.feature", "Feature: existing\n")
        results = {r["kind"]: r for r in scaffold.generate(self.repo, "F1") if r["path"]}
        self.assertEqual(results["acceptance"]["path"], "src/test/resources/features/f1_acceptance.feature")
        self.assertEqual(results["edges"]["path"], "src/test/resources/features/f1_edges.feature")
        self.assertEqual(results["properties"]["path"], "src/test/java/properties/F1PropertiesTest.java")
        text = (self.repo / results["acceptance"]["path"]).read_text()
        for expected in ("Feature: F1 acceptance", "  @AC-1\n  Scenario: AC-1 the total is the sum",
                         "    Given AC-1 is not written yet", "  # example: 250 and 750 → 1000"):
            self.assertIn(expected, text)
        pattern = declared.ids_of("acceptance")
        self.assertNotIn("AC-1", testaudit.tagged(self.repo, "F1", pattern))           # no Then: checks nothing
        self.assertIn("skeleton", {f["rule"] for f in testaudit.audit(self.repo, "F1")})
        (self.repo / results["acceptance"]["path"]).write_text(text.replace(
            "    Given AC-1 is not written yet", "    When the prices are 250 and 750\n    Then the total is 1000"))
        self.assertIn("AC-1", testaudit.tagged(self.repo, "F1", pattern))
        from aiharness import spectests
        self.assertTrue(spectests.acceptance_examples_tested(self.repo, "F1")[0])

    def test_statements_cannot_break_the_build_and_go_names_carry_the_feature(self):
        self.spec(edges=["- EDGE-1: paths like C:\\users\\x keep their drive letter"])
        self.use("Java")
        [java] = scaffold.generate(self.repo, "F1")
        self.assertIn("C:\\\\users", (self.repo / java["path"]).read_text())
        (self.repo / java["path"]).unlink()
        self.use("Go")
        [go] = scaffold.generate(self.repo, "F1")
        self.assertIn("func TestF1Edge1Paths", (self.repo / go["path"]).read_text())
