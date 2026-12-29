"""Acceptance tests for v0-8-1-fixes: small defects known when 0.8.0 was released, and rules of 0.8.0 that no
test pinned."""
import io
import json
import os
import signal
import subprocess
import threading
import time
import unittest
from contextlib import redirect_stderr
from unittest import mock

from helpers import KIT, TempRepoCase
from test_retrieval_latency_acceptance import DOC, QUERY, PackCase, RagCase
from test_review import ReviewCase
from aiharness import config, context, doctor, evals, feature, review, util
from aiharness.judge import ledger
from aiharness.knowledge import search


class PackKindTest(PackCase):
    def test_ac_1_hook_packs_never_push_out_a_prepared_pack(self):  # AC-1
        a = self.prepare()
        for n in range(60):
            self.prepare(f"{QUERY} {n}", light=True)
        self.assertIn("carrier is refunded", context.expand(self.repo, "rag:a#0", pack=a["pack"]))
        self.assertEqual(len(self.packs()), 51)

    def test_ac_1_a_pack_that_is_no_regular_file_blocks_no_prepare(self):  # AC-1
        self.prepare()
        fifo = self.packs()[0].parent / "p000000.json"
        os.mkfifo(fifo)
        waiting = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)     # so that a reader gets an answer instead of waiting
        self.addCleanup(os.close, waiting)
        os.write(waiting, b"x" * 300)
        self.prepare(light=True)
        self.assertEqual(os.read(waiting, 999), b"x" * 300)    # nobody read it


class LocaleTest(TempRepoCase):
    def test_ac_2_a_locale_that_is_not_utf8(self):  # AC-2
        feature.init_feature(self.repo, "F1", title="Đặc tả ✔")
        done = subprocess.run([str(KIT / "bin" / "ahk"), "status", "F1"], cwd=self.repo, capture_output=True,
                              timeout=60, env={**os.environ, "LC_ALL": "en_US.ISO8859-1"})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Đặc tả ✔", done.stdout.decode("utf-8"))


class EscalationTest(ReviewCase):
    def setUp(self):
        super().setUp()
        for line in (3, 4):
            self.verdict("code-reviewer", "changes_requested",
                         [{"severity": "major", "file": "a.py", "line": line, "problem": "x", "fix": "y"}])
            review.sync(self.repo, "PROJ-1")

    def open(self):
        return [q for q in feature.load(self.repo, "PROJ-1")["questions"] if q["status"] == "open"]

    def test_ac_3_the_user_closes_an_escalation_after_the_approval(self):  # AC-3
        self.verdict("code-reviewer", "approve")
        review.sync(self.repo, "PROJ-1")
        self.assertEqual(len(self.open()), 1)                  # the approval alone does not close it
        path = self.fdir / "review" / "code-reviewer.json"
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "approve"):
            review.decide(self.repo, "PROJ-1", "code-reviewer", "rework", "not yet")
        self.assertEqual(len(self.open()), 1)
        review.decide(self.repo, "PROJ-1", "code-reviewer", "accept", "all fixed")
        self.assertEqual((self.open(), path.read_bytes()), ([], before))
        self.assertEqual(ledger.read(self.repo)[-1]["human"]["override"], False)  # the reviewer agreed

    def test_ac_3_only_the_gated_command_closes_an_escalation(self):  # AC-3
        """The pre-tool hook asks the user before `ahk review decide`, not before `ahk question`."""
        qid = self.open()[0]["id"]
        for action in ("resolve", "assume"):
            with self.subTest(action):
                done = subprocess.run([str(KIT / "bin" / "ahk"), "question", action, "PROJ-1", "--qid", qid, "--text", "ok"],
                                      cwd=self.repo, capture_output=True, text=True, timeout=60)
                self.assertEqual(done.returncode, 1)
                self.assertIn("ahk review decide PROJ-1 code-reviewer", done.stdout + done.stderr)
        self.assertNotIn("assumption", self.open()[0])

    def test_ac_3_a_planted_question_does_not_replace_an_escalation(self):  # AC-3
        done = subprocess.run([str(KIT / "bin" / "ahk"), "question", "add", "PROJ-1", "--text", " [review:api] note"],
                              cwd=self.repo, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, len(self.open())), (1, 1))
        qid = feature.add_question(self.repo, "PROJ-1", "[review:api] note")  # one from an earlier version
        for line in (3, 4):
            self.verdict("api", "changes_requested", [{"severity": "major", "file": "a.py", "line": line, "problem": "x"}])
            review.sync(self.repo, "PROJ-1")
        self.assertEqual([q["owner"] for q in self.open()], ["user", "product", "user"])
        feature.answer(self.repo, "PROJ-1", qid, "just a note")  # and it can still be closed
        self.assertEqual(len(self.open()), 2)

    def test_ac_3_an_escalation_assumed_away_by_an_earlier_version_is_asked_again(self):  # AC-3
        feature.assume(self.repo, "PROJ-1", self.open()[0]["id"], "fine")
        self.verdict("code-reviewer", "changes_requested",
                     [{"severity": "major", "file": "a.py", "line": 9, "problem": "x"}])
        review.sync(self.repo, "PROJ-1")
        self.assertEqual([q.get("assumption") for q in self.open()], ["fine", None])

    def test_ac_4_the_status_names_the_command_that_decides(self):  # AC-4
        state = feature.load(self.repo, "PROJ-1")
        for sid, stage in state["stages"].items():
            stage["status"] = "pending" if sid in ("review", "verification", "release") else "recorded"
        with mock.patch.object(feature, "refresh"):            # the recorded stages have no artifacts here
            feature.save(self.repo, state)
            [blocker] = feature.status(self.repo, "PROJ-1")["blockers"]
        self.assertTrue(blocker["action"].startswith("ahk review decide PROJ-1 code-reviewer "), blocker["action"])


