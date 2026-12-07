from decimal import Decimal
from ledger import LedgerEngine, LineItem, RateTable

def test_basic_usd_journal():
    eng = LedgerEngine(RateTable())
    eng.post_journal('tx-1', '2026-05-01', [
        LineItem('cash', 'DEBIT', Decimal('100.00'), 'USD'),
        LineItem('revenue', 'CREDIT', Decimal('100.00'), 'USD'),
    ])
    assert eng.account_balance('cash') == Decimal('100.00')
    assert eng.account_balance('revenue') == Decimal('-100.00')
