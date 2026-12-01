import contextlib
import io
import os
import unittest

from helpers import TempRepoCase
from aiharness import cli, config, init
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


class GreenfieldIndieTest(TempRepoCase):
    def _cli(self, *args):
        cwd = os.getcwd()
        os.chdir(self.repo)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                code = cli.main(list(args))
        finally:
            os.chdir(cwd)
        return code, out.getvalue()

    def test_init_indie_on_an_empty_repo_starts_with_the_idea(self):
        code, out = self._cli("init", "--mode", "indie")
        self.assertEqual(code, 0)
        harness = self.repo / ".harness"
        for name in ("harness.toml", "idea.md", "goal.toml"):
            self.assertTrue((harness / name).is_file(), name)
        self.assertEqual(config.load(self.repo)["mode"], "indie")
        self.assertIn("## MVP Scope", (harness / "idea.md").read_text())
        self.assertIn("ahk plan check", out)

    def test_greenfield_never_overwrites_planning_files(self):
        init.greenfield(self.repo, "indie")
        (self.repo / ".harness/idea.md").write_text("# my idea\n")
        init.greenfield(self.repo, "indie")
        self.assertEqual((self.repo / ".harness/idea.md").read_text(), "# my idea\n")

    def test_company_greenfield_needs_a_spec(self):
        with self.assertRaises(init.InitError):
            init.greenfield(self.repo, "company")

    def test_company_greenfield_starts_from_the_business_spec(self):
        self.write("spec.md", "# Card controls\nCustomers freeze a lost card from the app.\n")
        code, out = self._cli("init", "--mode", "company", "--spec", "spec.md")
        self.assertEqual(code, 0)
        stored = (self.repo / ".harness/spec/biz-spec.md").read_text()
        self.assertIn("adapter: file", stored)
        self.assertIn("freeze a lost card", stored)
        self.assertEqual(config.load(self.repo)["mode"], "company")
        self.assertFalse((self.repo / ".harness/idea.md").exists())
        self.assertIn("ahk init --accept-stack", out)
        self.assertIn(".harness/spec/", init.GITIGNORE)


if __name__ == "__main__":
    unittest.main()
