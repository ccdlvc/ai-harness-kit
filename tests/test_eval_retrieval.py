import tomllib
import unittest

from helpers import TempRepoCase
from aiharness import config, context, egress, evals, experience
from aiharness.util import append_jsonl


class RetrievalEvalTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.write(".harness/invariants.md", "# Invariants\n- Controllers stay thin.\n")
        experience.write_record(experience.personal_dir("project"), {
            "id": "exp-refund", "type": "failure", "project": self.repo.name, "reuse_scope": "project",
            "trigger": "refund amount wrong on partial cancel", "root_cause": "rounding",
            "resolution": "round half even", "confidence": "verified", "evidence": ["commit:abc"],
            "symbols": [], "use_count": 0, "last_used": "2026-12-01"}, "")
        self.write(".harness/evals/retrieval.toml", '''
[[case]]
id = "refund"
query = "refund partial cancel rounding"
task_type = "debug"
expect = ["exp:exp-refund", "rules:invariants"]

[[case]]
id = "missing"
query = "refund partial cancel rounding"
task_type = "debug"
expect = ["exp:not-there"]
''')

    def test_metrics_without_touching_the_context_log(self):
        log = self.repo / ".harness" / "context" / "log.jsonl"
        result = evals.retrieval(self.repo)
        rows = {r["id"]: r for r in result["cases"]}
        self.assertTrue(rows["refund"]["hit"])
        self.assertEqual(rows["refund"]["recall"], 1.0)
        self.assertEqual(rows["refund"]["rr"], 1.0)                 # invariants come first
        self.assertFalse(rows["missing"]["hit"])
        self.assertEqual(result["metrics"]["hit_rate"], 0.5)
        self.assertEqual(result["metrics"]["recall"], 0.5)
        self.assertFalse(log.exists())                              # record=False: no pack, no log line

    def test_regression_against_the_baseline(self):
        first = evals.retrieval(self.repo, save_baseline=True)
        self.assertEqual(first["regressions"], [])
        baseline = self.repo / ".harness" / "evals" / "baseline-retrieval.json"
        baseline.write_text(baseline.read_text().replace('"recall": 0.5', '"recall": 0.9'))
        self.assertEqual(evals.retrieval(self.repo)["regressions"], ["recall"])

    def test_mine_turns_expanded_packs_into_cases(self):
        log = self.repo / ".harness" / "context" / "log.jsonl"
        append_jsonl(log, {"kind": "pack", "query": "how are refunds rounded", "stage": "impact",
                           "task_type": "discovery", "injected": ["rag:a#0", "rag:b#0"]})
        append_jsonl(log, {"kind": "expand", "id": "rag:b#0"})
        append_jsonl(log, {"kind": "expand", "id": "rag:zzz"})           # not in that pack
        append_jsonl(log, {"kind": "pack", "query": "never expanded", "injected": ["rag:c#0"]})
        append_jsonl(log, {"kind": "pack", "query": "how are refunds rounded", "injected": ["rag:b#0"]})
        append_jsonl(log, {"kind": "expand", "id": "rag:b#0"})
        added = evals.mine(self.repo)
        self.assertEqual([(c["query"], c["expect"]) for c in added], [("how are refunds rounded", ["rag:b#0"])])
        cases = tomllib.loads((self.repo / ".harness" / "evals" / "retrieval.toml").read_text())["case"]
        self.assertEqual(len(cases), 3)
        self.assertEqual(evals.mine(self.repo), [])                       # nothing new the second time

    def test_expectations_match_ids_and_paths_not_substrings(self):
        item = {"id": "rag:payment#0", "ref": "docs/data.md#0"}
        self.assertTrue(evals._matches("rag:payment#0", item))
        self.assertTrue(evals._matches("docs/data.md", item))
        self.assertTrue(evals._matches("data.md", item))
        self.assertFalse(evals._matches("a.md", item))

    def test_withheld_items_are_not_logged_when_not_recording(self):
        items = [{"id": "rag:x", "source": "rag", "meta": {"classification": "top-secret"},
                  "title": "t", "summary": "s", "full": "f"}]
        [out] = egress.guard(self.repo, config.load(self.repo), items, log=False)
        self.assertEqual(out["withheld"], "top-secret")
        self.assertFalse((self.repo / ".harness" / "context" / "log.jsonl").exists())

    def test_regression_when_no_case_can_be_scored_any_more(self):
        evals.retrieval(self.repo, save_baseline=True)
        (self.repo / ".harness" / "evals" / "retrieval.toml").write_text('[[case]]\nid = "x"\n')   # no query
        result = evals.retrieval(self.repo)
        self.assertEqual(result["regressions"], ["hit_rate", "recall", "mrr"])
        self.assertTrue(result["cases"][0]["error"])

    def test_prepare_still_records_by_default(self):
        context.prepare(self.repo, "refund partial cancel rounding", task_type="debug")
        self.assertTrue((self.repo / ".harness" / "context" / "log.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
