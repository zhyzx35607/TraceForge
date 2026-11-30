from threading import Lock

class Cache:
    def __init__(self):
        self.lock = Lock()
        self.values = {}
