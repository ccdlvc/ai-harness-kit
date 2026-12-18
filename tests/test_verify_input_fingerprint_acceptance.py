"""Acceptance tests for verify-input-fingerprint: a verification result counts only for the inputs it ran on."""
import json
import os
import subprocess
import sys
import unittest

from helpers import KIT, TempRepoCase
from aiharness import checks, evidence, feature, properties, verify


class InputFingerprintCase(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.write("src/app.py", "def add(a, b):\n    return a + b\n")
        self.cfg("true")
        self.commit_all("base")
        feature.init_feature(self.repo, "F1")
        self.fdir = feature.feature_dir(self.repo, "F1")

    def cfg(self, unit):
        """harness.toml with one suite; the command is a TOML literal string."""
        self.write(".harness/harness.toml", f"version = 1\n[verify]\nsuites = [\"unit\"]\n[verify.commands]\nunit = '{unit}'\n")

    def override(self, text):
        """The user's own configuration layer, outside the repository."""
        (self.home / "config.toml").write_text(text)

    def ahk(self, *args):
        env = {**os.environ, "PYTHONPATH": str(KIT)}
        return subprocess.run([sys.executable, "-m", "aiharness", *args], cwd=self.repo, env=env,
                              capture_output=True, text=True)

    def latest(self):
        return json.loads(verify.runs(self.fdir / "verify")[-1].read_text())

    def gate(self):
        return checks.run("verification_passed", {"feature_dir": self.fdir, "repo": self.repo})


class VerifyInputFingerprintAcceptance(InputFingerprintCase):

    def test_ac_1_code_changed_during_passing_run(self):  # AC-1
        self.cfg('echo "# x" >> src/app.py')
        done = self.ahk("verify", "F1")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("outcome: blocked", done.stdout)
        self.assertIn("src/app.py", done.stdout)
        self.assertIs(self.latest()["inputs_changed"], True, "inputs_changed: true")
        self.assertEqual(self.latest()["changed"], ["src/app.py"])
        self.assertFalse(self.gate()[0])
        # five files are named, the rest counted
        self.cfg("for n in 1 2 3 4 5 6 7; do echo x > src/gen$n.py; done")
        done = self.ahk("verify", "F1")
        self.assertIn("changed during the run: src/gen1.py, src/gen2.py, src/gen3.py, src/gen4.py, src/gen5.py "
                      "and 2 more;", done.stdout)
        self.cfg("for n in 1 2 3 4 5; do echo y > src/gen$n.py; done")   # exactly five: nothing left to count
        done = self.ahk("verify", "F1")
        self.assertIn("src/gen5.py; run it again", done.stdout)

    def test_ac_2_code_changed_during_failing_run(self):  # AC-2
        self.cfg('echo "# x" >> src/app.py; false')
        done = self.ahk("verify", "F1")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("outcome: fail", done.stdout)
        self.assertIs(self.latest()["inputs_changed"], True, "inputs_changed: true")

    def test_ac_3_run_that_changes_nothing_passes(self):  # AC-3
        done = self.ahk("verify", "F1")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIs(self.latest()["inputs_changed"], False, "inputs_changed: false")
        self.assertEqual(self.gate(), (True, "latest verification: pass"))

    def test_ac_4_suite_writing_file_that_is(self):  # AC-4
        self.cfg("mkdir -p out && date > out/report.txt")
        done = self.ahk("verify", "F1")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("outcome: blocked", done.stdout)
        self.assertIn("out/report.txt", done.stdout)
        self.write(".gitignore", "out/\n")
        done = self.ahk("verify", "F1")
        self.assertIn("outcome: pass", done.stdout)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_ac_5_verify_configuration_changed_after_the(self):  # AC-5
        self.assertEqual(verify.run(self.repo, "F1")["outcome"], "pass")
        self.assertTrue(self.gate()[0])
        self.override("[override.verify]\ntimeout_seconds = 5\n")
        self.assertEqual(self.gate(),
                         (False, "verify configuration changed since the latest verification; run it again"))

    def test_ac_6_an_unrelated_configuration_change_leaves(self):  # AC-6
        self.assertEqual(verify.run(self.repo, "F1")["outcome"], "pass")
        self.override('[override.judge]\nmodel = "x"\n')
        self.assertEqual(self.gate(), (True, "latest verification: pass"))

    def test_ac_7_result_recorded_without_configuration_digest(self):  # AC-7
        verify.run(self.repo, "F1")
        path = verify.runs(self.fdir / "verify")[-1]
        old = {k: v for k, v in json.loads(path.read_text()).items() if k not in ("mac", "config", "inputs_changed")}
        path.write_text(json.dumps(evidence.sign(old)))      # what the previous release wrote: signed, no digest
        self.assertEqual(self.gate(), (False, "latest verification was recorded before verify inputs were "
                                              "fingerprinted; run: ahk verify <id>"))

    def test_ac_8_committing_the_same_content_does(self):  # AC-8
        self.write("src/new.py", "X = 1\n")                  # untracked when the suites run
        self.assertEqual(verify.run(self.repo, "F1")["outcome"], "pass")
        subprocess.run(["git", "-C", str(self.repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qam", "x"], check=True)   # git commit -am x
        self.assertEqual(self.gate(), (True, "latest verification: pass"))

    def test_ac_9_single_suite_run_stays_partial(self):  # AC-9
        done = self.ahk("verify", "F1", "--suite", "unit")   # ahk verify --suite unit
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIs(self.latest()["partial"], True, "partial: true")
        ok, why = self.gate()
        self.assertFalse(ok)
        self.assertIn("latest verification ran only some suites", why)

    def test_ac_10_tool_noise_written_during_the(self):  # AC-10
        self.cfg("mkdir -p __pycache__ && touch __pycache__/a.pyc")
        done = self.ahk("verify", "F1")
        self.assertIn("outcome: pass", done.stdout)
        self.assertIs(self.latest()["inputs_changed"], False, "inputs_changed: false")

    def test_the_formal_suite_gate_reads_a_result_the_same_way(self):  # AC-1, AC-5
        """`ahk tests properties` also reads the verify result: it refuses what the verification gate refuses."""
        two = 'version = 1\n[verify]\nsuites = ["formal", "gen"]\n[verify.commands]\n'
        self.write(".harness/harness.toml", two + "formal = 'test -f src/app.py'\ngen = 'echo y >> src/app.py'\n")
        self.assertEqual(verify.run(self.repo, "F1")["outcome"], "blocked")
        self.assertEqual(properties._formal_passed(self.repo, "F1"),
                         (False, "the code changed during the latest verification; run: ahk verify"))
        self.write(".harness/harness.toml", two.replace(', "gen"', "") + "formal = 'test -f src/app.py'\n")
        self.assertEqual(verify.run(self.repo, "F1")["outcome"], "pass")
        self.assertEqual(properties._formal_passed(self.repo, "F1"), (True, "the formal suite passed"))
        self.override("[override.verify]\ntimeout_seconds = 5\n")
        self.assertEqual(properties._formal_passed(self.repo, "F1"),
                         (False, "the verify configuration changed since the latest verification; run: ahk verify"))


if __name__ == "__main__":
    unittest.main()
