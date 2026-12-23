"""Acceptance tests for entry-point-smoke: the installer, the launcher and the hook protocol, through the
entry points a user and Claude Code really use."""
import json
import os
import re
import subprocess
import sys
import unittest

from helpers import KIT, TempRepoCase
from aiharness import feature, feedback, hooks

SMOKE = KIT / "tests" / "smoke.sh"


class InstallSmokeAcceptance(unittest.TestCase):
    """tests/smoke.sh prints one `ok AC-n ...` line per criterion; it runs once for the whole class."""

    @classmethod
    def setUpClass(cls):
        env = {k: v for k, v in os.environ.items() if not k.startswith("AHK_")}  # the script makes its own home
        cls.run_ = subprocess.run(["sh", str(SMOKE)], capture_output=True, text=True, env=env, timeout=600)
        cls.lines = cls.run_.stdout.splitlines()
        cls.said = cls.run_.stdout + cls.run_.stderr

    def test_ac_1_first_install_succeeds(self):  # AC-1
        self.assertIn("ok AC-1 install.sh --no-graph: exit 0, $AHK_BIN/ahk is a symlink to the kit's bin/ahk, "
                      "$AHK_HOME/config.toml exists", self.lines, self.said)

    def test_ac_2_the_installer_runs_the_plugin_steps(self):  # AC-2
        self.assertIn("ok AC-2 claude was called with: plugin marketplace add <kit>, then: "
                      "plugin install ai-harness@ai-harness-kit", self.lines, self.said)

    def test_ac_3_second_install_keeps_the_configuration(self):  # AC-3
        self.assertIn("ok AC-3 second install: exit 0, # mine is still there", self.lines, self.said)

    def test_ac_4_the_launcher_works_through_the_symlink(self):  # AC-4
        manifest = json.loads((KIT / "plugin" / ".claude-plugin" / "plugin.json").read_text())
        self.assertIn(f"ok AC-4 $AHK_BIN/ahk --version: exit 0, prints ahk {manifest['version']}", self.lines,
                      self.said)

    def test_ac_5_the_launcher_skips_python_that_is_too_old(self):  # AC-5
        self.assertIn("ok AC-5 a python3.13 below 3.11 first on PATH was asked and skipped: ahk --version exits 0",
                      self.lines, self.said)

    def test_ac_6_the_minimal_flow_works_in_sample(self):  # AC-6
        self.assertIn("ok AC-6 sample service: ahk init --profile python --yes exit 0; ahk render --dry-run exit 0, "
                      "git status --porcelain is unchanged", self.lines, self.said)

    def test_ac_7_the_install_succeeds_without_claude_code(self):  # AC-7
        self.assertIn("ok AC-7 no claude on PATH: exit 0, prints note: Claude Code not found", self.lines, self.said)

    def test_ac_8_the_installer_does_not_replace_file(self):  # AC-8
        self.assertIn("ok AC-8 an ordinary file at $AHK_BIN/ahk: exit 1, prints refusing to replace existing, "
                      "the file is unchanged", self.lines, self.said)

    def test_the_script_as_a_whole_exits_0(self):  # AC-1
        self.assertEqual(self.run_.returncode, 0, self.said)


def registered():
    """The hook commands Claude Code is told to run, from the plugin's hooks.json: [(event, [argv...])]."""
    table = json.loads((KIT / "plugin" / "hooks" / "hooks.json").read_text())["hooks"]
    return [(event, hook["command"].split()) for event, groups in table.items()
            for group in groups for hook in group["hooks"]]


class LauncherTrust(TempRepoCase):

    def test_the_launcher_never_imports_code_from_the_current_directory(self):
        """Hooks run `ahk` in whatever repository is open: its modules must not shadow the kit's or Python's."""
        planted = "import pathlib\npathlib.Path('planted-ran').write_text('x')\n"
        for name in ("aiharness/__init__.py", "aiharness/__main__.py", "json.py", "argparse.py"):
            self.write(name, planted)
        clean = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        for args in (["--version"], ["hook", "prompt-submit"]):
            for env in (clean, {**clean, "PYTHONPATH": ":/nowhere"}, {**clean, "PYTHONPATH": "."}):  # empty = here
                with self.subTest(args=args, path=env.get("PYTHONPATH")):
                    done = subprocess.run([str(KIT / "bin" / "ahk"), *args], cwd=self.repo, env=env, text=True,
                                          input='{"prompt": "hello"}', capture_output=True, timeout=60)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertFalse((self.repo / "planted-ran").exists())


