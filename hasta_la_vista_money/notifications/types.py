from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User


@dataclass(frozen=True)
class RuleNotification:
    owner: 'User | None'
    kind: str
    severity: str
    dedup_key: str
    title: str
    message: str
    masked_message: str
    action_url: str
    action_label: str
    currency: str = ''
    payload: Mapping[str, Any] = field(default_factory=dict)
    is_critical: bool = False
