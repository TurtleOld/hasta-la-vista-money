"""Locale-independent decimal entry for web forms."""

import re
from decimal import Decimal
from typing import Any

from django import forms
from django.core.exceptions import ValidationError

from hasta_la_vista_money import constants


class DecimalInput(forms.TextInput):
    def __init__(self, attrs: dict[str, Any] | None = None) -> None:
        super().__init__({'inputmode': 'decimal', **(attrs or {})})


class DecimalField(forms.DecimalField):
    widget = DecimalInput

    def to_python(self, value: Any) -> Decimal | None:  # type: ignore[override]
        if isinstance(value, str):
            normalized = _normalize_decimal(value.strip())
            if normalized is None:
                raise ValidationError(
                    self.error_messages['invalid'],
                    code='invalid',
                )
            value = normalized
        return super().to_python(value)


def _normalize_decimal(value: str) -> str | None:
    if not value:
        return value
    if re.fullmatch(constants.GROUPED_DECIMAL_PATTERN, value):
        value = value.translate(constants.DECIMAL_GROUPING_TRANSLATION)
    if not re.fullmatch(constants.DECIMAL_INPUT_PATTERN, value):
        return None
    return value.replace(',', '.')
