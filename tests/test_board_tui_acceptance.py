"""Acceptance tests for board-tui.

Written by the harness from the feature's acceptance criteria when board-tui entered implementation. Each
test fails until someone writes it: call the code as a user of the feature would, with the example's values,
and check the example's expected result: the harness checks that the test states it.
"""
import fcntl
import curses
import io
import json
import locale
import os
import pty
import select
import struct
import subprocess
import sys
import termios
import threading
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

from helpers import KIT, TempRepoCase
from aiharness import checks, claims, cli, events, evidence, feature, hooks, review, verify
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

    def test_ac_6_running_the_board_is_a_persons_decision(self):  # AC-6
        for command in ("ahk board", "bin/ahk board", "cd repo && /usr/local/bin/ahk board",
                        "python3 -m aiharness board", "script -q /dev/null ahk board", "ahk -- board",
                        "ahk --verbose -- board", "bin/ahk -x board"):
            self.assertEqual(hooks._builtin_hit(command), {"name": "human-decision", "always": "ask"}, command)

    def test_ac_6_the_word_alone_is_not(self):  # AC-6
        for command in ('ahk context prepare "the board screen"', "ahk status board-tui", "ls aiharness/tui",
                        "grep board aiharness/cli.py", "ahk status board", "ahk -x status board", "ahk --board"):
            self.assertIsNone(hooks._builtin_hit(command), command)

    def test_ac_6_a_redirection_between_the_program_and_the_word_still_asks(self):  # AC-6
        for command in ("ahk 2>/dev/null board", "ahk 2>&1 board", "ahk >out.txt board", "ahk >>out.txt board",
                        "ahk <in.txt board", "ahk &>out.txt board", "ahk > out.txt board", "ahk >> out.txt board",
                        "ahk < in.txt board", "ahk 2> err.txt board", "ahk 2>&1 -- board", "ahk board>out.txt",
                        "ahk board 2>&1", "true & ahk board", "python3 -I -m aiharness 2>&1 board"):
            self.assertEqual(hooks._builtin_hit(command), {"name": "human-decision", "always": "ask"}, command)

    def test_ac_6_a_redirection_to_more_than_a_bare_word_still_asks(self):  # AC-6
        for command in ("ahk 2>| /dev/null board", 'ahk 2>"/tmp/a b" board', "ahk 2>$(mktemp) board",
                        "ahk 2>'/tmp/a b' board", "ahk 2>`mktemp` board", "ahk >|out.txt board",
                        'ahk 2>"$TMPDIR"/a.log board', "ahk 2>/tmp/a\\ b board", "ahk 2>$(mktemp).log -- board",
                        'python3 -m aiharness 2>"/tmp/a b" board', 'echo ">"; ahk board; echo ""',
                        "ahk 2>\\\n/dev/null board", 'sh -c "ahk 2>&1 board"', "bash -c 'ahk 2>/dev/null board'",
                        'sh -c "ahk 2>| /dev/null board"', "echo it's > f; ahk board; echo it's"):
            self.assertEqual(hooks._builtin_hit(command), {"name": "human-decision", "always": "ask"}, command)

    def test_ac_6_a_redirection_target_the_hook_cannot_read_asks(self):  # AC-6
        for command in ("ahk 2>$(mktemp -d $(pwd)) board", 'ahk 2>$(mktemp -t "x") status', "ahk <(echo x) board"):
            self.assertEqual(hooks._builtin_hit(command), {"name": "human-decision", "always": "ask"}, command)
        for command in ("ahk status 2>$(mktemp -d $(pwd)) board", "ls 2>$(mktemp -d $(pwd)) board",
                        'ahk 2>"/tmp/a b" status board', "ahk 2>| board", 'ahk 2>"board" status', "ahk 2>$(board) status",
                        'ahk status >"/tmp/a b"', "diff <(ls a) <(ls b)"):
            self.assertIsNone(hooks._builtin_hit(command), command)

    def test_ac_6_a_redirection_hides_neither_the_next_line_nor_a_command_in_its_target(self):  # AC-6
        for command in ("echo hi # see -->\nahk board", "true >\r\nahk board", "echo a >\nahk board",
                        "echo x >\t\nahk board", "true # next: a ->\npython3 -m aiharness board", "a >&\nahk board",
                        "foo >$(ahk board)", "foo >$(a;ahk board)", "foo >`a;ahk board`", 'foo 2>"$(ahk board)"',
                        "foo >`ahk board`", "echo ok >$(ahk board 2>&1; echo /dev/null)", "echo ok 2>`ahk board >&2`",
                        "foo >$(ahk 2>&1 board)", "foo >`ahk 2>$(mktemp) board`", "foo >/tmp/$(ahk board).log",
                        "ahk 2>$(ahk board) status",
                        # quotes that are not what they seem: the line is read as it stands too
                        "# it's\necho '>' ; ahk board 1>'a b'", "# it's >&\"$(\nsh -c \"ahk -v -> x board\"",
                        "cat <<EOF\nit's >\"x\nEOF\nsh -c \"ahk -> b board\"", "ls > 'a\nahk board'",
                        # a command line in quotes, with a target of more than a bare word
                        'sh -c "ahk 1>$(mktemp).log board"', "bash -c 'ahk 2>\"/tmp/a b\" board'",
                        'foo 2>"$(ahk >&2$(mktemp) board)"', 'foo 2>"$(env ahk 2>| "$(mktemp)" board)"',
                        # a comment does not go on in the next line, whatever it ends in
                        "# see --> 2>|`mktemp`\\\nahk board", "true # it's\\\npython3 -m aiharness\tboard\t>\t\r\n\\\nenv",
                        # and the command after it may go on over lines of its own
                        "true #\\\nahk \\\nboard", "echo hi # done\\\nahk 2>&1 \\\nboard", "true;# x\\\nahk\\\n board"):
            self.assertEqual(hooks._builtin_hit(command), {"name": "human-decision", "always": "ask"}, command)
        for command in ("ahk status >\nls board", "ahk status 2>$(mktemp) board", "ls >$(ahk status) board",
                        "ahk >$(mktemp)\nboard"):
            self.assertIsNone(hooks._builtin_hit(command), command)

    def test_ac_6_quotes_inside_a_quoted_substitution_are_its_own(self):  # AC-6
        for command in ('foo 2>"$(ahk 2>"a b" X)"', 'echo "$(ahk 2>"a b" X)"', 'foo 2>"$(ahk 2>" 1>$(true) " X)"',
                        'foo 2>"$(python3 -m aiharness >&\t"$(mktemp)" `true` X)"', 'x="$(echo "a" | ahk 2>"a b" X)"',
                        # only the text inside the quotes, read again as a command, shows these
                        """echo a >"$(ahk 2>'a b' X)\"""", """cat <"$(ahk 2>'a b' X)\"""", 'foo >"$(ahk 2>"a b" X)"',
                        # a quote left open in a substitution before: the target is read by its own quotes too
                        "`x '`; ahk 2>'a b' X", "`x '`; foo >`a;ahk 2>>'a b' X 2>&1`", "`x \"`; ahk 2>\"a b\" -- X"):
            command = command.replace("X", "board")
            self.assertEqual(hooks._builtin_hit(command), {"name": "human-decision", "always": "ask"}, command)
        for command in ('echo "$(ahk status "a b" X)"', 'foo 2>"$(ahk status 2>"a b" X)"', "`x '`; ahk status 2>'a b' X",
                        'ahk status "$(echo "X")"'):
            self.assertIsNone(hooks._builtin_hit(command.replace("X", "board")), command)

    def test_ac_6_a_closed_descriptor_ends_before_the_word_joined_to_it(self):  # AC-6
        for command in ("ahk 2>&-board", "ahk >&-board", "ahk <&-board x", "python3 -m aiharness 2>&-board",
                        'sh -c "ahk 2>&-board"', "ahk 2>&- board"):  # bash reads `2>&-` and then the word
            self.assertEqual(hooks._builtin_hit(command), {"name": "human-decision", "always": "ask"}, command)
        for command in ("ahk status 2>&-board", "ahk 2>&-status board", "ls 2>&-board"):
            self.assertIsNone(hooks._builtin_hit(command), command)

    def test_ac_6_a_word_the_shell_expands_right_after_the_program_asks(self):  # AC-6
        for command in ("ahk $(true) board", "ahk `true` board", "ahk $EMPTY board", 'ahk "$@"', "ahk ${X:-} board",
                        "ahk 2>&-$(true) board", "ahk 2>&- `true` board", "python3 -m aiharness -v $(true) board",
                        "{ python3 -m aiharness 2>&-$(true) board; }", "foo >`env ahk 2>&-$(true) board`"):
            self.assertEqual(hooks._builtin_hit(command), {"name": "human-decision", "always": "ask"}, command)
        for command in ("git commit -m 'run `ahk` first'", "ahk status $(true) board", "echo $(ahk status) board",
                        "x=`ahk status`", "ahk status \"$feature\"", "ls $HOME board"):
            self.assertIsNone(hooks._builtin_hit(command), command)

    def test_ac_6_the_module_is_seen_in_every_plain_spelling(self):  # AC-6
        for command in ("python3 -Bm aiharness board", "python3 -maiharness board", "python3 -m aiharness.__main__ board",
                        "pypy3 -m aiharness board", "/usr/bin/python3.12 -Im aiharness -- board",
                        "python3 -B -maiharness.__main__ 2>&1 board", "python3 -W ignore -m aiharness board"):
            self.assertEqual(hooks._builtin_hit(command), {"name": "human-decision", "always": "ask"}, command)
        for command in ("python3 -m aiharness.cli board", "python3 -m aiharness status board", "grep -Bm aiharness board",
                        "python3 -maiharness.cli board", "python3 -m aiharnessx board", "python3 -c aiharness board"):
            self.assertIsNone(hooks._builtin_hit(command), command)

    def test_ac_6_an_argument_named_as_the_module_is_not_the_program(self):  # AC-6
        for command in ("rg aiharness -- board", "ls aiharness board", "cd aiharness && ls board",
                        "ahk status 2>&1 board", "ahk > board", "ahk 2>board status", "grep -m aiharness board"):
            self.assertIsNone(hooks._builtin_hit(command), command)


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

    def test_ac_2_direction_marks_are_removed(self):  # AC-2
        marks = "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200e\u200f\u061c"
        self.assertEqual(views.clean("Refund " + "".join(f"{m}x" for m in marks) + " note"), "Refund " + "x" * 12 + " note")
        self.assertEqual(views.clean("ghi ch\u00fa \u2192 \u0111\u1ecf"), "ghi ch\u00fa \u2192 \u0111\u1ecf")

    def test_ac_2_the_word_to_type_is_drawn_clean(self):  # AC-2
        item = {**ITEM, "feature": "f1\x1b[31m\x07\u202e"}
        state = {**loop.START, "screen": "n", "mode": "confirm", "key": "a", "reason": "why", "item": item}
        drawn = loop.render(state, SNAP, [], [], [], "2026-12-31T10:00:00+00:00", 80, 24)
        self.assertIn("Type f1 and Enter to go on. Anything else cancels.", drawn)
        for mark in ("\x1b", "\x07", "\u202e"):
            self.assertNotIn(mark, "".join(drawn))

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

    def test_ac_2_a_long_finding_is_wrapped_not_cut(self):  # AC-2
        problem = " ".join(f"word{n}" for n in range(40))
        item = {**ITEM, "detail": [f"major a.py:1  {problem}", "  fix: do it"]}
        lines = views.detail(item, 0, 80, 30)
        self.assertLessEqual(max(len(line) for line in lines), 80)
        self.assertEqual(lines[4][:19], "- major a.py:1  wor")
        self.assertTrue(lines[5].startswith("  word"))
        self.assertIn("word39", " ".join(lines))
        self.assertIn("  fix: do it", lines)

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

    def test_ac_3_a_refusal_older_than_the_last_record_or_stale_does_not_wait(self):  # AC-3
        self.feature("f1", "story")
        self.feature("f2", "story")
        for later in ({"type": "stage_recorded", "stage": "story", "judge": "kev"}, {"type": "stale", "stages": ["story"]}):
            events.emit(self.repo, "confirmation_needed", feature="f1", stage="story", checks=["old check"])
            events.emit(self.repo, "confirmation_needed", feature="f2", stage="story", checks=["other"])
            events.emit(self.repo, later["type"], feature="f1", **{k: v for k, v in later.items() if k != "type"})
            self.assertEqual(self.kinds(), [("f2", "confirm", "c")], later)  # the stage is current and not recorded
            events.emit(self.repo, "confirmation_needed", feature="f1", stage="story", checks=["new check"])
            found = {i["feature"]: i["detail"] for i in actions.waiting(self.repo)}
            self.assertEqual(found, {"f1": ["new check"], "f2": ["other"]}, later)

    def test_ac_3_an_escalated_review_waits_with_both_keys(self):  # AC-3
        self.feature("f1", "review", recorded=("story", "implementation"), questions=(ESCALATED,))
        self.write(".harness/features/f1/review/code-reviewer.json",
                   json.dumps({"verdict": "changes_requested", "findings": [
                       {"severity": "major", "file": "notes.py", "line": 3, "problem": "an empty note is saved",
                        "fix": "refuse it", "owner": "code-engineer"},
                       {"severity": "minor", "problem": "no file is named"}, "a finding in plain words", 7]}))
        item = actions.waiting(self.repo)[0]
        self.assertEqual((item["kind"], item["role"], item["keys"]), ("review", "code-reviewer", "ar"))
        self.assertEqual(item["since"], "2026-12-29T10:00:00+00:00")
        self.assertEqual(item["detail"], ["major notes.py:3  an empty note is saved", "  fix: refuse it",
                                          "minor  no file is named", "a finding in plain words", "7"])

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

    def test_ac_3_an_event_seven_days_old_to_the_second_is_counted(self):  # AC-3
        stamped = [("2026-12-24T10:00:00+00:00", "on the bound"), ("2026-12-24T09:59:59+00:00", "a second older")]
        self.write(".harness/events.jsonl", "".join(
            json.dumps({"at": at, "type": "feature_done", "feature": name}) + "\n" for at, name in stamped))
        with mock.patch.object(actions, "now_iso", return_value="2026-12-31T10:00:00+00:00"):
            self.assertEqual(actions.snapshot(self.repo)["events"].get("feature_done", 0), 1)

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
        self.assertEqual((rows["bad"]["done"], rows["bad"]["total"]), (0, 0))  # no stage is counted as done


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


