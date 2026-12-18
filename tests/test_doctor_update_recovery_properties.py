"""Property tests for doctor-update-recovery: what holds for every doctor report, whatever the machine looks like."""
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from unittest import mock

from helpers import TempRepoCase
from proptest import booleans, given, sampled_from
from aiharness import cli, doctor, update

STATUSES = ("ok", "fail", "warn", "optional", "skipped")
CACHES = (None, {"behind": 0}, {"behind": 3, "upstream": "origin/main"}, {"error": "fetch failed: no route"},
          {"behind": 0, "plugin": {"status": "failed", "detail": "plugin update exited 1"}},
          {"behind": 0, "plugin": {"status": "skipped", "detail": "claude not found"}})
MACHINE = (booleans(), booleans(), booleans(), booleans(), booleans(), booleans(), sampled_from(CACHES))


class DoctorProperties(TempRepoCase):
    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        os.chdir(self.repo)

    def tearDown(self):
        os.chdir(self._cwd)
        super().tearDown()

    def report(self, git, claude, key, broken, initialized, offline, cache):
        """`ahk doctor --json` on a machine with or without each thing; returns (exit code, report)."""
        missing = {name for name, there in (("git", git), ("claude", claude)) if not there}
        harness = self.repo / ".harness" / "harness.toml"
        harness.unlink(missing_ok=True)
        if initialized or broken:
            self.write(".harness/harness.toml", "version = [\n" if broken else "version = 1\n")
        update.cache_path().unlink(missing_ok=True)
        if cache is not None:
            update.cache_path().parent.mkdir(parents=True, exist_ok=True)
            update.cache_path().write_text(json.dumps(cache))
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "x"} if key else {}), \
                mock.patch.object(doctor, "_kev_alive", return_value=False), \
                mock.patch.object(doctor.shutil, "which", side_effect=lambda n: None if n in missing else f"/bin/{n}"), \
                redirect_stdout(io.StringIO()) as out:
            if not key:
                os.environ.pop("ANTHROPIC_API_KEY", None)
            code = cli.main(["doctor", "--json"] + (["--offline"] if offline else []))
        return code, json.loads(out.getvalue())

    @given(*MACHINE, runs=40)
    def test_prop_1_status_ok_and_action_agree(self, *machine):  # PROP-1
        _, report = self.report(*machine)
        for check in report["checks"]:
            self.assertIn(check["status"], STATUSES)
            self.assertEqual(check["ok"], check["status"] == "ok", check)
            self.assertEqual(check["action"] is None, check["ok"], check)
        self.assertEqual(sorted(report["summary"]), sorted(STATUSES))
        self.assertEqual(sum(report["summary"].values()), len(report["checks"]))
        for status in STATUSES:
            self.assertEqual(report["summary"][status], sum(c["status"] == status for c in report["checks"]))

    @given(*MACHINE, runs=40)
    def test_prop_2_exit_1_exactly_when_a_check_fails(self, *machine):  # PROP-2
        code, report = self.report(*machine)
        self.assertEqual(code, 1 if report["summary"]["fail"] else 0, report["summary"])
        self.assertEqual(report["summary"]["fail"] > 0, not machine[0] or machine[3], "git missing or config broken")


if __name__ == "__main__":
    unittest.main()
