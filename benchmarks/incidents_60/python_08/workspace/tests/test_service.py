import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        ledger = service.Ledger()
        receipts = {}
        first = service.charge_once(ledger, receipts, "A", 75)
        self.assertEqual(service.charge_once(ledger, receipts, "A", 75), first)
        self.assertEqual(ledger.charges, [75])

    def test_preserved_behavior(self):
        ledger = service.Ledger()
        receipts = {}
        self.assertNotEqual(service.charge_once(ledger, receipts, "A", 75), service.charge_once(ledger, receipts, "B", 75))
