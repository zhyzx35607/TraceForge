import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        clock = service.Clock(wall=100, monotonic=0)
        end = service.deadline(clock)
        clock.wall = 10
        clock.monotonic = 31
        self.assertTrue(service.expired(clock, end))

    def test_preserved_behavior(self):
        clock = service.Clock(wall=100, monotonic=10)
        self.assertFalse(service.expired(clock, service.deadline(clock)))
