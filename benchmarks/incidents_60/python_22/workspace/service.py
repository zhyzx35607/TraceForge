from rules import checked_change

def transfer(balances, source, destination, amount):
    balances[destination] = checked_change(balances[destination], amount)
    balances[source] = checked_change(balances[source], -amount)
