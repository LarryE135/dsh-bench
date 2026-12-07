from dataclasses import dataclass
from typing import Any, Optional

@dataclass
class Entry:
    value: Any
    expires_at: Optional[float]
