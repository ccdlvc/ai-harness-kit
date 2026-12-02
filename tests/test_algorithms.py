"""Group D algorithm upgrades: calibration (D2), pack assembly (D3), learned shares (D4), similarity (D5).
The delivery forecast (D1) is tested with the rest of the plan in test_plan.py."""
import unittest

from helpers import TempRepoCase
from aiharness import context, experience, feedback, util
from aiharness.judge import calibrate, ledger
from aiharness.util import append_jsonl


class SimilarityTest(unittest.TestCase):
    def test_stems_fold_common_variants(self):
        for a, b in [("refunds", "refund"), ("rounding", "rounded"), ("cancelled", "cancel"),
                     ("cancellation", "cancels"), ("payments", "payment"), ("policies", "policy"),
                     ("processes", "processing"), ("classes", "class")]:
            with self.subTest(a=a, b=b):
                self.assertEqual(util.stem(a), util.stem(b))
        for word in ("bus", "status", "analysis", "speed", "family"):
            self.assertEqual(util.stem(word), word)                          # left alone
        self.assertEqual(util.stem("business"), util.stem("businesses"))
        self.assertNotEqual(util.stem("mission"), util.stem("missing"))
        self.assertEqual(util.stem("functions"), util.stem("function"))

    def test_similarity_sees_variants_that_exact_words_miss(self):
        a, b = "refunds rounded on partial cancellation", "refund rounding partial cancel"
        self.assertEqual(util.similarity(a, b), 1.0)
        self.assertLess(util.jaccard(a, b), 0.5)
        self.assertEqual(util.similarity("hoàn tiền một phần", "hoàn tiền một phần"), 1.0)   # not only ASCII


class ExperienceRankingTest(TempRepoCase):
    def _record(self, rid, uses=0, wrong=0):
        experience.write_record(experience.personal_dir("project"), {
            "id": rid, "type": "failure", "project": self.repo.name, "reuse_scope": "project",
            "trigger": "refund amount wrong on partial cancel", "root_cause": "rounding",
            "resolution": "round half even", "confidence": "verified", "evidence": ["commit:abc"],
            "symbols": [], "use_count": uses, "wrong_count": wrong, "last_used": "2026-12-01"}, "")

    def test_a_lesson_that_was_wrong_ranks_below_an_untested_one(self):
        self._record("exp-a-wrong", wrong=1)                                  # first on disk
        self._record("exp-fresh")
        self._record("exp-proven", uses=3)
        hits = experience.recall(self.repo, "refunds rounded on partial cancellation")
        self.assertEqual([h["id"] for h in hits], ["exp-proven", "exp-fresh", "exp-a-wrong"])

    def test_promote_merges_only_on_exact_words(self):
        a = {"trigger": "cache invalidation after deploy", "root_cause": "", "resolution": ""}
        b = {"trigger": "cache invalidations before deploys", "root_cause": "", "resolution": ""}
        self.assertGreaterEqual(util.similarity(experience._key(a), experience._key(b)), 0.6)
        self.assertFalse(experience._same_lesson(a, b, 0.6))

    def test_feedback_clusters_paraphrases(self):
        events = [{"class": "style", "text": "stop adding comments to every function"},
                  {"class": "style", "text": "stopped adding comment on functions"},
                  {"class": "style", "text": "use tabs"}]
        self.assertEqual([len(c) for c in feedback._clusters(events)], [2, 1])


def _item(iid, source, words, title=None):
    text = " ".join(words)
    return {"id": iid, "source": source, "title": title or iid, "summary": text[:160], "full": text}


