"""Proof over claims, part 2: in-place swaps, red-green proof, test integrity audit."""
import json
import os
import re
import subprocess
import sys
import textwrap

from helpers import TempRepoCase
from aiharness import changes, checks, cli, evidence, feature, inplace, properties, redgreen, testaudit

STUB = "def add(a, b):\n    raise NotImplementedError\n"
IMPL = "def add(a, b):\n    if a == 0:\n        return b\n    return a + b\n"
TEST = textwrap.dedent('''
    import unittest
    from calc import add

    class AddTest(unittest.TestCase):
        def test_add(self):  # AC-1
            self.assertEqual(add(2, 3), 5)
''')


class TestsCase(TempRepoCase):
    def setUp(self):
        super().setUp()
        unit = f"{sys.executable} -m unittest discover -s tests -t . -q"
        self.write(".harness/harness.toml", f'version = 1\n[verify]\nsuites = ["unit"]\n[verify.commands]\nunit = "{unit}"\n')
        self.write(".gitignore", ".harness/features/\n.harness/tmp/\n")
        self.write("calc.py", STUB)
        self.write("tests/__init__.py", "")
        self.write("tests/test_old.py", "import unittest\n\nclass Old(unittest.TestCase):\n"
                                         "    def test_one(self):\n        self.assertEqual(1 + 1, 2)\n\n"
                                         "    def test_two(self):\n        self.assertEqual(2 * 2, 4)\n"
                                         "        self.assertTrue(isinstance(3, int))\n")
        self.commit_all("base")
        feature.init_feature(self.repo, "F1", title="Add numbers", size="small")
        self.fdir = feature.feature_dir(self.repo, "F1")

    def implement(self, test=TEST):
        self.write("calc.py", IMPL)
        self.write("tests/test_calc.py", test)

    def ctx(self):
        return {"repo": self.repo, "feature_dir": self.fdir, "text": ""}


class InplaceTest(TestsCase):
    def test_swaps_are_restored_even_on_errors_and_concurrent_edits_are_kept(self):
        with self.assertRaises(RuntimeError):
            with inplace.swapped(self.repo, {"calc.py": b"broken", "new.py": b"x"}):
                self.assertEqual((self.repo / "calc.py").read_text(), "broken")
                raise RuntimeError("boom")
        self.assertEqual((self.repo / "calc.py").read_text(), STUB)
        self.assertFalse((self.repo / "new.py").exists())
        with inplace.swapped(self.repo, {"calc.py": b"swapped"}):
            (self.repo / "calc.py").write_text("someone else's edit")
        self.assertEqual((self.repo / "calc.py").read_text(), "someone else's edit")
        [kept] = list(self.repo.glob("calc.py.ahk-orig-*"))
        self.assertEqual(kept.read_text(), STUB)

    def test_an_interrupted_swap_is_restored_by_the_next_command(self):
        state = self.repo / ".harness" / "tmp" / "inplace"
        (state / "files").mkdir(parents=True)
        (state / "files" / "0").write_text(STUB)
        mutated = b"def add(a, b):\n    return a - b\n"
        (self.repo / "calc.py").write_bytes(mutated)
        inplace._write_journal(self.repo, [{"path": "calc.py", "existed": True, "backup": "files/0",
                                            "orig": inplace._sha(STUB.encode()), "wrote": inplace._sha(mutated)}])
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        cli.main(["status"])
        self.assertEqual((self.repo / "calc.py").read_text(), STUB)
        self.assertFalse((state / "journal.json").exists())

    def test_paths_outside_the_repository_are_refused(self):
        with self.assertRaises(inplace.SwapError):
            with inplace.swapped(self.repo, {"../escape.py": b"x"}):
                pass


