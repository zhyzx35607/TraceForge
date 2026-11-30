FRAME_HEADER_SIZE = 2

def read_size(frame):
    return int.from_bytes(frame[:FRAME_HEADER_SIZE], "big")
