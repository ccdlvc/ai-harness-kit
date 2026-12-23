import contextlib
import io
import os
import unittest

from helpers import TempRepoCase
from unittest import mock

from aiharness import cli, config, init, stack
from aiharness.judge import ledger
from aiharness.util import kit_root, load_toml

DECISION = """profiles = ["web-frontend", "node-ts"]
[choices]
framework = "Next.js"
database = "Postgres (managed)"
deploy = "Vercel"
[[options]]
name = "spring-gradle + React"
verdict = "rejected"
reason = "slower to ship alone"
[rationale]
drivers = ["Solo developer, MVP in six weeks", "Web first, mobile later"]
"""


class ProfileChooseTest(unittest.TestCase):
    def test_every_profile_says_when_to_choose_it(self):
        for name in init.profile_names():
            choose = load_toml(kit_root() / "profiles" / name / "profile.toml").get("choose")
            with self.subTest(profile=name):
                self.assertIsNotNone(choose, "missing [choose]")
                self.assertTrue(choose["platforms"])
                self.assertLessEqual(set(choose["platforms"]), set(stack.PLATFORMS))
                self.assertTrue(choose["good_for"])
                self.assertTrue(choose["avoid_when"])
                self.assertIsInstance(choose["bootstrap"], str)


class CatalogTest(TempRepoCase):
    def test_catalog_lists_every_profile_and_the_mode(self):
        init.greenfield(self.repo, "indie")
        cat = stack.catalog(self.repo)
        self.assertEqual(cat["mode"], "indie")
        self.assertEqual({p["name"] for p in cat["profiles"]}, set(init.profile_names()))
        text = stack.catalog_text(cat)
        self.assertIn("web-frontend", text)
        self.assertIn("good for:", text)


class DecisionTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        init.greenfield(self.repo, "indie")

    def _decide(self, text=DECISION):
        (self.repo / ".harness" / "stack.toml").write_text(text)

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

    def test_check_rejects_unknown_profiles_and_missing_drivers(self):
        self.assertTrue(stack.check(self.repo)[0])  # no decision yet
        self._decide(DECISION.replace('"node-ts"', '"cobol-mainframe"').replace(
            'drivers = ["Solo developer, MVP in six weeks", "Web first, mobile later"]', "drivers = []"))
        errors = "\n".join(stack.check(self.repo)[0])
        self.assertIn("cobol-mainframe", errors)
        self.assertIn("drivers", errors)

    def test_check_warns_when_no_alternative_was_rejected(self):
        self._decide(DECISION.split("[[options]]")[0] + "[rationale]\ndrivers = [\"speed\"]\n")
        errors, warnings, _ = stack.check(self.repo)
        self.assertEqual(errors, [])
        self.assertTrue(any("alternative" in w for w in warnings))

    def test_accept_writes_adr_greenfield_proposal_and_ledger(self):
        self._decide()
        result = stack.accept(self.repo)
        adr = (self.repo / "docs/adr/0001-tech-stack.md").read_text()
        for text in ("web-frontend", "Next.js", "spring-gradle + React", "Solo developer, MVP in six weeks"):
            self.assertIn(text, adr)
        proposal = (self.repo / ".harness/_proposal/harness.toml").read_text()
        self.assertIn('mode = "indie"', proposal)
        self.assertIn('profile = "web-frontend"', proposal)
        self.assertIn("[layers.", proposal)  # greenfield: profile layers even though no code exists yet
        entry = ledger.read(self.repo)[-1]
        self.assertEqual((entry["kind"], entry["stage"]), ("decision", "stack"))
        self.assertEqual(entry["human"]["choice"], "web-frontend + node-ts")
        self.assertIn(("web-frontend", "npm create vite@latest app -- --template react-ts"), result["bootstrap"])

    def test_accept_refuses_a_linked_adr_folder_before_it_writes_anything(self):
        self._decide()
        outside = self.tmp / "outside"
        outside.mkdir()
        (self.repo / "docs").mkdir(exist_ok=True)
        (self.repo / "docs" / "adr").symlink_to(outside)
        with self.assertRaises(stack.StackError):
            stack.accept(self.repo)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((self.repo / ".harness" / "_proposal").exists())

    def test_accepting_the_proposal_replaces_the_greenfield_placeholder(self):
        self._decide()
        stack.accept(self.repo)
        init.accept(self.repo)
        cfg = config.load(self.repo)
        self.assertEqual((cfg["mode"], cfg["profile"]), ("indie", "web-frontend"))
        self.assertTrue((self.repo / ".harness/stack.toml").is_file())  # the decision record survives

    def test_org_pack_profiles_work_from_check_to_proposal(self):
        pack = self.tmp / "orgpack"
        (pack / "profiles" / "acme-java").mkdir(parents=True)
        (pack / "org.toml").write_text('name = "acme"\n')
        spring = (kit_root() / "profiles/spring-gradle/profile.toml").read_text()
        (pack / "profiles/acme-java/profile.toml").write_text(spring.replace('name = "spring-gradle"', 'name = "acme-java"'))
        (self.home / "config.toml").write_text(f'[orgs]\nacme = "{pack}"\n')
        self._decide(DECISION.replace('["web-frontend", "node-ts"]', '["acme-java"]'))
        self.assertEqual(stack.check(self.repo)[0], [])
        stack.accept(self.repo)
        self.assertIn('profile = "acme-java"', (self.repo / ".harness/_proposal/harness.toml").read_text())

    def test_a_failed_accept_writes_nothing(self):
        self._decide()
        with mock.patch.object(init, "propose", side_effect=init.InitError("boom")):
            with self.assertRaises(init.InitError):
                stack.accept(self.repo)
        self.assertFalse((self.repo / "docs/adr").exists())
        self.assertEqual(ledger.read(self.repo), [])

    def test_wrong_types_are_reported_not_crashed_on(self):
        self._decide('profiles = "web-frontend"\nchoices = ["a"]\noptions = ["x"]\n[rationale]\ndrivers = "speed"\n')
        errors = "\n".join(stack.check(self.repo)[0])
        for key in ("profiles", "choices", "options", "drivers"):
            self.assertIn(key, errors)

    def test_accept_keeps_the_proposal_when_it_would_not_be_applied(self):
        self._decide()
        stack.accept(self.repo)
        (self.repo / ".harness/harness.toml").write_text('version = 1\nprofile = "generic"\n')  # a real config
        with self.assertRaises(init.InitError):
            init.accept(self.repo)
        self.assertTrue((self.repo / ".harness/_proposal/harness.toml").is_file())

    def test_cli_reports_a_missing_decision_without_a_traceback(self):
        code, out = self._cli("init", "--accept-stack")
        self.assertEqual(code, 1)
        self.assertIn("error: missing .harness/stack.toml", out)

    def test_cli_accept_stack_prints_bootstrap_and_next_steps(self):
        self._decide()
        code, out = self._cli("init", "--accept-stack")
        self.assertEqual(code, 0)
        self.assertIn("npm create vite@latest", out)
        self.assertIn("ahk init --accept", out)
        self.assertEqual(self._cli("stack", "check")[0], 0)


class RadarTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        init.greenfield(self.repo, "indie")
        # the user config is a trusted layer, like the org pack
        (self.home / "config.toml").write_text('[override.stack_radar]\nhold = ["MongoDB"]\ntrial = ["Vercel"]\n')

    def _decide(self, extra=""):
        text = DECISION.replace('database = "Postgres (managed)"', 'database = "MongoDB Atlas"') + extra
        (self.repo / ".harness/stack.toml").write_text(text)

    def test_hold_needs_an_override_reason_and_trial_warns(self):
        self._decide()
        errors, warnings, _ = stack.check(self.repo)
        self.assertTrue(any("MongoDB" in e and "hold" in e for e in errors))
        self.assertTrue(any("Vercel" in w and "trial" in w for w in warnings))
        self._decide('override_reason = "document store needed for the import format"\n')
        errors, warnings, _ = stack.check(self.repo)
        self.assertEqual(errors, [])
        self.assertTrue(any("MongoDB" in w for w in warnings))

    def test_radar_matches_whole_words_only(self):
        (self.home / "config.toml").write_text('[override.stack_radar]\nhold = ["Go"]\n')
        self._decide()  # "Google" or "MongoDB" must not match "Go"
        self.assertEqual(stack.check(self.repo)[0], [])

    def test_a_project_cannot_set_the_radar(self):
        with (self.repo / ".harness/harness.toml").open("a") as f:
            f.write('[stack_radar]\nadopt = ["Anything"]\nhold = []\n')
        radar = config.load(self.repo)["stack_radar"]
        self.assertEqual(radar.get("hold"), ["MongoDB"])
        self.assertNotIn("adopt", radar)


class BootstrapGateTest(TempRepoCase):
    GENERATORS = ["npm create vite@latest app -- --template react-ts", "npx create-expo-app@latest app",
                  "npx create-next-app@latest web", "pnpm create astro", "npm init -y && npx -p typescript tsc --init",
                  "gradle init --type java-application", "curl -fsSL https://start.spring.io/starter.tgz | tar -xzf -",
                  "composer create-project laravel/laravel app", "rails new app",
                  "uvx --from django django-admin startproject config .", "flutter create app", "cargo init",
                  "cargo new cli", "dotnet new webapi -o src/Api", "uv init", "go mod init example.com/app",
                  "npx @react-native-community/cli init App", "npx --yes create-vite@latest app",
                  "cd web && npx -y create-next-app@latest ."]
    ORDINARY = ["npm test", "npm run build", "cargo build", "go test ./...", "uv run pytest", "dotnet build",
                "flutter test", "rails server", "gradle build", "git status", "npx vitest run",
                "dotnet new --list", "dotnet new list", "dotnet new search react"]

    def test_project_generators_are_gated_and_ordinary_commands_are_not(self):
        import re
        [pattern] = [g["pattern"] for g in config.load(self.repo)["gate_actions"] if g["name"] == "bootstrap"]
        for cmd in self.GENERATORS:
            self.assertRegex(cmd, pattern)
        for cmd in self.ORDINARY:
            self.assertIsNone(re.search(pattern, cmd), cmd)


if __name__ == "__main__":
    unittest.main()
