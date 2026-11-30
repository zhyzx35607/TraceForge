import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        class Offline:
            def lookup(self, sku):
                raise OSError("temporarily unavailable")
        with self.assertRaises(OSError):
            service.price(Offline(), "item")

    def test_preserved_behavior(self):
        self.assertIsNone(service.price(service.Inventory({}), "absent"))
