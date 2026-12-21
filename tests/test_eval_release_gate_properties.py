"""Property tests for eval-release-gate: the order of the A/B arms and the counts of a summary."""
import unittest

from proptest import given, integers, lists, sampled_from, texts
from aiharness import replay


class EvalGateProperties(unittest.TestCase):

    @given(integers(0, 10 ** 9), texts("abcdefgh-", min_size=1, max_size=10), integers(1, 12))
    def test_prop_1_the_arm_order_is_balanced_and_repeatable(self, seed, case, trials):  # PROP-1
        orders = replay.arm_order(seed, case, trials)
        self.assertEqual(len(orders), trials)
        for order in orders:
            self.assertEqual(sorted(order), ["bare", "kit"])
        kit_first = sum(order[0] == "kit" for order in orders)
        self.assertLessEqual(abs(kit_first - (trials - kit_first)), 1)
        self.assertEqual(replay.arm_order(seed, case, trials), orders)

    @given(lists(sampled_from(("pass", "fail", "blocked")), max_size=20))
    def test_prop_2_the_counts_add_up_to_the_trials(self, outcomes):  # PROP-2
        summary = replay._summary([{"outcome": outcome, "seconds": 1.0} for outcome in outcomes])
        self.assertEqual(summary["passes"] + summary["fails"] + summary["blocked"], len(outcomes))
        self.assertEqual(summary["passes"], outcomes.count("pass"))
        self.assertEqual(summary["blocked"], outcomes.count("blocked"))
        self.assertEqual(summary["trials"], len(outcomes))


if __name__ == "__main__":
    unittest.main()
