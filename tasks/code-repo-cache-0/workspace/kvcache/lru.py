from collections import OrderedDict

class LRUBucket:
    def __init__(self, capacity):
        self.capacity = capacity
        self.data = OrderedDict()

    def peek(self, key):
        return self.data.get(key)

    def get(self, key):
        return self.data.get(key)

    def put(self, key, entry):
        if key in self.data:
            self.data.move_to_end(key)
        elif len(self.data) >= self.capacity:
            self.data.popitem(last=False)
        self.data[key] = entry

    def delete(self, key):
        return self.data.pop(key, None) is not None

    def keys(self):
        return list(self.data.keys())
