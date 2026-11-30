from rules import rank_key

def rank(items):
    return sorted(items, key=lambda item: rank_key(item)[0])
