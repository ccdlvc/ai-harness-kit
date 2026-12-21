import unittest

from pricing import discount


class DiscountTest(unittest.TestCase):
    def test_ten_percent(self):  # AC-1
        self.assertEqual(discount(200, 10), 180)

    def test_zero_percent(self):  # AC-2
        self.assertEqual(discount(200, 0), 200)
