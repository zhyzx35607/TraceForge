from rules import encode

def serialize(key, value):
    return encode({key: str(value)})
