from datetime import datetime
from rules import LOCAL as LOCAL

def business_day(timestamp):
    return datetime.fromisoformat(timestamp).date()
