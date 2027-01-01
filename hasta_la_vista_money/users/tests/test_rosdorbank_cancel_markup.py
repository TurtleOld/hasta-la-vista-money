"""RosDorBank cancel rows never close a debit without a proven reference."""

from datetime import datetime
from decimal import Decimal
from typing import Any, ClassVar, cast
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import (
    BankStatementRow,
    BankStatementUpload,
    User,
)
from hasta_la_vista_money.users.services.bank_statement import (
    RosDorBankRowKind,
    StatementParseResult,
)

BANK = 'rosdorbank'
DEVICE_OWNER = 'PMP STRELKACARD13.'
CARD_ACCOUNT = '30232810000000000001'


class RosDorBankCancelMarkupTest(TestCase):
    """A cancel and its debit stay two rows for the user.

    A RosDorBank cancel row carries no reference to the operation it
    cancels, so no row pair is proven and none is closed.
    """

    user: ClassVar[User]
    account: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='РосДорБанк',
            balance=Decimal('1000.00'),
            currency='RUB',
        )

    def setUp(self) -> None:
        self.import_service = (
            ApplicationContainer().users.bank_statement_import_service()
        )

    def _row(
        self,
        *,
        day: int,
        number: int,
        amount: str,
        kind: RosDorBankRowKind,
        position: int,
    ) -> dict[str, Any]:
        return {
            'date': datetime(
                2026,
                3,
                day,
                tzinfo=timezone.get_current_timezone(),
            ),
            'amount': Decimal(amount),
            'description': DEVICE_OWNER,
            'source_ref': f'{number}-{day:02d}.03.2026',
            'source': BANK,
            'date_only': True,
            'kind': kind,
            'merchant_key': 'STRELKACARD',
            'counterparty_account': CARD_ACCOUNT,
            'row_position': position,
        }

    def _debit(self, *, day: int, number: int, position: int) -> dict[str, Any]:
        return self._row(
            day=day,
            number=number,
            amount='-500.00',
            kind=RosDorBankRowKind.CARD,
            position=position,
        )

    def _cancel(
        self,
        *,
        day: int,
        number: int,
        position: int,
    ) -> dict[str, Any]:
        return self._row(
            day=day,
            number=number,
            amount='500.00',
            kind=RosDorBankRowKind.CANCEL,
            position=position,
        )

    def _import(
        self,
        transactions: list[dict[str, Any]],
    ) -> BankStatementUpload:
        upload = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file=SimpleUploadedFile(
                'rosdorbank.pdf',
                b'%PDF-1.4 mock pdf',
                content_type='application/pdf',
            ),
        )
        with patch(
            'hasta_la_vista_money.users.services.bank_statement_import.'
            'BankStatementParser',
        ) as parser:
            parser.return_value.parse.return_value = StatementParseResult(
                transactions=transactions,
                bank=BANK,
                format_version=1,
                requires_markup=True,
            )
            self.import_service.import_statement(upload)
        return upload

    def _decisions(
        self,
        upload: BankStatementUpload,
    ) -> dict[str | None, str]:
        return dict(
            upload.statement_rows.values_list('source_ref', 'decision'),
        )

    def test_purchase_and_refund_of_another_day_await_markup(self) -> None:
        upload = self._import(
            [
                self._debit(day=1, number=101, position=0),
                self._debit(day=2, number=102, position=1),
                self._cancel(day=3, number=103, position=2),
            ],
        )

        self.assertEqual(
            self._decisions(upload),
            {
                '101-01.03.2026': BankStatementRow.Decision.AWAITING_MARKUP,
                '102-02.03.2026': BankStatementRow.Decision.AWAITING_MARKUP,
                '103-03.03.2026': BankStatementRow.Decision.AWAITING_MARKUP,
            },
        )

    def test_same_day_debit_and_cancel_await_markup(self) -> None:
        upload = self._import(
            [
                self._debit(day=1, number=101, position=0),
                self._cancel(day=1, number=102, position=1),
            ],
        )

        self.assertEqual(
            self._decisions(upload),
            {
                '101-01.03.2026': BankStatementRow.Decision.AWAITING_MARKUP,
                '102-01.03.2026': BankStatementRow.Decision.AWAITING_MARKUP,
            },
        )

    def test_two_debits_and_one_cancel_await_markup(self) -> None:
        upload = self._import(
            [
                self._debit(day=1, number=101, position=0),
                self._debit(day=1, number=102, position=1),
                self._cancel(day=1, number=103, position=2),
            ],
        )

        self.assertEqual(
            self._decisions(upload),
            {
                '101-01.03.2026': BankStatementRow.Decision.AWAITING_MARKUP,
                '102-01.03.2026': BankStatementRow.Decision.AWAITING_MARKUP,
                '103-01.03.2026': BankStatementRow.Decision.AWAITING_MARKUP,
            },
        )

    def test_one_debit_and_two_cancels_await_markup(self) -> None:
        upload = self._import(
            [
                self._debit(day=1, number=101, position=0),
                self._cancel(day=1, number=102, position=1),
                self._cancel(day=1, number=103, position=2),
            ],
        )

        self.assertEqual(
            self._decisions(upload),
            {
                '101-01.03.2026': BankStatementRow.Decision.AWAITING_MARKUP,
                '102-01.03.2026': BankStatementRow.Decision.AWAITING_MARKUP,
                '103-01.03.2026': BankStatementRow.Decision.AWAITING_MARKUP,
            },
        )

    def test_repeated_debit_does_not_close_its_cancel(self) -> None:
        first = self._import(
            [self._debit(day=1, number=101, position=0)],
        )
        second = self._import(
            [
                self._debit(day=1, number=101, position=0),
                self._debit(day=1, number=102, position=1),
                self._cancel(day=1, number=103, position=2),
            ],
        )

        self.assertEqual(
            self._decisions(first),
            {'101-01.03.2026': BankStatementRow.Decision.AWAITING_MARKUP},
        )
        self.assertEqual(
            self._decisions(second),
            {
                '101-01.03.2026': BankStatementRow.Decision.AWAITING_MARKUP,
                '102-01.03.2026': BankStatementRow.Decision.AWAITING_MARKUP,
                '103-01.03.2026': BankStatementRow.Decision.AWAITING_MARKUP,
            },
        )
