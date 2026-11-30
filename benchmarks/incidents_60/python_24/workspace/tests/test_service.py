import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        self.assertEqual(service.display_name({"name": None}), "(untitled)")

    def test_preserved_behavior(self):
        self.assertEqual(service.display_name({"name": " Ada "}), "Ada")
        self.assertEqual(service.display_name({"name": ""}), "")
