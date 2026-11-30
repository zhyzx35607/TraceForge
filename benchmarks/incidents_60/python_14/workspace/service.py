from datetime import date
from rules import last_day

def billing_end(year, month):
    return date(year, month, min(28, last_day(year, month)))
