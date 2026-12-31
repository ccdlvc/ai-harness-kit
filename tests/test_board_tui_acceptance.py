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
from aiharness.tui import actions, loop, views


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

    def test_ac_6_the_hook_answers_human_decision(self):  # AC-6
        # AC-6: the hook answers `human-decision` for the shell commands `ahk board`, `bin/ahk board` and `python3 -m aiharness board`, and answers nothing for `ahk status board-tui`. (R5)
        # example: `ahk board` → `human-decision`; `ahk status board-tui` → no answer
        raise NotImplementedError("AC-6 is not written yet")

    def test_ac_7_started_in_pseudo_terminal_of(self):  # AC-7
        # AC-7: started in a pseudo-terminal of 100 columns and 30 rows, `ahk board` writes the word `overview` to it within 20 seconds, and exits with code 0 within 20 seconds after the byte `q` is written to it. (R1, R2)
        # example: `q` in the pseudo-terminal → exit code 0
        raise NotImplementedError("AC-7 is not written yet")


SNAP = {"name": "shop", "error": None,
        "features": [{"id": "f1", "title": "Export notes", "stage": "review", "done": 2, "total": 5},
                     {"id": "f2", "title": "Refuse \x1b[31mempty\x1b[0m note\x07", "stage": "story", "done": 0, "total": 5},
                     {"id": "bad", "title": None, "stage": None, "done": 0, "total": 0, "error": "unreadable state.json"}],
        "events": {"feature_done": 6, "review_changes_requested": 8, "verify_failed": 2, "verify_blocked": 1,
                   "gate_ask": 34}}
ITEM = {"kind": "review", "feature": "f1", "stage": "review", "role": "code-reviewer", "keys": "ar",
        "since": "2026-12-29T10:00:00+00:00", "text": "[review:code-reviewer] 3 rounds without approval",
        "command": 'ahk review decide f1 code-reviewer accept|rework --reason "<why>"', "detail": ["finding one"]}


class Views(unittest.TestCase):

    def test_ac_2_control_codes_are_removed(self):  # AC-2
        self.assertEqual(views.clean("Refuse \x1b[31mempty\x1b[0m note\x07\r\n"), "Refuse empty note")

    def test_ac_2_no_line_is_wider_than_the_terminal(self):  # AC-2
        now = "2026-12-31T10:00:00+00:00"
        screens = [views.overview(SNAP, [ITEM], 80), views.needs([ITEM], 0, now, 80),
                   views.detail(ITEM, 0, 80, 20), views.features(SNAP["features"], 0, 80),
                   views.evidence("f1", [("RED → GREEN", True, "proved"), ("mutation", False, "x" * 200)], 80),
                   views.projects(["/a/shop", "/a/" + "long" * 40], 0, 80), views.help_lines(80)]
        for lines in screens:
            self.assertTrue(lines)
            self.assertLessEqual(max(len(line) for line in lines), 80)
            self.assertNotIn("\x1b", "".join(lines))

    def test_ac_2_the_overview_counts_and_points_at_what_waits(self):  # AC-2
        text = "\n".join(views.overview(SNAP, [ITEM], 80))
        for part in ("shop", "Features done      6", "Reviews sent back  8", "Verify failed      2",
                     "Verify blocked     1", "Gates that asked   34", "1 waits for you: press n"):
            self.assertIn(part, text)

    def test_ac_2_what_needs_you_says_how_long_and_which_keys(self):  # AC-2
        line = views.needs([ITEM], 0, "2026-12-31T10:00:00+00:00", 80)[2]
        self.assertTrue(line.startswith("> f1"))
        self.assertIn("2 d", line)
        self.assertIn("[a r]", line)
        self.assertEqual(views.needs([], 0, "2026-12-31T10:00:00+00:00", 80)[2], "  Nothing waits for you.")

    def test_ac_2_features_stand_under_their_stage(self):  # AC-2
        lines = views.features(SNAP["features"], 1, 80)
        self.assertIn("review", lines[2])
        self.assertTrue(any(line.startswith("> f2") and "Refuse empty note" in line for line in lines))
        self.assertTrue(any("bad" in line and "unreadable state.json" in line for line in lines))

    def test_ac_2_a_small_terminal_says_so(self):  # AC-2
        self.assertEqual(views.too_small(60, 20), ["ahk board needs 80x24, this terminal is 60x20"])
        self.assertIsNone(views.too_small(80, 24))


