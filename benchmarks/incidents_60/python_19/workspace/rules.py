class Pool:
    def __init__(self):
        self.borrowed = set()

    def borrow(self):
        handle = object()
        self.borrowed.add(handle)
        return handle

    def release(self, handle):
        self.borrowed.remove(handle)