class PackAssemblyTest(unittest.TestCase):
    SHARES = {"rules": 20, "rag": 40, "code": 20, "experience": 20, "reserve": 0}

    def test_sources_interleave_by_rank(self):
        items = [_item("rules:inv", "rules", ["thin"]),
                 _item("rag:a", "rag", ["alpha"]), _item("rag:b", "rag", ["beta"]), _item("rag:c", "rag", ["gamma"]),
                 _item("graph:q", "code", ["delta"]), _item("exp:1", "experience", ["epsilon"])]
        ordered = context.interleave(items, self.SHARES)
        self.assertEqual([i["id"] for i in ordered], ["rules:inv", "rag:a", "graph:q", "exp:1", "rag:b", "rag:c"])

    def test_near_duplicates_are_dropped_and_long_items_skipped_not_fatal(self):
        words = ["refund", "partial", "cancel", "rounding", "card", "guarantee", "room"]
        items = [_item("rag:a#0", "rag", words), _item("rag:a#1", "rag", words[:-1] + ["rooms"]),
                 _item("rag:huge", "rag", ["long"], title="x" * 1000), _item("exp:1", "experience", ["epsilon"])]
        kept, _, used = context.fill(items, budget=200, header="Context", duplicate=0.8)
        self.assertEqual([i["id"] for i in kept], ["rag:a#0", "exp:1"])
        self.assertLessEqual(used, 200)

    def test_rules_and_incidents_are_never_deduplicated(self):
        trace = ["Traceback", "charge", "AssertionError", "expected", "pay"]
        items = [_item("runtime:1", "runtime", trace), _item("runtime:2", "runtime", trace),
                 _item("exp:1", "experience", ["boiler"] * 3), _item("exp:2", "experience", ["boiler"] * 3)]
        items[2]["summary"], items[3]["summary"] = "refund rounding → round half even", "slow login → add index"
        kept, _, _ = context.fill(items, budget=500, header="Context", duplicate=0.8)
        self.assertEqual([i["id"] for i in kept], ["runtime:1", "runtime:2", "exp:1", "exp:2"])


class LearnedSharesTest(TempRepoCase):
    SHARES = {"rules": 20, "rag": 15, "code": 40, "experience": 5, "reserve": 20}

    def _packs(self, n, expanded):
        log = self.repo / ".harness" / "context" / "log.jsonl"
        for _ in range(n):
            append_jsonl(log, {"kind": "pack", "task_type": "implement",
                               "injected": ["rules:invariants", "rag:a#0", "graph:query", "exp:e1"]})
            for iid in expanded:
                append_jsonl(log, {"kind": "expand", "id": iid})

    def test_shares_follow_what_the_agent_expands(self):
        self._packs(30, ["rag:a#0"])
        shares = context.learned_shares(self.repo, "implement", self.SHARES, {})
        self.assertGreater(shares["rag"], self.SHARES["rag"])
        self.assertLess(shares["code"], self.SHARES["code"])
        self.assertAlmostEqual(shares["rag"] + shares["code"] + shares["experience"], 60, places=6)
        self.assertEqual((shares["rules"], shares["reserve"]), (20, 20))

    def test_expansions_count_for_the_pack_that_injected_them(self):
        log = self.repo / ".harness" / "context" / "log.jsonl"
        for _ in range(25):
            append_jsonl(log, {"kind": "pack", "task_type": "discovery", "query": "line\u2028separator",
                               "injected": ["graph:cross", "exp:e1"]})
            append_jsonl(log, {"kind": "pack", "task_type": "implement", "injected": ["graph:query"]})
            append_jsonl(log, {"kind": "expand", "id": "graph:cross"})      # from the discovery pack before
        stats = context._pack_stats(self.repo, "discovery")
        self.assertEqual(len(stats), 25)
        self.assertEqual(stats[0][1], {"rag": 1, "code": 0, "experience": 0})   # graph:cross is a rag item

    def test_nothing_moves_before_enough_packs_or_when_off(self):
        self._packs(10, ["rag:a#0"])
        self.assertEqual(context.learned_shares(self.repo, "implement", self.SHARES, {}), self.SHARES)
        self._packs(30, ["rag:a#0"])
        off = {"context": {"adaptive_shares": False}}
        self.assertEqual(context.learned_shares(self.repo, "implement", self.SHARES, off), self.SHARES)


