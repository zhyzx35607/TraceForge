import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        with self.assertRaises(ValueError):
            service.advance("cancelled", "shipped")

    def test_preserved_behavior(self):
        self.assertEqual(service.advance("paid", "shipped"), "shipped")
