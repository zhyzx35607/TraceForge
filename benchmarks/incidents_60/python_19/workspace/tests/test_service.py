import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        pool = service.Pool()
        self.assertEqual(service.collect(pool, [1, 2, 3]), 3)
        self.assertFalse(pool.borrowed)

    def test_preserved_behavior(self):
        pool = service.Pool()
        self.assertEqual(service.collect(pool, []), 0)
        self.assertFalse(pool.borrowed)
