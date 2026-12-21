"""Property tests for feature-state-concurrency: operations spread over threads lose nothing."""
import threading
import unittest

from helpers import TempRepoCase
from proptest import given, lists, sampled_from
from aiharness import feature, intake

OPERATIONS = lists(sampled_from(("question", "question", "paste", "assume", "resolve")), min_size=2, max_size=12)
THREADS = 4


class ConcurrentOperations(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.write(".harness/harness.toml", "version = 1\n")
        self.runs = 0

    def apply(self, fid, operation, n):
        if operation == "question":
            feature.add_question(self.repo, fid, f"q{n}", "product", ["impact"])
        elif operation == "paste":
            intake.add_paste(self.repo, fid, "story", f"text {n}")
        else:  # on the first question, when there is one yet
            try:
                (feature.assume if operation == "assume" else feature.resolve)(self.repo, fid, "Q1", f"a{n}")
            except feature.FeatureError:
                pass

    @given(OPERATIONS, runs=25)
    def test_prop_1_threads_lose_nothing(self, operations):  # PROP-1
        self.runs += 1
        fid = f"P{self.runs}"
        feature.init_feature(self.repo, fid)
        start = threading.Barrier(THREADS)

        def work(mine):
            start.wait()
            for n, operation in mine:
                self.apply(fid, operation, n)
        numbered = list(enumerate(operations))
        threads = [threading.Thread(target=work, args=(numbered[k::THREADS],)) for k in range(THREADS)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
            self.assertFalse(thread.is_alive(), "a thread is still waiting for the lock")
        state = feature.load(self.repo, fid)
        ids = [q["id"] for q in state["questions"]]
        self.assertEqual(len(ids), operations.count("question"))
        self.assertEqual(len(set(ids)), len(ids), "no id twice")
        self.assertEqual(sorted(q["text"] for q in state["questions"]),
                         sorted(f"q{n}" for n, op in numbered if op == "question"))
        snapshots = [e["snapshot"] for e in state["intake"]]
        self.assertEqual(len(snapshots), operations.count("paste"))
        self.assertEqual(len(set(snapshots)), len(snapshots), "no snapshot twice")


if __name__ == "__main__":
    unittest.main()
