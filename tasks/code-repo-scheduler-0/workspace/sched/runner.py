from .graph import validate_dag
from .pool import WorkerPool
from .retry import run_with_retry
from .state import TaskStatus

class DAGRunner:
    def __init__(self, capacity=4):
        self.pool = WorkerPool(capacity)
        self.tasks = {}
        self.deps = {}
        self.retries = {}
        self.status = {}
        self.attempts = {}

    def add_task(self, name, fn, deps=(), max_retries=0):
        self.tasks[name] = fn
        self.deps[name] = list(deps)
        self.retries[name] = max_retries
        self.status[name] = TaskStatus.PENDING
        self.attempts[name] = 0

    def run_all(self):
        validate_dag(self.deps)
        results = {}
        while True:
            ready = [n for n, st in self.status.items()
                     if st == TaskStatus.PENDING and all(self.status[p] == TaskStatus.SUCCESS for p in self.deps[n])]
            if not ready:
                break
            for name in sorted(ready):
                self.status[name] = TaskStatus.RUNNING
                self.pool.acquire()
                try:
                    val, att = run_with_retry(self.tasks[name], self.retries[name])
                    self.attempts[name] = att
                    results[name] = val
                    self.status[name] = TaskStatus.SUCCESS
                    self.pool.release()
                except Exception:
                    self.status[name] = TaskStatus.FAILED
        return results
