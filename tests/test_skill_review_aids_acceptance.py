"""Acceptance tests for skill-review-aids: guidance the skills, agents and the engineer template were silent on,
a readiness mode for the code reviewer, and tool timings with a support summary that holds no content."""
import io
import json
import os
import re
import unittest
from contextlib import redirect_stdout

from helpers import KIT
from test_monitor import MonitorCase, _assistant
from aiharness import cli, feature, monitor, usage


def text(rel):
    return (KIT / rel).read_text(encoding="utf-8")


def section(rel, heading):
    """The text from a line starting with `heading` up to the next heading of the same level."""
    body = text(rel)
    start = body.index("\n" + heading)
    level = heading.split(" ")[0]
    end = body.find("\n" + level + " ", start + 1)
    return body[start:end if end != -1 else len(body)]


def paragraphs(rel):
    return re.split(r"\n\s*\n", text(rel))


def one_holds(chunks, *words):
    return any(all(w in c for w in words) for c in chunks)


SDD = "plugin/skills/sdd-harness/SKILL.md"
INTAKE = "plugin/skills/intake/SKILL.md"
BRAINSTORM = "plugin/skills/brainstorm/SKILL.md"
HARVEST = "plugin/skills/knowledge-harvest/SKILL.md"
ARCHITECT = "plugin/agents/architect.md"
REVIEWER = "plugin/agents/code-reviewer.md"
SECURITY = "plugin/agents/security-reviewer.md"
ENGINEER = "core/templates/agents/layer-engineer.md.tmpl"


class GuidanceTest(unittest.TestCase):
    def test_ac_1_the_orchestrator_names_what_makes_a_change_standard(self):  # AC-1
        self.assertTrue(one_holds(paragraphs(SDD), "--size small", "endpoint", "event", "schema", "migration",
                                  "dependency", "personal data", "authentication", "money"))

    def test_ac_2_intake_marks_added_lines_and_checks_them_before_recording(self):  # AC-2
        steps = re.split(r"\n(?=\d+\. )", text(INTAKE))
        check = next((i for i, s in enumerate(steps)
                      if all(w in s for w in ("(added)", "assumption", "without a source"))), None)
        record = next(i for i, s in enumerate(steps) if "`ahk record <ID> --stage" in s)
        self.assertIsNotNone(check)
        self.assertLess(check, record)

    def test_ac_3_brainstorm_asks_for_the_confirmation_on_its_own(self):  # AC-3
        confirm = section(BRAINSTORM, "## 4. Confirm")
        self.assertIn("question of its own", confirm)
        self.assertIn("is not a confirmation", confirm)

    def test_ac_4_the_architect_orders_the_changes_as_steps(self):  # AC-4
        step = next(s for s in re.split(r"\n(?=\d+\. )", text(ARCHITECT)) if "**technical-solution:**" in s)
        for words in ("one behaviour", "suites green", "add, switch, remove"):
            self.assertIn(words, step)

    def test_ac_5_the_suites_run_before_the_first_failing_test(self):  # AC-5
        implementation = section(SDD, "## 3.")
        self.assertIn("red before the change", implementation)
        self.assertLess(implementation.index("red before the change"), implementation.index("RED"))

    def test_ac_6_a_finding_is_not_cleared_by_an_agents_own_line(self):  # AC-6
        sentences = re.split(r"(?<=[.:])\s+", text(REVIEWER))
        self.assertTrue(one_holds(sentences, "finding", "(added)", "assumption"))
        review = section(SDD, "## 4.")
        self.assertIn("only the owner can settle", review)
        self.assertIn("ahk question add", review)

    def test_ac_7_intake_and_brainstorm_list_the_interfaces_with_their_contracts(self):  # AC-7
        for rel in (INTAKE, BRAINSTORM):
            with self.subTest(rel):
                self.assertTrue(one_holds(paragraphs(rel) + re.split(r"\n(?=\s*- )", text(rel)),
                                          "interface", "contract", "never an assumed endpoint or field"))

    def test_ac_8_the_security_reviewer_names_the_four_checks(self):  # AC-8
        for words in ("session rotation", "idempotency", "fail closed", "single-use"):
            self.assertIn(words, text(SECURITY))

    def test_ac_9_the_harvest_says_how_a_promoted_experience_is_worded(self):  # AC-9
        self.assertTrue(one_holds(re.split(r"\n(?=\s*- \*\*)", text(HARVEST)),
                                  "[experience]", "unrelated feature", "no feature id", "sharpen"))

    def test_ac_10_an_engineer_reports_a_block_with_options(self):  # AC-10
        for rel in (ENGINEER, ".claude/agents/code-engineer.md"):
            with self.subTest(rel):
                self.assertTrue(one_holds(re.split(r"\n(?=\d+\. )", text(rel)), "two to four options",
                                          "your pick first"))

    def test_ac_11_the_code_reviewer_has_a_readiness_mode(self):  # AC-11
        mode = section(REVIEWER, "## Readiness mode")
        for words in ("before any code exists", "Verdict: READY", "no verdict file"):
            self.assertIn(words, mode)
        self.assertIn("mode: readiness", text(SDD))


