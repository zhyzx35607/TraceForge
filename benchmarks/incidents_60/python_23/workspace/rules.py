MAX_AGE = 30

class Clock:
    def __init__(self, wall, monotonic):
        self.wall = wall
        self.monotonic = monotonic
