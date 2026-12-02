"""Property tests for PROJ-1, written from the skeletons the harness generated from the contract's properties:
what must hold for every input, checked on generated ones (Hypothesis shrinks a failure to the smallest one)."""
import unittest

from hypothesis import given, strategies as st

from receipts import receipt_total, render_receipt

PRICES = st.lists(st.integers(min_value=0, max_value=10 ** 6), max_size=50)
CURRENCIES = st.sampled_from(["EUR", "USD", "VND", "JPY"])


class Proj1Properties(unittest.TestCase):

    @given(PRICES)
    def test_prop_1_total_is_the_sum_of_the_prices(self, prices):  # PROP-1
        self.assertEqual(receipt_total(prices), sum(prices))

    @given(PRICES, PRICES)
    def test_prop_1_totals_add_up_across_receipts(self, first, second):  # PROP-1
        self.assertEqual(receipt_total(first + second), receipt_total(first) + receipt_total(second))

    @given(PRICES, CURRENCIES)
    def test_prop_2_the_receipt_ends_with_the_total_and_currency(self, prices, currency):  # PROP-2
        self.assertEqual(render_receipt(prices, currency).split(" ")[-2:], [str(receipt_total(prices)), currency])


if __name__ == "__main__":
    unittest.main()
