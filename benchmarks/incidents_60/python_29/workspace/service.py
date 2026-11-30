class Totals:
    def __init__(self):
        self._items = []
        self._cached = None

    def add(self, value):
        self._items.append(value)

    def total(self):
        if self._cached is None:
            self._cached = sum(self._items)
        return self._cached
