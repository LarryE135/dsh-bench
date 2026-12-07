class JournalStore:
    def __init__(self):
        self._entries = {}

    def get(self, tx_id):
        return self._entries.get(tx_id)

    def save(self, entry):
        self._entries[entry.tx_id] = entry

    def all_entries(self):
        return list(self._entries.values())
