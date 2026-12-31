from collections import OrderedDict


def view(shop, item, user, language):
    return shop + "/" + item, user


class Shelf(OrderedDict):
    def __init__(self, capacity):
        super().__init__()
        self.capacity = capacity

    def store(self, key, data):
        self[key] = data
        if len(self) > self.capacity:
            self.popitem(last=False)
