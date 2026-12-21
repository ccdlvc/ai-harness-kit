import unittest

from shipping import fee


class FeeTest(unittest.TestCase):
    def test_under_the_threshold(self):  # AC-1
        self.assertEqual(fee(99), 5)

    def test_at_the_threshold(self):  # AC-2
        self.assertEqual(fee(100), 0)
