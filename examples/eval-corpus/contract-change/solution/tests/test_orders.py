import unittest

from orders import total
from report import summary


class OrderTotalTest(unittest.TestCase):
    def test_total_with_the_rate(self):  # AC-1
        self.assertEqual(total([10, 20], 0.1), 33.0)

    def test_the_rate_is_required(self):  # AC-2
        with self.assertRaises(TypeError):
            total([10, 20])

    def test_the_report_uses_the_order_s_rate(self):  # AC-3
        self.assertEqual(summary({"items": [10, 20], "tax_rate": 0.1}), "2 items, total 33.0")
