"""Acceptance tests for board-tui.

Written by the harness from the feature's acceptance criteria when board-tui entered implementation. Each
test fails until someone writes it: call the code as a user of the feature would, with the example's values,
and check the example's expected result: the harness checks that the test states it.
"""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest import mock

from helpers import TempRepoCase
from aiharness import cli, events, feature, hooks, review


def state(fid: str, stage: str, recorded: tuple = (), questions: tuple = (), title: str = "A feature") -> str:
    stages = {s: {"status": "recorded" if s in recorded else "pending"}
              for s in ("story", "implementation", "review", "verification", "release")}
    return json.dumps({"id": fid, "title": title, "size": "small", "stage": stage, "stages": stages,
                       "questions": list(questions), "created": "2026-12-30T00:00:00+00:00"})


class BoardCase(TempRepoCase):

    def feature(self, fid: str, stage: str, **kw) -> None:
        self.write(f".harness/features/{fid}/state.json", state(fid, stage, **kw))


class ConfirmationEvent(BoardCase):

    def test_ac_8_a_refused_confirmation_is_an_event(self):  # AC-8
        failing = [{"check": "Is every acceptance criterion testable?", "verdict": "reject"}]
        with mock.patch.object(feature, "check_before", return_value=[]), \
             mock.patch.object(feature, "config") as cfg, \
             mock.patch.object(feature, "stages_mod") as stages, \
             mock.patch.object(feature, "load", return_value={"size": "small"}), \
             mock.patch.object(feature, "artifact_path") as art, \
             mock.patch.object(feature, "small_section", return_value="- AC-1: it works"), \
             mock.patch.object(feature, "_snapshots", return_value=[]), \
             mock.patch.object(feature, "_judge_checks", return_value=("kev", failing)), \
             mock.patch.object(feature, "_carry_confirmation", return_value=None):
            cfg.load.return_value = {}
            stages.get.return_value = {"id": "story"}
            art.return_value = self.write(".harness/features/f1/feature.md", "## story\n- AC-1: it works\n")
            with self.assertRaises(feature.NeedsConfirmation):
                feature.record(self.repo, "f1", "story")
        found = [e for e in events.read(self.repo) if e["type"] == "confirmation_needed"]
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["feature"], found[0]["stage"]), ("f1", "story"))
        self.assertEqual(found[0]["checks"], ["Is every acceptance criterion testable?"])


class BoardTuiAcceptance(unittest.TestCase):

    def test_ac_1_without_terminal_on_stdin_and(self):  # AC-1
        # AC-1: without a terminal on stdin and stdout, `ahk board` prints why and the commands `ahk status` and `ahk review decide`, and exits with code 2. (R1)
        # example: `ahk board` with stdin closed → the text `needs a terminal` and exit code 2
        raise NotImplementedError("AC-1 is not written yet")

    def test_ac_2_called_with_the_width_80(self):  # AC-2
        # AC-2: called with the width 80, each of the seven view functions (`overview`, `needs`, `detail`, `features`, `evidence`, `projects`, `help_lines`) returns at least one line, no line longer than 80 characters and no line that contains the character ESC, also when a feature title holds an escape sequence and a path is 160 characters long; `too_small(60, 20)` returns exactly `["ahk board needs 80x24, this terminal is 60x20"]` and `too_small(80, 24)` returns `None`. (R2)
        # example: the title `Refuse <ESC>[31mempty<ESC>[0m note<BEL>` → drawn as `Refuse empty note`
        raise NotImplementedError("AC-2 is not written yet")

    def test_ac_3_the_waiting_list_holds_stage(self):  # AC-3
        # AC-3: the waiting list holds a stage that is current, not recorded and has a `confirmation_needed` event, with the key `c`; an escalated review with the keys `a` and `r`; an open question for the user that is no escalation, with its `ahk question resolve` command and no key; a feature at the stage `release`, with `ahk record <id> --stage release` and no key. (R3)
        # example: a feature at `review` with the open question `[review:code-reviewer] …` of the owner `user` → one item of the kind `review` with the keys `ar`
        raise NotImplementedError("AC-3 is not written yet")

    def test_ac_4_calls_feature_record_repo_fid(self):  # AC-4
        # AC-4: `c` calls `feature.record(repo, fid, stage, confirm=True)`; `a` and `r` call `review.decide(repo, fid, role, "accept" | "rework", reason)`. An empty reason, a confirmation word other than the expected one, or `Esc` calls neither. The expected word is the feature's id for accept and `y` for confirm and rework. (R3)
        # example: `n`, `Enter`, `a`, a reason, `Enter`, `y`, `Enter` on an escalated review of `f1` → `review.decide` is not called and the screen says `cancelled: nothing was decided`
        raise NotImplementedError("AC-4 is not written yet")

    def test_ac_5_waiting_repo_decide_false_returns(self):  # AC-5
        # AC-5: `waiting(repo, decide=False)` returns every item with `keys == ""`; on such an item the keys `a`, `c` and `r` leave the step function in the mode `detail` and return no call. (R3)
        # example: the same escalated review read with `decide=False` → the keys are empty
        raise NotImplementedError("AC-5 is not written yet")

    def test_ac_6_the_hook_answers_human_decision(self):  # AC-6
        # AC-6: the hook answers `human-decision` for the shell commands `ahk board`, `bin/ahk board` and `python3 -m aiharness board`, and answers nothing for `ahk status board-tui`. (R5)
        # example: `ahk board` → `human-decision`; `ahk status board-tui` → no answer
        raise NotImplementedError("AC-6 is not written yet")

    def test_ac_7_started_in_pseudo_terminal_of(self):  # AC-7
        # AC-7: started in a pseudo-terminal of 100 columns and 30 rows, `ahk board` writes the word `overview` to it within 20 seconds, and exits with code 0 within 20 seconds after the byte `q` is written to it. (R1, R2)
        # example: `q` in the pseudo-terminal → exit code 0
        raise NotImplementedError("AC-7 is not written yet")


if __name__ == "__main__":
    unittest.main()
