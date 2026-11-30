import json

def encode(record):
    return json.dumps(record, sort_keys=True, separators=(",", ":"))
