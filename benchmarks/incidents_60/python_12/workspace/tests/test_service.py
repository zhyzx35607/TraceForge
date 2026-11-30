import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        def source():
            yield "one"
            raise AssertionError("preview overread")
        self.assertEqual(service.preview(source(), 1), ["one"])

    def test_preserved_behavior(self):
        self.assertEqual(service.preview(iter(["one", "two"]), 2), ["one", "two"])
