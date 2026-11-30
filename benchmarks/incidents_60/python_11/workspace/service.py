from rules import DEFAULT_WORKERS

def worker_count(config):
    return config.get("workers") or DEFAULT_WORKERS
