import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        self.assertEqual(service.worker_count({"workers": 0}), 0)

    def test_preserved_behavior(self):
        self.assertEqual(service.worker_count({}), 4)
