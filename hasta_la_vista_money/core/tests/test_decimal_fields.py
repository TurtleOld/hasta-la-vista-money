from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase
from django.utils import translation

from hasta_la_vista_money.core.decimal_fields import DecimalField


class DecimalFieldParsingTest(SimpleTestCase):
    def test_accepts_common_decimal_separators_in_each_locale(self) -> None:
        field = DecimalField()
        for language in ('ru', 'en'):
            with translation.override(language):
                for value in (
                    '80343.58',
                    '80343,58',
                    '80 343,58',
                    '80\xa0343,58',
                    '80\u202f343.58',
                ):
                    with self.subTest(language=language, value=value):
                        self.assertEqual(
                            field.clean(value),
                            Decimal('80343.58'),
                        )

    def test_rejects_malformed_numbers(self) -> None:
        field = DecimalField()
        for value in (
            '1__2',
            '1_000,25',
            '١٢',
            '1,234.56',
            '80 34,58',
            '0x100',
            'NaN',
            'Infinity',
        ):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                field.clean(value)

    def test_required_and_optional_empty_values(self) -> None:
        with self.assertRaises(ValidationError) as raised:
            DecimalField().clean('')
        self.assertEqual(raised.exception.code, 'required')
        self.assertIsNone(DecimalField(required=False).clean(''))
