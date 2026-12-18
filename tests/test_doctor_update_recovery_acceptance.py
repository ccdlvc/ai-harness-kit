"""Acceptance tests for doctor-update-recovery: `ahk update` reports the checkout and the plugin separately
and retries the plugin step; `ahk doctor` gives every check a status and an action, as text and as JSON."""
import io
import json
import os
import re
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from helpers import KIT, TempRepoCase
from aiharness import cli, doctor, update
from aiharness import judge as judge_mod

# A `claude` that writes down its arguments; `plugin update` fails while the file `broken` exists,
# with that file's content on stderr.
CLAUDE = """#!/bin/sh
echo "$*" >> "{log}"
case "$*" in "plugin update "*) if [ -f "{broken}" ]; then cat "{broken}" >&2; exit 1; fi ;; esac
exit 0
"""


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


class CliCase(TempRepoCase):
    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        os.chdir(self.repo)

    def tearDown(self):
        os.chdir(self._cwd)
        super().tearDown()

    def run_cli(self, *args):
        with redirect_stdout(io.StringIO()) as out:
            code = cli.main(list(args))
        return code, out.getvalue()


class UpdateRecoveryAcceptance(CliCase):
    """The kit is a clone one commit behind its (local, bare) remote."""

    def setUp(self):
        super().setUp()
        remote = self.tmp / "remote.git"
        _git(self.tmp, "init", "-q", "--bare", "-b", "main", str(remote))
        self.kit = self.tmp / "kit"
        other = self.tmp / "other"
        for clone in (self.kit, other):
            _git(self.tmp, "clone", "-q", str(remote), str(clone))
            _git(clone, "config", "user.email", "t@example.com")
            _git(clone, "config", "user.name", "T")
        (self.kit / "a.txt").write_text("1\n")
        _git(self.kit, "add", "-A")
        _git(self.kit, "commit", "-qm", "one")
        _git(self.kit, "push", "-q", "origin", "main")
        _git(other, "pull", "-q")
        (other / "a.txt").write_text("2\n")
        _git(other, "commit", "-qam", "two")
        _git(other, "push", "-q", "origin", "main")
        fake = self.tmp / "fake"
        fake.mkdir()
        self.log, self.broken = self.tmp / "claude.log", self.tmp / "broken"
        (fake / "claude").write_text(CLAUDE.format(log=self.log, broken=self.broken))
        (fake / "claude").chmod(0o755)
        self.path = f"{fake}{os.pathsep}{os.environ['PATH']}"

    def ahk(self, *args, claude=True):
        with mock.patch.object(update, "kit_root", return_value=self.kit), \
                mock.patch.dict(os.environ, {"PATH": self.path}):
            if claude:
                return self.run_cli(*args)
            with mock.patch("shutil.which", return_value=None):
                return self.run_cli(*args)

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def doctor_report(self):
        with mock.patch.object(doctor, "_kev_alive", return_value=False):
            return json.loads(self.ahk("doctor", "--json")[1])

    def failed_update(self, stderr="boom\n"):
        self.broken.write_text(stderr)
        return self.ahk("update")

    def test_ac_1_failed_plugin_step_after_fast_forward(self):  # AC-1
        code, out = self.failed_update("boom\n")
        self.assertEqual(code, 1, out)
        self.assertIn("checkout: updated", out)
        self.assertIn("plugin: failed (plugin update exited 1: boom)", out)
        self.assertIn("run ahk update again to retry the plugin step", out)
        self.assertEqual((self.kit / "a.txt").read_text(), "2\n")

    def test_ac_2_failed_plugin_step_with_no_output(self):  # AC-2
        code, out = self.failed_update("")
        self.assertEqual(code, 1, out)
        self.assertIn("plugin: failed (plugin update exited 1)", out)
        self.assertNotIn(": ok", out)

    def test_ac_3_next_update_retries_the_plugin_step_once(self):  # AC-3
        self.failed_update()
        self.broken.unlink()
        code, out = self.ahk("update")
        self.assertEqual(code, 0, out)
        self.assertIn("checkout: up to date", out)
        self.assertIn("plugin: refreshed", out)
        self.assertIn("restart Claude Code to load the updated plugin", out)
        before = len(self.calls())
        code, out = self.ahk("update")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.calls()) - before, 0, "claude is called 0 times")
        self.assertNotIn("restart Claude Code", out)

    def test_ac_4_without_claude_the_plugin_step_is_skipped(self):  # AC-4
        code, out = self.ahk("update", claude=False)
        self.assertEqual(code, 0, out)
        self.assertIn("checkout: updated", out)
        self.assertIn("plugin: skipped (claude not found", out)
        code, out = self.ahk("update")                       # Claude Code was installed since: the step runs
        self.assertEqual(code, 0, out)
        self.assertIn("plugin: refreshed", out)

    def test_ac_5_plugin_step_alone_on_a_dirty_checkout(self):  # AC-5
        self.failed_update()
        (self.kit / "a.txt").write_text("local edit\n")
        self.broken.unlink()
        before = len(self.calls())
        code, out = self.ahk("update", "--plugin")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.calls()) - before, 2, "claude is called 2 times")
        self.assertIn("a.txt", _git(self.kit, "status", "--porcelain"))
        self.assertIn("plugin: refreshed", out)
        self.assertNotIn("checkout:", out)

    def test_ac_6_dirty_or_ahead_checkout_is_refused(self):  # AC-6
        head = _git(self.kit, "rev-parse", "HEAD")
        (self.kit / "a.txt").write_text("local edit\n")
        code, out = self.ahk("update")
        self.assertEqual(code, 1, out)
        self.assertIn("the kit checkout has local changes", out)
        self.assertEqual(_git(self.kit, "rev-parse", "HEAD"), head)
        _git(self.kit, "commit", "-qam", "mine")
        head = _git(self.kit, "rev-parse", "HEAD")
        code, out = self.ahk("update")
        self.assertEqual(code, 1, out)
        self.assertIn("1 local commit(s) not on", out)
        self.assertEqual(_git(self.kit, "rev-parse", "HEAD"), head)
        self.assertEqual(len(self.calls()), 0, "claude is called 0 times")

    def test_ac_7_background_check_keeps_the_plugin_outcome(self):  # AC-7
        self.failed_update()
        update.refresh_cache(self.kit)
        cached = json.loads(update.cache_path().read_text())
        self.assertEqual(cached["plugin"]["status"], "failed")
        self.assertEqual(cached["behind"], 0)
        cached["checked_at"] = "2000-01-01T00:00:00+00:00"   # the daily check is due: it marks the cache first
        update.cache_path().write_text(json.dumps(cached))
        with mock.patch("subprocess.Popen") as spawn:
            update.maybe_check_in_background()
        self.assertTrue(spawn.called)
        self.assertEqual(json.loads(update.cache_path().read_text())["plugin"]["status"], "failed")

    def test_ac_8_the_kit_row_clears_after_the_command_it_names(self):  # AC-8
        kit_row = lambda: next(c for c in self.doctor_report()["checks"] if c["name"] == "kit up to date")
        self.assertEqual((kit_row()["status"], kit_row()["action"]), ("skipped", "run: ahk update --check"))
        code, out = self.ahk("update", "--check")
        self.assertEqual(code, 0, out)
        self.assertEqual((kit_row()["status"], kit_row()["action"]), ("warn", "run: ahk update"))
        code, out = self.ahk("update")
        self.assertEqual(code, 0, out)
        self.assertEqual((kit_row()["status"], kit_row()["action"]), ("ok", None))

    def test_ac_5_check_and_plugin_do_not_combine(self):  # AC-5
        with self.assertRaises(SystemExit) as stop, redirect_stderr(io.StringIO()):
            self.ahk("update", "--check", "--plugin")
        self.assertEqual(stop.exception.code, 2)
        self.assertEqual(len(self.calls()), 0)


