import unittest

from receipts import receipt_total, render_receipt


class ReceiptTest(unittest.TestCase):
    def test_ac_1_total_is_sum_of_prices(self):  # AC-1
        self.assertEqual(receipt_total([250, 750]), 1000)

    def test_ac_2_receipt_shows_currency(self):  # AC-2
        self.assertEqual(render_receipt([1000], "EUR"), "Total: 1000 EUR")


if __name__ == "__main__":
    unittest.main()
