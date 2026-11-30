from rules import MAX_QUANTITY

def can_order(quantity):
    return isinstance(quantity, int) and 1 <= quantity <= MAX_QUANTITY
