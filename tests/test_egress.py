import json
import os
import unittest

from helpers import TempRepoCase
from aiharness import config, context, egress, experience, mcp_server
from aiharness.knowledge import scopes

CONF = '+++\nid = "pricing"\nclassification = "confidential"\n+++\n# Pricing\nRefund margin rule is 12 percent.\n'


class GuardTest(TempRepoCase):
    def _log(self):
        path = self.repo / ".harness/context/log.jsonl"
        return [json.loads(l) for l in path.read_text().splitlines()] if path.is_file() else []

    def test_disallowed_classification_becomes_placeholder_and_is_logged(self):
        cfg = config.load(self.repo)
        [out] = egress.guard(self.repo, cfg, [{"id": "rag:x", "source": "rag", "title": "Pricing",
                                               "full": "margin 12%", "meta": {"classification": "confidential"}}])
        self.assertEqual(out["title"], "[withheld: confidential]")
        self.assertEqual(out["full"], "")
        self.assertEqual(out["withheld"], "confidential")
        [entry] = self._log()
        self.assertEqual((entry["kind"], entry["id"], entry["classification"]), ("withheld", "rag:x", "confidential"))
        self.assertNotIn("margin", json.dumps(entry))

    def test_unknown_classification_is_withheld(self):
        [out] = egress.guard(self.repo, config.load(self.repo),
                             [{"id": "a", "source": "rag", "full": "x", "meta": {"classification": "top-secret"}}])
        self.assertEqual(out["withheld"], "top-secret")

    def test_allowed_items_are_redacted(self):
        cfg = config.load(self.repo)
        [out] = egress.guard(self.repo, cfg, [{"id": "exp:1", "source": "experience", "summary": "token=abc123",
                                               "full": "use AKIAABCDEFGHIJKLMNOP"}])
        self.assertNotIn("abc123", out["summary"])
        self.assertNotIn("AKIAABCDEFGHIJKLMNOP", out["full"])
        self.assertNotIn("withheld", out)

    def test_sensitive_fields_and_text(self):
        cfg = {**config.load(self.repo), "compliance": {"sensitive_fields": ["nationalId"]}}
        self.assertEqual(egress.text(cfg, "nationalId: 123"), "nationalId: [REDACTED]")


class ExitPointsTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.write(".harness/invariants.md", "# Invariants\n- api_key=sk-live-should-not-leak-000000\n")
        company = scopes.scope_dir("company", "example-org")
        company.mkdir(parents=True)
        (company / "pricing.md").write_text(CONF)
        experience.write_record(experience.personal_dir("project"), {
            "id": "exp-refund", "type": "failure", "project": self.repo.name, "reuse_scope": "project",
            "trigger": "refund margin wrong", "root_cause": "password=hunter2 in config",
            "resolution": "rotate", "confidence": "verified", "evidence": ["commit:abc"],
            "symbols": [], "use_count": 0, "last_used": "2026-12-01"}, "")

    def test_prepare_withholds_confidential_and_redacts_experience(self):
        pack = context.prepare(self.repo, "refund margin rule", task_type="discovery")
        self.assertIn("[withheld: confidential]", pack["text"])
        self.assertNotIn("12 percent", json.dumps(pack))
        rag = next(i for i in pack["items"] if i.get("withheld"))
        self.assertIn("withheld: classification confidential", context.expand(self.repo, rag["id"]))
        exp = next(i for i in pack["items"] if i["source"] == "experience")
        self.assertNotIn("hunter2", context.expand(self.repo, exp["id"]))

    def test_l0_redacts_invariants(self):
        self.assertNotIn("sk-live-should-not-leak", context.l0(self.repo))

    def test_mcp_tools_are_guarded(self):
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.repo)
        self.addCleanup(os.environ.pop, "CLAUDE_PROJECT_DIR", None)
        hits = mcp_server.call("knowledge_search", {"query": "refund margin rule", "scopes": ["company"]})
        self.assertNotIn("12 percent", json.dumps(hits))
        self.assertTrue(any(h.get("withheld") == "confidential" for h in hits))
        mem = mcp_server.call("memory_recall", {"query": "refund margin"})
        self.assertNotIn("hunter2", json.dumps(mem))


if __name__ == "__main__":
    unittest.main()
