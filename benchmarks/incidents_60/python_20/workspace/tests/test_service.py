import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        self.assertEqual(service.pages_for(128), 2)

    def test_preserved_behavior(self):
        self.assertEqual(service.pages_for(129), 3)
