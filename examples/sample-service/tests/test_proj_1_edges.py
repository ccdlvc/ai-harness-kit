"""Boundary and negative tests for PROJ-1, written from the skeletons the harness generated from the
contract's edge cases."""
import unittest

from receipts import receipt_total, render_receipt


class Proj1Edges(unittest.TestCase):

    def test_edge_1_an_empty_receipt_totals_zero(self):  # EDGE-1
        self.assertEqual(receipt_total([]), 0)
        self.assertEqual(render_receipt([]), "Total: 0 EUR")

    def test_edge_2_a_free_item_counts_as_zero(self):  # EDGE-2
        self.assertEqual(receipt_total([0, 500]), 500)

    def test_edge_3_a_negative_price_is_refused(self):  # EDGE-3
        with self.assertRaises(ValueError):
            receipt_total([500, -1])

    def test_edge_4_a_currency_that_is_not_a_code_is_refused(self):  # EDGE-4
        for currency in ("", "eur", "EURO", "E1R"):
            with self.subTest(currency=currency), self.assertRaises(ValueError):
                render_receipt([1000], currency)


if __name__ == "__main__":
    unittest.main()
