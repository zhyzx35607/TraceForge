from rules import FileStore as FileStore

def first_line(store):
    handle = store.open()
    return handle.readline().rstrip("\n")