ESCALATED = {"id": "Q1", "text": "[review:code-reviewer] 3 rounds without approval", "owner": "user",
             "affects": ["review"], "status": "open", "created": "2026-12-29T10:00:00+00:00"}
PLAIN = {"id": "Q2", "text": "Which currency?", "owner": "user", "affects": ["story"], "status": "open",
         "created": "2026-12-30T10:00:00+00:00"}


class Waiting(BoardCase):

    def kinds(self, **kw) -> list[tuple]:
        return [(i["feature"], i["kind"], i["keys"]) for i in actions.waiting(self.repo, **kw)]

    def test_ac_3_a_refused_confirmation_waits_until_the_stage_is_recorded(self):  # AC-3
        self.feature("f1", "story")
        self.assertEqual(self.kinds(), [])
        events.emit(self.repo, "confirmation_needed", feature="f1", stage="story", checks=["Is it testable?"])
        item = actions.waiting(self.repo)[0]
        self.assertEqual((item["feature"], item["kind"], item["stage"], item["keys"]), ("f1", "confirm", "story", "c"))
        self.assertEqual(item["detail"], ["Is it testable?"])
        self.feature("f1", "implementation", recorded=("story",))
        self.assertEqual(self.kinds(), [])

    def test_ac_3_an_escalated_review_waits_with_both_keys(self):  # AC-3
        self.feature("f1", "review", recorded=("story", "implementation"), questions=(ESCALATED,))
        self.write(".harness/features/f1/review/code-reviewer.json",
                   json.dumps({"verdict": "changes_requested", "findings": [{"summary": "an empty note is saved"}]}))
        item = actions.waiting(self.repo)[0]
        self.assertEqual((item["kind"], item["role"], item["keys"]), ("review", "code-reviewer", "ar"))
        self.assertEqual(item["since"], "2026-12-29T10:00:00+00:00")
        self.assertEqual(item["detail"], ["an empty note is saved"])

    def test_ac_3_a_question_and_a_release_wait_with_their_command(self):  # AC-3
        self.feature("f1", "story", questions=(PLAIN,))
        self.feature("f2", "release", recorded=("story", "implementation", "review", "verification"))
        found = {i["feature"]: i for i in actions.waiting(self.repo)}
        self.assertEqual((found["f1"]["kind"], found["f1"]["keys"]), ("question", ""))
        self.assertIn("ahk question resolve f1 --qid Q2", found["f1"]["command"])
        self.assertEqual((found["f2"]["kind"], found["f2"]["keys"]), ("release", ""))
        self.assertEqual(found["f2"]["command"], "ahk record f2 --stage release")

    def test_ac_5_another_project_offers_no_key(self):  # AC-5
        self.feature("f1", "review", questions=(ESCALATED,))
        self.assertEqual(self.kinds(decide=False), [("f1", "review", "")])

    def test_ac_3_the_snapshot_counts_seven_days_and_survives_a_broken_state(self):  # AC-3
        self.feature("f1", "review", recorded=("story", "implementation"))
        self.write(".harness/features/bad/state.json", "{not json")
        events.emit(self.repo, "feature_done", feature="f0")
        self.write(".harness/events.jsonl", (self.repo / ".harness/events.jsonl").read_text()
                   + json.dumps({"at": "2026-01-01T00:00:00+00:00", "type": "feature_done", "feature": "old"}) + "\n")
        snap = actions.snapshot(self.repo)
        self.assertEqual(snap["events"]["feature_done"], 1)
        rows = {r["id"]: r for r in snap["features"]}
        self.assertEqual((rows["f1"]["stage"], rows["f1"]["done"], rows["f1"]["total"]), ("review", 2, 5))
        self.assertIn("unreadable state.json", rows["bad"]["error"])


    def test_ac_2_the_feature_list_moves_in_the_order_it_is_drawn(self):  # AC-2
        self.feature("a", "story")
        self.feature("b", "implementation", recorded=("story",))
        self.write(".harness/features/c/state.json", "{not json")
        self.feature("d", "implementation", recorded=("story",))
        rows = actions.snapshot(self.repo)["features"]
        self.assertEqual([r["id"] for r in rows], ["b", "d", "a", "c"])
        marked = []
        for selected in range(len(rows)):
            lines = views.features(rows, selected, 80)
            at = [n for n, line in enumerate(lines) if line.startswith(">")]
            self.assertEqual(len(at), 1)
            marked.append((at[0], lines[at[0]].split()[1]))
        self.assertEqual([fid for _, fid in marked], ["b", "d", "a", "c"])
        self.assertEqual([n for n, _ in marked], sorted(n for n, _ in marked))
        drawn = views.features(list(reversed(rows)), 0, 80)  # the view draws what it is given, in that order
        self.assertEqual([line[2:].split()[0] for line in drawn if line[:2] in ("> ", "  ")], ["c", "a", "d", "b"])

