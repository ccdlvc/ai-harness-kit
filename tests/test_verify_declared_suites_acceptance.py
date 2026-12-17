"""Acceptance tests for verify-declared-suites: a declared suite is never dropped silently."""
import json
import os
import subprocess
import sys
import unittest

from helpers import KIT, TempRepoCase
from aiharness import changes, checks, config, feature, verify

MATRIX_SUITE = "component:${matrix.tenant}"


class DeclaredSuitesCase(TempRepoCase):
    def cfg(self, suites, commands, matrix=None, tests=None):
        """Write harness.toml; `matrix=None` leaves the [matrix] table out. Commands are TOML literal strings."""
        body = f"version = 1\n[verify]\nsuites = {json.dumps(suites)}\n[verify.commands]\n"
        body += "".join(f"\"{name}\" = '{command}'\n" for name, command in commands.items())
        if matrix is not None:
            body += f"[matrix]\ntenant = {json.dumps(matrix)}\n"
        if tests is not None:
            body += f"[tests]\nsuites = {json.dumps(tests)}\n"
        self.write(".harness/harness.toml", body)

    def ahk(self, *args):
        """The real CLI, as a user runs it."""
        env = {**os.environ, "PYTHONPATH": str(KIT)}
        return subprocess.run([sys.executable, "-m", "aiharness", *args], cwd=self.repo, env=env,
                              capture_output=True, text=True)

    def printed(self, done):
        """The suite rows `ahk verify` printed, as "<outcome> <name>"."""
        return [" ".join(line.split()[:2]) for line in done.stdout.splitlines()]

    def rows(self, result):
        return [(s["outcome"], s["name"]) for s in result["suites"]]

    def log(self, result, name):
        [suite] = [s for s in result["suites"] if s["name"] == name]
        return (self.repo / result["dir"] / suite["log"]).read_text()

    def run_dirs(self):
        return len(verify.runs(self.repo / ".harness" / "verify"))


