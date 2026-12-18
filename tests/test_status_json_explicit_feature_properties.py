"""Property tests for status-json-explicit-feature: what the report says for any combination of stage statuses."""
import io
import json
import os
import unittest
from contextlib import redirect_stdout

from helpers import TempRepoCase
from proptest import given, lists, sampled_from
from aiharness import cli, config, feature
from aiharness import stages as stages_mod

STATUSES = lists(sampled_from(("recorded", "recorded", "pending", "stale")), min_size=11, max_size=11)


class StatusProperties(TempRepoCase):
    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        os.chdir(self.repo)
        self.write(".harness/harness.toml", "version = 1\n")
        feature.init_feature(self.repo, "F1")
        self.order = [s["id"] for s in stages_mod.load(config.load(self.repo))]

    def tearDown(self):
        os.chdir(self._cwd)
        super().tearDown()

    def status(self, statuses):
        state = feature.load(self.repo, "F1")
        state["stages"] = {sid: {"status": status} for sid, status in zip(self.order, statuses)}
        feature.save(self.repo, state)
        with redirect_stdout(io.StringIO()) as out:
            code = cli.main(["status", "F1", "--json"])
        return code, out.getvalue()

    @given(STATUSES, runs=60)
    def test_prop_1_stage_is_the_first_one_not_recorded(self, statuses):  # PROP-1
        self.assertEqual(len(self.order), 11)
        report = json.loads(self.status(statuses)[1])
        open_stages = [sid for sid, status in zip(self.order, statuses) if status != "recorded"]
        self.assertEqual(report["stage"], open_stages[0] if open_stages else None)
        self.assertEqual(report["state"] == "done", not open_stages)
        self.assertEqual([s["status"] for s in report["stages"]], statuses)

    @given(STATUSES, runs=60)
    def test_prop_2_exit_0_and_one_json_object(self, statuses):  # PROP-2
        code, out = self.status(statuses)
        self.assertEqual(code, 0)
        self.assertIsInstance(json.loads(out), dict)
        self.assertIn(json.loads(out)["state"], ("blocked", "stale", "in_progress", "done"))


if __name__ == "__main__":
    unittest.main()
