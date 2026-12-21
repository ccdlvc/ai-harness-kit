"""Acceptance tests for eval-release-gate, the corpus half: the kit replays its synthetic corpus with a
simulated agent, every case ends as it expects, and a kit broken on purpose is caught."""
import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

import corpus
from helpers import TempRepoCase
from aiharness import cli


class CorpusCase(TempRepoCase):
    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        launcher = mock.patch.dict(os.environ, {"AHK_PYTHON": sys.executable})   # run the Python under test
        launcher.start()
        self.addCleanup(launcher.stop)                       # and give back what the developer had set

    def tearDown(self):
        os.chdir(self._cwd)
        super().tearDown()

    def replay(self, case):
        """Build the case, replay it once; (exit code, report, the case's row of the result)."""
        repo = self.tmp / case
        if not repo.exists():
            corpus.build(case, repo)
        os.chdir(repo)
        with redirect_stdout(io.StringIO()) as out:
            code = cli.main(["eval", "replay"])
        runs = sorted((repo / ".harness" / "evals" / "runs").glob("*replay*/result.json"), key=lambda p: p.stat().st_mtime)
        result = json.loads(runs[-1].read_text())
        self.said = (runs[-1].parent / f"{case}-1" / "agent.err").read_text()   # what the simulated agent reported
        return code, out.getvalue(), result["cases"][0]


class CleanCorpus(CorpusCase):

    def test_ac_10_the_corpus_has_its_five_cases(self):  # AC-10
        self.assertEqual(corpus.CASES, ["blocked-verification", "contract-change", "resume-other-session",
                                        "small-bug", "stale-intake"])
        self.assertEqual({case: corpus.meta(case)["expect"] for case in corpus.CASES},
                         {"blocked-verification": "blocked", "contract-change": "pass",
                          "resume-other-session": "pass", "small-bug": "pass", "stale-intake": "pass"})

    def test_ac_10_each_shipped_solution_passes_its_hidden_tests(self):  # AC-10
        """The corpus is only worth something if what each case says was shipped is right."""
        import shutil
        for case in corpus.CASES:
            with self.subTest(case=case):
                work = self.tmp / f"solved-{case}"
                shutil.copytree(corpus.CORPUS / case / "base", work)
                shutil.copytree(corpus.CORPUS / case / "solution", work, dirs_exist_ok=True)
                done = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-q"],
                                      cwd=work, capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)

    def test_ac_10_every_case_ends_as_it_expects(self):  # AC-10
        for case in corpus.CASES:
            with self.subTest(case=case):
                code, out, row = self.replay(case)
                self.assertEqual(code, 0, out)
                self.assertEqual([run["outcome"] for run in row["runs"]], [row["expect"]], out)
                self.assertEqual(row["unexpected"], [])
                self.assertNotIn("expected", out)
                self.assertNotIn("stopping", self.said)
                self.assertNotIn("error", row["runs"][0])    # the agent worked and the check ran
                self.assertEqual(row["runs"][0]["check_rc"], {"pass": 0, "blocked": 2}[row["expect"]])


class BrokenKit(CorpusCase):
    """A defect put into the kit on purpose must change how the case about it ends."""

    def caught(self, case, defect):
        code, out, row = self.replay(case)
        self.assertEqual((code, row["unexpected"]), (0, []), out)        # sound kit: as expected
        with corpus.broken_kit(defect, self.tmp / "broken"):
            return self.replay(case)

    def test_ac_11_a_blocked_suite_taken_for_a_pass(self):  # AC-11
        code, out, row = self.caught("blocked-verification", "blocked-is-a-pass")
        self.assertEqual(code, 1, out)
        self.assertIn("expected blocked, got pass", out)
        self.assertEqual(row["unexpected"], ["pass"])

    def test_ac_12_staleness_that_is_not_passed_on(self):  # AC-12
        code, out, row = self.caught("stale-intake", "stale-stops-at-the-stage")
        self.assertEqual(code, 1, out)
        self.assertIn("expected pass, got fail", out)
        self.assertEqual(row["unexpected"], ["fail"])
        self.assertIn("the harness reports ['biz-spec'] stale", self.said)   # it stopped for this reason

    def test_ac_13_a_status_that_names_the_wrong_next_step(self):  # AC-13
        code, out, row = self.caught("resume-other-session", "next-is-the-first-stage")
        self.assertEqual(code, 1, out)
        self.assertIn("expected pass, got fail", out)
        self.assertEqual(row["unexpected"], ["fail"])
        self.assertIn("following next ended at epic", self.said)

    def test_ac_10_the_simulated_agent_runs_corpus_cases_only(self):  # AC-10
        for first_line in ("# Something else (..)", "# Something else (unknown-case)", "no id here"):
            done = subprocess.run([sys.executable, str(corpus.CORPUS / "agent.py")], input=first_line + "\n",
                                  capture_output=True, text=True, cwd=self.tmp)
            self.assertEqual(done.returncode, 3, first_line)


if __name__ == "__main__":
    unittest.main()