CONFIRM = {"kind": "confirm", "feature": "f1", "stage": "story", "role": None, "keys": "c"}
REVIEW = {"kind": "review", "feature": "f1", "stage": "review", "role": "code-reviewer", "keys": "ar"}


class Decisions(BoardCase):

    def test_ac_4_confirm_records_the_stage_with_the_persons_yes(self):  # AC-4
        with mock.patch.object(feature, "record") as record, mock.patch.object(feature, "next_action", return_value="x"):
            said = actions.decide(self.repo, CONFIRM, "c", "")
        record.assert_called_once_with(self.repo, "f1", "story", confirm=True)
        self.assertIn("recorded story", said)

    def test_ac_4_accept_and_rework_go_to_review_decide(self):  # AC-4
        for key, choice in (("a", "accept"), ("r", "rework")):
            with mock.patch.object(review, "decide") as decide:
                actions.decide(self.repo, REVIEW, key, "the finding is about another change")
            decide.assert_called_once_with(self.repo, "f1", "code-reviewer", choice, "the finding is about another change")

    def test_ac_4_a_key_the_item_does_not_offer_decides_nothing(self):  # AC-4
        with mock.patch.object(review, "decide") as decide, mock.patch.object(feature, "record") as record:
            for item, key in ((CONFIRM, "a"), (REVIEW, "c"), ({**REVIEW, "keys": ""}, "a")):
                with self.assertRaises(ValueError):
                    actions.decide(self.repo, item, key, "why")
        decide.assert_not_called()
        record.assert_not_called()

    def test_ac_4_accept_wants_the_feature_id_the_others_a_y(self):  # AC-4
        self.assertEqual(actions.confirm_word(REVIEW, "a"), "f1")
        self.assertEqual(actions.confirm_word(REVIEW, "r"), "y")
        self.assertEqual(actions.confirm_word(CONFIRM, "c"), "y")

    def test_ac_4_a_review_is_proved_only_when_every_required_reviewer_approves(self):  # AC-4
        self.feature("f1", "review")
        self.write(".harness/features/f1/review/code-reviewer.json", json.dumps({"verdict": "approve"}))
        self.write(".harness/features/f1/review/notes.v2.json", json.dumps({"verdict": "approve"}))
        need = [{"role": "code-reviewer", "why": "always"}, {"role": "security-reviewer", "why": "auth"}]
        with mock.patch.object(review, "required", return_value=need):
            row = dict((name, (ok, why)) for name, ok, why in actions.evidence(self.repo, "f1"))["review"]
        self.assertEqual(row, (False, "code-reviewer: approve, security-reviewer: missing"))
        with mock.patch.object(review, "required", return_value=need[:1]):
            row = dict((name, (ok, why)) for name, ok, why in actions.evidence(self.repo, "f1"))["review"]
        self.assertEqual(row, (True, "code-reviewer: approve"))

    def test_ac_4_evidence_names_each_proof_and_never_raises(self):  # AC-4
        self.feature("f1", "review")
        rows = actions.evidence(self.repo, "f1")
        self.assertEqual([name for name, _, _ in rows], ["RED → GREEN", "review", "verify", "mutation", "AC tests"])
        self.assertTrue(all(isinstance(ok, bool) and isinstance(why, str) for _, ok, why in rows))


