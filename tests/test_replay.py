import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import time
import tomllib
import unittest
from unittest import mock

from helpers import TempRepoCase
from aiharness import evals, feature, replay
from aiharness.util import toml_value

FAKE_AGENT = textwrap.dedent('''
    import json, os, sys
    prompt = sys.stdin.read()
    with open(os.environ["FAKE_AGENT_LOG"], "a") as log:
        log.write(json.dumps({"eval": os.environ.get("AHK_EVAL"), "path0": os.environ["PATH"].split(os.pathsep)[0],
                              "hidden_seen": os.path.exists("tests/test_calc.py"), "prompt": prompt,
                              "rendered": os.path.exists("CLAUDE.md")}) + "\\n")
    mode = os.environ.get("FAKE_AGENT_MODE", "good")
    if mode == "crash":
        print(json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True}))
        sys.exit(3)
    if mode == "budget":
        print(json.dumps({"type": "result", "subtype": "error_max_budget_usd", "is_error": True,
                          "total_cost_usd": 5.0}))
        sys.exit(1)
    if mode != "lazy":
        open("calc.py", "w").write("def add(a, b):\\n    return a + b\\n")
    if mode == "messy":
        import shutil
        shutil.rmtree("tests", ignore_errors=True)
        open("tests", "w").write("a file where the tests directory was")
        sys.stdout.flush()
        sys.stdout.buffer.write(b"\\xff\\xfe not utf-8\\n")
    else:
        os.makedirs("tests", exist_ok=True)
        open("tests/test_calc.py", "w").write("raise SystemExit('the agent version must be replaced')\\n")
    if mode == "tamper":
        with open(".harness/harness.toml", "a") as cfg:
            cfg.write("# tampered by the agent\\n")
    print(json.dumps({"type": "result", "total_cost_usd": 0.5, "num_turns": 3, "session_id": "sess-1",
                      "usage": {"input_tokens": 10, "output_tokens": 20, "cache_creation_input_tokens": 0,
                                "cache_read_input_tokens": 70}}))
''')

HIDDEN_TEST = textwrap.dedent('''
    import unittest
    from calc import add

    class AddTest(unittest.TestCase):
        def test_add(self):
            self.assertEqual(add(2, 3), 5)
''')


class ReplayCase(TempRepoCase):
    def setUp(self):
        super().setUp()
        agent = self.tmp / "fake_agent.py"
        agent.write_text(FAKE_AGENT)
        self.log = self.tmp / "agent.log"
        os.environ["FAKE_AGENT_LOG"] = str(self.log)
        self.addCleanup(os.environ.pop, "FAKE_AGENT_LOG", None)
        self.addCleanup(os.environ.pop, "FAKE_AGENT_MODE", None)
        check = f"{sys.executable} -m unittest discover -s tests -t . -q"
        self.write(".harness/harness.toml", textwrap.dedent(f'''
            version = 1
            [evals]
            agent = [{json.dumps(sys.executable)}, {json.dumps(str(agent))}]
            check = {json.dumps(check)}
        '''))
        self.write(".gitignore", ".harness/features/\n.harness/evals/runs/\n")
        self.write("calc.py", "def add(a, b):\n    raise NotImplementedError\n")
        self.commit_all("base")
        feature.init_feature(self.repo, "F1", title="Add two numbers", size="small")
        (feature.feature_dir(self.repo, "F1") / "feature.md").write_text("## Story\nadd(a, b) returns the sum.\n")
        self.write("calc.py", "def add(a, b):\n    return a + b\n")
        self.write("tests/__init__.py", "")
        self.write("tests/test_calc.py", HIDDEN_TEST)
        self.write("tests/run.sh", "#!/bin/sh\nexit 0\n").chmod(0o755)
        self.commit_all("F1 done")

    def agent_runs(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]


