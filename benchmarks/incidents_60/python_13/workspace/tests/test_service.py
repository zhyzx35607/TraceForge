import unittest
import service


class IncidentTests(unittest.TestCase):
    def test_regression(self):
        from concurrent.futures import ThreadPoolExecutor
        cache = service.Cache()
        created = []
        def factory():
            created.append(1)
            return "value"
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: service.get_or_create(cache, "shared", factory), range(2)))
        self.assertEqual(results, ["value", "value"])
        self.assertEqual(created, [1])

    def test_preserved_behavior(self):
        cache = service.Cache()
        self.assertEqual(service.get_or_create(cache, "new", lambda: 19), 19)
