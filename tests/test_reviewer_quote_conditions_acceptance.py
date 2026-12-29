"""Acceptance tests for reviewer-quote-conditions: every reviewer that writes evidence is told the two conditions
the evidence check (`aiharness/claims.py`) puts on a quote."""
import unittest
from pathlib import Path

from helpers import TempRepoCase
from aiharness import init

KIT = Path(__file__).resolve().parent.parent


def _text(path: Path) -> str:
    return " ".join(path.read_text().split())


class ReviewerQuoteConditionsAcceptance(TempRepoCase):

    def test_ac_1_each_plugin_reviewer_states_both_conditions_of_a_quote(self):  # AC-1
        for role in ("code-reviewer", "architecture-reviewer", "security-reviewer"):
            reviewer = _text(KIT / "plugin/agents" / f"{role}.md")
            for condition in ("at least 12 characters that are not blanks", "on a line the feature added or changed"):
                with self.subTest(role=role, condition=condition):
                    self.assertIn(condition, reviewer)

    def test_ac_2_a_rendered_stack_reviewer_states_both_conditions_of_a_quote(self):  # AC-2
        self.write(".harness/harness.toml", 'version = 1\nprofile = "spring-gradle"\n')
        init.render(self.repo)
        reviewer = _text(self.repo / ".claude/agents/java-reviewer.md")
        for condition in ("at least 12 characters that are not blanks", "on a line the feature added or changed"):
            with self.subTest(condition=condition):
                self.assertIn(condition, reviewer)


if __name__ == "__main__":
    unittest.main()
