"""Acceptance tests for eval-release-gate, the measurement half: a replay or A/B result carries a manifest,
the A/B order is balanced by a seed, the report counts every outcome, and a case can state what it expects."""
import io
import json
import os
import re
import sys
import unittest
from contextlib import redirect_stdout

from test_replay import ReplayCase
from aiharness import cli, config, feature, replay


class GateCase(ReplayCase):
    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        os.chdir(self.repo)

    def tearDown(self):
        os.chdir(self._cwd)
        super().tearDown()

    def ahk(self, *args):
        with redirect_stdout(io.StringIO()) as out:
            code = cli.main(list(args))
        return code, out.getvalue()

    def last_result(self, suite="replay"):
        runs = sorted((self.repo / ".harness" / "evals" / "runs").glob(f"*{suite}*/result.json"),
                      key=lambda p: p.stat().st_mtime)
        return json.loads(runs[-1].read_text())


def summary_of(*outcomes, seconds=None):
    """A replay result of one case whose trials ended with these outcomes."""
    runs = [{"trial": n + 1, "outcome": outcome, "seconds": (seconds or [1.0] * len(outcomes))[n],
             **({"error": "agent could not start: claude: No such file or directory"} if outcome == "blocked" else {})}
            for n, outcome in enumerate(outcomes)]
    row = {"id": "F1", "title": "Add two numbers", **replay._summary(runs, spread=True), "runs": runs}
    return {"kit": "0.7.1 (abc1234)", "run": "r1", "cases": [row], "overall": replay._summary(runs)}


class Manifest(GateCase):

    def test_ac_1_a_replay_result_has_a_manifest(self):  # AC-1
        replay.capture(self.repo, "F1")
        code, out = self.ahk("eval", "replay", "--trials", "2")
        self.assertEqual(code, 0, out)
        manifest = self.last_result()["manifest"]
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["trials"], 2)
        self.assertEqual(manifest["suite"], "replay")
        self.assertEqual(manifest["mode"], "company")
        self.assertIn("profile", manifest)
        self.assertEqual(manifest["agent"]["program"], os.path.basename(sys.executable))
        self.assertRegex(manifest["agent"]["digest"], r"^[0-9a-f]{64}$")
        self.assertNotIn("fake_agent.py", json.dumps(manifest))   # the arguments stay out of a result
        self.assertEqual([c["id"] for c in manifest["cases"]], ["F1"])
        self.assertRegex(manifest["cases"][0]["hash"], r"^[0-9a-f]{64}$")
        self.assertRegex(manifest["scoring"], r"^[0-9a-f]{64}$")
        self.assertEqual(manifest["kit"], self.last_result()["kit"])
        self.assertNotIn("seed", manifest)                   # a replay has one arm: nothing to order

    def test_ac_2_the_hash_of_a_case_follows_its_content(self):  # AC-2
        case_dir = replay.capture(self.repo, "F1")
        feature.init_feature(self.repo, "F2", title="Subtract", size="small")
        (feature.feature_dir(self.repo, "F2") / "feature.md").write_text("## Story\nsub(a, b) returns the difference.\n")
        self.write("calc2.py", "def sub(a, b):\n    return a - b\n")
        self.write("tests/test_calc2.py", "import unittest\nfrom calc2 import sub\n\n\nclass SubTest(unittest.TestCase):\n"
                                          "    def test_sub(self):\n        self.assertEqual(sub(5, 3), 2)\n")
        self.commit_all("F2 done")
        replay.capture(self.repo, "F2")
        hashes = lambda: {c["id"]: c["hash"] for c in replay._manifest(
            config.load(self.repo), replay.load_cases(self.repo), 1, "replay")["cases"]}
        before = hashes()
        self.assertEqual(hashes(), before)                   # untouched: the same hashes
        (case_dir / ".DS_Store").write_text("not part of the case")
        self.assertEqual(hashes(), before)                   # what merely lies in the folder does not count
        hidden = case_dir / "hidden" / "tests" / "test_calc.py"
        hidden.write_text(hidden.read_text().replace("add(2, 3), 5", "add(2, 2), 4"))
        after = hashes()
        self.assertNotEqual(after["F1"], before["F1"])
        self.assertEqual(after["F2"], before["F2"])          # the untouched case keeps its hash
        scoring = replay.replay(self.repo)["manifest"]["scoring"]
        with (self.repo / ".harness" / "harness.toml").open("a") as cfg:
            cfg.write("[verify]\ntimeout_seconds = 99\n")
        self.assertNotEqual(replay.replay(self.repo)["manifest"]["scoring"], scoring)


