from decimal import Decimal
from rules import CENT

def invoice_total(lines):
    return Decimal(sum(float(line) for line in lines)).quantize(CENT)