class DoctorAcceptance(CliCase):
    def doctor(self, *args):
        with mock.patch.object(doctor, "_kev_alive", return_value=False):
            return self.run_cli("doctor", *args)

    def check(self, report, name):
        return next(c for c in report["checks"] if c["name"] == name)

    def test_ac_8_json_report_carries_status_and_action(self):  # AC-8
        done = subprocess.run([sys.executable, "-m", "aiharness", "doctor", "--json"], cwd=self.repo,
                              env={**os.environ, "PYTHONPATH": str(KIT)}, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        report = json.loads(done.stdout)                     # nothing but the object on stdout
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(sorted(report), ["checks", "judge_backend", "offline", "schema_version", "summary", "tier"])
        check = self.check(report, "project initialized")
        self.assertEqual(check["status"], "warn")
        self.assertIs(check["ok"], False)
        self.assertEqual(check["action"], "run: ahk init")
        self.assertEqual(self.check(report, "kit up to date")["status"], "skipped")   # never checked

    def test_ac_9_broken_requirement_makes_doctor_exit_1(self):  # AC-9
        self.write(".harness/harness.toml", "version = [\n")
        code, out = self.doctor()
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"(?m)^✖ config\b")
        code, out = self.doctor("--json")
        self.assertEqual(code, 1, out)
        check = self.check(json.loads(out), "config")
        self.assertEqual(check["status"], "fail")
        self.assertTrue(check["action"])

    def test_ac_10_optional_capability_off_is_not_a_failure(self):  # AC-10
        with mock.patch.dict(os.environ):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            code, out = self.doctor()
        self.assertEqual(code, 0, out)
        self.assertIn("○ llm judge key", out)
        self.assertRegex(out, r"(?m)^○ llm judge key .* → ")
        self.assertRegex(out, r"(?m)^! project initialized .* → run: ahk init$")
        self.assertRegex(out, r"(?m)^✔ git\b")
        self.assertRegex(out, r"(?m)^Tier: core\S* · judge backend: none$")

    def test_ac_11_offline_kev_is_not_probed(self):  # AC-11
        with mock.patch.dict(os.environ), mock.patch.object(doctor, "_kev_alive") as mine, \
                mock.patch.object(judge_mod, "_kev_alive") as theirs:
            os.environ.pop("AHK_JUDGE", None)               # backend auto: the judge would probe kev too
            os.environ.pop("ANTHROPIC_API_KEY", None)
            code, out = self.run_cli("doctor", "--json", "--offline")
        report = json.loads(out)
        self.assertEqual(mine.call_count + theirs.call_count, 0, "the kev probe is called 0 times")
        self.assertEqual(self.check(report, "kev judge")["status"], "skipped")
        self.assertIs(report["offline"], True)
        self.assertEqual(report["judge_backend"], "none")
        self.assertEqual(code, 0, out)
        code, out = self.doctor("--json")
        self.assertIs(json.loads(out)["offline"], False)
        self.assertEqual(self.check(json.loads(out), "kev judge")["status"], "optional")

    def test_ac_12_doctor_shows_a_failed_plugin_step(self):  # AC-12
        code, out = self.doctor("--json")
        self.assertEqual(self.check(json.loads(out), "plugin")["status"], "ok")
        update.cache_path().parent.mkdir(parents=True, exist_ok=True)
        update.cache_path().write_text(json.dumps({"behind": 0, "plugin": {
            "status": "failed", "detail": "plugin update exited 1"}}))
        code, out = self.doctor("--json")
        check = self.check(json.loads(out), "plugin")
        self.assertEqual(check["status"], "warn")
        self.assertEqual(check["action"], "run: ahk update --plugin")
        self.assertIn("plugin update exited 1", check["detail"])
        self.assertEqual(code, 0, out)
        update.cache_path().write_text(json.dumps({"behind": 0, "plugin": {
            "status": "skipped", "detail": "claude not found"}}))
        check = self.check(json.loads(self.doctor("--json")[1]), "plugin")
        self.assertEqual((check["status"], check["action"]),
                         ("optional", "install Claude Code, then run: ahk update --plugin"))

    def test_ac_13_readme_minimal_core_path_is_what_the_smoke_script_runs(self):  # AC-13
        readme = (KIT / "README.md").read_text()
        found = re.search(r"Minimal core path.*?```bash\n(.*?)```", readme, re.S)
        self.assertIsNotNone(found, "README.md has no minimal core path block")
        commands = [line.split("#")[0].strip()[len("ahk "):] for line in found.group(1).splitlines()
                    if line.startswith("ahk ")]
        self.assertGreaterEqual(len(commands), 3, commands)
        smoke = (KIT / "tests" / "smoke.sh").read_text()
        for command in commands:
            self.assertIn(f'/ahk" {command}', smoke)


if __name__ == "__main__":
    unittest.main()