def _call(cwd, at, mid, tool_id, name, tool_input):
    line = json.loads(_assistant(cwd, at, mid))
    line["message"]["content"] = [{"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}]
    return json.dumps(line)


def _result(cwd, at, tool_id, error=False, content="ok"):
    return json.dumps({"type": "user", "cwd": str(cwd), "timestamp": at, "sessionId": "s1",
                       "message": {"role": "user", "content": [
                           {"type": "tool_result", "tool_use_id": tool_id, "is_error": error, "content": content}]}})


# model ids a person chose, or that no provider publishes: summed as `other`
REFUSED = ["claude-acme-prod", "us.acme.claude-opus-5-5", "acme.anthropic.claude-opus-5-5", "jo.anthropic.claude-2",
           "claude-12345678901234567890", "claude-opus-0412-345-678-901-234-567", "claude-opus-\u0665",
           "claude-opus-5@acme", "claude-opus-5-v1:x", "claude-opus-5\n"]


class ToolUsageTest(MonitorCase):
    def setUp(self):
        super().setUp()
        prompt = json.dumps({"type": "user", "cwd": str(self.repo), "timestamp": "2026-12-02T09:59:00Z",
                             "sessionId": "s1", "message": {"role": "user", "content": "TOP-SECRET-PROMPT"}})
        self.transcript("repo", [
            prompt,
            _call(self.repo, "2026-12-02T10:00:00Z", "m1", "t1", "Bash", {"command": "cat /private/customer.csv"}),
            _result(self.repo, "2026-12-02T10:00:02Z", "t1", content="name,phone"),
            _call(self.repo, "2026-12-02T10:01:00Z", "m2", "t2", "Bash", {"command": "false"}),
            _result(self.repo, "2026-12-02T10:01:01Z", "t2", error=True, content="exit 1"),
            _call(self.repo, "2026-12-02T10:02:00.000Z", "m3", "t3", "Read", {"file_path": "/private/customer.csv"}),
            _result(self.repo, "2026-12-02T10:02:00.500Z", "t3"),
            _call(self.repo, "2026-12-02T10:03:00Z", "m4", "t4", "Read", {"file_path": "x"}),   # never answered
        ])

    def test_ac_12_calls_failures_and_time_are_counted_per_tool(self):  # AC-12
        tools = usage.aggregate(usage.collect(self.claude))["tools"]
        self.assertEqual(tools["Bash"], {"calls": 2, "errors": 1, "ms": 3000})
        self.assertEqual(tools["Read"], {"calls": 2, "errors": 0, "ms": 500})   # the open call counts, without time

    def test_ac_12_a_result_without_its_call_and_odd_blocks_count_nothing(self):  # AC-12
        self.transcript("odd", [_result(self.repo, "2026-12-02T10:00:02Z", "unknown"),
                                json.dumps({"type": "user", "message": {"content": [{"type": "tool_result"}, 7]}}),
                                _call(self.repo, "not a time", "m9", "t9", "Grep", {}),
                                _result(self.repo, "2026-12-02T10:00:02Z", "t9")])
        tools = usage.aggregate(usage.collect(self.claude / "odd"))["tools"]
        self.assertEqual(tools, {"Grep": {"calls": 1, "errors": 0, "ms": 0}})

    def test_ac_12_a_broken_clock_and_a_repeated_call_add_nothing(self):  # AC-12
        call = _call(self.repo, "2026-12-02T10:00:00Z", "m1", "t1", "Bash", {})
        self.transcript("clock", [call, _result(self.repo, "2026-12-02T10:00:02Z", "t1"), call,
                                  _result(self.repo, "2026-12-02T10:00:09Z", "t1"),
                                  _call(self.repo, "2026-12-02T10:00:00Z", "m2", "t2", "Edit", {}),
                                  _result(self.repo, "9999-12-31T23:59:59-12:00", "t2")])
        tools = usage.aggregate(usage.collect(self.claude / "clock"))["tools"]
        self.assertEqual(tools, {"Bash": {"calls": 1, "errors": 0, "ms": 2000},
                                 "Edit": {"calls": 1, "errors": 0, "ms": 0}})

    def test_ac_12_a_row_with_odd_tools_counts_nothing(self):  # AC-12
        rows = usage.collect(self.claude)
        for odd in ("Bash", ["Bash"], None, {"Bash": "many"}):
            with self.subTest(odd):
                tools = usage.aggregate([{**rows[0], "tools": odd}])["tools"]
                self.assertEqual(tools, {"Bash": {"calls": 0, "errors": 0, "ms": 0}} if isinstance(odd, dict) else {})

    def test_ac_12_a_name_the_transcript_chose_is_not_printed(self):  # AC-12
        named = json.loads(_assistant(self.repo, "2026-12-02T11:00:00Z", "m7", model="acme-prod-deployment"))
        self.transcript("names", [
            json.dumps(named),
            _call(self.repo, "2026-12-02T11:01:00Z", "m8", "n1", "/private/customer.csv", {}),
            _call(self.repo, "2026-12-02T11:02:00Z", "m9", "n2", "mcp__payroll-internal__list", {}),
            _result(self.repo, "2026-12-02T11:02:01Z", "n2", error=True)])
        summary = monitor.support(self.repo)
        printed = json.dumps(summary)
        for secret in ("customer.csv", "payroll", "acme"):
            self.assertNotIn(secret, printed)
        self.assertEqual(summary["tools"]["mcp"], {"calls": 1, "errors": 1, "ms": 1000})
        self.assertEqual(summary["tools"]["other"], {"calls": 1, "errors": 0, "ms": 0})
        self.assertEqual(summary["tokens"]["models"]["other"]["output"], 100)
        self.assertEqual(summary["tokens"]["models"]["claude-opus-5-5"]["output"], 600)

    def test_ac_12_a_gateway_alias_and_an_edited_state_are_not_printed(self):  # AC-12
        self.transcript("alias", [_assistant(self.repo, "2026-12-02T12:00:00Z", "m10", model="claude-acme-prod"),
                                  _assistant(self.repo, "2026-12-02T12:00:01Z", "m11", model="claude-3-5-sonnet-20241022")])
        feature.init_feature(self.repo, "F1")
        state = self.repo / ".harness/features/F1/state.json"
        edited = json.loads(state.read_text())
        edited.update(stage="SECRET-STAGE /etc/passwd", size=["x"], id={"a": 1})
        state.write_text(json.dumps(edited))
        self.write(".harness/features/Refund for Mr Smith/state.json", "not json")
        summary = monitor.support(self.repo)
        printed = json.dumps(summary)
        for secret in ("acme", "SECRET-STAGE", "passwd", "Smith"):
            self.assertNotIn(secret, printed)
        self.assertIn("claude-3-5-sonnet-20241022", summary["tokens"]["models"])
        self.assertEqual([(f["id"], f["stage"], f["size"]) for f in summary["features"]], [(None, None, None)] * 2)

    def test_ac_12_a_feature_row_keeps_only_what_the_harness_writes(self):  # AC-12
        row = monitor._support_row({"id": "F1", "stage": "story", "size": "small", "done": True, "total": "3",
                                    "open_questions": 2, "verify": ["x"], "title": "Refund", "error": "boom"})
        self.assertEqual(row, {"id": "F1", "stage": "story", "size": "small", "done": 0, "total": 0,
                               "open_questions": 2, "verify": None})
        self.assertEqual(monitor._support_row({"verify": "pass", "stage": "kiểm thử"}),
                         {"id": None, "stage": None, "size": None, "done": 0, "total": 0, "open_questions": 0,
                          "verify": "pass"})

    def test_ac_12_published_model_ids_of_every_shape_are_printed(self):  # AC-12
        ids = ["claude-opus-5-5", "claude-3-5-sonnet-20241022", "claude-opus-4-5@20251101", "claude-2.1",
               "us.anthropic.claude-3-5-sonnet-20241022-v2:0", "anthropic.claude-haiku-4-5-v1:0", "claude-instant-1.2",
               "global.anthropic.claude-opus-4-5-20251101-v1:0", "claude-opus"]
        self.transcript("shapes", [_assistant(self.repo, "2026-12-02T12:00:00Z", f"s{n}", model=m)
                                   for n, m in enumerate(ids + REFUSED)])
        models = monitor.support(self.repo)["tokens"]["models"]
        self.assertEqual(sorted(models), sorted(ids + ["other"]))
        self.assertEqual(models["other"]["output"], 100 * len(REFUSED))

    def test_ac_12_a_timestamp_outside_the_calendar_counts_without_a_day(self):  # AC-12
        self.transcript("year1", [_assistant(self.repo, "0001-01-01T00:00:00+14:00", "y1"),
                                  _assistant(self.repo, "9999-12-31T23:59:59-12:00", "y2")])
        agg = usage.aggregate(usage.collect(self.claude / "year1"))
        self.assertEqual((agg["messages"], agg["days"]), (2, {}))

    def test_ac_12_the_cli_still_writes_the_snapshot(self):  # AC-12
        out = self.tmp / "page.html"
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        with redirect_stdout(io.StringIO()) as printed:
            self.assertEqual(cli.main(["monitor", "--html", str(out)]), 0)
        self.assertIn("<html", out.read_text())
        self.assertIn("written", printed.getvalue())

    def test_ac_12_the_support_summary_holds_numbers_and_stages_but_no_content(self):  # AC-12
        feature.init_feature(self.repo, "F1", title="Refund the TOP-SECRET-PROMPT carrier")
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["monitor", "--support"])
        self.assertEqual(code, 0)
        printed = out.getvalue()
        summary = json.loads(printed)
        self.assertEqual(summary["tools"]["Bash"], {"calls": 2, "errors": 1, "ms": 3000})
        self.assertEqual(summary["tokens"]["messages"], 4)
        self.assertEqual([(f["id"], f["stage"]) for f in summary["features"]], [("F1", "story")])
        for secret in ("TOP-SECRET-PROMPT", "customer.csv", str(self.repo), str(self.tmp), "name,phone"):
            self.assertNotIn(secret, printed)


if __name__ == "__main__":
    unittest.main()
