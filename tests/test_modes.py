import contextlib
import io
import os
import unittest
from pathlib import Path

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


class OrgPackCase(TempRepoCase):
    def org_pack(self, org_toml: str = "") -> Path:
        pack = self.tmp / "orgpack"
        pack.mkdir()
        (pack / "org.toml").write_text('name = "acme"\n' + org_toml)
        (self.home / "config.toml").write_text(f'[orgs]\nacme = "{pack}"\n')
        return pack


class LayeredOverridesTest(OrgPackCase):
    def test_org_overrides_and_project_overrides_both_apply(self):
        self.org_pack('[[stage_overrides]]\nid = "release"\nenabled = false\n')
        self.write(".harness/harness.toml",
                   'version = 1\norg = "acme"\n[[stage_overrides]]\nid = "story"\ntitle = "Team story"\n')
        stages = stages_mod.load(config.load(self.repo))
        self.assertNotIn("release", [s["id"] for s in stages])          # the org's override survives
        self.assertEqual(stages_mod.get(stages, "story")["title"], "Team story")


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


class InitFlagsTest(OrgPackCase):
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

    def test_company_greenfield_keeps_the_org_through_the_stack_decision(self):
        from aiharness import stack
        from test_stack import DECISION
        self.org_pack()
        self.write("spec.md", "# Card controls\nFreeze a lost card.\n")
        self.assertEqual(self._cli("init", "--mode", "company", "--org", "acme", "--spec", "spec.md")[0], 0)
        self.assertEqual(config.load(self.repo)["org"], "acme")   # the radar check sees the org pack
        (self.repo / ".harness/stack.toml").write_text(DECISION)
        stack.accept(self.repo)
        self.assertIn('org = "acme"', (self.repo / ".harness/_proposal/harness.toml").read_text())

    def test_mode_on_existing_code_still_starts_the_plan(self):
        self.write("build.gradle", "plugins {}\n")
        self.assertEqual(self._cli("init", "--mode", "indie")[0], 0)
        self.assertIn('mode = "indie"', (self.repo / ".harness/_proposal/harness.toml").read_text())
        self.assertTrue((self.repo / ".harness/idea.md").is_file())
        self.assertTrue((self.repo / ".harness/goal.toml").is_file())

    def test_changing_the_mode_of_an_initialised_repo_is_an_error(self):
        self._cli("init", "--mode", "indie")
        code, out = self._cli("init", "--mode", "company", "--spec", "x.md")
        self.assertEqual(code, 1)
        self.assertIn("already", out)

    def test_accept_and_accept_stack_are_exclusive(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            cli.main(["init", "--accept", "--accept-stack"])


if __name__ == "__main__":
    unittest.main()
