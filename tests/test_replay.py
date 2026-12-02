import json
import os
import subprocess
import sys
import textwrap
import tomllib
import unittest

from helpers import TempRepoCase
from aiharness import evals, feature, replay

FAKE_AGENT = textwrap.dedent('''
    import json, os, sys
    prompt = sys.stdin.read()
    with open(os.environ["FAKE_AGENT_LOG"], "a") as log:
        log.write(json.dumps({"eval": os.environ.get("AHK_EVAL"), "path0": os.environ["PATH"].split(os.pathsep)[0],
                              "hidden_seen": os.path.exists("tests/test_calc.py"), "prompt": prompt,
                              "rendered": os.path.exists("CLAUDE.md")}) + "\\n")
    if os.environ.get("FAKE_AGENT_MODE") != "lazy":
        open("calc.py", "w").write("def add(a, b):\\n    return a + b\\n")
    os.makedirs("tests", exist_ok=True)
    open("tests/test_calc.py", "w").write("raise SystemExit('the agent version must be replaced')\\n")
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
        self.commit_all("F1 done")

    def agent_runs(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]


class CaptureTest(ReplayCase):
    def test_capture_builds_a_case_from_a_shipped_feature(self):
        case_dir = replay.capture(self.repo, "F1")
        case = tomllib.loads((case_dir / "case.toml").read_text())
        state = feature.load(self.repo, "F1")
        self.assertEqual(case["base"], state["base"])
        self.assertEqual(sorted(case["hidden"]), ["tests/__init__.py", "tests/test_calc.py"])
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


class StatsTest(unittest.TestCase):
    def test_wilson_interval(self):
        self.assertEqual(evals.wilson(0, 10), (0.0, 0.278))
        self.assertEqual(evals.wilson(5, 10), (0.237, 0.763))
        self.assertEqual(evals.wilson(10, 10), (0.722, 1.0))

    def test_sign_test(self):
        self.assertEqual(evals.sign_test(5, 0), 0.0625)
        self.assertEqual(evals.sign_test(3, 3), 1.0)
        self.assertEqual(evals.sign_test(0, 0), 1.0)


if __name__ == "__main__":
    unittest.main()
