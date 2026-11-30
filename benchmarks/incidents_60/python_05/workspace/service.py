from rules import ALLOWED

def advance(current, requested):
    if requested not in ALLOWED:
        raise ValueError("illegal transition")
    return requested
