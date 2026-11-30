import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        with self.assertRaises(ValueError):
            service.decode_message(bytes([0, 2]) + b"yes")
        with self.assertRaises(ValueError):
            service.decode_message(b"")

    def test_preserved_behavior(self):
        self.assertEqual(service.decode_message(bytes([0, 3]) + b"yes"), b"yes")
