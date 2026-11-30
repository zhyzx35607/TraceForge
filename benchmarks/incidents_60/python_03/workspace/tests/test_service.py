import unittest
from service import calculate
class CalculationTests(unittest.TestCase):
    def test_values(self): self.assertEqual(calculate([2, 3]), 5)
    def test_empty(self): self.assertEqual(calculate([]), 0)
