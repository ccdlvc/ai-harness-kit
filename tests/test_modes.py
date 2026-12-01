import unittest

from helpers import TempRepoCase
from aiharness import config, init
from aiharness import stages as stages_mod

BASE = ["biz-spec", "epic", "story", "impact", "hld", "technical-solution", "contract",
        "implementation", "review", "verification", "release"]


class ModeLayerTest(TempRepoCase):
    def _stages(self):
        return stages_mod.load(config.load(self.repo))

    def test_company_is_the_default_and_keeps_every_stage(self):
        self.write(".harness/harness.toml", "version = 1\n")
        self.assertEqual([s["id"] for s in self._stages()], BASE)
        self.assertEqual(config.load(self.repo)["features"]["size"], "standard")

    def test_indie_runs_a_lean_workflow(self):
        self.write(".harness/harness.toml", 'version = 1\nmode = "indie"\n')
        stages = self._stages()
        self.assertEqual([s["id"] for s in stages], ["story", "implementation", "review", "verification", "release"])
        story = stages_mod.get(stages, "story")
        self.assertFalse(story.get("intake", True))
        self.assertIn("Approach", story["required_sections"])
        self.assertEqual(stages_mod.get(stages, "release").get("exit", {}).get("checks"), [])
        self.assertEqual(config.load(self.repo)["features"]["size"], "small")

    def test_project_overrides_merge_with_the_mode_preset(self):
        self.write(".harness/harness.toml",
                   'version = 1\nmode = "indie"\n[[stage_overrides]]\nid = "story"\ntitle = "Custom story"\n')
        story = stages_mod.get(self._stages(), "story")
        self.assertEqual(story["title"], "Custom story")
        self.assertFalse(story.get("intake", True))          # the preset's change survives
        self.assertIn("Approach", story["required_sections"])

    def test_unknown_mode_is_an_error(self):
        self.write(".harness/harness.toml", 'version = 1\nmode = "solo"\n')
        with self.assertRaises(config.ConfigError):
            config.load(self.repo)


class LeanReviewTest(TempRepoCase):
    def test_indie_renders_code_review_only_with_a_security_reminder(self):
        self.write(".harness/harness.toml", 'version = 1\nmode = "indie"\nprofile = "spring-gradle"\n')
        init.render(self.repo)
        self.assertFalse((self.repo / ".claude/agents/java-reviewer.md").exists())
        block = (self.repo / "AGENTS.md").read_text()
        self.assertNotIn("Stack reviewers", block)
        self.assertIn("security-reviewer when the diff touches auth, payment or personal data", block)

    def test_company_keeps_stack_reviewers(self):
        self.write(".harness/harness.toml", 'version = 1\nprofile = "spring-gradle"\n')
        init.render(self.repo)
        self.assertTrue((self.repo / ".claude/agents/java-reviewer.md").exists())


if __name__ == "__main__":
    unittest.main()
