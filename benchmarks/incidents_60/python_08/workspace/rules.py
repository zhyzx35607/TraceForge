class Ledger:
    def __init__(self):
        self.charges = []

    def charge(self, token, amount):
        self.charges.append(amount)
        return len(self.charges)
