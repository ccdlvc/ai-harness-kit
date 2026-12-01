"""Stack profiles v2: detection, expertise in agents, QA test kinds, stack reviewers, multi-stack repos."""
import tomllib
import unittest

from helpers import KIT, TempRepoCase
from aiharness import config, init
from aiharness.util import load_toml

PROFILES = sorted(p.parent.name for p in (KIT / "profiles").glob("*/profile.toml"))


class ProfileSchemaTest(unittest.TestCase):
    """Every shipped profile parses and follows the schema in profiles/README.md."""

    def test_every_profile_is_valid(self):
        for name in PROFILES:
            with self.subTest(profile=name):
                prof = tomllib.loads((KIT / "profiles" / name / "profile.toml").read_text())
                self.assertEqual(prof["name"], name)
                suites = prof.get("verify", {}).get("suites", [])
                commands = prof.get("verify", {}).get("commands", {})
                for suite in suites:
                    self.assertIn(suite.split(":")[0], commands, f"suite {suite} has no command")
                for kind, spec in prof.get("test_kinds", {}).items():
                    self.assertIn(spec["suite"], commands, f"test kind {kind} points to unknown suite")
                    self.assertTrue(spec.get("tool") and spec.get("guidance"), f"test kind {kind} incomplete")
                for layer, spec in prof.get("layers", {}).items():
                    self.assertTrue(spec.get("paths"), f"layer {layer} has no paths")
                for rev, spec in prof.get("reviewers", {}).items():
                    self.assertTrue(rev.endswith("-reviewer") and spec.get("focus"), f"reviewer {rev} incomplete")
                if name != "generic":
                    self.assertTrue(prof.get("stack", {}).get("expertise"), "stack.expertise missing")
                    self.assertTrue(prof["detect"].get("files") or prof["detect"].get("globs"), "no detect rule")


MATRIX = [  # repo layout → profiles expected, most specific first
    (["build.gradle", "src/main/java/App.java"], ["spring-gradle"]),
    (["pom.xml"], ["spring-maven"]),
    (["build.gradle.kts", "app/src/main/AndroidManifest.xml"], ["android-gradle"]),
    (["settings.gradle.kts", "feature/src/main/AndroidManifest.xml"], ["android-gradle"]),
    (["App.xcodeproj/project.pbxproj"], ["ios"]),
    (["pubspec.yaml", "lib/main.dart", "ios/Runner.xcodeproj/x", "android/app/src/main/AndroidManifest.xml"], ["flutter"]),
    (["package.json", "metro.config.js", "ios/App.xcodeproj/x", "android/app/src/main/AndroidManifest.xml"], ["react-native"]),
    (["package.json", "app.json", "tsconfig.json"], ["react-native"]),
    (["package.json", "tsconfig.json", "src/server.ts"], ["node-ts"]),
    (["package.json", "next.config.js"], ["web-frontend"]),
    (["package.json", "apps/web/next.config.js", "apps/web/package.json"], ["web-frontend", "node-ts"]),
    (["pyproject.toml"], ["python"]),
    (["manage.py", "requirements.txt"], ["django"]),
    (["manage.py", "package.json"], ["django"]),
    (["go.mod"], ["go"]),
    (["Cargo.toml"], ["rust"]),
    (["CMakeLists.txt"], ["cpp-cmake"]),
    (["App.sln"], ["dotnet"]),
    (["artisan", "composer.json", "package.json"], ["php-laravel"]),
    (["Gemfile", "config/application.rb", "package.json"], ["ruby-rails"]),
    (["README.md"], ["generic"]),
]


class DetectMatrixTest(TempRepoCase):
    def test_every_layout_detects_exactly_its_stacks(self):
        for files, expected in MATRIX:
            with self.subTest(files=files):
                repo = self.tmp / ("m" + str(abs(hash(tuple(files)))))
                for rel in files:
                    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
                    (repo / rel).write_text("x")
                self.assertEqual(init.detect_profiles(repo), expected)


class DetectRenderTest(TempRepoCase):
    def _profile(self, name, body):
        path = self.home / "orgs" / "acme" / "profiles" / name / "profile.toml"
        path.parent.mkdir(parents=True)
        path.write_text(body)

    def test_detect_uses_globs_and_priority(self):
        self.write("App.xcodeproj/project.pbxproj", "x")
        self.write("build.gradle", "x")
        found = init.detect_profiles(self.repo)
        if "ios" in PROFILES:
            self.assertIn("ios", found)
        self.assertIn("spring-gradle", found)
        self.assertEqual(init.detect_profile(self.repo), found[0])

    def test_render_adds_expertise_qa_and_reviewers_and_skips_empty_layers(self):
        self.write("src/main/java/x/controller/A.java", "class A {}\n")
        self.write("src/test/java/x/ATest.java", "class ATest {}\n")
        self.write(".harness/harness.toml", 'profile = "spring-gradle"\n')
        actions = {p.relative_to(self.repo).as_posix(): a for p, a in init.render(self.repo)}
        self.assertIn(".claude/agents/api-engineer.md", actions)
        self.assertNotIn(".claude/agents/infra-engineer.md", actions)  # no infra files yet
        api = (self.repo / ".claude/agents/api-engineer.md").read_text()
        self.assertIn("## Stack expertise", api)
        self.assertIn("Spring", api)
        qa = (self.repo / ".claude/agents/qa-engineer.md").read_text()
        self.assertIn("generated by ai-harness-kit", qa)
        self.assertIn("| unit |", qa)
        prof = load_toml(KIT / "profiles" / "spring-gradle" / "profile.toml")
        for rev in prof.get("reviewers", {}):
            self.assertIn(f".claude/agents/{rev}.md", actions)
        self.assertIn("Stack reviewers", (self.repo / "AGENTS.md").read_text())

    def test_explicit_project_layer_renders_even_without_files(self):
        self.write(".harness/harness.toml", 'profile = "generic"\n[layers.code]\npaths = ["app/**"]\n')
        actions = {p.relative_to(self.repo).as_posix() for p, _ in init.render(self.repo)}
        self.assertIn(".claude/agents/code-engineer.md", actions)

    def test_multi_stack_proposal_extends_and_prefixes_colliding_layers(self):
        self.write("build.gradle", "x")
        self.write("src/main/java/x/service/S.java", "x")
        self.write("package.json", "{}")
        self.write("src/app/services/s.ts", "x")
        init.propose(self.repo, ["spring-gradle", "node-ts"])
        text = (self.repo / ".harness/_proposal/harness.toml").read_text()
        proposal = tomllib.loads(text)
        self.assertEqual(proposal["profile"], "spring-gradle")
        self.assertEqual(proposal["stacks"], ["spring-gradle", "node-ts"])
        self.assertIn("domain", proposal["layers"])
        node = proposal["layers"]["node-ts-domain"]
        self.assertEqual(node["agent"], "node-ts-domain-engineer")
        self.assertTrue(node["expertise"])  # the extra stack's expertise travels with its layers
        suites = proposal["verify"]["suites"]
        for suite in load_toml(KIT / "profiles/node-ts/profile.toml")["verify"]["suites"]:
            self.assertIn(f"node-ts-{suite}", suites)
            self.assertIn(f"node-ts-{suite}", proposal["verify"]["commands"])
        init.accept(self.repo)
        cfg = config.load(self.repo)
        self.assertEqual(cfg["verify"]["suites"], suites)
        actions = {p.relative_to(self.repo).as_posix() for p, _ in init.render(self.repo)}
        self.assertIn(".claude/agents/node-ts-domain-engineer.md", actions)


if __name__ == "__main__":
    unittest.main()
