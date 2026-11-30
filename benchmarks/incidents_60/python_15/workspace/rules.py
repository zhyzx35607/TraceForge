class MissingProduct(Exception):
    pass

class Inventory:
    def __init__(self, data):
        self.data = data

    def lookup(self, sku):
        if sku not in self.data:
            raise MissingProduct(sku)
        return self.data[sku]