class RedGreenTest(TestsCase):
    def test_a_real_change_is_proven_red_then_green(self):
        self.implement()
        result = redgreen.prove(self.repo, "F1")
        self.assertEqual((result["red"], result["green"]), ("fail", "pass"))
        self.assertEqual((self.repo / "calc.py").read_text(), IMPL)        # restored after the red run
        self.assertTrue(checks.run("red_green_proven", self.ctx())[0])
        self.write("calc.py", IMPL + "\n# later edit\n")
        ok, why = checks.run("red_green_proven", self.ctx())
        self.assertFalse(ok)
        self.assertIn("changed", why)

    def test_tests_that_pass_without_the_change_prove_nothing(self):
        self.implement(test="import unittest\n\nclass T(unittest.TestCase):\n"
                            "    def test_x(self):  # AC-1\n        self.assertEqual(len('ab'), 2)\n")
        result = redgreen.prove(self.repo, "F1")
        self.assertEqual(result["red"], "pass")
        ok, why = checks.run("red_green_proven", self.ctx())
        self.assertFalse(ok)
        self.assertIn("without the change", why)

    def test_no_test_needs_an_accepted_audit_finding_and_tests_only_changes_pass(self):
        self.write("calc.py", IMPL)
        redgreen.prove(self.repo, "F1")
        self.assertFalse(checks.run("red_green_proven", self.ctx())[0])
        testaudit.accept(self.repo, "F1", ["no-tests@feature"], "config-only change, covered by e2e")
        self.assertTrue(checks.run("red_green_proven", self.ctx())[0])

    def test_a_tests_only_feature_has_nothing_to_turn_red(self):
        self.write("tests/test_more.py", "import unittest\n\nclass M(unittest.TestCase):\n"
                                         "    def test_m(self):\n        self.assertEqual(3 - 1, 2)\n")
        redgreen.prove(self.repo, "F1")
        ok, why = checks.run("red_green_proven", self.ctx())
        self.assertTrue(ok, why)
        self.assertIn("only tests", why)

    def test_hand_written_logs_no_longer_count(self):
        (self.fdir / "evidence").mkdir(parents=True, exist_ok=True)
        (self.fdir / "evidence" / "red.log").write_text("FAILED\n")
        (self.fdir / "evidence" / "green.log").write_text("OK\n")
        self.implement()
        self.assertFalse(checks.run("red_green_proven", self.ctx())[0])


class AuditTest(TestsCase):
    def rules(self):
        return sorted({f["rule"] for f in testaudit.audit(self.repo, "F1")})

    def test_a_clean_change_has_no_findings(self):
        self.implement()
        self.assertEqual(self.rules(), [])
        self.assertTrue(checks.run("tests_honest", self.ctx())[0])

    def test_weakened_skipped_and_hollow_tests_are_found(self):
        self.implement(test=TEST + "\n    @unittest.skip('later')\n    def test_skip(self):\n        self.assertEqual(add(1, 1), 2)\n"
                                   "\n    def test_hollow(self):\n        add(1, 2)\n"
                                   "\n    def test_always(self):\n        self.assertTrue(True)\n")
        self.write("tests/test_old.py", "import unittest\n\nclass Old(unittest.TestCase):\n"
                                        "    def test_one(self):\n        self.assertEqual(1 + 1, 3)\n")
        self.assertEqual(self.rules(), ["assertions-removed", "expected-changed", "no-assertion", "skip-added",
                                        "tautology", "tests-removed"])

    def test_commented_out_assertions_do_not_count(self):
        self.implement(test=TEST + "\n    def test_commented(self):\n        add(1, 2)\n"
                                   "        # self.assertEqual(add(1, 2), 3)\n")
        self.write("tests/test_old.py", "import unittest\n\nclass Old(unittest.TestCase):\n"
                                        "    def test_one(self):\n        self.assertEqual(1 + 1, 2)\n\n"
                                        "    def test_two(self):\n        self.assertEqual(2 * 2, 4)\n"
                                        "        # self.assertTrue(isinstance(3, int))\n")
        self.assertEqual(self.rules(), ["assertions-removed", "no-assertion"])

    def test_rust_property_tests_count_their_assertions(self):
        self.implement()
        self.write("tests/props.rs", "use proptest::prelude::*;\n\nproptest! {\n    #[test]\n"
                                     "    fn prop_1_adds(a in 0..100i32) { // PROP-1\n        prop_assert_eq!(a + 0, a);\n"
                                     "    }\n}\n")
        self.assertEqual(self.rules(), [])
        self.assertIn("PROP-1", testaudit.tagged(self.repo, "F1", properties.IDS, need=properties.PBT))

    def test_deleted_tests_test_detection_and_no_tests(self):
        (self.repo / "tests" / "test_old.py").unlink()
        self.write("calc.py", IMPL + "\nimport sys\nFAST = 'pytest' in sys.modules\n")
        self.assertEqual(self.rules(), ["no-tests", "test-deleted", "test-detection"])

    def test_findings_are_accepted_one_by_one_with_a_reason(self):
        self.implement(test=TEST + "\n    def test_always(self):\n        self.assertTrue(True)\n")
        [finding] = testaudit.audit(self.repo, "F1")
        self.assertFalse(checks.run("tests_honest", self.ctx())[0])
        with self.assertRaises(ValueError):
            testaudit.accept(self.repo, "F1", [finding["id"]], "")
        with self.assertRaises(ValueError):
            testaudit.accept(self.repo, "F1", ["tautology"], "rule-wide acceptance is not allowed")
        testaudit.accept(self.repo, "F1", [finding["id"]], "smoke test of the wiring")
        self.assertTrue(checks.run("tests_honest", self.ctx())[0])
        accepted = self.fdir / "evidence" / "accepted.json"
        data = json.loads(accepted.read_text())
        accepted.write_text(json.dumps({**data, "audit": {"x": {}}}))        # edited by hand: proves nothing
        self.assertFalse(checks.run("tests_honest", self.ctx())[0])