class ArmOrder(GateCase):

    def test_ac_3_the_ab_order_is_balanced_and_repeats_with_the_seed(self):  # AC-3
        replay.capture(self.repo, "F1")
        code, out = self.ahk("eval", "ab", "--trials", "4", "--seed", "7")
        self.assertEqual(code, 0, out)
        result = self.last_result("ab")
        self.assertEqual(result["manifest"]["seed"], 7)
        orders = [run["order"] for run in result["arms"]["kit"]["cases"][0]["runs"]]
        self.assertEqual(orders, [run["order"] for run in result["arms"]["bare"]["cases"][0]["runs"]])
        self.assertEqual(sum(order[0] == "kit" for order in orders), 2)
        self.assertEqual(sum(order[0] == "bare" for order in orders), 2)
        self.assertEqual(orders, replay.arm_order(7, "F1", 4))                 # the same run again: the same orders
        ran = ["kit" if run["rendered"] else "bare" for run in self.agent_runs()]
        self.assertEqual(ran, [arm for order in orders for arm in order])      # and it is the order they ran in
        self.assertNotEqual([replay.arm_order(7, c, 4) for c in "abcde"], [replay.arm_order(8, c, 4) for c in "abcde"])

    def test_ac_4_and_7_a_run_without_a_seed_prints_the_one_it_drew(self):  # AC-4 AC-7
        replay.capture(self.repo, "F1")
        code, out = self.ahk("eval", "ab", "--trials", "1")
        self.assertEqual(code, 0, out)
        drawn = re.search(r"seed (\d+)", out)
        self.assertIsNotNone(drawn, out)
        self.assertEqual(self.last_result("ab")["manifest"]["seed"], int(drawn.group(1)))
        self.assertIn("only checks that the pipeline works", out)               # one trial per arm
        self.assertIn("controlled comparison", out)
        self.assertNotIn("only checks that the pipeline works",
                         replay.ab_report({**self.last_result("ab"), "manifest": {"trials": 3, "seed": 1}}))


class Report(unittest.TestCase):

    def test_ac_5_the_report_counts_every_outcome(self):  # AC-5
        text = replay.report(summary_of("pass", "fail", "blocked"))
        self.assertIn("pass 1 · fail 1 · blocked 1", text)
        self.assertIn("blocked (trial 3): agent could not start: claude: No such file or directory", text)
        self.assertNotIn("blocked (trial", replay.report(summary_of("pass", "fail")))

    def test_ac_5_a_result_of_the_previous_release_still_reads(self):  # AC-5
        old_row = {"id": "F1", "title": "Add", "trials": 2, "decisive": 1, "passes": 1, "pass_rate": 1.0,
                   "interval": [0.2, 1.0], "tokens": 100, "cost": 0.5, "seconds": 3.0,
                   "runs": [{"trial": 1, "outcome": "pass"}, {"trial": 2, "outcome": "blocked", "error": "no agent"}]}
        overall = {k: v for k, v in old_row.items() if k not in ("id", "title", "runs")}
        old = {"kit": "0.7.0 (543bd25)", "run": "r0", "cases": [old_row], "overall": overall}
        text = replay.report(old)
        self.assertIn("F1: pass 1 · fail 0 · blocked 1", text)
        self.assertIn("blocked (trial 2): no agent", text)
        self.assertEqual(replay.compare(summary_of("pass"), old)["regressions"], [])
        arms = {arm: {"cases": [old_row], "overall": overall} for arm in replay.ARMS}
        text = replay.ab_report({"kit": "0.7.0 (543bd25)", "run": "r0", "arms": arms,
                                 "compare": {"better": 0, "worse": 0, "p": 1.0}})
        self.assertIn("with the kit 1/1 · without 1/1", text)
        self.assertIn("with the kit: pass 1 · fail 0 · blocked 1 · without: pass 1 · fail 0 · blocked 1", text)
        self.assertIn("blocked (without, trial 2): no agent", text)
        self.assertNotIn("seed", text)

    def test_ac_5_a_blocked_reason_is_cleaned_before_it_is_shown(self):  # AC-5
        from unittest import mock
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(replay, "_attempt", return_value={
                "outcome": "blocked", "error": "agent failed: \x1b[31mAuthorization: Bearer abcdefghijklmnopqrstuvwxyz123456\n"}):
            run = replay._trial(Path(tmp), {"id": "F1"}, 1, Path(tmp) / "run", {}, keep=True)
        self.assertNotIn("\x1b", run["error"])
        self.assertNotIn("\n", run["error"])
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz123456", run["error"])

    def test_ac_6_the_percentile_is_a_measured_value_by_nearest_rank(self):  # AC-6
        from aiharness import evals
        self.assertEqual(evals.percentile(range(1, 102), 50), 51)     # rank ceil(0.5 * 101) = 51
        self.assertEqual(evals.percentile(range(1, 102), 100), 101)
        self.assertEqual(evals.percentile([3.0, 1.0, 2.0], 95), 3.0)
        self.assertIsNone(evals.percentile([], 50))

    def test_ac_6_percentiles_appear_with_five_trials(self):  # AC-6
        five = replay.report(summary_of(*["pass"] * 5, seconds=[10.0, 20.0, 30.0, 40.0, 100.0]))
        line = next(line for line in five.splitlines() if line.strip().startswith("F1:"))
        self.assertIn("p50 30.0s", line)
        self.assertIn("p95 100.0s", line)
        four = replay.report(summary_of(*["pass"] * 4, seconds=[10.0, 20.0, 30.0, 40.0]))
        self.assertNotIn("p50", four)
        self.assertNotIn("p95", four)
        overall = next(line for line in five.splitlines() if line.strip().startswith("overall:"))
        self.assertNotIn("p50", overall)                     # the overall row spans cases
        blocked = replay.report(summary_of(*["pass"] * 4, "blocked", seconds=[10.0, 20.0, 30.0, 40.0, 0.1]))
        self.assertNotIn("p50", blocked)                     # four scored trials: the blocked one does not count


