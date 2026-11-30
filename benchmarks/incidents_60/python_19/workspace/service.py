from rules import Pool as Pool

def collect(pool, tasks):
    handles = [pool.borrow() for _ in tasks]
    if handles:
        pool.release(handles[-1])
    return len(handles)