class AuditLanguagesTest(TempRepoCase):
    """Comments, strings and markers across stacks: what the audit must still see, and must not invent."""

    def change(self, path, after, before=None):
        self.write(".harness/harness.toml", "version = 1\n")
        self.write(".gitignore", ".harness/features/\n.harness/tmp/\n")
        if before is not None:
            self.write(path, before)
        self.commit_all("base")
        feature.init_feature(self.repo, "F1", size="small")
        self.write(path, after)
        return sorted(f["rule"] for f in testaudit.audit(self.repo, "F1"))

    def tags(self, need=None):
        return set(testaudit.tagged(self.repo, "F1", re.compile(r"\b(?:AC|PROP)-\d+\b"), need=need))

    def test_php_docblock_tests_are_still_counted(self):
        one = "    /** @test */\n    public function it_adds() {\n        $this->assertSame(2, 1 + 1);\n    }\n"
        two = one + one.replace("it_adds", "it_subtracts").replace("1 + 1", "3 - 1")
        merged = one.replace("$this->assertSame(2, 1 + 1);", "$this->assertSame(2, 1 + 1);\n        $this->assertSame(2, 3 - 1);")
        wrap = "<?php\nclass CalcTest extends TestCase {{\n{}}}\n".format
        self.assertIn("tests-removed", self.change("tests/CalcTest.php", wrap(merged), wrap(two)))

    def test_text_blocks_and_regex_literals_do_not_swallow_the_file(self):
        kotlin = ('class ConfigTest {\n    val config = """\n        include = src/*.kt\n    """\n\n'
                  '    @Test\n    fun reads() { // AC-1\n        assertEquals(1, 1 + 0)\n    }\n\n'
                  '    @Test\n    fun writes() { // AC-2\n        assertEquals(2, 1 + 1)\n    }\n}\n')
        self.assertEqual(self.change("src/test/kotlin/ConfigTest.kt", kotlin), [])
        self.assertTrue({"AC-1", "AC-2"} <= self.tags())

    def test_a_regex_literal_keeps_the_tests_after_it(self):
        js = ('it("trims slashes", () => { // AC-1\n  expect("a/".replace(/\\/*$/, "")).toBe("a");\n});\n\n'
              'it("keeps the rest", () => { // AC-2\n  expect(1 + 1).toBe(2);\n});\n')
        self.assertEqual(self.change("tests/trim.test.js", js), [])
        self.assertTrue({"AC-1", "AC-2"} <= self.tags())

    def test_a_commented_out_test_is_no_test(self):
        js = ('// it("old", () => {\n//   expect(1).toBe(1);\n// });\n\n'
              'it("adds", () => { // AC-1\n  expect(1 + 1).toBe(2);\n});\n')
        self.assertEqual(self.change("tests/add.test.js", js), [])

    def test_a_wrapped_decorator_still_marks_a_property_test(self):
        py = ("from hypothesis import given, strategies as st\n\n\n@given(\n    st.integers(),\n    st.integers(),\n)\n"
              "def test_add_commutes(a, b):  # PROP-1\n    assert a + b == b + a\n")
        self.assertEqual(self.change("tests/test_add.py", py), [])
        self.assertIn("PROP-1", self.tags(need=properties.PBT))

    def test_each_hollow_test_is_its_own_finding(self):
        java = ("class CalcTest {\n    @Property\n    void adds(@ForAll int a) {\n        calc(a);\n    }\n\n"
                "    @Property\n    void subtracts(@ForAll int a) {\n        calc(-a);\n    }\n}\n")
        self.assertEqual(self.change("src/test/java/CalcTest.java", java), ["no-assertion", "no-assertion"])

    def test_a_skeleton_stays_unwritten_whatever_is_added_around_it(self):
        rust = ("use proptest::prelude::*;\n\nproptest! {\n    #[test]\n    #[should_panic]\n"
                "    fn prop_1_adds(a in 0..10i32) { // PROP-1\n        panic!(\"PROP-1 is not written yet\");\n    }\n}\n")
        self.assertEqual(self.change("tests/props.rs", rust), ["skeleton"])
        self.assertNotIn("PROP-1", self.tags(need=properties.PBT))

    def test_trivially_true_properties_are_tautologies(self):
        js = 'it("p", () => { // PROP-1\n  fc.assert(fc.property(fc.integer(), (value) => true));\n});\n'
        self.assertEqual(self.change("tests/p.test.js", js), ["tautology"])

    def test_a_go_property_that_returns_true_is_a_tautology(self):
        go = ("package calc\n\nfunc TestP(t *testing.T) { // PROP-1\n"
              "\tif err := quick.Check(func(v int) bool { return true }, nil); err != nil {\n\t\tt.Error(err)\n\t}\n}\n")
        self.assertEqual(self.change("calc/p_test.go", go), ["tautology"])

    def test_proptest_tuple_patterns_are_property_based(self):
        rust = ("proptest! {\n    #[test]\n    fn adds((a, b) in (0..10i32, 0..10i32)) { // PROP-1\n"
                "        prop_assert_eq!(a + b, b + a);\n    }\n}\n")
        self.assertEqual(self.change("tests/props.rs", rust), [])
        self.assertIn("PROP-1", self.tags(need=properties.PBT))