class Malformed(BoardCase):
    """Repository data of a wrong shape: the screen goes on, and says what it could not read."""
    NOW = "2026-12-31T10:00:00+00:00"

    def page(self, screen: str, **state) -> str:
        snap, items = actions.snapshot(self.repo), actions.waiting(self.repo)
        drawn = loop.render({**loop.START, "screen": screen, **state}, snap, items, [], [], self.NOW, 80, 24)
        self.assertEqual(len(drawn), 24)
        return "\n".join(drawn)

    def test_ac_3_an_event_that_is_no_event_is_counted_out_and_named(self):  # AC-3
        self.feature("f1", "story")
        events.emit(self.repo, "feature_done", feature="f0")
        log = self.repo / ".harness/events.jsonl"
        log.write_text(log.read_text() + '7\n"text"\n[1]\n' + json.dumps({"at": "2026-12-31T00:00:00+00:00",
                                                                         "type": ["feature_done"]}) + "\n")
        events.emit(self.repo, "confirmation_needed", feature="f1", stage="story", checks=5)
        snap = actions.snapshot(self.repo)
        self.assertEqual(snap["events"], {"feature_done": 1, "confirmation_needed": 1})
        self.assertEqual(snap["error"], "events.jsonl: 4 line(s) are no event and were left out")
        [item] = actions.waiting(self.repo)
        self.assertEqual((item["kind"], item["detail"]), ("confirm", []))
        self.assertIn("! events.jsonl: 4 line(s) are no event", self.page("h"))

    def test_ac_3_questions_that_are_no_list_make_the_feature_unreadable(self):  # AC-3
        self.write(".harness/features/f1/state.json", json.dumps({**json.loads(state("f1", "story")), "questions": 5}))
        self.assertEqual(actions.waiting(self.repo), [])
        [row] = actions.snapshot(self.repo)["features"]
        self.assertEqual(row["error"], "unreadable state.json: questions is not a list")
        self.assertIn("unreadable state.json: questions is not a list", self.page("f"))

    def test_ac_3_a_question_without_text_or_id_still_waits(self):  # AC-3
        bare = {"owner": "user", "status": "open", "affects": 5, "created": "2026-12-30T10:00:00"}  # and no zone
        self.feature("f1", "story", questions=(bare, "not a question"))
        [item] = actions.waiting(self.repo)
        self.assertEqual((item["kind"], item["keys"], item["text"]), ("question", "", "(a question without text)"))
        self.assertIn("ahk question resolve f1 --qid", item["command"])
        self.assertIn("f1  question: story", self.page("n"))
        self.assertIn("(a question without text)", self.page("n", mode="detail", item=item))

    def test_ac_3_a_feature_folder_with_no_valid_name_shows_why_it_has_no_findings(self):  # AC-3
        self.feature("bad name!", "review", questions=(ESCALATED,))
        self.write(".harness/features/bad name!/review/code-reviewer.json", json.dumps({"findings": ["x"]}))
        [item] = actions.waiting(self.repo)
        self.assertEqual((item["kind"], item["role"]), ("review", "code-reviewer"))
        self.assertEqual(len(item["detail"]), 1)
        self.assertIn("findings cannot be read: invalid feature id", item["detail"][0])
        self.assertIn("findings cannot be read", self.page("n", mode="detail", item=item))

    def test_ac_3_the_loop_keeps_the_last_reading_and_names_the_fault(self):  # AC-3
        self.feature("f1", "review", questions=(ESCALATED,))
        snap, items = loop._read(self.repo, self.repo, loop.EMPTY, [])
        self.assertEqual(([r["id"] for r in snap["features"]], [i["feature"] for i in items]), (["f1"], ["f1"]))
        for fault in (AttributeError("'int' object has no attribute 'get'"), feature.FeatureError("invalid feature id")):
            with mock.patch.object(actions, "waiting", side_effect=fault):
                again = loop._read(self.repo, self.repo, snap, items)
            self.assertEqual(again, ({**snap, "error": f"could not read {self.repo.name}: {fault}"}, items))
        self.assertIn(f"! could not read {self.repo.name}: invalid feature id",
                      "\n".join(loop.render(loop.START, again[0], again[1], [], [], self.NOW, 80, 24)))

    def test_ac_3_a_read_fault_is_named_on_every_page(self):  # AC-3
        self.feature("f1", "review", questions=(ESCALATED,))
        snap, items = loop._read(self.repo, self.repo, loop.EMPTY, [])
        with mock.patch.object(actions, "snapshot", side_effect=RuntimeError("boom")):
            snap, items = loop._read(self.repo, self.repo, snap, items)
        fault = f"! could not read {self.repo.name}: boom"
        open_item = {"screen": "n", "item": items[0]}
        states = [{"screen": screen} for screen in "hnfep?"] + [
            {**open_item, "mode": "detail"}, {**open_item, "mode": "reason", "key": "r"},
            {**open_item, "mode": "confirm", "key": "r", "reason": "why"},
            {**open_item, "mode": "result", "message": "rework recorded for code-reviewer of f1"}]
        for state in states:
            drawn = loop.render({**loop.START, "feature": "f1", **state}, snap, items, [], [], self.NOW, 80, 24)
            self.assertEqual((len(drawn), drawn[-2:]), (24, [fault, views.BAR]), state)
            self.assertEqual(drawn.count(fault), 1, state)  # once, and in the same place on every page
        said = loop.render({**loop.START, **states[-1]}, snap, items, [], [], self.NOW, 80, 24)
        self.assertEqual(said[0], "rework recorded for code-reviewer of f1")  # the result stays, the fault below it
        for message in ("a reason is required", "cancelled: nothing was decided"):  # what the person just did first
            drawn = loop.render({**loop.START, "screen": "n", "message": message}, snap, items, [], [], self.NOW, 80, 24)
            self.assertEqual(drawn[-2:], [message, views.BAR])
            self.assertNotIn(fault, drawn)
        fine = loop.render({**loop.START, "screen": "n"}, {**snap, "error": None}, items, [], [], self.NOW, 80, 24)
        self.assertEqual(fine[-2:], ["", views.BAR])

    def rows_of(self, reading: "loop.Reading", fid: str = "f1") -> list:
        """What the loop draws once nothing is being read any more: the loop asks on every turn and never waits."""
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            reading.rows(self.repo, fid)  # starts what was asked for, as a turn of the loop does
            if not reading.busy() and reading._wanted is None:  # the last reading ended and none is to start:
                return reading.rows(self.repo, fid)  # its rows, not those from before it ended
            time.sleep(0.01)
        self.fail("the reading did not end")

    def test_ac_4_the_evidence_is_read_again_while_its_page_is_shown(self):  # AC-4
        new = [("verify", True, "latest verification: pass")]
        shown = {**loop.START, "screen": "e", "feature": "f1"}
        with mock.patch.object(actions, "evidence", return_value=new) as read:
            reading = loop.Reading()
            loop._ask(reading, self.repo, shown)  # the key e, Enter on a feature, the refresh
            self.assertEqual(self.rows_of(reading), new)
            read.assert_called_once_with(self.repo, "f1")
            read.reset_mock()
            for state in (loop.START, {**loop.START, "screen": "n", "feature": "f1"}, {**loop.START, "screen": "e"}):
                loop._ask(reading, self.repo, state)  # no page that shows it: nothing is read
                self.assertEqual(self.rows_of(reading), new)
            read.assert_not_called()
        opened, call = loop.step({**loop.START, "screen": "f"}, "\n", [], SNAP["features"], 0)
        again, _ = loop.step({**opened, "screen": "n"}, "e", [], SNAP["features"], 0)
        for state in (opened, again):  # both ways onto the page are a state `_ask` reads for
            self.assertEqual((state["screen"], state["feature"]), ("e", "f1"))

    def test_ac_4_a_slow_reading_of_the_evidence_does_not_hold_the_keys(self):  # AC-4
        old, new = [("verify", False, "no verification run")], [("verify", True, "latest verification: pass")]
        began, go, calls = threading.Event(), threading.Event(), []

        def slow(repo, fid):
            calls.append(fid)
            began.set()
            go.wait(60)
            return new if len(calls) > 1 else old

        with mock.patch.object(actions, "evidence", side_effect=slow):
            reading = loop.Reading()
            reading.ask(self.repo, "f1")
            self.assertEqual(reading.rows(self.repo, "f1"), [])  # nothing read yet: the page says so
            self.assertTrue(began.wait(60), "the reading did not start")
            self.assertTrue(reading.busy())  # the loop has its answer while the reading still waits on `go`
            reading.ask(self.repo, "f1")  # the next refresh, and a decision, while the first reading runs
            reading.ask(self.repo, "f1")
            self.assertEqual(reading.rows(self.repo, "f1"), [])
            self.assertEqual(calls, ["f1"])  # no second reading beside the first
            go.set()
            self.assertEqual(self.rows_of(reading), new)  # what was asked meanwhile is read after it, once
            self.assertEqual(calls, ["f1", "f1"])
            self.assertEqual(self.rows_of(reading), new)
            self.assertEqual(calls, ["f1", "f1"])  # nothing asked, nothing read
            self.assertTrue(reading._thread.daemon)  # q leaves at once, a reading does not hold the process
        self.assertEqual(views.evidence("f1", [], 80)[2:], ["  The evidence is being read."])

    def test_ac_4_the_rows_of_one_feature_are_not_shown_for_another(self):  # AC-4
        with mock.patch.object(actions, "evidence", side_effect=lambda repo, fid: [("verify", True, fid)]):
            reading = loop.Reading()
            reading.ask(self.repo, "f1")
            self.assertEqual(self.rows_of(reading), [("verify", True, "f1")])
            self.assertEqual(reading.rows(self.repo, "f2"), [])
            self.assertEqual(reading.rows(self.repo / "other", "f1"), [])

    def test_ac_4_a_fault_of_the_reading_is_a_row_not_a_crash(self):  # AC-4
        with mock.patch.object(actions, "evidence", side_effect=RuntimeError("git is gone")):
            reading = loop.Reading()
            reading.ask(self.repo, "f1")
            self.assertEqual(self.rows_of(reading), [("evidence", False, "cannot be read: git is gone")])

    def test_ac_5_the_loop_reads_another_project_without_keys(self):  # AC-5
        self.feature("f1", "review", questions=(ESCALATED,))
        home = self.tmp / "home-repo"
        self.assertEqual([i["keys"] for i in loop._read(self.repo, home, loop.EMPTY, [])[1]], [""])
        self.assertEqual([i["keys"] for i in loop._read(self.repo, self.repo, loop.EMPTY, [])[1]], ["ar"])

    def test_ac_5_the_project_picked_in_the_list_is_the_one_read_next(self):  # AC-5
        first, second = self.tmp / "first", self.tmp / "second"
        screen = mock.MagicMock()
        screen.getmaxyx.return_value = (24, 80)
        screen.getch.side_effect = [ord("p"), curses.KEY_DOWN, ord("\n"), ord("q")]  # the second row, then leave
        with mock.patch.object(locale, "nl_langinfo", return_value="US-ASCII"), \
                mock.patch("aiharness.projects.known", return_value=[first, second]), \
                mock.patch.object(loop, "_read", return_value=(loop.EMPTY, [])) as read:
            self.assertEqual(loop._run(screen, curses, self.repo), 0)
        self.assertEqual([(c.args[0], c.args[1]) for c in read.call_args_list],
                         [(self.repo, self.repo), (second, self.repo)])

    def test_ac_5_the_loop_decides_only_where_the_screen_was_opened(self):  # AC-5
        call = ("decide", REVIEW, "r", "fix it")
        with mock.patch.object(actions, "decide", return_value="rework recorded") as decide:
            self.assertEqual(loop._decide(self.repo, self.repo, call), "rework recorded")
            decide.assert_called_once_with(self.repo, REVIEW, "r", "fix it")
            decide.reset_mock()
            said = loop._decide(self.tmp / "other", self.repo, call)
            decide.assert_not_called()
        self.assertEqual(said, f"not done: a decision is made in {self.repo.name}, the screen shows other")
        with mock.patch.object(actions, "decide", side_effect=feature.FeatureError("nothing to decide")):
            self.assertEqual(loop._decide(self.repo, self.repo, call), "not done: nothing to decide")

    def test_ac_2_a_page_that_cannot_be_drawn_says_so_and_keeps_the_keys(self):  # AC-2
        broken = {"name": "shop", "error": None}  # no features, no events
        for screen in "hf":
            drawn = loop.draw({**loop.START, "screen": screen}, broken, [], [], [], self.NOW, 80, 24)
            self.assertEqual((len(drawn), drawn[-1]), (24, views.BAR))
            self.assertTrue(drawn[0].startswith("this page cannot be drawn: "), drawn[0])
        fine = loop.draw(loop.START, SNAP, [ITEM], [], [], self.NOW, 80, 24)
        self.assertEqual(fine, loop.render(loop.START, SNAP, [ITEM], [], [], self.NOW, 80, 24))


