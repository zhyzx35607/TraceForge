import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        self.assertEqual(service.serialize("count", 7), '{"count":7}')

    def test_preserved_behavior(self):
        self.assertEqual(service.serialize("state", "ready"), '{"state":"ready"}')
