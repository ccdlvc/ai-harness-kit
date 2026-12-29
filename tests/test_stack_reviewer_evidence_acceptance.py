"""Acceptance test for stack-reviewer-evidence: a rendered stack reviewer is told to write the evidence that the
review gate requires of an approval."""
import unittest

from helpers import TempRepoCase
from aiharness import init


class StackReviewerEvidenceTest(TempRepoCase):
    def test_ac_1_a_rendered_stack_reviewer_states_the_evidence_rule(self):  # AC-1
        self.write(".harness/harness.toml", 'version = 1\nprofile = "spring-gradle"\n')
        init.render(self.repo)
        reviewer = " ".join((self.repo / ".claude/agents/java-reviewer.md").read_text().split())
        self.assertIn('"evidence": [{"file": "path", "line": 1, "quote":', reviewer)
        self.assertIn("copy at least three lines exactly as they appear, from different files the feature changed",
                      reviewer)
        self.assertIn("review/java-reviewer.json", reviewer)


if __name__ == "__main__":
    unittest.main()