class QuotedStageTest(TempRepoCase):
    def test_ac_5_a_stage_id_is_quoted_in_suggested_commands(self):  # AC-5
        self.write(".harness/harness.toml", 'version = 1\n[[stage_overrides]]\nid = "z; touch PWN"\ntitle = "Z"\n'
                                            'artifact = "z.md"\n')
        feature.init_feature(self.repo, "F1")
        for status in ("pending", "stale"):
            state = feature.load(self.repo, "F1")
            for sid, stage in state["stages"].items():
                stage["status"] = status if sid == "z; touch PWN" else "recorded"
            with self.subTest(status), mock.patch.object(feature, "refresh"):
                feature.save(self.repo, state)
                told = feature.status(self.repo, "F1")
                for command in (told["next"]["command"], feature.next_action(self.repo, "F1"),
                                *(b["action"] for b in told["blockers"])):
                    self.assertIn("ahk record F1 --stage 'z; touch PWN'", command)
        with self.assertRaisesRegex(feature.FeatureError, "ahk artifact F1 'z; touch PWN'"):
            feature.record(self.repo, "F1", "z; touch PWN")

    def test_ac_5_a_question_id_is_quoted_too(self):  # AC-5
        self.assertIn("--qid 'Q1; touch PWN'", feature._answer_command("F1", {"id": "Q1; touch PWN", "text": "Why?"}))


