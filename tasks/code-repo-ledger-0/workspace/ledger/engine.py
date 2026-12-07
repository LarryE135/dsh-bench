from decimal import Decimal, ROUND_HALF_UP
from .errors import JournalStateError
from .models import JournalEntry, LineItem
from .store import JournalStore
from .validator import validate_lines

class LedgerEngine:
    def __init__(self, rate_table, store=None):
        self.rates = rate_table
        self.store = store or JournalStore()

    def to_base(self, amount, currency, on_date):
        rate = self.rates.get_rate(currency, on_date)
        return Decimal(str(round(float(amount) * float(rate), 2)))

    def post_journal(self, tx_id, on_date, lines):
        existing = self.store.get(tx_id)
        if existing is not None:
            return existing
        base_lines = [(ln.account, ln.side, self.to_base(ln.amount, ln.currency, on_date)) for ln in lines]
        validate_lines(lines, base_lines)
        entry = JournalEntry(tx_id=tx_id, on_date=on_date, lines=list(lines), base_lines=base_lines)
        self.store.save(entry)
        return entry

    def reverse_journal(self, tx_id, rev_tx_id, on_date):
        orig = self.store.get(tx_id)
        if orig is None:
            raise JournalStateError(f'missing {tx_id}')
        flipped = [
            LineItem(account=ln.account, side=('CREDIT' if ln.side == 'DEBIT' else 'DEBIT'),
                     amount=ln.amount, currency=ln.currency)
            for ln in orig.lines
        ]
        rev = self.post_journal(rev_tx_id, on_date, flipped)
        orig.reversed_by = rev_tx_id
        return rev

    def account_balance(self, account):
        total = Decimal('0.00')
        for entry in self.store.all_entries():
            for acc, side, amt in entry.base_lines:
                if acc == account:
                    total += amt if side == 'DEBIT' else -amt
        return total
