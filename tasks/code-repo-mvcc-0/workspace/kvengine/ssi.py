class SSIGraph:
    def __init__(self):
        self.committed = []

    def clear(self):
        self.committed.clear()

    def try_commit(self, tx, commit_ts):
        # Bug: only tracks commits, never checks rw-antidependencies or cycles.
        self.committed.append((tx.nid, commit_ts))
        return True
