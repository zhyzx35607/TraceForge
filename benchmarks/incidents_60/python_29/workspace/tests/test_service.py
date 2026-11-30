import unittest
from service import Totals

class TotalsTests(unittest.TestCase):
    def test_recompute_after_add(self):
        totals = Totals()
        totals.add(2)
        self.assertEqual(totals.total(), 2)
        totals.add(3)
        self.assertEqual(totals.total(), 5)

    def test_empty(self):
        self.assertEqual(Totals().total(), 0)
