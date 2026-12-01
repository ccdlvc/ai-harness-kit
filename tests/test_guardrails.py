import json
import unittest

from helpers import TempRepoCase
from aiharness import feature, guardrails, hooks, verify

RULE = """id = "no-field-injection"
description = "Constructor injection only"
engine = "regex"
paths = ["src/main/**/*.java"]
pattern = '@Autowired\\s+(private|protected|public)'
baseline = []

[fixtures]
bad = ["@Autowired private OrderRepository repo;"]
good = ["public OrderService(OrderRepository repo) { this.repo = repo; }"]
"""


class GuardrailCase(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.write(".harness/harness.toml", "version = 1\n")

    def draft(self, text=RULE, rid="no-field-injection"):
        path = self.repo / ".harness/guardrails/_proposed" / f"{rid}.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def activate(self, text=RULE, rid="no-field-injection"):
        path = self.repo / ".harness/guardrails" / f"{rid}.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path


class RuleTest(GuardrailCase):
    def test_fixtures_must_prove_the_rule(self):
        rule = guardrails.load_rule(self.activate(RULE.replace('bad = ["@Autowired private', 'bad = ["@Inject private')))
        self.assertTrue(any("bad" in e for e in guardrails.fixture_errors(rule)))
        rule = guardrails.load_rule(self.activate(RULE.replace("this.repo = repo;", "@Autowired private X x;")))
        self.assertTrue(any("good" in e for e in guardrails.fixture_errors(rule)))

    def test_scan_respects_paths_suppressions_and_baseline(self):
        self.write("src/main/java/a/A.java", "class A {\n  @Autowired private Repo repo;\n}\n")
        self.write("src/main/java/a/B.java", "class B {\n  @Autowired private Repo repo; // harness-ignore: no-field-injection legacy\n}\n")
        self.write("src/test/java/a/T.java", "@Autowired private Repo repo;\n")  # outside paths
        rule = guardrails.load_rule(self.activate())
        found = guardrails.scan(self.repo, rule)
        self.assertEqual([(v["path"], v["line"]) for v in found["violations"]], [("src/main/java/a/A.java", 2)])
        self.assertEqual(found["suppressed"], 1)
        rule["baseline"] = [found["violations"][0]["fingerprint"]]
        self.assertEqual(guardrails.scan(self.repo, rule)["violations"], [])

    def test_command_engine_exit_codes(self):
        for command, expect in (("true", "pass"), ("false", "fail"), ("exit 127", "blocked")):
            self.activate(f'id = "arch"\ndescription = "x"\nengine = "command"\ncommand = "{command}"\n', rid="arch")
            [result] = guardrails.check(self.repo, "arch")
            self.assertEqual(result["outcome"], expect, command)


class VerifyTest(GuardrailCase):
    def test_verify_runs_active_guardrails_with_counts(self):
        feature.init_feature(self.repo, "PROJ-1")
        self.write(".harness/harness.toml", 'version = 1\n[verify]\nsuites = ["unit"]\n[verify.commands]\nunit = "true"\n')
        self.activate()
        self.write("src/main/java/a/A.java", "@Autowired private Repo repo;\n")
        res = verify.run(self.repo, "PROJ-1")
        suite = next(s for s in res["suites"] if s["name"] == "guardrails")
        self.assertEqual((res["outcome"], suite["outcome"]), ("fail", "fail"))
        self.assertEqual(suite["rules"]["no-field-injection"]["fires"], 1)
        self.write("src/main/java/a/A.java", "class A { A(Repo repo) {} }\n")
        self.assertEqual(verify.run(self.repo, "PROJ-1")["outcome"], "pass")


class LifecycleTest(GuardrailCase):
    def test_adopt_refuses_broken_fixtures_and_existing_violations_unless_baselined(self):
        self.draft(RULE.replace('bad = ["@Autowired private', 'bad = ["@Inject private'))
        with self.assertRaises(guardrails.GuardrailError):
            guardrails.adopt(self.repo, "no-field-injection")
        self.draft()
        self.write("src/main/java/a/A.java", "@Autowired private Repo repo;\n")
        with self.assertRaises(guardrails.GuardrailError):
            guardrails.adopt(self.repo, "no-field-injection")
        path = guardrails.adopt(self.repo, "no-field-injection", baseline=True)
        self.assertFalse((self.repo / ".harness/guardrails/_proposed/no-field-injection.toml").exists())
        [result] = guardrails.check(self.repo, "no-field-injection")
        self.assertEqual(result["outcome"], "pass")                      # the legacy one is baselined
        self.write("src/main/java/a/B.java", "@Autowired protected Repo repo;\n")
        self.assertEqual(guardrails.check(self.repo, "no-field-injection")[0]["outcome"], "fail")
        self.assertIn("adopted", path.read_text())

    def test_new_from_a_feedback_proposal_and_retire(self):
        from aiharness import feedback
        (feedback._dir()).mkdir(parents=True, exist_ok=True)
        (feedback._dir() / "proposals.json").write_text(json.dumps([{"id": "fb-1", "summary": "use constructor injection"}]))
        draft = guardrails.new(self.repo, "ctor-injection", source="fb-1")
        self.assertIn("use constructor injection", draft.read_text())
        self.activate()
        retired = guardrails.retire(self.repo, "no-field-injection", "replaced by ArchUnit")
        self.assertIn("replaced by ArchUnit", retired.read_text())
        self.assertFalse((self.repo / ".harness/guardrails/no-field-injection.toml").exists())

    def test_report_flags_silent_and_noisy_rules(self):
        self.activate(RULE.replace('baseline = []', 'baseline = []\nadopted = 2026-01-01'))
        noisy = self.activate(RULE.replace("no-field-injection", "noisy").replace('baseline = []', 'baseline = []\nadopted = 2026-11-01'),
                              rid="noisy")
        for i in range(12):
            run = self.repo / ".harness/verify" / f"{i + 1:03d}"
            run.mkdir(parents=True)
            rules = {"no-field-injection": {"fires": 0, "suppressed": 0}, "noisy": {"fires": 1, "suppressed": 1}}
            (run / "result.json").write_text(json.dumps({"outcome": "pass", "suites": [
                {"name": "guardrails", "outcome": "pass", "rules": rules}]}))
        flags = {r["id"]: r["flag"] for r in guardrails.report(self.repo)}
        self.assertIn("never fired", flags["no-field-injection"])
        self.assertIn("suppressed", flags["noisy"])
        self.assertTrue(noisy.exists())


class WiringTest(GuardrailCase):
    def _decision(self, payload):
        out = hooks.handle("pre-tool", {"cwd": str(self.repo), **payload}) or {}
        return out.get("hookSpecificOutput", {}).get("permissionDecision")

    def test_active_rules_are_protected_drafts_are_not_and_adoption_is_gated(self):
        edit = lambda rel: self._decision({"tool_name": "Edit", "tool_input": {"file_path": str(self.repo / rel)}})
        self.assertEqual(edit(".harness/guardrails/no-field-injection.toml"), "deny")
        self.assertIsNone(edit(".harness/guardrails/_proposed/no-field-injection.toml"))
        bash = {"tool_name": "Bash", "tool_input": {"command": "ahk guardrail adopt no-field-injection --baseline"}}
        self.assertEqual(self._decision(bash), "ask")


if __name__ == "__main__":
    unittest.main()
