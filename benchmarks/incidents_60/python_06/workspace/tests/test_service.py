import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        lease = service.Lease()
        with self.assertRaises(ValueError):
            service.decode(lease, "corrupt")
        self.assertTrue(lease.released)

    def test_preserved_behavior(self):
        lease = service.Lease()
        self.assertEqual(service.decode(lease, "sample"), "SAMPLE")
        self.assertTrue(lease.released)
