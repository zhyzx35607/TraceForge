import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        self.assertEqual(str(service.invoice_total(["2.675"])), "2.68")

    def test_preserved_behavior(self):
        self.assertEqual(str(service.invoice_total(["0.20", "0.10"])), "0.30")
