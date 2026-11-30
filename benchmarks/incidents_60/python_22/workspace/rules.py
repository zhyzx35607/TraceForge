def checked_change(balance, delta):
    balance += delta
    if balance < 0:
        raise ValueError("negative balance")
    return balance
