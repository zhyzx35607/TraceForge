import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        store = service.FileStore("one\ntwo")
        self.assertEqual(service.first_line(store), "one")
        self.assertTrue(store.handle.closed)

    def test_preserved_behavior(self):
        self.assertEqual(service.first_line(service.FileStore("")), "")
