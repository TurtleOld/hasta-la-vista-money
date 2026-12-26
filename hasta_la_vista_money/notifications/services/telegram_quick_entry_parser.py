import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Final

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import TransactionType

_AMOUNT_BODY: Final = (
    r'([+-])?\s*(\d{1,3}(?:[ \xa0]\d{3})+|\d+)(?:[.,](\d{1,2}))?'
)
_START_AMOUNT_RE: Final[re.Pattern[str]] = re.compile(
    rf'^\s*{_AMOUNT_BODY}\s+(.+?)\s*$',
)
_END_AMOUNT_RE: Final[re.Pattern[str]] = re.compile(
    rf'^(.+?)\s+{_AMOUNT_BODY}\s*$',
)


@dataclass(frozen=True)
class ParsedAmountText:
    amount: Decimal
    type_value: str
    text: str


def _build_amount(
    sign: str | None,
    int_part: str,
    frac_part: str | None,
) -> tuple[Decimal, str] | None:
    digits = int_part.replace(' ', '').replace('\xa0', '')
    normalized = f'{digits}.{frac_part}' if frac_part else digits
    try:
        amount = Decimal(normalized).quantize(Decimal('0.01'))
    except InvalidOperation:
        return None
    if amount < constants.TELEGRAM_MIN_TRANSACTION_AMOUNT:
        return None
    type_value = (
        TransactionType.INCOME if sign == '+' else TransactionType.EXPENSE
    )
    return amount, type_value


def parse_quick_entry_text(raw_text: str) -> ParsedAmountText | None:
    text = raw_text.strip()
    if not text:
        return None

    start_match = _START_AMOUNT_RE.match(text)
    if start_match is not None:
        sign, int_part, frac_part, remainder = start_match.groups()
        built = _build_amount(sign, int_part, frac_part)
        if built is not None and remainder.strip():
            return ParsedAmountText(
                amount=built[0],
                type_value=built[1],
                text=remainder.strip(),
            )

    end_match = _END_AMOUNT_RE.match(text)
    if end_match is not None:
        remainder, sign, int_part, frac_part = end_match.groups()
        built = _build_amount(sign, int_part, frac_part)
        if built is not None and remainder.strip():
            return ParsedAmountText(
                amount=built[0],
                type_value=built[1],
                text=remainder.strip(),
            )

    return None


def _match_single_account(
    candidate: str,
    accounts: Sequence[Account],
) -> Account | None:
    needle = candidate.strip().lower()
    if not needle:
        return None
    lowered = [(a, a.name_account.strip().lower()) for a in accounts]
    candidates = [
        [a for a, name in lowered if name == needle],
    ]
    if len(needle) >= constants.TELEGRAM_ACCOUNT_MATCH_MIN_LENGTH:
        candidates.extend(
            [
                [a for a, name in lowered if name.startswith(needle)],
                [a for a, name in lowered if needle in name],
            ],
        )
    for matches in candidates:
        if matches:
            return matches[0] if len(matches) == 1 else None
    return None


def match_account_in_text(
    text: str,
    accounts: Sequence[Account],
) -> tuple[Account | None, str]:
    tokens = text.split()
    if not tokens or not accounts:
        return None, text.strip()

    for length in range(len(tokens), 0, -1):
        start = len(tokens) - length
        candidate = ' '.join(tokens[start:])
        matched = _match_single_account(candidate, accounts)
        if matched is not None:
            remaining = ' '.join(tokens[:start]).strip()
            return matched, remaining or text.strip()

    for idx, token in enumerate(tokens):
        matched = _match_single_account(token, accounts)
        if matched is not None:
            remaining = ' '.join(
                (*tokens[:idx], *tokens[idx + 1 :]),
            ).strip()
            return matched, remaining or text.strip()

    return None, text.strip()
