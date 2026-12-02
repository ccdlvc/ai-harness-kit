"""Acceptance tests for PROJ-1, written from the skeletons the harness generated from the story: each states
its acceptance criterion's example as the ticket gives it."""
import unittest

from receipts import receipt_total, render_receipt


class Proj1Acceptance(unittest.TestCase):

    def test_ac_1_the_total_is_the_sum_of_item_prices(self):  # AC-1
        self.assertEqual(receipt_total([250, 750]), 1000)

    def test_ac_2_the_receipt_shows_the_total_with_the_currency_code(self):  # AC-2
        self.assertEqual(render_receipt([1000], "EUR"), "Total: 1000 EUR")


if __name__ == "__main__":
    unittest.main()
