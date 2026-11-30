import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        self.assertEqual(service.restore({"status": "interrupted"}), "queued")

    def test_preserved_behavior(self):
        self.assertEqual(service.restore({"status": "completed"}), "completed")
