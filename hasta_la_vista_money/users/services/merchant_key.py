"""Deterministic merchant key of a bank statement row.

Every statement parser builds the key through this module, so one merchant
collapses to one key regardless of terminal numbers, cities, card masks
and bank wording. Normalisation is pure text work: no ORM access here, so
parsers, services and data migrations share the same rules.
"""

from __future__ import annotations

import re
from typing import Final

from hasta_la_vista_money.constants import (
    MERCHANT_KEY_CITY_TOKENS,
    MERCHANT_KEY_COUNTRY_TOKENS,
    MERCHANT_KEY_CURRENCY_TOKENS,
    MERCHANT_KEY_MARKETPLACE_ALIASES,
    MERCHANT_KEY_MARKETPLACES,
    MERCHANT_KEY_MIN_LETTERS,
    MERCHANT_KEY_PERSON_TRANSFER_PATTERNS,
    MERCHANT_KEY_STORE_TYPE_TOKENS,
    MERCHANT_KEY_TECHNICAL_TOKENS,
    MERCHANT_KEY_WRAPPER_PATTERNS,
    TWO_HUNDRED_FIFTY,
)

_WORD_SEPARATOR: Final = re.compile(r'[^0-9A-Za-zА-Яа-яЁё]+')
_DIGITS: Final = re.compile(r'\d+')
_PLACE_TOKENS: Final = (
    MERCHANT_KEY_CITY_TOKENS
    | MERCHANT_KEY_COUNTRY_TOKENS
    | MERCHANT_KEY_STORE_TYPE_TOKENS
)
_MARKETPLACE_PATTERNS: Final = tuple(
    (
        token,
        re.compile(
            rf'(?<![0-9A-ZА-ЯЁ]){re.escape(token)}(?![0-9A-ZА-ЯЁ])',
        ),
    )
    for token in sorted(MERCHANT_KEY_MARKETPLACES, key=len, reverse=True)
)


def merchant_key(text: str | None) -> str:
    """Return the cleaned merchant key of a statement row text.

    Args:
        text: Description or purpose of the bank operation.

    Returns:
        Uppercase key without bank wrappers, technical tokens, card masks,
        numbers, cities and countries. A universal marketplace mentioned
        in the text is the key itself, so one platform never splits into
        a key per payment purpose. Empty when nothing identifies a
        merchant.
    """
    if not text:
        return ''
    words = _without_currency_tokens(_words(_without_wrappers(text)))
    words = _without_edge_tokens(_without_technical_tokens(words))
    if not words:
        return ''
    with_numbers = ' '.join(words).upper()
    without_numbers = ' '.join(
        cleaned
        for cleaned in (_DIGITS.sub('', word) for word in words)
        if cleaned
    ).upper()
    key = without_numbers
    if _letters_count(key) < MERCHANT_KEY_MIN_LETTERS:
        key = with_numbers
    if not _letters_count(key):
        return ''
    return _marketplace_key(_collapse_spaces(key))


def is_person_transfer(text: str | None) -> bool:
    """Return whether the row transfers money to a person, not a merchant.

    Args:
        text: Description or purpose of the bank operation.

    Returns:
        ``True`` for ``C2C``, own-account and phone/card transfers of any
        supported bank.
    """
    if not text:
        return False
    return any(
        pattern.search(text)
        for pattern in MERCHANT_KEY_PERSON_TRANSFER_PATTERNS
    )


def row_merchant_key(
    description: str | None,
    *,
    bank_hint: str | None = None,
) -> str:
    """Return the merchant key of a row, empty for person transfers.

    Args:
        description: Description of the bank operation.
        bank_hint: Bank label of the same operation, when the parser reads
            it from another row of the statement.

    Returns:
        Merchant key, or an empty string when any text of the row reads as
        a transfer, so a person's name never reaches a remembered
        category rule.
    """
    if is_person_transfer(description) or is_person_transfer(bank_hint):
        return ''
    return merchant_key(description)


def is_universal_marketplace(key: str) -> bool:
    """Return whether a merchant key belongs to a universal marketplace.

    Args:
        key: Merchant key built by :func:`merchant_key`.

    Returns:
        ``True`` when the key names a marketplace whose category changes
        from purchase to purchase.
    """
    normalized = key.strip().upper()
    return (
        normalized in MERCHANT_KEY_MARKETPLACES
        or normalized in MERCHANT_KEY_MARKETPLACE_ALIASES
    )


def _marketplace_key(key: str) -> str:
    for token, pattern in _MARKETPLACE_PATTERNS:
        if pattern.search(key):
            return MERCHANT_KEY_MARKETPLACE_ALIASES.get(token, token)
    return key[:TWO_HUNDRED_FIFTY]


def _without_wrappers(text: str) -> str:
    cleaned = text
    for pattern in MERCHANT_KEY_WRAPPER_PATTERNS:
        cleaned = pattern.sub(' ', cleaned)
    return cleaned


def _words(text: str) -> list[str]:
    return [word for word in _WORD_SEPARATOR.split(text) if word]


def _without_currency_tokens(words: list[str]) -> list[str]:
    return [
        word
        for word in words
        if word.upper() not in MERCHANT_KEY_CURRENCY_TOKENS
    ]


def _without_technical_tokens(words: list[str]) -> list[str]:
    return [
        word
        for word in words
        if word.upper() not in MERCHANT_KEY_TECHNICAL_TOKENS
    ]


def _without_edge_tokens(words: list[str]) -> list[str]:
    start = 0
    end = len(words)
    while start < end and _edge_holds_no_identity(words[start]):
        start += 1
    while end > start and _edge_holds_no_identity(words[end - 1]):
        end -= 1
    return words[start:end]


def _edge_holds_no_identity(word: str) -> bool:
    return not _DIGITS.sub('', word) or word.upper() in _PLACE_TOKENS


def _collapse_spaces(text: str) -> str:
    return ' '.join(text.split())


def _letters_count(text: str) -> int:
    return sum(1 for char in text if char.isalpha())
