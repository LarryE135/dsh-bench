from dataclasses import dataclass, field
from decimal import Decimal
from typing import List

@dataclass(frozen=True)
class LineItem:
    account: str
    side: str  # 'DEBIT' or 'CREDIT'
    amount: Decimal
    currency: str = 'USD'

@dataclass
class JournalEntry:
    tx_id: str
    on_date: str
    lines: List[LineItem]
    base_lines: List[tuple] = field(default_factory=list)
    reversed_by: str = ''
