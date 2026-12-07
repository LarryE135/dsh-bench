class LedgerError(Exception):
    pass

class RateNotFoundError(LedgerError):
    pass

class BalanceError(LedgerError):
    pass

class JournalStateError(LedgerError):
    pass