CONFIRM = {"kind": "confirm", "feature": "f1", "stage": "story", "role": None, "keys": "c"}
REVIEW = {"kind": "review", "feature": "f1", "stage": "review", "role": "code-reviewer", "keys": "ar"}


class Decisions(BoardCase):

    def test_ac_4_confirm_records_the_stage_with_the_persons_yes(self):  # AC-4
        with mock.patch.object(feature, "record") as record, mock.patch.object(feature, "next_action", return_value="x"), \
             mock.patch.object(feature, "confirmed_checks", return_value=["Is it testable?", "Is it small?"]):
            said = actions.decide(self.repo, CONFIRM, "c", "")
        record.assert_called_once_with(self.repo, "f1", "story", confirm=True)
        self.assertIn("recorded story", said)
        self.assertEqual(said.splitlines()[1:], ["You confirmed 2 check(s) the judge did not approve:",
                                                 "- Is it testable?", "- Is it small?"])

    def test_ac_4_a_confirmation_the_judge_no_longer_needs_says_so(self):  # AC-4
        with mock.patch.object(feature, "record"), mock.patch.object(feature, "next_action", return_value="x"), \
             mock.patch.object(feature, "confirmed_checks", return_value=[]):
            said = actions.decide(self.repo, CONFIRM, "c", "")
        self.assertEqual(said.splitlines()[1:], ["The judge was asked again and refused no check: nothing was confirmed.",
                                                 "What it said: .harness/ledger.jsonl"])

    def test_ac_4_the_confirmed_checks_are_those_of_the_stage_as_recorded(self):  # AC-4
        self.feature("f1", "implementation", recorded=("story",))
        self.write(".harness/features/f1/confirmed/story.json", json.dumps({"Is it testable?": {"verdict": "reject"}}))
        self.assertEqual(feature.confirmed_checks(self.repo, "f1", "story"), [])  # recorded without a person's yes
        state_now = json.loads((self.repo / ".harness/features/f1/state.json").read_text())
        stages = {**state_now["stages"], "story": {"status": "recorded", "user_confirmed": True}}
        self.write(".harness/features/f1/state.json", json.dumps({**state_now, "stages": stages}))
        self.assertEqual(feature.confirmed_checks(self.repo, "f1", "story"), ["Is it testable?"])
        self.assertEqual(feature.confirmed_checks(self.repo, "f1", "review"), [])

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

    def held(self, fid: str) -> subprocess.Popen:
        """Another process that holds the feature's lock until it is killed."""
        lock = self.repo / ".harness" / "features" / fid / "state.lock"
        code = ("import fcntl, sys, time; h = open(sys.argv[1], 'a'); fcntl.flock(h, fcntl.LOCK_EX); "
                "print('held', flush=True); time.sleep(60)")
        holder = subprocess.Popen([sys.executable, "-c", code, str(lock)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline(), "held\n")
        self.addCleanup(holder.stdout.close)
        return holder

    def test_ac_4_a_feature_another_command_writes_is_not_decided(self):  # AC-4
        self.feature("f1", "review", questions=(ESCALATED,))
        self.assertIs(feature.busy(self.repo, "f1"), False)
        self.assertIs(feature.busy(self.repo, "no-such-feature"), False)  # an answer, not nothing
        with feature.locked(self.repo, "f1"):
            self.assertIs(feature.busy(self.repo, "f1"), False)  # this thread holds it: it may write
            other = []
            thread = threading.Thread(target=lambda: other.append(feature.busy(self.repo, "f1")))
            thread.start()
            thread.join()
            self.assertEqual(other, [True])  # another thread of the same process
        holder = self.held("f1")
        self.assertTrue(feature.busy(self.repo, "f1"))
        refused = "f1 is being written by another command: nothing was decided. Press the key again in a moment."
        with mock.patch.object(review, "decide") as decide, mock.patch.object(feature, "record") as record:
            started = time.monotonic()
            said = [actions.decide(self.repo, item, key, "why") for item, key in ((REVIEW, "a"), (REVIEW, "r"), (CONFIRM, "c"))]
            self.assertLess(time.monotonic() - started, 1)
            self.assertEqual(said, [refused] * 3)
            decide.assert_not_called()
            record.assert_not_called()
            self.assertEqual(loop._decide(self.repo, self.repo, ("decide", REVIEW, "r", "why")), refused)
            holder.kill()
            holder.wait()
            self.assertFalse(feature.busy(self.repo, "f1"))
            self.assertEqual(actions.decide(self.repo, REVIEW, "r", "why"), "rework recorded for code-reviewer of f1")
            decide.assert_called_once_with(self.repo, "f1", "code-reviewer", "rework", "why")

    def test_ac_4_a_fault_after_the_record_does_not_say_not_done(self):  # AC-4
        for late in ("confirmed_checks", "next_action"):
            with mock.patch.object(feature, "record") as record, mock.patch.object(feature, "next_action", return_value="x"), \
                 mock.patch.object(feature, "confirmed_checks", return_value=[]), \
                 mock.patch.object(feature, late, side_effect=ValueError("bad json")):
                said = loop._decide(self.repo, self.repo, ("decide", CONFIRM, "c", ""))
            record.assert_called_once_with(self.repo, "f1", "story", confirm=True)
            self.assertEqual(said, "recorded story. What was confirmed and what is next could not be read: bad json")
        with mock.patch.object(feature, "record", side_effect=feature.FeatureError("the judge is away")):
            self.assertEqual(loop._decide(self.repo, self.repo, ("decide", CONFIRM, "c", "")), "not done: the judge is away")

    def test_ac_4_a_fault_after_the_stage_was_saved_says_recorded(self):  # AC-4
        call = ("decide", CONFIRM, "c", "")

        def saves_then_fails(repo, fid, stage, confirm=False):  # as feature.record: the state, then the event
            self.feature(fid, "implementation", recorded=(stage,))
            raise OSError("events.jsonl: disk full")

        self.feature("f1", "story")
        with mock.patch.object(feature, "record", side_effect=saves_then_fails):
            self.assertEqual(loop._decide(self.repo, self.repo, call), "recorded story, but then: events.jsonl: disk full")
        self.feature("f1", "story")
        with mock.patch.object(feature, "record", side_effect=OSError("state.json: disk full")):  # before the save
            self.assertEqual(loop._decide(self.repo, self.repo, call), "not done: state.json: disk full")
        self.feature("f1", "implementation", recorded=("story",))  # recorded before the key, not by it
        with mock.patch.object(feature, "record", side_effect=feature.FeatureError("cannot record story")):
            self.assertEqual(loop._decide(self.repo, self.repo, call), "not done: cannot record story")

    def escalated(self) -> None:
        self.write(".harness/harness.toml", "")
        self.feature("f1", "review", recorded=("story", "implementation"), questions=(ESCALATED,))
        self.write(".harness/features/f1/review/code-reviewer.json", json.dumps({"verdict": "changes_requested"}))

    def on_disk(self) -> tuple[str, list[str], int]:
        """What `review.decide` writes: the verdict, the open questions, the lines of the ledger."""
        verdict = json.loads((self.repo / ".harness/features/f1/review/code-reviewer.json").read_text())["verdict"]
        waits = [q["id"] for q in feature.load(self.repo, "f1")["questions"] if q["status"] == "open"]
        ledger = self.repo / ".harness" / "ledger.jsonl"
        return verdict, waits, len(ledger.read_text().splitlines()) if ledger.exists() else 0

    def test_ac_4_a_fault_after_the_review_was_decided_says_recorded(self):  # AC-4
        for key, choice, verdict in (("a", "accept", "approve"), ("r", "rework", "changes_requested")):
            self.escalated()
            before = self.on_disk()[2]
            # the first sync counts the verdict, the second is the last thing it does
            with mock.patch.object(review, "_sync", side_effect=[None, OSError("git is gone")]):
                said = loop._decide(self.repo, self.repo, ("decide", REVIEW, key, "why"))
            self.assertEqual(said, f"{choice} recorded for code-reviewer of f1, but then: git is gone")
            self.assertEqual(self.on_disk(), (verdict, [], before + 1))

    def test_ac_4_a_fault_in_the_middle_of_a_review_decision_says_to_check(self):  # AC-4
        check = "may have been recorded for code-reviewer of f1, but then: disk full\ncheck: ahk review status f1"
        for key, choice, verdict in (("a", "accept", "approve"), ("r", "rework", "changes_requested")):
            self.escalated()
            before = self.on_disk()[2]
            with mock.patch.object(feature, "resolve", side_effect=OSError("disk full")):  # verdict and ledger are written
                said = loop._decide(self.repo, self.repo, ("decide", REVIEW, key, "why"))
            self.assertEqual(said, f"{choice} {check}")
            self.assertEqual(self.on_disk(), (verdict, ["Q1"], before + 1))
        self.escalated()
        with mock.patch.object(review.ledger, "record", side_effect=OSError("disk full")):  # the verdict is written
            said = loop._decide(self.repo, self.repo, ("decide", REVIEW, "a", "why"))
        self.assertEqual((said, self.on_disk()[:2]), (f"accept {check}", ("approve", ["Q1"])))

    def test_ac_4_a_review_decision_whose_outcome_cannot_be_read_says_to_check(self):  # AC-4
        self.escalated()
        unread = [actions._decided(self.repo, "f1", "code-reviewer"), None]  # readable before, not after
        with mock.patch.object(actions, "_decided", side_effect=unread), \
                mock.patch.object(review.ledger, "record", side_effect=OSError("disk full")):
            said = loop._decide(self.repo, self.repo, ("decide", REVIEW, "r", "why"))
        self.assertEqual(said, "rework may have been recorded for code-reviewer of f1, but then: disk full\n"
                               "check: ahk review status f1")

    def test_ac_4_a_decision_another_terminal_made_first_is_not_named_as_this_one(self):  # AC-4
        self.escalated()
        real, other = feature.locked, [("accept", "decided in the other terminal")]

        def other_first(repo, fid):  # the lock goes to the other terminal, which closes the question, then to us
            if other:
                review.decide(repo, fid, "code-reviewer", *other.pop())
            return real(repo, fid)

        before = self.on_disk()[2]
        with mock.patch.object(feature, "locked", side_effect=other_first):
            said = loop._decide(self.repo, self.repo, ("decide", REVIEW, "r", "why"))
        self.assertEqual(said, "not done: nothing to decide: code-reviewer says 'approve'")  # no rework was recorded
        self.assertEqual(self.on_disk(), ("approve", [], before + 1))

    def test_ac_4_a_review_decision_that_wrote_nothing_says_not_done(self):  # AC-4
        self.escalated()
        before = self.on_disk()
        with mock.patch.object(review.ledger, "record", side_effect=OSError("disk full")):  # rework writes it first
            said = loop._decide(self.repo, self.repo, ("decide", REVIEW, "r", "why"))
        self.assertEqual((said, self.on_disk()), ("not done: disk full", before))
        self.write(".harness/features/f1/review/code-reviewer.json", json.dumps({"verdict": "blocked"}))
        said = loop._decide(self.repo, self.repo, ("decide", REVIEW, "r", "why"))
        self.assertEqual(said, "not done: nothing to send back: code-reviewer says 'blocked'")
        self.assertEqual(loop._decide(self.repo, self.repo, ("decide", REVIEW, "a", "why")),
                         "not done: nothing to send back: code-reviewer says 'blocked'")
        (self.repo / ".harness/features/f1/review/code-reviewer.json").unlink()
        self.assertTrue(loop._decide(self.repo, self.repo, ("decide", REVIEW, "a", "why")).startswith("not done: no verdict"))

    def test_ac_4_a_review_decision_that_could_not_count_the_verdict_says_not_done(self):  # AC-4
        for name in ("_sync", "worktree_digest"):  # the first thing `review.decide` does, and what that needs
            self.escalated()
            before = self.on_disk()
            with mock.patch.object(review, name, side_effect=OSError("git is gone")):
                said = loop._decide(self.repo, self.repo, ("decide", REVIEW, "a", "why"))
            self.assertEqual((said, self.on_disk()), ("not done: git is gone", before))

    def test_ac_4_a_round_counted_on_the_way_to_a_decision_that_failed_is_not_a_decision(self):  # AC-4
        self.write(".harness/harness.toml", "")
        self.feature("f1", "review", recorded=("story", "implementation"))  # the item is old: its question is closed
        for line in (3, 4):  # the second round is written and not yet counted
            self.write(".harness/features/f1/review/code-reviewer.json", json.dumps(
                {"verdict": "changes_requested", "findings": [{"severity": "major", "file": "a.py", "line": line}]}))
            if line == 3:
                review.sync(self.repo, "f1")
        before = self.on_disk()
        with mock.patch.object(review.ledger, "record", side_effect=OSError("disk full")):
            said = loop._decide(self.repo, self.repo, ("decide", REVIEW, "r", "why"))
        self.assertEqual(said, "not done: disk full")
        verdict, waits, lines = self.on_disk()
        self.assertEqual((verdict, len(waits), lines), ("changes_requested", 1, before[2]))  # only the round's question

    def test_ac_4_accept_wants_the_feature_id_the_others_a_y(self):  # AC-4
        self.assertEqual(actions.confirm_word(REVIEW, "a"), "f1")
        self.assertEqual(actions.confirm_word(REVIEW, "r"), "y")
        self.assertEqual(actions.confirm_word(CONFIRM, "c"), "y")

    def test_ac_4_a_feature_is_not_busy_where_locks_do_not_work(self):  # AC-4
        self.feature("f1", "review")
        with mock.patch.object(feature.fcntl, "flock", side_effect=OSError("no locks on this mount")):
            self.assertIs(feature.busy(self.repo, "f1"), False)  # `locked` goes on unserialized there, so may a decision
        with mock.patch.object(feature.fcntl, "flock", side_effect=BlockingIOError()):
            self.assertIs(feature.busy(self.repo, "f1"), True)

    def test_ac_4_the_gates_record_a_round_unless_told_to_only_read(self):  # AC-4
        self.feature("f1", "review")
        for ask in (claims.verdicts, review.status, checks.reviewers_approve):
            with mock.patch.object(review, "sync") as sync:
                ask(self.repo, "f1")
                sync.assert_called_with(self.repo, "f1")  # the default is the gate's: `ahk claims`, `ahk review status`
                sync.reset_mock()
                ask(self.repo, "f1", record=False)
                sync.assert_not_called()

    def test_ac_4_evidence_names_each_proof_and_never_raises(self):  # AC-4
        self.feature("f1", "review")
        rows = actions.evidence(self.repo, "f1")
        self.assertEqual([name for name, _, _ in rows], ["RED → GREEN", "review", "verify", "mutation", "AC tests"])
        self.assertTrue(all(isinstance(ok, bool) and isinstance(why, str) for _, ok, why in rows))


class Proof(BoardCase):
    """The evidence rows against a feature the harness made, with a change of its own."""

    def setUp(self):
        super().setUp()
        self.write(".harness/harness.toml", 'version = 1\n[verify]\nsuites = ["unit"]\n[verify.commands]\nunit = "true"\n')
        self.write("README.md", "# service\n")
        self.commit_all("base")
        feature.init_feature(self.repo, "F1")
        self.fdir = feature.feature_dir(self.repo, "F1")
        self.write("src/app.py", "def refund(amount, fee):\n    if amount < fee:\n        return 0\n    return amount - fee\n")

    def row(self, name: str) -> tuple[bool, str]:
        return dict((n, (ok, why)) for n, ok, why in actions.evidence(self.repo, "F1"))[name]

    def gate(self, name: str) -> tuple[bool, str]:
        return checks.run(name, {"repo": self.repo, "feature_dir": self.fdir})

    def test_ac_4_the_verify_row_says_what_the_gate_says(self):  # AC-4
        self.assertEqual(self.row("verify"), (False, "no verification run; use: ahk verify <id>"))
        verify.run(self.repo, "F1")
        self.assertEqual(self.row("verify"), (True, "latest verification: pass"))
        [result] = list((self.fdir / "verify").glob("*/result.json"))
        signed = json.loads(result.read_text())
        partial = evidence.sign({**{k: v for k, v in signed.items() if k != "mac"}, "partial": True})
        result.write_text(json.dumps(partial))
        self.assertEqual(self.row("verify"), (False, "latest verification ran only some suites; run the full gate: "
                                                     "ahk verify <id>"))
        result.write_text(json.dumps(signed))
        newer = result.parent.parent / "9999" / "result.json"  # a newer run nobody signed hides the older pass
        newer.parent.mkdir()
        newer.write_text(json.dumps({"outcome": "pass"}))
        self.assertFalse(self.row("verify")[0])
        self.assertIn("not signed", self.row("verify")[1])
        newer.unlink()
        self.write("src/app.py", "def refund(amount, fee):\n    return amount - fee\n")
        self.assertEqual(self.row("verify"), (False, "code changed since the latest verification; run it again"))
        self.assertEqual(self.row("verify"), self.gate("verification_passed"))


    def verdict(self, role: str, data: dict) -> None:
        self.write(f".harness/features/F1/review/{role}.json", json.dumps(data))

    def files(self) -> dict:
        return {str(p): p.read_bytes() for p in sorted(self.repo.rglob("*")) if p.is_file() and ".git/" not in str(p)}

    def test_ac_4_a_review_is_proved_only_when_every_required_reviewer_approves(self):  # AC-4
        quote = {"file": "src/app.py", "line": 2, "quote": "if amount < fee:"}
        self.verdict("code-reviewer", {"verdict": "approve", "findings": [], "evidence": [quote]})
        need = [{"role": "code-reviewer", "why": "always"}, {"role": "security-reviewer", "why": "auth"}]
        with mock.patch.object(review, "required", return_value=need):
            self.assertEqual(self.row("review"), (False, "missing verdicts: security-reviewer (auth) — run them "
                                                         "(ahk review status)" + actions.READ_ONLY))
        with mock.patch.object(review, "required", return_value=need[:1]):
            self.assertEqual(self.row("review"), (True, "1 required reviewers approve" + actions.READ_ONLY))

    def test_ac_4_the_review_row_refuses_what_the_gate_refuses_and_writes_nothing(self):  # AC-4
        self.verdict("code-reviewer", {"verdict": "approve", "findings": [],
                                       "evidence": [{"file": "README.md", "line": 1, "quote": "# service"}]})
        self.verdict("security-reviewer", {"verdict": "changes_requested", "findings": []})
        before = self.files()
        ok, why = self.row("review")
        self.assertEqual(self.files(), before)  # drawing a screen records no round and no event
        self.assertFalse(ok)
        self.assertIn("not approved: security-reviewer", why)  # a reviewer nobody required, who says no
        self.assertIn("unverified verdicts", why)
        self.assertIn("quotes README.md, which this feature did not change", why)
        self.assertTrue(why.endswith(actions.READ_ONLY))
        self.assertIn("ahk review status", actions.READ_ONLY)
        gate = self.gate("all_active_reviewers_approve")  # the gate itself, which records the round
        self.assertEqual((ok, why), (gate[0], gate[1] + actions.READ_ONLY))
        self.assertNotEqual(self.files(), before)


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

    def test_ac_4_a_detail_opens_at_its_top_every_time(self):  # AC-4
        state, _ = self.play(["n", "\n"])
        self.assertEqual((state["mode"], state["scroll"]), ("detail", 0))
        state, _ = self.play(["DOWN", "DOWN", "ESC", "\n"], state)
        self.assertEqual((state["mode"], state["scroll"]), ("detail", 0))

    def test_ac_4_a_y_does_not_accept(self):  # AC-4
        state, calls = self.play(["n", "\n", "a"] + self.typed("why") + ["\n", "y", "\n"])  # an escalated review of f1
        self.assertEqual(calls, [])
        with mock.patch("aiharness.review.decide") as decide:
            for _, item, key, reason in calls:
                actions.decide(KIT, item, key, reason)
        decide.assert_not_called()
        self.assertEqual((state["mode"], state["message"]), ("browse", "cancelled: nothing was decided"))
        drawn = loop.render(state, SNAP, self.ITEMS, [], [], "2026-12-31T10:00:00+00:00", 80, 24)
        self.assertIn("cancelled: nothing was decided", drawn)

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


class Command(BoardCase):

    def utf8(self) -> str:
        """A UTF-8 locale this machine has: the screen writes its letters by the locale, the tests read UTF-8."""
        before = locale.setlocale(locale.LC_CTYPE)
        try:
            for name in ("C.UTF-8", "en_US.UTF-8"):
                try:
                    locale.setlocale(locale.LC_CTYPE, name)
                    return name
                except locale.Error:
                    continue
        finally:
            locale.setlocale(locale.LC_CTYPE, before)
        self.fail("this machine has neither C.UTF-8 nor en_US.UTF-8: the terminal tests cannot run, and that is no pass")

    def ahk_board(self, **kw) -> subprocess.Popen:
        """The command, in a terminal and a locale the test names: the caller's own (LC_ALL=C) decide nothing."""
        env = {k: v for k, v in os.environ.items() if k != "LANG" and not k.startswith("LC_")}
        return subprocess.Popen([sys.executable, "-m", "aiharness", "board"], cwd=self.repo,
                                env={**env, "PYTHONPATH": str(KIT), "TERM": "xterm", "LC_ALL": self.utf8()}, **kw)

    def test_ac_1_without_a_terminal_it_says_why_and_leaves_with_2(self):  # AC-1
        self.write(".harness/harness.toml", "")
        proc = self.ahk_board(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            said, _ = proc.communicate(timeout=20)
        finally:
            proc.kill()
        self.assertEqual(proc.returncode, 2)
        for part in ("needs a terminal", "ahk status", "ahk review decide"):
            self.assertIn(part, said)

    def test_ac_1_one_end_that_is_no_terminal_is_enough_to_leave_with_2(self):  # AC-1
        for stdin, stdout in ((True, False), (False, True)):
            with mock.patch.object(sys.stdin, "isatty", return_value=stdin), redirect_stdout(io.StringIO()) as said, \
                    mock.patch.object(said, "isatty", return_value=stdout), \
                    mock.patch.object(curses, "wrapper") as opened:  # `said` is sys.stdout here: its answer counts
                self.assertEqual(loop.main(self.repo), 2)
            opened.assert_not_called()
            self.assertIn("needs a terminal", said.getvalue())

    def test_ac_4_keys_are_read_as_bytes_where_the_terminal_does_not_speak_utf_8(self):  # AC-4
        self.write(".harness/harness.toml", "")
        screen = mock.MagicMock()  # it has get_wch, as every curses window has
        screen.getmaxyx.return_value = (24, 80)
        screen.getch.side_effect = [ord("q")]  # one key: a loop that does not end on it fails, it does not spin
        screen.get_wch.side_effect = AssertionError("a wide character was asked for in an ASCII terminal")
        with mock.patch.object(locale, "nl_langinfo", return_value="US-ASCII"):
            self.assertEqual(loop._run(screen, curses, self.repo), 0)
        screen.getch.assert_called_once_with()

    def test_ac_2_the_page_shows_the_question_being_asked(self):  # AC-2
        state = {**loop.START, "screen": "n", "mode": "confirm", "key": "a", "reason": "about another change",
                 "item": ITEM}
        text = "\n".join(loop.render(state, SNAP, [], [], [], "2026-12-31T10:00:00+00:00", 80, 24))  # no list: the item
        for part in ("accept", "code-reviewer", "f1", "about another change", "Type f1 and Enter"):
            self.assertIn(part, text)
        asked = loop.render({**state, "mode": "reason", "text": "bec"}, SNAP, [], [], [], "", 80, 24)
        self.assertIn("> bec", asked)
        opened = loop.render({**state, "mode": "detail", "key": ""}, SNAP, [], [], [], "", 80, 24)
        self.assertIn("finding one", "\n".join(opened))
        long = {**state, "mode": "detail", "item": {**ITEM, "detail": [f"finding {n}" for n in range(60)]}}
        self.assertIn("a accept  r send back  Esc back", loop.render(long, SNAP, [], [], [], "", 80, 24))
        for lines in (text.splitlines(), asked, opened, loop.render(loop.START, SNAP, [ITEM], [], [], "", 80, 24)):
            self.assertEqual(len(lines), 24)
            self.assertLessEqual(max(len(line) for line in lines), 80)
        small = loop.render(loop.START, SNAP, [], [], [], "2026-12-31T10:00:00+00:00", 60, 20)
        self.assertEqual(small, ["ahk board needs 80x24, this terminal is 60x20"])

    def test_ac_4_what_the_terminal_sends_is_named_as_the_step_names_it(self):  # AC-4
        sent = (("\n", "\n"), (13, "\n"), (curses.KEY_ENTER, "\n"), ("\x1b", "ESC"), (27, "ESC"), (127, "BS"),
                (curses.KEY_BACKSPACE, "BS"), (curses.KEY_UP, "UP"), (curses.KEY_DOWN, "DOWN"), ("a", "a"), (97, "a"),
                ("ý", "ý"), (195, ""), (curses.KEY_RESIZE, ""), ("\x07", ""), (-1, ""))
        for got, key in sent:
            self.assertEqual(loop._key(got, curses), key, got)

    def test_ac_7_in_a_terminal_it_draws_the_overview_and_leaves_on_q(self):  # AC-7
        seen, code = self.in_a_terminal(100, 30, [b"q"])
        self.assertIn(b"overview", seen)
        self.assertIn(" · overview".encode(), seen)  # the page's title: the bar of keys holds the word on every page
        self.assertEqual(code, 0)

    def test_ac_7_every_screen_draws_in_the_smallest_terminal(self):  # AC-7
        keys = [b"n", b"\n", b"\x1b", b"f", b"\x1bOB", b"\n"]  # the evidence is read beside the keys: its rows
        seen, code = self.in_a_terminal(80, 24, keys, b"AC tests", [b"?", b"p", b"h", b"q"])  # come with no key pressed
        for part in (b"overview", b"What needs you", b"Features by stage", b"evidence", b"Keys", b"Projects"):
            self.assertIn(part, seen)
        for title in (" · overview", "Last 7 days", "f1 · evidence", "AC tests", "Projects (to look, not to decide)"):
            self.assertIn(title.encode(), seen)  # text that only its page has, not the bar of keys
        self.assertNotIn(b"needs 80x24", seen)
        self.assertEqual(code, 0)

    def in_a_terminal(self, columns: int, rows: int, keys: list[bytes], shown: bytes = b"",
                      later: tuple | list = ()) -> tuple[bytes, int | None]:
        """What `ahk board` wrote to a pseudo-terminal of that size, and its exit code: `keys` go in once the
        overview stands, `later` once it wrote `shown` after them."""
        self.write(".harness/harness.toml", "")
        self.feature("f1", "review", recorded=("story", "implementation"))
        master, slave = pty.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
            proc = self.ahk_board(stdin=slave, stdout=slave, stderr=slave)
        finally:
            os.close(slave)
        try:
            seen = self.read_until(master, lambda seen: b"overview" in seen)
            if b"overview" in seen:
                os.write(master, b"".join(keys))
            if later:
                seen += self.read_until(master, lambda new: shown in new)
                os.write(master, b"".join(later))
            seen += self.read_until(master, lambda new: proc.poll() is not None)
            seen += self.read_until(master, lambda new: False, seconds=0.5)  # what it wrote last, still in the terminal
            try:  # Linux says the terminal is closed a moment before the command has left: its code is waited for
                return seen, proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                return seen, None
        finally:
            proc.kill()
            proc.wait()
            os.close(master)

    def read_until(self, master: int, done, seconds: float = 20) -> bytes:
        """What the command wrote, read until `done(seen)` or the time is up. It is read all along: a command
        whose last lines nobody reads cannot close its terminal, and so cannot leave."""
        seen, until = b"", time.time() + seconds
        while not done(seen) and time.time() < until:
            if select.select([master], [], [], 0.1)[0]:
                try:
                    seen += os.read(master, 65536)
                except OSError:  # Linux says so when the command has closed its side
                    break
        return seen


if __name__ == "__main__":
    unittest.main()
