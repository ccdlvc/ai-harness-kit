import json
import os
import time
import unittest

from helpers import TempRepoCase
from aiharness import checks, feature

STORY = """# Story
## Stories
As a buyer I want a receipt.
## Acceptance Criteria
- AC-1: receipt is emailed
- AC-2: receipt has total
## Examples
AC-1: order 1 -> mail sent. AC-2: total 10.
## Open Questions
none
"""


class ChecksTest(TempRepoCase):
    def test_ac_checks(self):
        ok, _ = checks.run("ac_ids_unique", {"text": STORY})
        self.assertTrue(ok)
        dup = STORY.replace("AC-2: receipt has total", "AC-1: receipt has total")
        self.assertFalse(checks.run("ac_ids_unique", {"text": dup})[0])
        missing = STORY.replace("AC-2: total 10.", "")
        self.assertFalse(checks.run("every_ac_has_example", {"text": missing})[0])

    def test_required_sections(self):
        missing = checks.missing_sections(STORY, ["Stories", "Examples", "Risks"])
        self.assertEqual(missing, ["Risks"])

    def test_red_before_green(self):
        fdir = self.repo / "f"
        (fdir / "evidence").mkdir(parents=True)
        (fdir / "evidence" / "red.log").write_text("1 test FAILED")
        time.sleep(0.01)
        (fdir / "evidence" / "green.log").write_text("ok")
        self.assertTrue(checks.run("red_before_green", {"feature_dir": fdir})[0])
        (fdir / "evidence" / "red.log").write_text("all good")
        self.assertFalse(checks.run("red_before_green", {"feature_dir": fdir})[0])

    def test_unknown_check_fails_loudly(self):
        with self.assertRaises(KeyError):
            checks.run("nope", {})


