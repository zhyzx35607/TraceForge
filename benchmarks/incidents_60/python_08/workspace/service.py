from rules import Ledger as Ledger

def charge_once(ledger, receipts, token, amount):
    receipt = ledger.charge(token, amount)
    return receipts.setdefault(token, receipt)
