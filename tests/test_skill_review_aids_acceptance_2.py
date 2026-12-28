"""Acceptance tests for skill-review-aids, AC-13 to AC-18: the skill gaps left after the first twelve."""
import re
import unittest

from test_skill_review_aids_acceptance import (ARCHITECT, BRAINSTORM, ENGINEER, INTAKE, REVIEWER, SDD, one_holds,
                                               section, text)


class SkillReviewAidsAcceptance2(unittest.TestCase):
    def test_ac_13_the_orchestrator_lists_the_stops(self):  # AC-13
        stops = section(SDD, "## When to stop")
        for words in ("is not a stop", "`blocked`", "exit code 3", "two rounds", "gated action",
                      "red before the change", "merge"):
            self.assertIn(words, stops)

    def test_ac_14_the_later_stages_questions_are_asked_now(self):  # AC-14
        for rel in (BRAINSTORM, INTAKE):
            with self.subTest(rel):
                self.assertTrue(one_holds(re.split(r"(?<=[.:])\s+", text(rel)), "each later stage", "ask it now"))

    def test_ac_15_the_architect_marks_risky_steps(self):  # AC-15
        step = next(s for s in re.split(r"\n(?=\d+\. )", text(ARCHITECT)) if "**technical-solution:**" in s)
        for words in ("`Risk:", "migration", "data deletion", "authentication", "payments", "infrastructure", "CI"):
            self.assertIn(words, step)

    def test_ac_16_an_engineer_handles_code_written_first_and_mock_only_tests(self):  # AC-16
        for rel in (ENGINEER, ".claude/agents/code-engineer.md"):
            with self.subTest(rel):
                for words in ("written before its test", "only that a mock was called"):
                    self.assertIn(words, text(rel))

    def test_ac_17_the_code_reviewer_flags_leftovers_and_caps_minor_findings(self):  # AC-17
        check = text(REVIEWER)[:text(REVIEWER).index("## Readiness mode")]
        for words in ("commented-out", "shim", "at most five minor"):
            self.assertIn(words, check)

    def test_ac_18_the_orchestrator_has_the_post_release_check(self):  # AC-18
        release = section(SDD, "## 5.")
        for words in ("post-release check", "pass condition", "only on their word"):
            self.assertIn(words, release)


if __name__ == "__main__":
    unittest.main()
