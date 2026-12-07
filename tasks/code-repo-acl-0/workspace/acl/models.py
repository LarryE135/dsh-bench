from dataclasses import dataclass

@dataclass(frozen=True)
class Rule:
    role: str
    effect: str   # 'ALLOW' or 'DENY'
    action: str   # e.g. 'read', 'write', '*'
    resource: str