class SigtermTest(RagCase):
    def test_ac_6_sigterm_stops_the_whole_rag_process_group(self):  # AC-6
        done, started = self.tmp / "done", self.tmp / "started"
        with self.env(SYNC_SLEEP=2.5, DONE=done, STARTED=started):
            ahk = subprocess.Popen([str(KIT / "bin" / "ahk"), "knowledge", "index"], cwd=self.repo,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.monotonic() + 30
        while not started.exists() and time.monotonic() < end:
            time.sleep(0.05)
        self.assertTrue(started.exists())
        ahk.send_signal(signal.SIGTERM)
        self.assertEqual(ahk.wait(timeout=10), -15)              # ended by the signal, as without a handler
        time.sleep(3)
        self.assertFalse(done.exists())

    def test_ac_6_an_earlier_handler_is_called_and_put_back(self):  # AC-6
        called = []

        def mine(*_):
            called.append(True)
        self.addCleanup(signal.signal, signal.SIGTERM, signal.signal(signal.SIGTERM, mine))
        timer = threading.Timer(0.5, os.kill, (os.getpid(), signal.SIGTERM))
        timer.start()
        self.assertEqual(search._run(["sleep", "20"], 10).returncode, -9)
        self.assertEqual((called, signal.getsignal(signal.SIGTERM)), ([True], mine))
        search._run(["true"], 10)
        self.assertIs(signal.getsignal(signal.SIGTERM), mine)

    def test_ac_6_an_ignored_sigterm_stays_ignored(self):  # AC-6
        self.addCleanup(signal.signal, signal.SIGTERM, signal.signal(signal.SIGTERM, signal.SIG_IGN))
        timer = threading.Timer(0.3, os.kill, (os.getpid(), signal.SIGTERM))
        timer.start()
        self.assertEqual(search._run(["sleep", "1"], 10).returncode, 0)


class DigestTest(TempRepoCase):
    def test_ac_9_an_edit_in_the_second_of_git_add_changes_the_digest(self):  # AC-9
        """Same size, same times: git compares the content only when the index is not newer than the file."""
        then = time.time() - 60
        path = self.write("a.py", "x = 1\n")
        os.utime(path, (then, then))
        for args in (("config", "core.trustctime", "false"), ("add", "a.py")):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True)
        os.utime(self.repo / ".git" / "index", (then, then))
        before = util.worktree_digest(self.repo)
        path.write_text("x = 2\n")
        os.utime(path, (then, then))
        self.assertNotEqual(before, util.worktree_digest(self.repo))

    def test_ac_9_a_file_git_is_told_not_to_look_at_changes_the_digest(self):  # AC-9
        for flag in ("assume-unchanged", "skip-worktree"):
            with self.subTest(flag):
                path = self.write("a.py", "x = 1\n")
                for args in (("add", "a.py"), ("update-index", f"--{flag}", "a.py")):
                    subprocess.run(["git", "-C", str(self.repo), *args], check=True)
                before = util.worktree_digest(self.repo)
                path.write_text("x = 1000\n")
                self.assertNotEqual(before, util.worktree_digest(self.repo))
                subprocess.run(["git", "-C", str(self.repo), "update-index", f"--no-{flag}", "a.py"], check=True)

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)

    def seen(self, change):
        before = util.worktree_digest(self.repo)
        self.assertEqual(before, util.worktree_digest(self.repo))
        change()
        return before != util.worktree_digest(self.repo)

    def test_ac_9_a_flagged_file_that_is_gone_is_gone(self):  # AC-9
        """A run without a failing test must not stay valid once the test is back."""
        self.write("b.py", "y = 1\n")
        path = self.write("a.py", "x = 1\n")
        self.git("add", "a.py", "b.py")
        whole = util.worktree_digest(self.repo)
        self.git("update-index", "--skip-worktree", "a.py")
        self.assertEqual(whole, util.worktree_digest(self.repo))
        self.assertTrue(self.seen(path.unlink))
        path.write_text("x = 1\n")
        self.assertEqual(whole, util.worktree_digest(self.repo))

    def test_ac_9_a_sparse_checkout_hides_no_change(self):  # AC-9
        self.write("keep/b.py", "y = 1\n")
        self.write("a.py", "x = 1\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.git("config", "core.sparseCheckout", "true")
        self.write(".git/info/sparse-checkout", "/keep/\n")
        self.assertTrue(self.seen(lambda: self.write("a.py", "x = 1000\n")))    # tracked, outside the patterns
        self.assertTrue(self.seen(lambda: self.write("new.py", "z = 1\n")))     # new, outside them
        self.assertTrue(self.seen(lambda: self.write("keep/b.py", "y = 1000\n")))

    def test_ac_9_a_file_monitor_is_not_believed(self):  # AC-9
        self.write("a.py", "x = 1\n")
        ran = self.tmp / "ran"
        monitor = self.tmp / "monitor"
        monitor.write_text(f'#!/bin/sh\ntouch "{ran}"\nprintf "token\\0"\n')
        monitor.chmod(0o755)
        self.git("config", "core.fsmonitor", str(monitor))
        self.git("add", "a.py")
        self.git("status")
        ran.unlink(missing_ok=True)
        self.assertTrue(self.seen(lambda: self.write("a.py", "x = 1000\n")))
        self.assertFalse(ran.exists())

    def test_ac_9_a_carriage_return_in_a_name_hides_nothing(self):  # AC-9
        for name in ("a\rb.py", "z.py"):
            self.write(name, "x = 1\n")
            self.git("add", name)
            self.git("update-index", "--assume-unchanged", name)
        for name in ("a\rb.py", "z.py"):
            with self.subTest(name):
                self.assertTrue(self.seen(lambda: self.write(name, "x = 1000\n")))

    def test_ac_9_what_git_cannot_read_is_never_current(self):  # AC-9
        """No digest equals another one while git cannot tell what the files hold, and the reason is told."""
        self.write("a.bin", "x\n")
        self.write(".gitattributes", "*.bin filter=gone\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.git("config", "filter.gone.clean", "/no/such/program")
        self.git("config", "filter.gone.required", "true")
        self.write("a.bin", "xx\n")
        frozen = self.tmp / "frozen"
        frozen.mkdir()
        cases = {"filter": lambda: None,
                 "worktree": lambda: (self.write("a.bin", "x\n"), self.git("config", "--remove-section", "filter.gone"),
                                      self.git("config", "core.worktree", str(frozen))),
                 "config": lambda: self.write(".git/config", "[broken\n")}
        for name, prepare in cases.items():
            prepare()
            with self.subTest(name), redirect_stderr(io.StringIO()) as told:
                util._told.clear()
                self.assertNotEqual(util.worktree_digest(self.repo), util.worktree_digest(self.repo))
                self.assertEqual(told.getvalue().count("no evidence counts as current"), 1)

    def test_ac_9_a_submodule_that_is_not_checked_out_is_no_error(self):  # AC-9
        """The state after `git clone` without --recurse-submodules, and in every new linked worktree."""
        lib = self.tmp / "lib"
        lib.mkdir()
        for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "x"]):
            subprocess.run(["git", "-C", str(lib), *args], check=True)
        self.write("a.py", "x = 1\n")
        self.git("-c", "protocol.file.allow=always", "submodule", "--quiet", "add", str(lib), "lib")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.git("clone", "-q", str(self.repo), str(self.tmp / "clone"))
        self.git("worktree", "add", "-q", str(self.tmp / "linked"))
        for name in ("clone", "linked"):
            self.repo = self.tmp / name
            with self.subTest(name):
                self.assertTrue(self.seen(lambda: self.write("a.py", "x = 1000\n")))
        self.write("lib/x.py", "x = 1\n")                      # files, but no repository to ask about them
        with redirect_stderr(io.StringIO()):
            self.assertNotEqual(util.worktree_digest(self.repo), util.worktree_digest(self.repo))

    def test_ac_9_the_folder_of_the_repository_may_be_spelled_another_way(self):  # AC-9
        self.repo = self.tmp / "ends in a space "
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.assertTrue(self.seen(lambda: self.write("a.py", "x = 1\n")))

    def test_ac_9_a_broken_link_to_the_repository_is_no_folder_without_git(self):  # AC-9
        broken = self.tmp / "broken"
        broken.mkdir()
        (broken / ".git").symlink_to(self.tmp / "gone")
        with redirect_stderr(io.StringIO()):
            self.assertNotEqual(util.worktree_digest(broken), util.worktree_digest(broken))

    def test_ac_9_a_folder_without_git_keeps_its_digest(self):  # AC-9
        plain = self.tmp / "plain"
        plain.mkdir()
        self.assertEqual(util.worktree_digest(plain), util.worktree_digest(plain))

    def test_ac_9_an_unreadable_file_hides_no_other(self):  # AC-9
        self.write("a.py", "x = 1\n")
        self.assertTrue(self.seen(lambda: self.write("locked.py", "x = 1\n").chmod(0)))
        self.assertTrue(self.seen(lambda: self.write("a.py", "x = 1000\n")))


