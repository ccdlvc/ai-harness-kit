"""Acceptance tests for doctor-update-recovery: `ahk update` reports the checkout and the plugin separately
and retries the plugin step."""
import io
import json
import os
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from helpers import TempRepoCase
from aiharness import cli, update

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

    def test_ac_5_check_and_plugin_do_not_combine(self):  # AC-5
        with self.assertRaises(SystemExit) as stop, redirect_stderr(io.StringIO()):
            self.ahk("update", "--check", "--plugin")
        self.assertEqual(stop.exception.code, 2)
        self.assertEqual(len(self.calls()), 0)


if __name__ == "__main__":
    unittest.main()