class Steps(unittest.TestCase):
    ITEMS = [{**ITEM}, {"kind": "confirm", "feature": "f2", "stage": "story", "role": None, "keys": "c",
                        "since": None, "text": "The judge did not approve story", "detail": [], "command": "x"}]
    ROWS = SNAP["features"]

    def play(self, keys: list[str], state: dict | None = None) -> tuple[dict, list]:
        state, calls = state or loop.START, []
        for key in keys:
            state, call = loop.step(state, key, self.ITEMS, self.ROWS, 2)
            if call:
                calls.append(call)
        return state, calls

    def typed(self, text: str) -> list[str]:
        return list(text)

    def test_ac_4_accept_runs_only_with_a_reason_and_the_feature_id(self):  # AC-4
        keys = ["n", "\n", "a"] + self.typed("about another change") + ["\n"] + self.typed("f1") + ["\n"]
        state, calls = self.play(keys)
        self.assertEqual(calls, [("decide", self.ITEMS[0], "a", "about another change")])
        self.assertEqual(state["mode"], "result")

    def test_ac_4_a_y_does_not_accept(self):  # AC-4
        state, calls = self.play(["n", "\n", "a"] + self.typed("why") + ["\n", "y", "\n"])
        self.assertEqual(calls, [])
        self.assertEqual((state["mode"], state["message"]), ("browse", "cancelled: nothing was decided"))

    def test_ac_4_an_empty_reason_goes_nowhere(self):  # AC-4
        state, calls = self.play(["n", "\n", "r", " ", "\n"])
        self.assertEqual(calls, [])
        self.assertEqual((state["mode"], state["message"]), ("reason", "a reason is required"))

    def test_ac_4_rework_and_confirm_run_on_y(self):  # AC-4
        _, calls = self.play(["n", "\n", "r"] + self.typed("fix it") + ["\n", "y", "\n"])
        self.assertEqual(calls, [("decide", self.ITEMS[0], "r", "fix it")])
        _, calls = self.play(["n", "DOWN", "\n", "c", "y", "\n"])
        self.assertEqual(calls, [("decide", self.ITEMS[1], "c", "")])

    def test_ac_4_escape_cancels_at_every_point(self):  # AC-4
        for keys in (["n", "\n", "ESC"], ["n", "\n", "a", "x", "ESC"], ["n", "\n", "a", "x", "\n", "ESC"]):
            state, calls = self.play(keys)
            self.assertEqual((calls, state["mode"]), ([], "browse"))

    def test_ac_4_a_decision_stays_on_the_item_the_person_opened(self):  # AC-4
        self.assertIsNone(loop.START["item"])
        for later in ([self.ITEMS[1], self.ITEMS[0]], []):  # the list is read again while the person decides
            state, calls = self.play(["n", "\n"])
            self.assertEqual(state["item"], self.ITEMS[0])
            for key in ["DOWN", "a"] + self.typed("why") + ["\n"] + self.typed("f1"):
                state, call = loop.step(state, key, later, self.ROWS, 2)
                self.assertIsNone(call)
                self.assertNotEqual(state["mode"], "browse")
            state, call = loop.step(state, "\n", later, self.ROWS, 2)
            self.assertEqual(call, ("decide", self.ITEMS[0], "a", "why"))
            self.assertEqual(loop.step(state, "x", later, self.ROWS, 2)[0]["item"], None)

    def test_ac_4_a_cancelled_decision_keeps_no_item(self):  # AC-4
        for keys in (["n", "\n", "ESC"], ["n", "\n", "a", "x", "\n", "ESC"], ["n", "\n", "r", "x", "\n", "n", "\n"]):
            state, calls = self.play(keys)
            self.assertEqual((calls, state["mode"], state["item"]), ([], "browse", None))

    def test_ac_5_an_item_without_keys_takes_no_decision(self):  # AC-5
        self.ITEMS = [{**ITEM, "keys": ""}]
        state, calls = self.play(["n", "\n", "a", "c", "r"])
        self.assertEqual((calls, state["mode"]), ([], "detail"))

    def test_ac_2_the_keys_move_between_the_screens(self):  # AC-2
        state, calls = self.play(["f", "DOWN", "\n"])
        self.assertEqual((state["screen"], calls), ("e", [("feature", "f2")]))
        self.assertEqual(self.play(["e"])[0]["screen"], "h")  # no feature is open yet
        self.assertEqual(self.play(["p", "DOWN", "\n"])[1], [("project", 1)])
        self.assertEqual(self.play(["?"])[0]["screen"], "?")
        self.assertEqual(self.play(["q"])[1], [("quit",)])
        self.assertEqual(self.play(["n", "UP", "UP"])[0]["sel"], 0)


if __name__ == "__main__":
    unittest.main()
