from rules import FRAME_HEADER_SIZE, read_size

def decode_message(frame):
    body = frame[FRAME_HEADER_SIZE:]
    size = read_size(frame)
    if len(body) < size:
        raise ValueError("invalid message size")
    return body