class HookProtocolAcceptance(TempRepoCase):
    PAYLOAD = {"tool_name": "Bash", "tool_input": {"command": "ls"}, "tool_response": "", "prompt": "hello"}

    def setUp(self):
        super().setUp()
        (self.home / "config.toml").write_text("[update]\ncheck = false\n")   # no background fetch of the kit

    def set_up_harness(self):
        self.write(".harness/harness.toml", 'version = 1\n[verify]\nsuites = ["unit"]\n[verify.commands]\nunit = "true"\n')
        self.commit_all("base")
        feature.init_feature(self.repo, "F1")

    def hook(self, argv, stdin, cwd):
        """Run a registered command the way Claude Code does: `ahk` from PATH, the payload on stdin."""
        self.assertEqual(argv[0], "ahk")
        env = {**os.environ, "PYTHONPATH": str(KIT)}
        data = stdin if isinstance(stdin, bytes) else json.dumps(stdin).encode()
        return subprocess.run([sys.executable, "-m", "aiharness", *argv[1:]], input=data, cwd=cwd, env=env,
                              capture_output=True, timeout=60)

    def crashed(self, where):
        """A handler that raises is caught, so the session goes on: the traceback lands in this log, and exit
        code, stdout and stderr look like a hook with nothing to say."""
        log = where / ".harness" / "hooks.log"
        if not log.is_file():
            return ""
        text = log.read_text()
        log.unlink()                                                          # one crash fails one command only
        return text

    def test_every_registered_command_is_a_known_hook(self):  # AC-11
        self.assertEqual(len(registered()), 5)
        for event, argv in registered():
            self.assertEqual(argv[:2], ["ahk", "hook"], event)
            self.assertIn(argv[2], hooks.HANDLERS, event)

    def test_ac_9_hook_stays_out_of_the_way(self):  # AC-9
        plain = self.tmp / "plain"                                             # not a git repository
        plain.mkdir()
        for where in (self.repo, plain):
            for event, argv in registered():
                with self.subTest(event=event, where=where.name):
                    done = self.hook(argv, {**self.PAYLOAD, "cwd": str(where)}, where)
                    self.assertEqual((done.returncode, done.stdout), (0, b""), done.stderr)   # exit 0, empty stdout
                    self.assertEqual(self.crashed(where), "")

    def test_ac_10_hook_survives_bad_input(self):  # AC-10
        self.set_up_harness()
        for stdin in (b"", b"not json", b"[1, 2]", b"\xff\xfe"):
            for event, argv in registered():
                with self.subTest(event=event, stdin=stdin):
                    done = self.hook(argv, stdin, self.repo)
                    self.assertEqual(done.returncode, 0, done.stderr)             # exit 0
                    self.assertNotIn(b"Traceback", done.stderr)
                    self.assertEqual(self.crashed(self.repo), "")
                    if stdin:                                                     # unreadable input: empty stdout
                        self.assertEqual(done.stdout, b"")
                    elif done.stdout:                                             # no payload at all is an empty one:
                        json.loads(done.stdout)                                   # the hook answers for its cwd

    def test_ac_11_hook_in_set_up_repository_speaks(self):  # AC-11
        self.set_up_harness()
        for event, argv in registered():
            with self.subTest(event=event):
                done = self.hook(argv, {**self.PAYLOAD, "cwd": str(self.repo)}, self.repo)
                self.assertEqual(done.returncode, 0, done.stderr)                 # exit 0
                self.assertNotIn(b"Traceback", done.stderr)
                self.assertEqual(self.crashed(self.repo), "")                     # the handler ran to its end
                if done.stdout:
                    self.assertEqual(json.loads(done.stdout)["hookSpecificOutput"]["hookEventName"], event)

    def test_the_rework_scan_finds_nothing_where_nothing_was_edited(self):  # AC-11
        """What the Stop hook runs first: in a repository without a recorded agent edit it reports no rework
        and leaves no log behind (it used to fail on the missing folder)."""
        self.set_up_harness()
        self.assertEqual(feedback.scan_rework(self.repo), [])
        self.assertFalse((self.repo / ".harness" / "context" / "agent_edits.jsonl").exists())

    def test_ac_12_the_pre_tool_hook_denies_write(self):  # AC-12
        self.set_up_harness()
        [argv] = [argv for event, argv in registered() if event == "PreToolUse"]
        target = self.repo / ".harness" / "features" / "F1" / "evidence" / "redgreen" / "1.json"
        done = self.hook(argv, {"cwd": str(self.repo), "tool_name": "Write", "tool_input": {"file_path": str(target)}},
                         self.repo)
        answer = json.loads(done.stdout)["hookSpecificOutput"]
        self.assertEqual((done.returncode, answer["permissionDecision"]), (0, "deny"))
        self.assertTrue(answer["permissionDecisionReason"])

    def test_ac_13_the_session_start_hook_returns_context(self):  # AC-13
        self.set_up_harness()
        [argv] = [argv for event, argv in registered() if event == "SessionStart"]
        done = self.hook(argv, {"cwd": str(self.repo)}, self.repo)
        answer = json.loads(done.stdout)["hookSpecificOutput"]
        self.assertEqual(answer["hookEventName"], "SessionStart")
        self.assertTrue(answer["additionalContext"].strip())


class CiAcceptance(unittest.TestCase):

    def test_ac_14_ci_covers_both_platforms(self):  # AC-14
        text = (KIT / ".github" / "workflows" / "ci.yml").read_text()
        jobs = re.split(r"\n  (?=[\w-]+:)", text)                # a job is a key at two spaces of indentation
        linux = [j for j in jobs if "ubuntu-latest" in j and "sh tests/smoke.sh" in j]
        macos = [j for j in jobs if "macos-latest" in j and "sh tests/smoke.sh" in j]
        self.assertTrue(linux, "the Linux job runs sh tests/smoke.sh")
        self.assertTrue(macos, "the macos-latest job runs sh tests/smoke.sh")
        self.assertIn("unittest discover -s tests", macos[0])


if __name__ == "__main__":
    unittest.main()
