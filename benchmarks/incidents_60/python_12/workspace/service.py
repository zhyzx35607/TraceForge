from rules import first

def preview(source, limit):
    return first(list(source), limit)
