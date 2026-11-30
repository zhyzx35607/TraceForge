from datetime import datetime
from rules import LOCAL

def business_day(timestamp):
    return datetime.fromisoformat(timestamp).date()
