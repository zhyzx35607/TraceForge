# Concurrent cache clients rebuild an entry already created under lock

Call the cache factory only for misses, while holding the cache lock.

Preserve the existing public contract and tests.