class CalibrationTest(TempRepoCase):
    def _decisions(self, labelled):
        for i, (p, label) in enumerate(labelled):
            entry = ledger.record(self.repo, feature="F1", stage=f"s{i}", kind="rank", task="pick",
                                  candidates=["a", "b"], result={"backend": "kev", "best_probability": p})
            ledger.label_outcome(self.repo, entry["id"], label, "test")

    def test_pool_adjacent_violators(self):
        fit = calibrate.isotonic([(0.1, 0), (0.2, 1), (0.3, 0), (0.4, 1), (0.4, 1)])
        self.assertEqual(fit, [(0.1, 0.0), (0.2, 0.5), (0.3, 0.5), (0.4, 1.0)])

    def test_thresholds_from_labelled_decisions(self):
        points = [round(0.5 + i * 0.0125, 4) for i in range(40)]           # 0.5 … 0.9875
        self._decisions([(p, "good" if p >= 0.7 else "bad") for p in points])
        result = calibrate.report(self.repo)["kev"]
        self.assertEqual((result["labelled"], result["wrong"]), (40, 16))
        self.assertEqual(result["suggested"], {"review": 0.7, "keep": 0.7, "auto": 0.7})
        self.assertIn("[judge.thresholds.kev]", calibrate.render(calibrate.report(self.repo)))

    def test_lowering_needs_wrong_decisions_and_little_data_suggests_nothing(self):
        self._decisions([(round(0.5 + i * 0.0125, 4), "good") for i in range(40)])
        result = calibrate.report(self.repo)["kev"]
        self.assertEqual(result["suggested"], {"review": 0.6, "keep": 0.75, "auto": 0.85})   # held at the defaults
        self.assertTrue(result["notes"])
        ledger_path = ledger.path(self.repo)
        ledger_path.write_text("\n".join(ledger_path.read_text().splitlines()[:10]) + "\n")
        self.assertIsNone(calibrate.report(self.repo)["kev"]["suggested"])

    def _evaluate(self, stage, checks, label):
        entry = ledger.record(self.repo, feature="F1", stage=stage, kind="evaluate", task="t", result={
            "backend": "kev", "checks": [{"check": c, "yes": p, "verdict": v} for c, p, v in checks]})
        ledger.label_outcome(self.repo, entry["id"], label, "test")

    def test_a_bad_label_blames_the_failing_checks_or_else_the_passing_ones(self):
        self._evaluate("story", [("a", 0.3, "reject"), ("b", 0.9, "auto-approve")], "bad")   # overridden catch
        self._evaluate("hld", [("c", 0.95, "auto-approve")], "bad")                           # a wrong pass
        self._evaluate("impact", [("d", 0.2, "reject")], "good")                              # a correct catch
        self.assertEqual(sorted(calibrate.pairs(ledger.read(self.repo))["kev"]),
                         [(0.2, 0, 0), (0.3, 1, 1), (0.9, 1, 0), (0.95, 0, 1)])

    def test_correct_catches_are_not_wrong_decisions(self):
        self.write(".harness/harness.toml", "version = 1\n[judge.thresholds.kev]\nreview = 0.5\nkeep = 0.95\n"
                                            "auto = 0.99\n")
        for i in range(30):
            self._evaluate(f"s{i}", [("x", 0.2, "reject")] if i < 6 else [("x", 0.9, "auto-approve")], "good")
        result = calibrate.report(self.repo)["kev"]
        self.assertEqual(result["wrong"], 0)
        self.assertEqual((result["suggested"]["keep"], result["suggested"]["auto"]), (0.95, 0.99))  # not lowered

    def test_thresholds_round_up(self):
        self.assertEqual(calibrate._ceil2(0.834), 0.84)
        self.assertEqual(calibrate._ceil2(0.7), 0.7)


if __name__ == "__main__":
    unittest.main()
