"""Acceptance tests for feature-state-concurrency: two `ahk` processes on one feature keep each other's
updates, and a record that met a change says so instead of writing.

Where the order must be certain, the "other session" is a thread started from inside the step that waits (the
judge, the fetch, the digest): it either finishes at once (the step runs outside the lock) or waits for the
lock, and the test goes on after half a second. Real races use several processes."""
import io
import json
import os
import subprocess
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from helpers import KIT, TempRepoCase
from aiharness import cli, events, feature, init, intake, review
from aiharness.util import sha256_file

BIZ = "# Biz\n## Goal\nx\n## Rules\ny\n## Scope\nz\n"
OLD_STATE = {  # what 0.7.0 wrote
    "id": "OLD", "title": "Receipts", "size": "standard", "created": "2026-11-01T10:00:00+00:00", "head": None,
    "base": None, "stage": "biz-spec",
    "stages": {s: {"status": "pending"} for s in (
        "biz-spec", "epic", "story", "impact", "hld", "technical-solution", "contract", "implementation", "review",
        "verification", "release")},
    "questions": [], "intake": []}


class Other:
    """Another session: a thread that runs once, started from inside a step of the session under test."""

    def __init__(self, action, blocks=False):
        """`blocks`: the step holds the lock, so the other session must wait: half a second is enough to see
        that. Otherwise it must get through while the step waits, however slow the machine is."""
        self.action, self.blocks, self.thread, self.got_through = action, blocks, None, None

    def __call__(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self.action)
            self.thread.start()
            self.thread.join(0.5 if self.blocks else 30)
            self.got_through = not self.thread.is_alive()

    def done(self):
        self.thread.join(20)
        return not self.thread.is_alive()


