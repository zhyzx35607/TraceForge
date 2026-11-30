from rules import CAPACITY

def pages_for(items):
    return (items + CAPACITY) // CAPACITY
