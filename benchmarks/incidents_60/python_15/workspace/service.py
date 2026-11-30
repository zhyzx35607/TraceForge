from rules import Inventory as Inventory, MissingProduct as MissingProduct

def price(inventory, sku):
    try:
        return inventory.lookup(sku)
    except Exception:
        return None
