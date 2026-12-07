from decimal import Decimal
from .errors import RateNotFoundError

class RateTable:
    def __init__(self, base_currency='USD'):
        self.base_currency = base_currency
        self._rows = []

    def add_rate(self, currency, effective_date, rate):
        self._rows.append((currency, str(effective_date), Decimal(str(rate))))

    def get_rate(self, currency, on_date):
        if currency == self.base_currency:
            return Decimal('1')
        for cur, dt, rate in self._rows:
            if cur == currency and dt < str(on_date):
                return rate
        raise RateNotFoundError(f'no rate for {currency} on {on_date}')
