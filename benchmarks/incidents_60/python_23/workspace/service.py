from rules import Clock as Clock, MAX_AGE

def deadline(clock):
    return clock.wall + MAX_AGE

def expired(clock, end):
    return clock.wall >= end
