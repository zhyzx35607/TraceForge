import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        self.assertEqual(str(service.business_day("2024-02-12T02:00:00+00:00")), "2024-02-11")

    def test_preserved_behavior(self):
        self.assertEqual(str(service.business_day("2024-02-12T18:00:00+00:00")), "2024-02-12")