class VerifyDeclaredSuitesAcceptance(DeclaredSuitesCase):

    def test_ac_1_missing_matrix_blocks_the_full(self):  # AC-1
        self.cfg(["unit", MATRIX_SUITE], {"unit": "true", "component": "true"})
        done = self.ahk("verify")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("pass unit", self.printed(done))
        self.assertIn("blocked component:${matrix.tenant}", self.printed(done))
        self.assertIn("outcome: blocked", done.stdout)

    def test_ac_2_an_empty_matrix_blocks_the(self):  # AC-2
        self.cfg(["unit", MATRIX_SUITE], {"unit": "true", "component": "true"}, matrix=[])
        self.assertEqual(self.ahk("verify").returncode, 2)
        result = verify.run(self.repo)
        self.assertEqual(self.rows(result), [("pass", "unit"), ("blocked", MATRIX_SUITE)])
        self.assertEqual((result["outcome"], result["partial"]), ("blocked", False))
        self.assertEqual(len([s for s in result["suites"] if s["outcome"] == "blocked"]), 1)
        self.assertIn("matrix.tenant is not configured or empty", self.log(result, MATRIX_SUITE))

    def test_ac_3_valid_matrix_runs_every_instance(self):  # AC-3
        # the command passes only when the instance's own value arrives in AHK_MATRIX_TENANT
        self.cfg(["unit", MATRIX_SUITE], {"unit": "true", "component": "env | grep -x AHK_MATRIX_TENANT=${tenant}"},
                 matrix=["acme", "beta"])
        done = self.ahk("verify")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("outcome: pass", done.stdout)
        result = verify.run(self.repo)
        self.assertEqual(self.rows(result), [("pass", "unit"), ("pass", "component:acme"), ("pass", "component:beta")])
        self.assertIn("\nAHK_MATRIX_TENANT=acme\n", self.log(result, "component:acme"))
        self.assertIn("\nAHK_MATRIX_TENANT=beta\n", self.log(result, "component:beta"))

    def test_ac_4_malformed_matrix_blocks_without_traceback(self):  # AC-4
        for matrix in ("acme", [1, 2], ["acme", ""]):
            with self.subTest(matrix=matrix):
                self.cfg(["unit", MATRIX_SUITE], {"unit": "true", "component": "true"}, matrix=matrix)
                done = self.ahk("verify")
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertNotIn("Traceback", done.stdout + done.stderr)
                result = verify.run(self.repo)
                self.assertEqual(self.rows(result), [("pass", "unit"), ("blocked", MATRIX_SUITE)])
                self.assertIn("matrix.tenant must be a list of strings", self.log(result, MATRIX_SUITE))

    def test_ac_5_duplicate_matrix_values_or_duplicate(self):  # AC-5
        self.cfg([MATRIX_SUITE], {"component": "true"}, matrix=["acme", "acme"])
        result = verify.run(self.repo)
        self.assertEqual(self.rows(result), [("blocked", MATRIX_SUITE)])
        self.assertIn("duplicate value: acme", self.log(result, MATRIX_SUITE))
        # a plain suite and a matrix instance with the same name: the first one runs, the clash is blocked
        self.cfg(["component:acme", MATRIX_SUITE], {"component:acme": "echo plain", "component": "echo instance"},
                 matrix=["acme"])
        result = verify.run(self.repo)
        self.assertEqual(self.rows(result), [("pass", "component:acme"), ("blocked", MATRIX_SUITE)])
        self.assertEqual(result["outcome"], "blocked")
        self.assertIn("plain", self.log(result, "component:acme"))              # its log was not overwritten
        self.assertIn("component:acme", self.log(result, MATRIX_SUITE))
        # two different names that would share a log file name each keep their own log
        self.cfg(["lint:py", "lint_py"], {"lint:py": "echo first", "lint_py": "echo second"})
        result = verify.run(self.repo)
        self.assertEqual(self.rows(result), [("pass", "lint:py"), ("pass", "lint_py")])
        self.assertIn("first", self.log(result, "lint:py"))
        self.assertIn("second", self.log(result, "lint_py"))
        # the very same entry written twice is one suite, run once
        self.cfg(["unit", "unit"], {"unit": "true"})
        self.assertEqual(self.rows(verify.run(self.repo)), [("pass", "unit")])

    def test_ac_6_suite_without_command_stays_blocked(self):  # AC-6
        self.cfg([MATRIX_SUITE], {}, matrix=["acme"])
        done = self.ahk("verify")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("blocked component:acme", self.printed(done))
        self.assertEqual(self.rows(verify.run(self.repo)), [("blocked", "component:acme")])

    def test_ac_7_an_unknown_suite_name_is(self):  # AC-7
        self.cfg(["unit", MATRIX_SUITE], {"unit": "true", "component": "true"}, matrix=["acme"])
        before = self.run_dirs()
        done = self.ahk("verify", "--suite", "unit", "--suite", "nope")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("unknown suite: nope (declared: unit, component, guardrails)", done.stderr)
        self.assertEqual(self.run_dirs(), before)                               # nothing ran, nothing recorded

    def test_ac_8_single_suite_run_still_works(self):  # AC-8
        self.cfg(["unit", MATRIX_SUITE], {"unit": "true", "component": "true"}, matrix=["acme", "beta"])
        feature.init_feature(self.repo, "F1")
        self.assertEqual(self.ahk("verify", "F1", "--suite", "unit").returncode, 0)
        result = verify.run(self.repo, "F1", only=["unit"])
        self.assertEqual(self.rows(result), [("pass", "unit")])
        self.assertIs(result["partial"], True, "a single-suite run is recorded with partial: true")
        result = verify.run(self.repo, "F1", only=["component"])
        self.assertEqual(self.rows(result), [("pass", "component:acme"), ("pass", "component:beta")])
        self.assertEqual(self.rows(verify.run(self.repo, "F1", only=["component:beta"])), [("pass", "component:beta")])
        ok, why = checks.run("verification_passed", {"feature_dir": feature.feature_dir(self.repo, "F1"),
                                                     "repo": self.repo})
        self.assertFalse(ok)
        self.assertIn("latest verification ran only some suites", why)

    def test_ac_9_no_proof_is_signed_over(self):  # AC-9
        self.cfg(["unit", MATRIX_SUITE], {"unit": "true", "component": "true"}, matrix=[], tests=["unit", "component"])
        self.commit_all("base")
        feature.init_feature(self.repo, "F1")
        self.write("src/app.py", "def add(a, b):\n    return a + b\n")
        self.write("tests/test_app.py", "from src.app import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n")
        done = self.ahk("tests", "prove", "F1")
        self.assertEqual(done.returncode, 1, "ahk tests must stop: " + done.stdout + done.stderr)
        self.assertIn("component", done.stdout)
        self.assertIn("matrix.tenant", done.stdout)
        self.assertNotIn("Traceback", done.stdout + done.stderr)
        evidence_dir = feature.feature_dir(self.repo, "F1") / "evidence"
        self.assertEqual(list(evidence_dir.glob("redgreen/*.json")), [])
        done = self.ahk("tests", "mutate", "F1")
        self.assertEqual(done.returncode, 1, "ahk tests mutate must stop too: " + done.stdout + done.stderr)
        self.assertIn("matrix.tenant", done.stdout)
        self.assertEqual(list(evidence_dir.glob("mutation/*.json")), [])
        # a name that matches no declared suite is not dropped either
        self.cfg(["unit", MATRIX_SUITE], {"unit": "true", "component": "true"}, matrix=["acme"],
                 tests=["unit", "componnet"])
        done = self.ahk("tests", "prove", "F1")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("[tests] suites takes the suite names of [verify] suites (unit, component); "
                      "componnet is not one of them", done.stdout)
        self.assertEqual(list(evidence_dir.glob("redgreen/*.json")), [])
        # with the matrix filled in, the proof runs exactly the suites [tests] names
        self.cfg(["unit", MATRIX_SUITE], {"unit": "true", "component": "true"}, matrix=["acme", "beta"],
                 tests=["unit", "component"])
        self.assertEqual([s["name"] for s in changes.suites(config.load(self.repo))],
                         ["unit", "component:acme", "component:beta"])

    def test_ac_10_the_golden_flow_over_examples(self):  # AC-10
        golden = unittest.defaultTestLoader.loadTestsFromName("test_golden")
        with open(os.devnull, "w") as quiet:
            outcome = unittest.TextTestRunner(stream=quiet).run(golden)
        self.assertTrue(outcome.testsRun and outcome.wasSuccessful(), outcome.failures + outcome.errors)


if __name__ == "__main__":
    unittest.main()
