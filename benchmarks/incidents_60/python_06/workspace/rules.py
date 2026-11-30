BAD_RECORD = "corrupt"

class Lease:
    def __init__(self):
        self.released = False

    def release(self):
        self.released = True