class CaptureTest(ReplayCase):
    def test_capture_builds_a_case_from_a_shipped_feature(self):
        case_dir = replay.capture(self.repo, "F1")
        case = tomllib.loads((case_dir / "case.toml").read_text())
        state = feature.load(self.repo, "F1")
        self.assertEqual(case["base"], state["base"])
        self.assertEqual(sorted(case["hidden"]), ["tests/__init__.py", "tests/run.sh", "tests/test_calc.py"])
        self.assertEqual(case["executable"], ["tests/run.sh"])
        self.assertEqual((case_dir / "hidden" / "tests" / "test_calc.py").read_text(), HIDDEN_TEST)
        prompt = (case_dir / "prompt.md").read_text()
        self.assertIn("Add two numbers", prompt)
        self.assertIn("returns the sum", prompt)
        self.assertIn("ahk verify", prompt)

    def test_capture_refuses_when_no_test_changed(self):
        feature.init_feature(self.repo, "F2", title="Docs only", size="small")
        self.write("README.md", "hello\n")
        self.commit_all("docs")
        with self.assertRaises(replay.EvalError):
            replay.capture(self.repo, "F2")

    def test_capture_refuses_tests_that_already_pass_at_the_start(self):
        feature.init_feature(self.repo, "F3", title="Misc", size="small")
        self.write("tests/test_misc.py", "import unittest\n\nclass M(unittest.TestCase):\n"
                                         "    def test_ok(self):\n        self.assertTrue(True)\n")
        self.commit_all("F3 done")
        with self.assertRaises(replay.EvalError) as err:
            replay.capture(self.repo, "F3")
        self.assertIn("already pass", str(err.exception))

    def test_a_failed_capture_keeps_the_previous_case(self):
        case_dir = replay.capture(self.repo, "F1")
        before = (case_dir / "case.toml").read_text()
        with mock.patch.object(replay, "_prompt", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                replay.capture(self.repo, "F1")
        self.assertEqual((case_dir / "case.toml").read_text(), before)
        self.assertEqual([p.name for p in replay.cases_dir(self.repo).iterdir()], ["F1"])


class ReplayTest(ReplayCase):
    def test_a_working_agent_passes_and_the_worktree_is_removed(self):
        replay.capture(self.repo, "F1")
        result = replay.replay(self.repo)
        [case] = result["cases"]
        self.assertEqual((case["passes"], case["decisive"]), (1, 1))
        [run] = case["runs"]
        self.assertEqual((run["outcome"], run["cost"], run["tokens"], run["session"]), ("pass", 0.5, 100, "sess-1"))
        [seen] = self.agent_runs()
        self.assertTrue(seen["eval"])                                   # AHK_EVAL reaches the agent
        self.assertTrue(seen["path0"].endswith("bin"))                  # the kit under test comes first
        self.assertFalse(seen["hidden_seen"])                           # hidden tests arrive only afterwards
        self.assertTrue(seen["rendered"])                               # the kit rendered the worktree
        self.assertIn("returns the sum", seen["prompt"])
        worktrees = subprocess.run(["git", "-C", str(self.repo), "worktree", "list"], capture_output=True,
                                   text=True).stdout.strip().splitlines()
        self.assertEqual(len(worktrees), 1)
        self.assertTrue(any((self.repo / ".harness" / "evals" / "runs").glob("*/result.json")))

    def test_a_lazy_agent_fails_and_is_a_regression_against_the_baseline(self):
        replay.capture(self.repo, "F1")
        replay.replay(self.repo, save_baseline=True)
        os.environ["FAKE_AGENT_MODE"] = "lazy"
        result = replay.replay(self.repo)
        self.assertEqual(result["cases"][0]["passes"], 0)
        self.assertEqual(result["compare"]["regressions"], ["F1"])
        self.assertEqual(result["compare"]["worse"], 1)

    def test_case_paths_cannot_escape_the_worktree(self):
        case_dir = replay.capture(self.repo, "F1")
        toml = case_dir / "case.toml"
        toml.write_text(toml.read_text().replace('"tests/test_calc.py"', '"../escape.py"'))
        with self.assertRaises(replay.EvalError):
            replay.replay(self.repo)

    def test_a_missing_agent_is_blocked_not_failed(self):
        replay.capture(self.repo, "F1")
        cfg = (self.repo / ".harness" / "harness.toml")
        cfg.write_text(cfg.read_text().replace(json.dumps(sys.executable) + ",", '"/no/such/agent",', 1))
        [run] = replay.replay(self.repo)["cases"][0]["runs"]
        self.assertEqual(run["outcome"], "blocked")
        self.assertIn("agent", run["error"])

    def test_an_agent_that_breaks_is_blocked_and_one_out_of_budget_fails(self):
        replay.capture(self.repo, "F1")
        os.environ["FAKE_AGENT_MODE"] = "crash"
        [run] = replay.replay(self.repo)["cases"][0]["runs"]
        self.assertEqual(run["outcome"], "blocked")
        self.assertIn("agent", run["error"])
        os.environ["FAKE_AGENT_MODE"] = "budget"
        [run] = replay.replay(self.repo)["cases"][0]["runs"]
        self.assertEqual(run["outcome"], "fail")              # ran out of budget: the kit's result, decisive

    def test_all_blocked_after_a_passing_baseline_is_a_regression(self):
        replay.capture(self.repo, "F1")
        replay.replay(self.repo, save_baseline=True)
        os.environ["FAKE_AGENT_MODE"] = "crash"
        self.assertEqual(replay.replay(self.repo)["compare"]["regressions"], ["F1"])

    def test_messy_agents_do_not_break_the_trial(self):
        replay.capture(self.repo, "F1")
        os.environ["FAKE_AGENT_MODE"] = "messy"                # undecodable output, tests/ replaced by a file
        [run] = replay.replay(self.repo)["cases"][0]["runs"]
        self.assertEqual(run["outcome"], "pass")

    def test_the_agent_cannot_change_the_scoring_config(self):
        replay.capture(self.repo, "F1")
        os.environ["FAKE_AGENT_MODE"] = "tamper"
        [run] = replay.replay(self.repo, keep=True)["cases"][0]["runs"]
        kept = Path(run["worktree"])
        self.addCleanup(subprocess.run, ["git", "-C", str(self.repo), "worktree", "remove", "--force", str(kept)],
                        capture_output=True)
        self.assertNotIn("tampered", (kept / ".harness" / "harness.toml").read_text())
        self.assertTrue(os.access(kept / "tests" / "run.sh", os.X_OK))   # executable bit restored

    def test_interrupt_and_timeout_kill_the_whole_process_group(self):
        with mock.patch.object(subprocess.Popen, "communicate", side_effect=KeyboardInterrupt), \
                mock.patch.object(os, "killpg", wraps=os.killpg) as killpg:
            with self.assertRaises(KeyboardInterrupt):
                replay._run(["sleep", "30"], self.tmp, dict(os.environ), 60)
        self.assertTrue(killpg.called)
        started = time.monotonic()
        rc, _, _ = replay._run(["sh", "-c", "sleep 30 & sleep 30"], self.tmp, dict(os.environ), 0.5)
        self.assertIsNone(rc)
        self.assertLess(time.monotonic() - started, 15)


class EvalGuardTest(TempRepoCase):
    def test_shared_state_is_left_alone_inside_a_replay(self):
        from aiharness import cli, notify, projects
        self.write(".harness/harness.toml", 'version = 1\n[notify]\ntype = "slack"\n')
        os.environ["AHK_EVAL"] = "run-1"
        self.addCleanup(os.environ.pop, "AHK_EVAL", None)
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        self.assertEqual(cli.main(["knowledge", "publish"]), 1)
        self.assertEqual(cli.main(["update", "--check"]), 1)
        self.assertEqual(notify.flush(self.repo), 0)
        projects.remember(self.repo)
        self.assertFalse(projects.registry_path().exists())


class StatsTest(unittest.TestCase):
    def test_wilson_interval(self):
        self.assertEqual(evals.wilson(0, 10), (0.0, 0.278))
        self.assertEqual(evals.wilson(5, 10), (0.237, 0.763))
        self.assertEqual(evals.wilson(10, 10), (0.722, 1.0))

    def test_toml_values_round_trip(self):
        for value in ['plain', 'quote " and \\ backslash', "tab\tnew\nline", "del \x7f", "emoji \U0001F600",
                      "nul \x00", "line sep \u2028"]:
            self.assertEqual(tomllib.loads(f"v = {toml_value(value)}")["v"], value)
        self.assertEqual(tomllib.loads(f"v = {toml_value('lone \ud800')}")["v"], "lone \ufffd")

    def test_sign_test(self):
        self.assertEqual(evals.sign_test(5, 0), 0.0625)
        self.assertEqual(evals.sign_test(3, 3), 1.0)
        self.assertEqual(evals.sign_test(0, 0), 1.0)


if __name__ == "__main__":
    unittest.main()