class ScoringAfterAHarnessRun(unittest.TestCase):

    def test_ac_10_the_verify_result_of_a_run_with_an_active_feature_is_found(self):  # AC-10
        """An agent that follows the harness starts a feature; `ahk verify` then writes into its folder."""
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            wt = Path(tmp)
            self.assertIsNone(replay._verify_outcome(wt, set()))
            result = wt / ".harness" / "features" / "F9" / "verify" / "001" / "result.json"
            result.parent.mkdir(parents=True)
            result.write_text(json.dumps({"outcome": "pass"}))
            self.assertEqual(replay._verify_outcome(wt, set()), "pass")
            self.assertIsNone(replay._verify_outcome(wt, replay._verify_results(wt)))   # it was there before

    def test_ac_8_a_result_the_agent_left_in_the_worktree_is_not_the_check_s(self):  # AC-8
        """Dated in the future, in either folder: it was there before the check, so it does not count."""
        import tempfile
        import time
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            wt = Path(tmp)
            for planted in (wt / ".harness" / "verify" / "999" / "result.json",
                            wt / ".harness" / "features" / "x" / "verify" / "1" / "result.json"):
                planted.parent.mkdir(parents=True)
                planted.write_text(json.dumps({"outcome": "pass"}))
                os.utime(planted, (time.time() + 3600, time.time() + 3600))
            before = replay._verify_results(wt)
            self.assertIsNone(replay._verify_outcome(wt, before))              # the check wrote nothing: blocked
            real = wt / ".harness" / "verify" / "001" / "result.json"
            real.parent.mkdir(parents=True)
            real.write_text(json.dumps({"outcome": "blocked"}))
            self.assertEqual(replay._verify_outcome(wt, before), "blocked")    # the check's word, not the newest date


class Expectation(GateCase):

    def test_ac_8_a_case_that_ends_unlike_its_expectation_fails_the_replay(self):  # AC-8
        self.assertEqual(self.ahk("eval", "capture", "F1", "--expect", "blocked")[0], 0)
        code, out = self.ahk("eval", "replay")
        self.assertEqual(code, 1, out)
        self.assertIn("expected blocked, got pass", out)
        self.assertEqual(self.last_result()["unexpected"], ["F1"])
        os.environ["FAKE_AGENT_MODE"] = "crash"              # the agent cannot work: the trial is blocked
        code, out = self.ahk("eval", "replay")
        self.assertEqual(code, 0, out)
        self.assertNotIn("expected", out)
        self.assertEqual(self.last_result()["unexpected"], [])
        self.assertEqual(self.ahk("eval", "capture", "F1")[0], 0)              # captured again: it keeps the expectation
        self.assertEqual(replay.load_cases(self.repo)[0]["expect"], "blocked")
        with self.assertRaises(SystemExit):
            self.ahk("eval", "capture", "F1", "--expect", "sometimes")
        case_file = replay.cases_dir(self.repo) / "F1" / "case.toml"
        case_file.write_text("id = [\n")                     # a damaged case is replaced, not a reason to stop
        self.assertEqual(self.ahk("eval", "capture", "F1")[0], 0)
        self.assertNotIn("expect", replay.load_cases(self.repo)[0])

    def test_ac_9_a_case_without_an_expectation_behaves_as_before(self):  # AC-9
        replay.capture(self.repo, "F1")
        os.environ["FAKE_AGENT_MODE"] = "lazy"
        code, out = self.ahk("eval", "replay")
        self.assertEqual(code, 0, out)
        self.assertIn("pass 0 · fail 1 · blocked 0", out)
        self.assertNotIn("expected", out)


if __name__ == "__main__":
    unittest.main()
