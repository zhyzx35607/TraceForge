def last_day(year, month):
    from calendar import monthrange
    return monthrange(year, month)[1]
