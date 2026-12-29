"""Acceptance tests for retrieval-test-budget: the retrieval tests pass on a machine that starts processes slowly,
and still fail when sync and query stop sharing one budget."""
import os
import time
import unittest
from unittest import mock

import test_retrieval_latency_acceptance as latency
import test_v0_8_1_acceptance as v0_8_1
from aiharness.knowledge import search


def failures(*tests: unittest.TestCase) -> list[str]:
    result = unittest.TestResult()
    unittest.TestSuite(tests).run(result)
    return [text for _, text in result.failures + result.errors]


class RetrievalTestBudgetAcceptance(unittest.TestCase):

    def test_ac_1_a_slow_process_start_fails_no_test_that_is_not_about_time(self):  # AC-1
        renamed = latency.RenameTest(
            "test_ac_5_a_renamed_or_deleted_document_is_never_returned_under_its_old_path")
        shared = v0_8_1.UnpinnedRulesTest("test_ac_8_sync_and_query_share_one_budget")
        with mock.patch.dict(os.environ, FAKE_RAG_START_SLEEP="1.1"):
            started = time.monotonic()
            found = failures(renamed, shared)
        self.assertEqual(len(found), 0, "\n".join(found))
        self.assertGreater(time.monotonic() - started, 6 * 1.1)   # the starts were slow: six in the first test

    def test_ac_2_a_query_with_a_budget_of_its_own_is_noticed(self):  # AC-2
        shared = v0_8_1.UnpinnedRulesTest("test_ac_8_sync_and_query_share_one_budget")
        frozen = mock.Mock(wraps=time, monotonic=lambda: 0.0)     # the sync takes nothing off: 60 s for each process
        with mock.patch.object(search, "time", frozen):
            found = failures(shared)
        self.assertEqual(len(found), 1, "\n".join(found))
        self.assertIn("60.0 not less than or equal to 59.5", found[0])


if __name__ == "__main__":
    unittest.main()
