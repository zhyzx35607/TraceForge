import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        self.assertEqual(service.rank([("beta", 10), ("alpha", 10)]), [("alpha", 10), ("beta", 10)])

    def test_preserved_behavior(self):
        self.assertEqual(service.rank([("alpha", 2), ("beta", 3)])[0], ("beta", 3))
