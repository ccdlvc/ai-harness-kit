import json
import unittest

from helpers import TempRepoCase
from aiharness import config, context, experience, feature, feedback
from aiharness.knowledge import scopes

TRACE = """Traceback (most recent call last):
  File "app/pay.py", line 3, in charge
AssertionError: expected 10"""


class SignalsTest(unittest.TestCase):
    def test_detect(self):
        s = context.detect_signals(TRACE + " see OrderService.charge and https://x.atlassian.net/browse/PROJ-2")
        self.assertTrue(s["stack_trace"])
        self.assertIn("OrderService.charge", s["symbols"])
        self.assertTrue(s["links"])
        self.assertFalse(any(context.detect_signals("hello there").values()))


class ContextTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.write(".harness/invariants.md", "# Invariants\n- Controllers stay thin.\n")
        self.write("docs/payment.md", "# Payment\nRefunds go back to the card. Guarantee holds the room.\n")
        experience.write_record(experience.personal_dir("project"), {
            "id": "exp-refund", "type": "failure", "project": self.repo.name, "reuse_scope": "project",
            "trigger": "refund amount wrong on partial cancel", "root_cause": "rounding",
            "resolution": "round half even", "confidence": "verified", "evidence": ["commit:abc"],
            "symbols": [], "use_count": 0, "last_used": "2026-12-01"}, "")

    def test_task_type_routing(self):
        cfg = config.load(self.repo)
        self.assertEqual(context.task_type(cfg, stage="impact"), "discovery")
        self.assertEqual(context.task_type(cfg, prompt=TRACE), "debug")
        self.assertEqual(context.task_type(cfg, explicit="refactor", stage="impact"), "refactor")

    def test_prepare_pack_respects_budget_and_expand(self):
        pack = context.prepare(self.repo, "refund partial cancel rounding", task_type="debug", budget=2000)
        sources = {i["source"] for i in pack["items"]}
        self.assertIn("rules", sources)
        self.assertIn("experience", sources)
        self.assertLessEqual(pack["tokens"], 2000)
        exp = next(i for i in pack["items"] if i["source"] == "experience")
        self.assertIn("round half even", context.expand(self.repo, exp["id"]))
        log = (self.repo / ".harness" / "context" / "log.jsonl").read_text()
        self.assertIn('"kind": "expand"', log)

    def test_pack_and_expand_log_what_the_bodies_would_have_cost(self):
        pack = context.prepare(self.repo, "refund partial cancel rounding", task_type="debug", budget=2000)
        context.expand(self.repo, pack["items"][0]["id"])
        lines = [json.loads(l) for l in (self.repo / ".harness" / "context" / "log.jsonl").read_text().splitlines()]
        logged = next(l for l in lines if l["kind"] == "pack")
        full = sum(len(str(i["full"])) // 4 for i in pack["items"])
        self.assertEqual(logged["full_tokens"], full)
        self.assertEqual(next(l for l in lines if l["kind"] == "expand")["tokens"], len(str(pack["items"][0]["full"])) // 4)

    def test_signal_pointers_small_or_empty(self):
        self.assertEqual(context.signal_pointers(self.repo, "thanks"), "")
        text = context.signal_pointers(self.repo, TRACE + " refund rounding")
        self.assertTrue(text)
        self.assertLessEqual(len(text) // 4, 300)

    def test_l0_includes_active_feature(self):
        feature.init_feature(self.repo, "PROJ-1", title="Receipts")
        self.assertIn("PROJ-1", context.l0(self.repo))

    def test_gap_logged_when_no_knowledge(self):
        feature.init_feature(self.repo, "PROJ-1")
        context.prepare(self.repo, "zzzqqq nonexistent", stage="impact", feature="PROJ-1")
        entries = [json.loads(l) for l in (self.repo / ".harness/context/log.jsonl").read_text().splitlines()]
        self.assertTrue(any(e["kind"] == "gap" for e in entries))


class ExperienceTest(TempRepoCase):
    def _candidate(self, **kw):
        feature.init_feature(self.repo, "PROJ-1")
        rec = {"type": "failure", "trigger": "token rejected by gateway", "root_cause": "context mapping",
               "resolution": "validate keys", "evidence": [], "reuse_scope": "project"}
        rec.update(kw)
        return experience.capture(self.repo, "PROJ-1", rec)

    def test_no_evidence_no_memory(self):
        path = self._candidate()
        with self.assertRaises(experience.ExperienceError) as ctx:
            experience.promote(self.repo, "PROJ-1", path.stem, approve=True)
        self.assertIn("evidence", str(ctx.exception))

    def test_promote_dedupe_and_scope_guard(self):
        self.write("evidence.txt", "ok")
        path = self._candidate(evidence=["evidence.txt"], reuse_scope="org")
        out = experience.promote(self.repo, "PROJ-1", path.stem, approve=True)
        meta = experience.read_record(out)[0]
        self.assertEqual(meta["reuse_scope"], "project")  # org needs ≥2 projects
        self.assertEqual(meta["confidence"], "verified")
        again = experience.capture(self.repo, "PROJ-1", {"type": "failure", "trigger": "token rejected by gateway again",
                                   "root_cause": "context mapping", "resolution": "validate keys",
                                   "evidence": ["evidence.txt"]})
        merged = experience.promote(self.repo, "PROJ-1", again.stem, approve=True)
        self.assertEqual(merged, out)
        self.assertEqual(len(experience.read_record(out)[0]["evidence"]), 1)  # same evidence not duplicated

    def test_mark_proven_and_archive(self):
        self.write("evidence.txt", "ok")
        out = experience.promote(self.repo, "PROJ-1", self._candidate(evidence=["evidence.txt"]).stem, approve=True)
        rid = experience.read_record(out)[0]["id"]
        experience.mark(rid, "used_ok")
        experience.mark(rid, "used_ok")
        self.assertEqual(experience.read_record(out)[0]["confidence"], "proven")
        (self.repo / "docs").mkdir(exist_ok=True)
        (self.repo / "docs" / "experience").symlink_to(self.tmp)  # leads out of the repository: nothing is written
        with self.assertRaises(ValueError):
            experience.propose_proven(self.repo)
        (self.repo / "docs" / "experience").unlink()
        proposed = experience.propose_proven(self.repo)
        self.assertTrue(proposed and proposed[0].exists())
        experience.mark(rid, "wrong")
        experience.mark(rid, "wrong")
        self.assertEqual(experience.read_record(out)[0]["status"], "archived")
        self.assertEqual(experience.recall(self.repo, "token gateway"), [])

    def test_recall_excludes_stale_symbols(self):
        self.write("graphify-out/graph.json", json.dumps({"nodes": [{"label": "Other"}]}))
        self.write("evidence.txt", "ok")
        out = experience.promote(self.repo, "PROJ-1", self._candidate(
            evidence=["evidence.txt"], symbols=["GoneClass.method"]).stem, approve=True)
        self.assertEqual(experience.recall(self.repo, "token gateway"), [])


class FeedbackTest(TempRepoCase):
    def test_detect_correction(self):
        self.assertTrue(feedback.is_correction("Don't use field injection, use constructor injection instead"))
        self.assertTrue(feedback.is_correction("không dùng field injection, dùng constructor injection"))
        self.assertFalse(feedback.is_correction("please add a test for refunds"))

    def test_rule_proposal_after_threshold(self):
        for _ in range(3):
            feedback.capture(self.repo, "prompt", "Don't use field injection in Spring, use constructor injection")
        props = feedback.build_proposals(config.load(self.repo))
        rule = [p for p in props if p["kind"] == "rule"]
        self.assertEqual(len(rule), 1)
        self.assertEqual(rule[0]["level"], "L3")
        self.assertTrue(rule[0]["guardrail_candidate"])
        self.assertIn(rule[0]["id"], feedback.digest(scope="project"))

    def test_cross_project_goes_to_stack_scope(self):
        feedback.capture(self.repo, "prompt", "never log the full request body, mask it instead", repo_name="svc-a")
        feedback.capture(self.repo, "prompt", "never log the full request body, mask it instead", repo_name="svc-b")
        props = feedback.build_proposals(config.load(self.repo))
        self.assertEqual(props[0]["scope"], "stack")

    def test_rework_scan(self):
        self.write("app.py", "x = 1\n")
        self.commit_all()
        feedback.note_agent_edit(self.repo, "app.py", "y = compute_total(items)")
        self.write("app.py", "x = 1\ny = sum(items)\n")
        self.commit_all("human rework")
        found = feedback.scan_rework(self.repo)
        self.assertEqual(found, ["app.py"])


if __name__ == "__main__":
    unittest.main()
