from rules import RECOVERABLE as RECOVERABLE

def restore(checkpoint):
    status = checkpoint["status"]
    return "queued" if status == "running" else status