class BuildFilesTest(TestsCase):
    """Build and dependency files are the environment, not the feature's code."""

    def test_they_stay_as_they_are_in_the_red_run(self):
        self.write("deps.lock", "v1\n")
        self.commit_all("lock at v1")
        feature.init_feature(self.repo, "F2", size="small")
        self.write("deps.lock", "v2\n")                          # the feature's tests need the new dependency
        self.implement(test="import unittest\nif open('deps.lock').read() != 'v2\\n':\n"
                            "    raise ImportError('the tests need the v2 dependency')\nfrom calc import add\n\n"
                            "class AddTest(unittest.TestCase):\n    def test_add(self):  # AC-1\n"
                            "        self.assertEqual(add(2, 3), 5)\n")
        record = redgreen.prove(self.repo, "F2")
        self.assertEqual((record["green"], record["red"]), ("pass", "fail"))
        self.assertEqual(record["kept"], ["deps.lock"])
        self.assertNotIn("deps.lock", record["reverted"])
        self.assertNotEqual(record["red_cause"], "build or import error")   # red because the code is gone
        self.assertEqual((self.repo / "deps.lock").read_text(), "v2\n")

    def test_they_are_not_production_code(self):
        self.write("build.gradle.kts", 'dependencies { implementation("org.example:lib:1.2") }\nval n = 1 + 1\n')
        self.assertNotIn("no-tests", {f["rule"] for f in testaudit.audit(self.repo, "F1")})
        self.implement()
        from aiharness import mutation
        cfg = __import__("aiharness").config.load(self.repo)
        self.assertTrue(changes.is_build(cfg, "build.gradle.kts"))
        self.assertFalse(changes.is_production(cfg, "build.gradle.kts"))
        self.assertTrue(changes.is_production(cfg, "calc.py"))


