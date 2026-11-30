from rules import BAD_RECORD, Lease as Lease

def decode(lease, record):
    if record == BAD_RECORD:
        raise ValueError("invalid record")
    lease.release()
    return record.upper()
