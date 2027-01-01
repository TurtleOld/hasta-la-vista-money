"""Wide and unknown statement rows wait for markup instead of a category.

A closed local rule names a category the parser can prove from the bank
text. Every other row — a platform purchase, a bank label like
``Прочие расходы``, a generic purchase — has no such proof, so it stays an
unresolved observation: no movement is posted and no category is invented
from the raw operation description.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any, ClassVar
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import (
    BankStatementRow,
    BankStatementUpload,
    User,
)
from hasta_la_vista_money.users.services.bank_statement import (
    StatementParseResult,
)


class StatementWideRuleMarkupTest(TestCase):
    """Broad and unknown operations never become a category."""

    fixtures: ClassVar[list[str]] = ['users.yaml']  # type: ignore[misc]

    user: ClassVar[User]
    account: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.get(pk=1)
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Основной',
            balance=Decimal('10000.00'),
            currency='RUB',
        )

    def setUp(self) -> None:
        self.service = (
            ApplicationContainer().users.bank_statement_import_service()
        )
        self.when = datetime(
            2026,
            3,
            1,
            12,
            tzinfo=timezone.get_current_timezone(),
        )

    def _import(
        self,
        bank: str,
        transactions: list[dict[str, Any]],
        file_hash: str = 'hash-1',
    ) -> BankStatementUpload:
        upload = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='statement.pdf',
            file_hash=file_hash,
        )
        with mock.patch(
            'hasta_la_vista_money.users.services.bank_statement_import.'
            'BankStatementParser',
        ) as parser:
            parser.return_value.parse.return_value = StatementParseResult(
                transactions=transactions,
                bank=bank,
            )
            self.service.import_statement(upload)
        return upload

    def _assert_only_marked_up(
        self,
        upload: BankStatementUpload,
        *,
        merchant_key: str,
    ) -> BankStatementRow:
        row = BankStatementRow.objects.get(upload=upload)
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertEqual(row.merchant_key, merchant_key)
        self.assertFalse(
            Transaction.objects.filter(account=self.account).exists(),
        )
        self.assertFalse(Category.objects.filter(user=self.user).exists())
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('10000.00'))
        return row

    def test_ozon_platform_purchase_waits_for_markup(self) -> None:
        upload = self._import(
            'ozon',
            [
                {
                    'date': self.when,
                    'amount': Decimal('-2561.00'),
                    'description': (
                        'Оплата товаров/услуг на Платформе Ozon, заказ № 0814.'
                    ),
                    'category_name': None,
                    'merchant_key': 'OZON',
                    'source_ref': '12110154130',
                    'source_ref_strength': 'weak',
                    'source': 'ozon',
                },
            ],
        )

        row = self._assert_only_marked_up(upload, merchant_key='OZON')
        self.assertIn('Платформе Ozon', row.description)

    def test_sberbank_other_expenses_wait_for_markup(self) -> None:
        upload = self._import(
            'sberbank',
            [
                {
                    'date': self.when,
                    'amount': Decimal('-2958.00'),
                    'description': 'Moscow Aliexpress.',
                    'category_name': None,
                    'suggested_category': 'Прочие расходы',
                    'merchant_key': 'ALIEXPRESS',
                    'source_ref': '311925',
                    'source_ref_strength': 'weak',
                },
            ],
        )

        row = self._assert_only_marked_up(upload, merchant_key='ALIEXPRESS')
        self.assertEqual(row.description, 'Moscow Aliexpress.')

    def test_generic_purchase_waits_for_markup(self) -> None:
        upload = self._import(
            'generic',
            [
                {
                    'date': self.when,
                    'amount': Decimal('-1500.00'),
                    'description': 'Покупка в магазине',
                    'category_name': None,
                    'merchant_key': 'ПОКУПКА В МАГАЗИНЕ',
                    'source_ref': None,
                    'source_ref_strength': 'weak',
                },
            ],
        )

        self._assert_only_marked_up(
            upload,
            merchant_key='ПОКУПКА В МАГАЗИНЕ',
        )

    def test_unknown_merchant_never_becomes_a_category_on_replay(
        self,
    ) -> None:
        rows = [
            {
                'date': self.when,
                'amount': Decimal('-500.00'),
                'description': 'MAGNIT 1234',
                'category_name': None,
                'merchant_key': 'MAGNIT',
                'source_ref': 'doc-1',
                'source_ref_strength': 'weak',
                'row_position': 0,
            },
        ]

        first = self._import('raiffeisen', rows, file_hash='hash-1')
        second = self._import('raiffeisen', rows, file_hash='hash-2')

        for upload in (first, second):
            self._assert_only_marked_up(upload, merchant_key='MAGNIT')
        self.assertFalse(
            Category.objects.filter(
                user=self.user,
                name__icontains='MAGNIT',
            ).exists(),
        )

    def test_unknown_bank_merchant_never_becomes_a_category(self) -> None:
        """A bank without closed rules leaves the raw merchant unresolved."""
        upload = self._import(
            'testbank',
            [
                {
                    'date': self.when,
                    'amount': Decimal('-500.00'),
                    'description': 'MAGNIT 1234',
                    'merchant_key': 'MAGNIT',
                    'source_ref': 'doc-9',
                    'source_ref_strength': 'weak',
                    'row_position': 0,
                },
            ],
        )

        self._assert_only_marked_up(upload, merchant_key='MAGNIT')

    def test_narrow_bank_rule_still_posts_the_movement(self) -> None:
        upload = self._import(
            'raiffeisen',
            [
                {
                    'date': self.when,
                    'amount': Decimal('50000.00'),
                    'description': 'Зачисление заработной платы',
                    'category_name': 'Заработная плата',
                    'source_ref': 'doc-2',
                    'source_ref_strength': 'weak',
                    'row_position': 0,
                },
            ],
        )

        row = BankStatementRow.objects.get(upload=upload)
        self.assertEqual(row.decision, BankStatementRow.Decision.NEW)
        transaction = Transaction.objects.get(account=self.account)
        self.assertEqual(
            transaction.category.name,
            'Заработная плата',
        )
        self.assertEqual(transaction.type, TransactionType.INCOME)
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('60000.00'))
