import unittest

from library import late_fee


class LateFeeTest(unittest.TestCase):
    def test_within_the_grace_period(self):  # AC-1
        self.assertEqual(late_fee(3), 0)

    def test_after_it(self):  # AC-2
        self.assertEqual(late_fee(5), 4)