class DoctorIndexTest(RagCase):
    def row(self, directory):
        (self.home / "rag" / "indexed.json").write_text(json.dumps({directory: {"error": "boom", "at": 0}}))
        return next(c for c in doctor.run(self.repo, offline=True)["checks"] if c["name"] == "knowledge index")

    def test_ac_7_only_failures_of_this_repository(self):  # AC-7
        self.assertNotIn("/elsewhere/docs", self.row("/elsewhere/docs")["detail"])
        mine = self.row(str((self.repo / "docs").resolve()))
        self.assertEqual((mine["status"], mine["action"]), ("warn", "run: ahk knowledge index"))
        for docs in ("5", "[5]", json.dumps(["a" * 5000])):                           # the doctor still reports with a broken setting
            self.write(".harness/harness.toml", f"version = 1\n[knowledge]\ndocs = {docs}\n")
            self.assertNotIn("/elsewhere/docs", self.row("/elsewhere/docs")["detail"])


class UnpinnedRulesTest(RagCase):
    """Rules of 0.8.0 that could be broken without a failing test."""

    def test_ac_8_the_ceiling_is_two_minutes(self):  # AC-8
        self.budget("1e8")
        self.assertEqual(search._budget(config.load(self.repo)), 120)

    def test_ac_8_index_records_of_0_7_0_count_as_indexed(self):  # AC-8
        self.assertTrue(search._ready({"sig": "x", "error": None, "at": 1}))
        self.assertFalse(search._ready({"sig": "x", "error": "boom", "at": 1}))

    def test_ac_8_one_directory_never_indexed_is_enough_to_fall_back_when_busy(self):  # AC-8
        self.find()
        self.write("more/b.md", DOC)
        self.budget(2, docs=["docs", "more"])
        self.hold_lock()
        self.assertEqual(self.find()[1], {"engine": "keyword", "fallback": "sync_busy"})

    def test_ac_8_sync_and_query_share_one_budget(self):  # AC-8
        given, run = [], search._run

        def spy(argv, timeout):
            given.append(timeout)
            return run(argv, timeout)
        with self.env(SYNC_SLEEP=0.5), mock.patch.object(search, "_run", spy):
            self.assertEqual(self.find()[1]["engine"], "rag")
        for_sync, for_query = given
        self.assertLessEqual(for_query, for_sync - 0.5)        # what the sync took is gone for the query

    def test_ac_8_a_query_that_cannot_start_is_an_error_not_a_timeout(self):  # AC-8
        self.find()                                            # indexed, so the next call is the query
        with mock.patch.object(search, "_run", side_effect=OSError("no such program")):
            self.assertEqual(self.find()[1], {"engine": "keyword", "fallback": "query_error"})

    def test_ac_8_expand_applies_the_classification_stored_in_the_pack(self):  # AC-8
        self.write("docs/a.md", "---\nclassification: confidential\n---\n" + DOC)
        config_file = self.home / "config.toml"
        config_file.write_text('[override.egress]\nconfidential = ["*"]\n')
        a = context.prepare(self.repo, QUERY, task_type_="docs")
        self.write("docs/a.md", "---\nclassification: public\n---\n" + DOC)
        self.assertIn("carrier is refunded", context.expand(self.repo, "rag:a#0", pack=a["pack"]))
        config_file.unlink()                                   # now `confidential` may go nowhere
        self.assertTrue(context.expand(self.repo, "rag:a#0", pack=a["pack"]).startswith("withheld:"))

    def test_ac_8_the_percentile_is_the_nearest_rank_above(self):  # AC-8
        self.assertEqual([evals.percentile(range(1, 11), q) for q in (50, 95)], [5, 10])

    def test_ac_8_recall_is_averaged_over_the_runs(self):  # AC-8
        run = {"id": "x", "hit": True, "rr": 1.0, "tokens": 1, "seconds": 0.1, "expand_seconds": 0.1,
               "engine": "rag", "fallback": None}
        with mock.patch.object(evals, "_score", side_effect=[{**run, "recall": 1.0}, {**run, "recall": 0.5}]):
            self.assertEqual(evals._case(self.repo, {}, 2)[0]["recall"], 0.75)


if __name__ == "__main__":
    unittest.main()
