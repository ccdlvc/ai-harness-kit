"""Property tests for retrieval-latency: a search ends within its budget, `fallback` is null exactly when the
RAG answered, and the packs stay bounded."""
import json
import os
import time

from proptest import given, integers, sampled_from
from test_retrieval_latency_acceptance import QUERY, PackCase, RagCase
from aiharness import context


class SearchProperties(RagCase):

    @given(sampled_from((0, 0.3, 1.5, 4)), sampled_from((0, 0.3, 4)), sampled_from((1, 2)),
           sampled_from((0, 1)), runs=8)
    def test_prop_1_and_2_a_search_ends_within_its_budget_and_says_why(self, sync, query, budget, fails):  # PROP-1, PROP-2
        self.budget(budget)
        self.write("docs/a.md", f"# Refunds {time.monotonic_ns()}\n\nA carrier is refunded when a door fault.\n")
        with self.env(SYNC_SLEEP=sync, QUERY_SLEEP=query, QUERY_EXIT=fails):
            _, info, took = self.find()
        self.assertLessEqual(took, budget + 1)                                       # PROP-1
        self.assertIn(info["engine"], ("rag", "keyword"))
        self.assertEqual(info["fallback"] is None, info["engine"] == "rag")         # PROP-2
        self.assertIn(info["fallback"], (None, "sync_timeout", "sync_error", "query_timeout", "query_error"))


class PackProperties(PackCase):

    @given(integers(0, 120), integers(0, 4), runs=6)
    def test_prop_3_packs_stay_bounded(self, existing, old):  # PROP-3
        for f in self.packs():
            f.unlink()
        store = self.repo / ".harness" / "context" / "packs"
        store.mkdir(parents=True, exist_ok=True)
        now = time.time()
        for n in range(existing):                     # packs left by earlier prepares, some of them old
            path = store / f"p{n:06x}.json"
            path.write_text(json.dumps({"id": path.stem, "at": "", "light": n % 2 == 0, "items": {}}))
            age = (30 + n) * 3600 if n < old else n
            os.utime(path, (now - age, now - age))
        context.prepare(self.repo, QUERY, task_type_="docs", light=True)
        left = self.packs()
        kinds = [json.loads(f.read_text())["light"] for f in left]
        for light in (True, False):                   # hooks' packs and the others, counted apart
            self.assertLessEqual(kinds.count(light), context.PACKS_KEPT)
        self.assertTrue(all(now - f.stat().st_mtime <= context.PACK_HOURS * 3600 for f in left))


if __name__ == "__main__":
    import unittest
    unittest.main()