class FeatureLifecycleTest(TempRepoCase):
    def _story(self, fid="PROJ-1"):
        path = feature.feature_dir(self.repo, fid) / "story.md"
        path.write_text(STORY)
        return path

    def test_init_creates_state_and_active(self):
        state = feature.init_feature(self.repo, "PROJ-1", title="Receipts")
        self.assertEqual(state["stages"]["biz-spec"]["status"], "pending")
        self.assertEqual(feature.active(self.repo), "PROJ-1")
        with self.assertRaises(feature.FeatureError):
            feature.init_feature(self.repo, "../evil")

    def test_record_requires_upstream(self):
        feature.init_feature(self.repo, "PROJ-1")
        self._story()
        with self.assertRaises(feature.FeatureError) as ctx:
            feature.record(self.repo, "PROJ-1", "story", confirm=True)
        self.assertIn("biz-spec", str(ctx.exception))

    def _record_intake(self, fid="PROJ-1"):
        fdir = feature.feature_dir(self.repo, fid)
        (fdir / "biz-spec.md").write_text("# Biz\n## Goal\nx\n## Rules\ny\n## Scope\nz\n")
        (fdir / "epic.md").write_text("# Epic\n## Outcome\nx\n## Dependencies\nnone\n")
        self._story(fid)
        for sid in ("biz-spec", "epic", "story"):
            feature.record(self.repo, fid, sid, confirm=True)

    def test_judge_none_needs_confirmation(self):
        feature.init_feature(self.repo, "PROJ-1")
        fdir = feature.feature_dir(self.repo, "PROJ-1")
        (fdir / "biz-spec.md").write_text("# Biz\n## Goal\nx\n## Rules\ny\n## Scope\nz\n")
        with self.assertRaises(feature.NeedsConfirmation):
            feature.record(self.repo, "PROJ-1", "biz-spec")

    def test_stale_propagates_downstream(self):
        feature.init_feature(self.repo, "PROJ-1")
        self._record_intake()
        story = self._story()
        story.write_text(STORY + "\nchanged\n")
        stale = feature.refresh(self.repo, "PROJ-1")
        self.assertEqual(stale, ["story"])
        problems = feature.check_before(self.repo, "PROJ-1", "impact")
        self.assertTrue(any("story" in p for p in problems))

    def test_open_question_blocks_affected_stage_until_assumed(self):
        feature.init_feature(self.repo, "PROJ-1")
        self._record_intake()
        qid = feature.add_question(self.repo, "PROJ-1", "Refunds included?", owner="product", affects=["impact"])
        self.assertTrue(any(qid in p for p in feature.check_before(self.repo, "PROJ-1", "impact")))
        feature.assume(self.repo, "PROJ-1", qid, "refunds out of scope")
        self.assertEqual(feature.check_before(self.repo, "PROJ-1", "impact"), [])

    def test_small_size_uses_sections_of_one_file(self):
        feature.init_feature(self.repo, "PROJ-2", size="small")
        fmd = feature.feature_dir(self.repo, "PROJ-2") / "feature.md"
        self.assertTrue(fmd.exists())
        text = fmd.read_text().replace("<!-- biz-spec -->", "Goal: send receipts")
        fmd.write_text(text)
        feature.record(self.repo, "PROJ-2", "biz-spec", confirm=True)
        self.assertEqual(feature.load(self.repo, "PROJ-2")["stages"]["biz-spec"]["status"], "recorded")

    def test_events_written(self):
        feature.init_feature(self.repo, "PROJ-1")
        self._record_intake()
        lines = (self.repo / ".harness" / "events.jsonl").read_text().splitlines()
        types = [json.loads(l)["type"] for l in lines]
        self.assertIn("feature_init", types)
        self.assertEqual(types.count("stage_recorded"), 3)

    def test_next_action_points_to_first_open_stage(self):
        feature.init_feature(self.repo, "PROJ-1")
        self._record_intake()
        self.assertIn("impact", feature.next_action(self.repo, "PROJ-1"))

    def test_judge_check_reads_only_its_sections(self):
        from aiharness import judge as judge_mod
        seen = []

        class Spy:
            name = "spy"

            def evaluate(self, text, questions):
                seen.append((text, list(questions)))
                return {"backend": "spy", "checks": [{"check": q, "verdict": "approve"} for q in questions]}

        original = judge_mod.get
        judge_mod.get = lambda cfg: Spy()
        try:
            ctx = {"exit": {"judge": [{"q": "Compat?", "sections": ["Compatibility"]}, "Whole?"]}}
            text = "# C\n## Interfaces\n" + "x" * 7000 + "\n## Compatibility\nold clients ok\n"
            backend, failing = feature._judge_checks(self.repo, {}, "PROJ-1", "contract", text, ctx["exit"]["judge"])
        finally:
            judge_mod.get = original
        self.assertEqual((backend, failing), ("spy", []))
        by_q = {qs[0]: t for t, qs in seen}
        self.assertIn("old clients ok", by_q["Compat?"])
        self.assertNotIn("xxxx", by_q["Compat?"])
        self.assertTrue(by_q["Whole?"].startswith("# C"))

    def _review_judge(self):
        from aiharness import judge as judge_mod

        class Review:
            name = "spy"

            def evaluate(self, text, questions):
                return {"backend": "spy", "checks": [{"check": q, "verdict": "review"} for q in questions]}

        original = judge_mod.get
        judge_mod.get = lambda cfg: Review()
        self.addCleanup(setattr, judge_mod, "get", original)

    def test_confirmation_carries_over_a_near_identical_edit_only(self):
        self._review_judge()
        feature.init_feature(self.repo, "PROJ-1")
        self._record_intake()
        fdir = feature.feature_dir(self.repo, "PROJ-1")
        body = ("# Impact\n## Affected Components\n" + "".join(f"- C{i}: OrderService uses CODE_A for rule {i}\n" for i in range(30))
                + "## Consumers\nweb\n## Tests\n- AC-1 → OrderTest\n- AC-2 → TotalTest\n## Risks\nnone\n")
        (fdir / "impact.md").write_text(body)
        with self.assertRaises(feature.NeedsConfirmation):
            feature.record(self.repo, "PROJ-1", "impact")
        feature.record(self.repo, "PROJ-1", "impact", confirm=True)
        # a rename inside the judged sections: the earlier approval still holds
        (fdir / "impact.md").write_text(body.replace("CODE_A for rule 3", "CODE_B for rule 3"))
        state = feature.record(self.repo, "PROJ-1", "impact")
        self.assertEqual(state["stages"]["impact"]["user_confirmed"], "carried")
        # a substantive rewrite of the judged sections needs a new confirmation
        (fdir / "impact.md").write_text(body.replace("## Tests\n- AC-1 → OrderTest\n- AC-2 → TotalTest\n",
                                                     "## Tests\nTo be decided after the spike; no test mapped yet for any criterion.\n"))
        with self.assertRaises(feature.NeedsConfirmation):
            feature.record(self.repo, "PROJ-1", "impact")

    def test_stage_disabled_after_init_is_hidden(self):
        feature.init_feature(self.repo, "PROJ-1")
        self.write(".harness/harness.toml", '[[stage_overrides]]\nid = "epic"\nenabled = false\n')
        text = feature.status_text(self.repo, "PROJ-1")
        self.assertNotIn(" epic ", text)
        self.assertIn(" story ", text)


if __name__ == "__main__":
    unittest.main()


class StatusWithoutAFeatureTest(TempRepoCase):
    def status(self):
        import io
        from contextlib import redirect_stdout
        from aiharness import cli
        cwd = os.getcwd()
        os.chdir(self.repo)
        try:
            with redirect_stdout(io.StringIO()) as out:
                code = cli.main(["status"])
        finally:
            os.chdir(cwd)
        return code, out.getvalue()

    def test_it_says_where_the_repository_stands_and_what_to_run(self):
        self.assertIn("ahk init", self.status()[1])
        self.write(".harness/_proposal/harness.toml", "version = 1\n")
        self.assertIn("ahk init --accept", self.status()[1])
        self.write(".harness/harness.toml", "version = 1\n")
        self.assertIn("ahk feature-init <ID>", self.status()[1])
        self.commit_all("base")
        feature.init_feature(self.repo, "PROJ-1", size="small")
        (self.repo / ".harness" / "active").unlink()
        code, out = self.status()
        self.assertEqual(code, 1)
        self.assertIn("PROJ-1: biz-spec", out)
        self.assertIn("ahk use <ID>", out)
