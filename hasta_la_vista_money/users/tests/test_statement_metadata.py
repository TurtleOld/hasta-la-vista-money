"""Metadata a bank statement prints about itself.

The currency, the period and the closing balance are read from the
document; the account currency is never assumed for them.
"""

from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from hasta_la_vista_money.users.models import BankStatementUpload
from hasta_la_vista_money.users.services.bank_statement import (
    ClosingBalanceParse,
    _currency_from_account_number,
    _currency_from_text,
    _OzonBankParser,
    _RaiffeisenBankParser,
    _RosDorBankParser,
    _SberbankParser,
    closing_balance_parse_state,
)

FIXTURES = Path(__file__).parent / 'fixtures'


class AccountNumberCurrencyTest(SimpleTestCase):
    def test_cbr_currency_code_comes_from_the_account_number(self) -> None:
        cases: tuple[tuple[str | None, str | None], ...] = (
            ('40817810000000000001', 'RUB'),
            ('40817840000000000001', 'USD'),
            ('40817978000000000001', 'EUR'),
            ('40817850000000000001', None),
            ('4081781000000000000', None),
            ('', None),
            (None, None),
        )
        for account_number, currency in cases:
            with self.subTest(account_number=account_number):
                self.assertEqual(
                    _currency_from_account_number(account_number),
                    currency,
                )

    def test_currency_is_not_read_from_an_operation_description(
        self,
    ) -> None:
        text = 'Оплата покупки 1000.00 RUB Jsgnkkmk. Осуществлен через СБП.'

        self.assertIsNone(_currency_from_text(text))

    def test_currency_is_read_next_to_the_label(self) -> None:
        text = 'Валюта\nRUB\n\nОписание операции 100.00 USD'

        self.assertEqual(_currency_from_text(text), 'RUB')


class RosDorBankMetadataTest(SimpleTestCase):
    def test_currency_comes_from_the_statement_account(self) -> None:
        result = _RosDorBankParser(
            FIXTURES / 'rosdorbank_statement.pdf',
        ).parse()

        self.assertEqual(result.closing_balance_currency, 'RUB')


class SberbankMetadataTest(SimpleTestCase):
    def test_currency_comes_from_the_statement_header(self) -> None:
        result = _SberbankParser(FIXTURES / 'sberbank_statement.pdf').parse()

        self.assertEqual(result.closing_balance_currency, 'RUB')


class RaiffeisenMetadataTest(SimpleTestCase):
    def test_currency_comes_from_the_statement_header(self) -> None:
        result = _RaiffeisenBankParser(
            FIXTURES / 'raiffeisen_statement.pdf',
        ).parse()

        self.assertEqual(result.closing_balance_currency, 'RUB')
        self.assertEqual(result.closing_balance, Decimal('0.00'))
        self.assertEqual(result.closing_balance_semantics, 'closing_day')


class ClosingBalanceParseStateTest(SimpleTestCase):
    def test_a_printed_balance_the_parser_misses_is_a_parser_gap(self) -> None:
        result = _SberbankParser(FIXTURES / 'sberbank_statement.pdf').parse()

        self.assertIsNone(result.closing_balance)
        self.assertEqual(
            result.closing_balance_parse,
            BankStatementUpload.BalanceParse.UNRECOGNISED,
        )

    def test_a_read_balance_is_reported_as_extracted(self) -> None:
        result = _OzonBankParser(FIXTURES / 'ozon_statement.pdf').parse()

        self.assertEqual(
            result.closing_balance_parse,
            BankStatementUpload.BalanceParse.EXTRACTED,
        )

    def test_a_statement_without_the_word_balance_reports_absence(self) -> None:
        state = closing_balance_parse_state(
            'Операции:\n10.03.2026 Покупка 100.00',
            None,
        )

        self.assertEqual(state, ClosingBalanceParse.ABSENT)

    def test_unreadable_text_reports_an_unknown_outcome(self) -> None:
        self.assertEqual(
            closing_balance_parse_state('', None),
            ClosingBalanceParse.UNKNOWN,
        )

    def test_a_balance_word_that_names_no_closing_balance_stays_unknown(
        self,
    ) -> None:
        state = closing_balance_parse_state(
            'Входящий остаток 100,00\nМагазин «Новый Баланс»',
            None,
        )

        self.assertEqual(state, ClosingBalanceParse.UNKNOWN)

    def test_an_unread_closing_balance_is_a_parser_gap(self) -> None:
        state = closing_balance_parse_state(
            'Остаток на 01.07.2026',
            None,
            date(2026, 7, 1),
        )

        self.assertEqual(state, ClosingBalanceParse.UNRECOGNISED)

    def test_an_opening_balance_is_not_a_parser_gap(self) -> None:
        state = closing_balance_parse_state(
            'Начальный остаток на 01.03.2026 100,00',
            None,
            date(2026, 3, 1),
        )

        self.assertEqual(state, ClosingBalanceParse.UNKNOWN)

    def test_an_opening_balance_on_the_previous_line_is_no_guard(self) -> None:
        state = closing_balance_parse_state(
            'Начальный остаток 0,00\nОстаток на 31.03.2026 100,00',
            None,
            date(2026, 3, 31),
        )

        self.assertEqual(state, ClosingBalanceParse.UNRECOGNISED)

    def test_a_balance_column_header_is_not_a_parser_gap(self) -> None:
        state = closing_balance_parse_state(
            'СУММА В РУБЛЯХ\nОСТАТОК СРЕДСТВ\nСумма в валюте операции',
            None,
            date(2026, 3, 31),
        )

        self.assertEqual(state, ClosingBalanceParse.UNKNOWN)


class OzonMetadataTest(SimpleTestCase):
    def test_statement_prints_period_balance_and_currency(self) -> None:
        result = _OzonBankParser(FIXTURES / 'ozon_statement.pdf').parse()

        self.assertEqual(result.closing_balance_currency, 'RUB')
        self.assertEqual(result.account_number, '40807316575152382827')
        self.assertEqual(result.period_start, date(2026, 10, 17))
        self.assertEqual(result.period_end, date(2026, 10, 28))
        self.assertEqual(result.closing_balance, Decimal('50.50'))
        self.assertEqual(result.closing_balance_date, date(2026, 10, 28))
        self.assertEqual(result.closing_balance_semantics, 'closing_day')

    def test_metadata_reads_only_the_header_and_totals_pages(self) -> None:
        parser = _OzonBankParser(FIXTURES / 'ozon_statement.pdf')

        with patch(
            'hasta_la_vista_money.users.services.bank_statement.extract_text',
        ) as extract:
            extract.return_value = ''
            parser._read_metadata_text()

        self.assertEqual(extract.call_count, 1)
        self.assertEqual(
            extract.call_args.kwargs['page_numbers'],
            [0, 7],
        )

    def test_balance_without_its_own_period_keeps_no_date(self) -> None:
        balance, closing_date = _OzonBankParser._extract_closing(
            'Исходящий остаток: 100.00 ₽',
            None,
        )

        self.assertEqual(balance, Decimal('100.00'))
        self.assertIsNone(closing_date)