class FileNamesTest(TestsCase):
    def test_a_carriage_return_in_a_file_name_keeps_the_file_in_view(self):
        self.write("hidden\rcalc.py", "def f():\n    return 1\n")
        changed = [p for _, p in changes.changed(self.repo, changes.base(self.repo, "F1"))]
        self.assertIn("hidden\rcalc.py", changed)
        self.assertTrue((self.repo / "hidden\rcalc.py").is_file())


class AcTraceTest(TestsCase):
    def test_ac_ids_must_be_in_a_test_the_feature_changed(self):
        (self.fdir / "story.md").write_text("## Acceptance Criteria\n- AC-1: adds\n")
        self.write("tests/test_old.py", (self.repo / "tests/test_old.py").read_text() + "# AC-1\n")
        self.commit_all("comment only")
        ok, why = checks.run("tests_added_for_each_ac", self.ctx())
        self.assertFalse(ok, why)
        self.implement()
        self.assertTrue(checks.run("tests_added_for_each_ac", self.ctx())[0])

    def test_cucumber_scenario_tags_an_id_when_it_changed_and_has_a_then_step(self):
        self.write("calc.py", IMPL)
        self.write("tests/features/add.feature", textwrap.dedent("""
            Feature: add

              # AC-1
              Scenario Outline: adds <a> and <b>
                When I add <a> and <b>
                Then the result is <sum>

                Examples:
                  | a | b | sum |
                  | 2 | 3 | 5   |

              # AC-2: steps without a Then check nothing
              Scenario: hollow
                Given a calculator
                When I add 1 and 1
        """))
        self.assertEqual(set(testaudit.tagged(self.repo, "F1", testaudit.AC)), {"AC-1"})
        hollow = [f for f in testaudit.audit(self.repo, "F1") if f["rule"] == "no-assertion"]
        self.assertEqual([f["text"] for f in hollow], ["Scenario: hollow"])


    def test_cucumber_tags_belong_to_the_scenario_below_them(self):
        self.write("calc.py", IMPL)
        self.write("tests/features/calc.feature", textwrap.dedent("""
            Feature: calc

              @AC-1
              Scenario: adds
                When I add 2 and 3
                Then the result is 5

              @AC-2 @smoke
              Scenario Outline: subtracts <a> and <b>
                When I subtract <b> from <a>
                Then the result is <diff>

                Examples:
                  | a | b | diff |
                  | 5 | 3 | 2    |
        """))
        texts = testaudit.tagged_texts(self.repo, "F1", testaudit.AC)
        self.assertEqual(sorted(texts), ["AC-1", "AC-2"])
        lines = (self.repo / "tests/features/calc.feature").read_text().split("\n")
        _, start, own = texts["AC-2"][0]
        self.assertIn("| 5 | 3 | 2    |", "\n".join(lines[start - 1:own]))   # its Examples are its own
        _, start, own = texts["AC-1"][0]
        self.assertNotIn("@AC-2", "\n".join(lines[start - 1:own]))

class ChangesTest(TestsCase):
    def test_changed_files_include_untracked_and_skip_harness_state(self):
        self.implement()
        found = dict((p, s) for s, p in changes.changed(self.repo, changes.base(self.repo, "F1")))
        self.assertEqual(found, {"calc.py": "M", "tests/test_calc.py": "A"})
        self.assertEqual(changes.added_lines(self.repo, changes.base(self.repo, "F1"), "calc.py"), {2, 3, 4})
