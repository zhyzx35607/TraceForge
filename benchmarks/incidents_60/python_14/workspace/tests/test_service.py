import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        self.assertEqual(str(service.billing_end(2024, 2)), "2024-02-29")

    def test_preserved_behavior(self):
        self.assertEqual(str(service.billing_end(2023, 2)), "2023-02-28")
