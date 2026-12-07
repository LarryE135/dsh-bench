from decimal import Decimal
from .errors import BalanceError

def validate_lines(lines, base_lines):
    if not lines:
        raise BalanceError('empty journal')
    debit = Decimal('0')
    credit = Decimal('0')
    for item in lines:
        if Decimal(str(item.amount)) <= 0:
            raise BalanceError('non-positive amount')
        if item.side == 'DEBIT':
            debit += Decimal(str(item.amount))
        elif item.side == 'CREDIT':
            credit += Decimal(str(item.amount))
        else:
            raise BalanceError(f'invalid side {item.side}')
    if debit != credit:
        raise BalanceError(f'unbalanced: {debit} != {credit}')
