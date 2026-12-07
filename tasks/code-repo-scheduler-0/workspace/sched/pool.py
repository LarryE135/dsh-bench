class WorkerPool:
    def __init__(self, capacity=4):
        self.capacity = capacity
        self.in_use = 0

    def acquire(self):
        if self.in_use >= self.capacity:
            raise RuntimeError('pool exhausted')
        self.in_use += 1

    def release(self):
        self.in_use = max(0, self.in_use - 1)