class ConcurrencyCase(TempRepoCase):
    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        os.chdir(self.repo)
        self.write(".harness/harness.toml", "version = 1\n")
        self.write("README.md", "x\n")
        self.commit_all("base")
        feature.init_feature(self.repo, "F1")
        self.fdir = feature.feature_dir(self.repo, "F1")
        (self.fdir / "biz-spec.md").write_text(BIZ)

    def tearDown(self):
        os.chdir(self._cwd)
        super().tearDown()

    def ahk(self, *args):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            code = cli.main(list(args))
        return code, out.getvalue()

    def spawn(self, *args, stdin=None):
        return subprocess.Popen([sys.executable, "-m", "aiharness", *args], cwd=self.repo, text=True,
                                env={**os.environ, "PYTHONPATH": str(KIT)}, stdin=stdin,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def state(self, fid="F1"):
        return json.loads(feature.state_path(self.repo, fid).read_text())

    def record_while(self, stage, action, *more, fid="F1"):
        """`ahk record` of a stage; `action` is what another session does while it waits for the judge."""
        other = Other(action)

        def judge(*args, **kwargs):
            other()
            return "none", []
        with mock.patch.object(feature, "_judge_checks", side_effect=judge):
            code, out = self.ahk("record", fid, "--stage", stage, *more)
        self.assertTrue(other.done())
        self.assertTrue(other.got_through, "the judge must run outside the feature's lock")
        return code, out

    def recorded(self, stage):
        return [e for e in events.read(self.repo) if e["type"] == "stage_recorded" and e.get("stage") == stage]


class LostUpdates(ConcurrencyCase):

    def test_ac_1_questions_added_at_the_same_time_are_all_kept(self):  # AC-1
        procs = [self.spawn("question", "add", "F1", "--text", f"q{n}", "--affects", "impact") for n in range(8)]
        for proc in procs:
            self.assertEqual(proc.wait(60), 0, proc.stderr.read())
            proc.stdout.close(), proc.stderr.close()
        questions = self.state()["questions"]
        self.assertEqual(len(questions), 8)
        self.assertEqual(len({q["id"] for q in questions}), 8, "8 different ids")
        self.assertEqual(sorted(q["text"] for q in questions), [f"q{n}" for n in range(8)])

    def test_ac_2_a_writer_waits_for_that_feature_s_lock_only(self):  # AC-2
        feature.init_feature(self.repo, "F2")
        with feature.locked(self.repo, "F1"):
            waiting = self.spawn("question", "add", "F1", "--text", "mine", "--affects", "impact")
            free = self.spawn("question", "add", "F2", "--text", "theirs", "--affects", "impact")
            self.assertEqual(free.wait(30), 0, free.stderr.read())          # finishes meanwhile
            with self.assertRaises(subprocess.TimeoutExpired):
                waiting.wait(0.5)                                            # not after half a second
            self.assertEqual(self.state()["questions"], [])
        self.assertEqual(waiting.wait(30), 0, waiting.stderr.read())
        for proc in (waiting, free):
            proc.stdout.close(), proc.stderr.close()
        self.assertEqual([q["text"] for q in self.state()["questions"]], ["mine"])
        self.assertEqual([q["text"] for q in self.state("F2")["questions"]], ["theirs"])

    def test_ac_3_marking_stale_keeps_a_question_added_meanwhile(self):  # AC-3
        spec = self.write("spec.md", "the total is the sum\n")
        state = feature.load(self.repo, "F1")
        state["stages"]["biz-spec"] = {"status": "recorded", "artifacts": [{"path": "spec.md", "sha256": sha256_file(spec)}]}
        feature.save(self.repo, state)
        spec.write_text("the total is the sum, rounded\n")
        other = Other(lambda: feature.add_question(self.repo, "F1", "Which currency?", "product", ["impact"]),
                      blocks=True)
        digest = feature._digest

        def slow(*args):
            other()                                          # the other session writes while this one compares
            return digest(*args)
        with mock.patch.object(feature, "_digest", side_effect=slow):
            code, _ = self.ahk("status", "F1")
        self.assertEqual(code, 0)
        self.assertFalse(other.got_through, "marking stale holds the lock; the other session waits")
        self.assertTrue(other.done())
        self.assertEqual(self.state()["stages"]["biz-spec"]["status"], "stale")
        self.assertEqual([q["text"] for q in self.state()["questions"]], ["Which currency?"])
        self.assertEqual(len([e for e in events.read(self.repo) if e["type"] == "stale"]), 1)

    def test_ac_8_two_pastes_at_once_give_two_snapshots(self):  # AC-8
        other = Other(lambda: intake.add_paste(self.repo, "F1", "story", "theirs"), blocks=True)
        snapshot = intake._snapshot

        def slow(*args):
            other()                                          # a second paste arrives while the first one stores
            return snapshot(*args)
        with mock.patch.object(intake, "_snapshot", side_effect=slow):
            intake.add_paste(self.repo, "F1", "story", "mine")
        self.assertFalse(other.got_through, "storing holds the lock; the other session waits")
        self.assertTrue(other.done())
        entries = self.state()["intake"]
        self.assertEqual(len(entries), 2)
        self.assertEqual(sorted(os.path.basename(e["snapshot"]) for e in entries), ["story-1.md", "story-2.md"])
        texts = sorted((self.repo / e["snapshot"]).read_text().splitlines()[-1] for e in entries)
        self.assertEqual(texts, ["mine", "theirs"])

    def test_ac_9_intake_refresh_keeps_a_revision_stored_meanwhile(self):  # AC-9
        source = self.write("notes.md", "first\n")
        intake.add_sources(self.repo, "F1", ["biz-spec=notes.md"])
        intake.add_paste(self.repo, "F1", "story", "wiki text", source="https://wiki.example/p/1", revision="r1")
        source.write_text("second\n")
        other = Other(lambda: intake.add_paste(self.repo, "F1", "story", "wiki text, edited",
                                               source="https://wiki.example/p/1", revision="r2"))
        fetch = intake.fetch

        def slow(*args):
            data = fetch(*args)
            other()                                          # the other session pastes while this one fetches
            return data
        with mock.patch.object(intake, "fetch", side_effect=slow):
            intake.refresh(self.repo, "F1")
        self.assertTrue(other.done())
        self.assertTrue(other.got_through, "the fetch must run outside the feature's lock")
        by_url = {e["url"]: e for e in self.state()["intake"]}
        self.assertEqual(by_url["https://wiki.example/p/1"]["revision"], "r2")
        self.assertIn("second", (self.repo / by_url["notes.md"]["snapshot"]).read_text())
        self.assertNotEqual(by_url["notes.md"]["revision"], intake.sha256_text("first\n")[:12])

    def test_ac_9_refresh_leaves_an_entry_another_session_refreshed_meanwhile(self):  # AC-9
        source = self.write("notes.md", "first\n")
        intake.add_sources(self.repo, "F1", ["biz-spec=notes.md"])
        source.write_text("second\n")

        def theirs():                                        # the source moves on and they refresh first
            source.write_text("third\n")
            intake.refresh(self.repo, "F1")
        other = Other(theirs)
        fetch = intake.fetch

        def slow(*args):
            data = fetch(*args)                              # this session holds "second" from here on
            other()
            return data
        with mock.patch.object(intake, "fetch", side_effect=slow):
            intake.refresh(self.repo, "F1")
        self.assertTrue(other.done())
        entry = self.state()["intake"][0]
        self.assertIn("third", (self.repo / entry["snapshot"]).read_text())   # not put back to what it read
        self.assertEqual(len(self.state()["intake"]), 1)

    def test_ac_10_a_new_verdict_is_one_round(self):  # AC-10
        self.assertEqual(self.ahk("review", "status", "F1")[0], 0)
        (self.fdir / "review").mkdir(exist_ok=True)
        (self.fdir / "review" / "code-reviewer.json").write_text(json.dumps({
            "verdict": "changes_requested", "findings": [{"severity": "major", "file": "a.py", "problem": "x"}]}))
        procs = [self.spawn("review", "status", "F1") for _ in range(6)]
        for proc in procs:
            self.assertEqual(proc.wait(60), 0, proc.stderr.read())
            proc.stdout.close(), proc.stderr.close()
        history = sorted(p.name for p in (self.fdir / "review" / "history").glob("code-reviewer-*.json"))
        self.assertEqual(len(history), 1, history)
        self.assertEqual(review.status(self.repo, "F1")["required"][0]["rounds"], 1)

    def test_ac_11_failed_write_of_the_active_marker_leaves_the_old_one(self):  # AC-11
        feature.init_feature(self.repo, "F2")
        feature.set_active(self.repo, "F1")
        with mock.patch("os.replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            feature.set_active(self.repo, "F2")
        self.assertEqual(feature.active(self.repo), "F1")
        self.assertEqual([p.name for p in (self.repo / ".harness").iterdir() if p.name.startswith(".active")], [])
        feature.set_active(self.repo, "F2")
        self.assertEqual(feature.active(self.repo), "F2")

    def test_ac_12_a_state_from_the_previous_release_works_unchanged(self):  # AC-12
        path = feature.state_path(self.repo, "OLD")
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(OLD_STATE, indent=2))
        self.assertEqual(self.ahk("status", "OLD")[0], 0)
        self.assertEqual(self.ahk("question", "add", "OLD", "--text", "Which currency?", "--affects", "impact")[0], 0)
        after = self.state("OLD")
        self.assertEqual(sorted(after), sorted(OLD_STATE))
        self.assertEqual([q["id"] for q in after["questions"]], ["Q1"])
        self.assertEqual({k: v for k, v in after.items() if k != "questions"},
                         {k: v for k, v in OLD_STATE.items() if k != "questions"})
        self.assertIn(".harness/features/*/state.lock", init.GITIGNORE)


class RecordMeetsAChange(ConcurrencyCase):
    def setUp(self):
        super().setUp()
        (self.fdir / "epic.md").write_text("# Epic\n## Outcome\nx\n## Dependencies\nnone\n")

    def test_ac_4_unrelated_changes_are_kept(self):  # AC-4
        def other():
            feature.add_question(self.repo, "F1", "Which gateway?", "architect", ["contract"])
            intake.add_paste(self.repo, "F1", "epic", "epic notes")
        code, out = self.record_while("biz-spec", other)
        self.assertEqual(code, 0, out)
        state = self.state()
        self.assertEqual(state["stages"]["biz-spec"]["status"], "recorded")
        self.assertEqual(state["stage"], "epic")
        self.assertEqual([q["text"] for q in state["questions"]], ["Which gateway?"])
        self.assertEqual([e["stage"] for e in state["intake"]], ["epic"])
        self.assertEqual(len(self.recorded("biz-spec")), 1)

    def test_ac_5_refuses_when_the_stage_s_intake_changed(self):  # AC-5
        paste = lambda rev, text: intake.add_paste(self.repo, "F1", "biz-spec", text,
                                                   source="https://wiki.example/p/1", revision=rev)
        paste("r1", "the total is the sum")
        before = self.state()
        code, out = self.record_while("biz-spec", lambda: paste("r2", "the total is the sum, rounded"))
        self.assertEqual(code, 1, out)
        self.assertIn("error: conflict:", out)
        self.assertIn("biz-spec", out)
        self.assertIn("run the command again", out)
        state = self.state()
        self.assertEqual(state["stages"]["biz-spec"]["status"], "pending")
        self.assertEqual(state["intake"][0]["revision"], "r2")
        self.assertEqual({**state, "intake": None}, {**before, "intake": None})   # nothing else moved
        self.assertEqual(self.recorded("biz-spec"), [])
        code, out = self.ahk("record", "F1", "--stage", "biz-spec", "--confirm")       # the same command again
        self.assertEqual(code, 0, out)
        self.assertEqual(self.state()["stages"]["biz-spec"]["status"], "recorded")
        self.assertEqual(len(self.recorded("biz-spec")), 1)

    def test_ac_5_refuses_when_intake_was_added_to_the_stage(self):  # AC-5
        code, out = self.record_while("biz-spec", lambda: intake.add_paste(self.repo, "F1", "biz-spec", "late notes"))
        self.assertEqual(code, 1, out)
        self.assertIn("error: conflict:", out)
        self.assertEqual(self.state()["stages"]["biz-spec"]["status"], "pending")
        self.assertEqual(len(self.state()["intake"]), 1)

    def test_ac_6_refuses_when_a_blocking_question_arrived(self):  # AC-6
        code, out = self.record_while("biz-spec", lambda: feature.add_question(
            self.repo, "F1", "Which currency?", "product", ["biz-spec"]))
        self.assertEqual(code, 1, out)
        self.assertIn("error: conflict:", out)
        self.assertIn("Q1", out)
        self.assertEqual(self.state()["stages"]["biz-spec"]["status"], "pending")
        self.assertEqual([q["id"] for q in self.state()["questions"]], ["Q1"])
        self.assertEqual(self.recorded("biz-spec"), [])

    def test_ac_7_refuses_when_the_artifact_changed(self):  # AC-7
        code, out = self.record_while("biz-spec", lambda: (self.fdir / "biz-spec.md").write_text(BIZ + "and more\n"))
        self.assertEqual(code, 1, out)
        self.assertIn("error: conflict:", out)
        self.assertIn("biz-spec.md", out)
        self.assertEqual(self.state()["stages"]["biz-spec"]["status"], "pending")
        code, out = self.ahk("record", "F1", "--stage", "biz-spec", "--confirm")
        self.assertEqual(code, 0, out)
        pinned = self.state()["stages"]["biz-spec"]["artifacts"][0]["sha256"]
        self.assertEqual(pinned, sha256_file(self.fdir / "biz-spec.md"))

    def test_ac_7_refuses_when_an_extra_artifact_changed(self):  # AC-7
        extra = self.write("docs/rules.md", "rule one\n")
        code, out = self.record_while("biz-spec", lambda: extra.write_text("rule one, changed\n"),
                                      "--artifact", "docs/rules.md")
        self.assertEqual(code, 1, out)
        self.assertIn("error: conflict:", out)
        self.assertIn("docs/rules.md changed", out)
        self.assertEqual(self.state()["stages"]["biz-spec"]["status"], "pending")

    def test_ac_4_a_small_feature_with_its_file_as_extra_artifact_records(self):  # AC-4
        feature.init_feature(self.repo, "S", size="small")
        page = feature.feature_dir(self.repo, "S") / "feature.md"
        page.write_text(page.read_text().replace("<!-- biz-spec -->", "Goal: a receipt has a total.\n"))
        code, out = self.record_while("biz-spec", lambda: None, "--artifact", str(page.relative_to(self.repo)), fid="S")
        self.assertEqual(code, 0, out)                       # one path pinned twice (section, whole file)
        self.assertEqual(self.state("S")["stages"]["biz-spec"]["status"], "recorded")

    def test_ac_6_refuses_when_an_upstream_stage_went_stale(self):  # AC-6
        self.assertEqual(self.ahk("record", "F1", "--stage", "biz-spec", "--confirm")[0], 0)
        before = self.state()
        code, out = self.record_while("epic", lambda: (self.fdir / "biz-spec.md").write_text(BIZ + "and more\n"))
        self.assertEqual(code, 1, out)
        self.assertIn("error: conflict:", out)
        self.assertIn("stage biz-spec is stale", out)
        self.assertEqual(self.state(), before)               # nothing written, the stale mark neither
        self.assertEqual(self.recorded("epic"), [])

    def test_ac_4_a_later_stage_gone_stale_meanwhile_is_reported(self):  # AC-4
        for stage in ("biz-spec", "epic"):
            self.assertEqual(self.ahk("record", "F1", "--stage", stage, "--confirm")[0], 0)
        (self.fdir / "biz-spec.md").write_text(BIZ + "rounded\n")           # biz-spec and epic are stale now
        self.assertEqual(self.ahk("status", "F1")[0], 0)
        self.assertEqual(self.ahk("record", "F1", "--stage", "biz-spec", "--confirm")[0], 0)
        self.assertEqual(self.ahk("record", "F1", "--stage", "epic", "--confirm")[0], 0)
        stale = lambda: [e["stages"] for e in events.read(self.repo) if e["type"] == "stale"]
        seen = len(stale())
        code, out = self.record_while("biz-spec", lambda: (self.fdir / "epic.md").write_text("# Epic\n## Outcome\ny\n## Dependencies\nnone\n"))
        self.assertEqual(code, 0, out)                       # its own inputs did not move
        self.assertEqual(self.state()["stages"]["epic"]["status"], "stale")
        self.assertEqual(stale()[seen:], [["epic"]])


if __name__ == "__main__":
    unittest.main()
