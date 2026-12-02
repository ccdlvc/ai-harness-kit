"""Proof over claims, part 2: in-place swaps, red-green proof, test integrity audit."""
import json
import os
import subprocess
import sys
import textwrap

from helpers import TempRepoCase
from aiharness import changes, checks, cli, evidence, feature, inplace, redgreen, testaudit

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


class AcTraceTest(TestsCase):
    def test_ac_ids_must_be_in_a_test_the_feature_changed(self):
        (self.fdir / "story.md").write_text("## Acceptance Criteria\n- AC-1: adds\n")
        self.write("tests/test_old.py", (self.repo / "tests/test_old.py").read_text() + "# AC-1\n")
        self.commit_all("comment only")
        ok, why = checks.run("tests_added_for_each_ac", self.ctx())
        self.assertFalse(ok, why)
        self.implement()
        self.assertTrue(checks.run("tests_added_for_each_ac", self.ctx())[0])


class ChangesTest(TestsCase):
    def test_changed_files_include_untracked_and_skip_harness_state(self):
        self.implement()
        found = dict((p, s) for s, p in changes.changed(self.repo, changes.base(self.repo, "F1")))
        self.assertEqual(found, {"calc.py": "M", "tests/test_calc.py": "A"})
        self.assertEqual(changes.added_lines(self.repo, changes.base(self.repo, "F1"), "calc.py"), {2, 3, 4})
