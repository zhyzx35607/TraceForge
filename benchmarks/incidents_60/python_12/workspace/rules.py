from itertools import islice

def first(source, limit):
    return list(islice(source, limit))
