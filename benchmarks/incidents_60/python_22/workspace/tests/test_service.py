import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        balances = {"left": 3, "right": 5}
        with self.assertRaises(ValueError):
            service.transfer(balances, "left", "right", 4)
        self.assertEqual(balances, {"left": 3, "right": 5})

    def test_preserved_behavior(self):
        balances = {"left": 3, "right": 5}
        service.transfer(balances, "left", "right", 2)
        self.assertEqual(balances, {"left": 1, "right": 7})
