import io

class FileStore:
    def __init__(self, raw):
        self.handle = io.StringIO(raw)

    def open(self):
        return self.handle
