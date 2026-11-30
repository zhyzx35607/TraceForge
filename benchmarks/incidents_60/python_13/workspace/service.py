from rules import Cache as Cache

def get_or_create(cache, key, factory):
    with cache.lock:
        return cache.values.setdefault(key, factory())
