import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        self.assertFalse(service.can_order(True))

    def test_preserved_behavior(self):
        self.assertTrue(service.can_order(20))
        self.assertFalse(service.can_order(21))
