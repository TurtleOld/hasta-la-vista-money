"""Tests for finance account views."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar, cast
from zoneinfo import ZoneInfo

from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
from django.core.handlers.wsgi import WSGIRequest
from django.db import connection
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse, reverse_lazy
from django.utils import timezone

from hasta_la_vista_money import constants
from hasta_la_vista_money.constants import (
    ACCOUNT_TYPE_CREDIT,
    ACCOUNT_TYPE_CREDIT_CARD,
    ACCOUNT_TYPE_DEPOSIT,
)
from hasta_la_vista_money.deposits.models import (
    Deposit,
    DepositPrincipalEvent,
)
from hasta_la_vista_money.finance_account.factories import AccountFactory
from hasta_la_vista_money.finance_account.models import (
    Account,
    Bank,
    StatementPeriodCoverage,
    TransferMoneyLog,
)
from hasta_la_vista_money.finance_account.tests.helpers import (
    setup_container_for_request,
)
from hasta_la_vista_money.finance_account.views import (
    AccountCreateView,
    AccountView,
    ChangeAccountView,
    DeleteAccountView,
    FinancesFilter,
    TransferMoneyAccountView,
    _day_label,
    _finances_categories,
    _finances_transactions,
    _group_finances_by_day,
)
from hasta_la_vista_money.receipts.models import Product, Receipt, Seller
from hasta_la_vista_money.receipts.repositories import ProductCategoryRepository
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import (
    BankStatementRow,
    BankStatementUpload,
    FamilyGroupMembership,
    User,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.core.types import RequestWithContainer
    from hasta_la_vista_money.users.views import AuthRequest


class TestAccountView(TestCase):
    """Test cases for AccountView."""

    fixtures = [
        'users.yaml',
        'finance_account.yaml',
        'categories.yaml',
        'transactions.yaml',
    ]

    def setUp(self) -> None:
        """Set up test data."""
        self.user = User.objects.get(id=1)
        self.factory = RequestFactory()

    def test_account_view_get_context_data(self) -> None:
        """Test AccountView get_context_data method."""
        self.client.force_login(self.user)
        url = reverse('finance_account:list')
        response = self.client.get(url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertIn('finance_account', response.context)
        self.assertIn('add_account_form', response.context)
        self.assertIn('transfer_money_form', response.context)
        self.assertIn('transfer_money_log', response.context)
        self.assertIn('sum_all_accounts', response.context)
        self.assertIn('sum_all_accounts_in_group', response.context)
        self.assertIn('credit_balances_in_group', response.context)
        self.assertIn('deposit_balances_in_group', response.context)

    def test_account_view_separates_summary_balances_by_account_type(
        self,
    ) -> None:
        AccountFactory(
            user=self.user,
            type_account=constants.ACCOUNT_TYPE_DEBIT,
            balance=Decimal('101.00'),
        )
        AccountFactory(
            user=self.user,
            type_account=ACCOUNT_TYPE_CREDIT_CARD,
            balance=Decimal('202.00'),
        )
        Account.objects.create_deposit(
            user=self.user,
            name_account='Test deposit',
            bank=Bank.objects.get(pk=1),
            balance=Decimal('303.00'),
            currency='RUB',
        )

        self.client.force_login(self.user)
        response = self.client.get(reverse('finance_account:list'))

        request = cast('RequestWithContainer', response.wsgi_request)
        account_service = request.container.core.account_service()
        accounts = Account.objects.by_user(self.user)
        self.assertEqual(
            response.context['sum_all_accounts_in_group'],
            account_service.get_balances_by_currency(accounts.debit()),
        )
        self.assertEqual(
            response.context['credit_balances_in_group'],
            account_service.get_balances_by_currency(accounts.credit()),
        )
        self.assertEqual(
            response.context['deposit_balances_in_group'],
            account_service.get_balances_by_currency(
                accounts.filter(type_account=ACCOUNT_TYPE_DEPOSIT),
            ),
        )

    def test_account_view_unauthenticated(self) -> None:
        """Test AccountView for unauthenticated user."""
        url = reverse('finance_account:list')
        response = self.client.get(url)
        self.assertEqual(response.status_code, constants.REDIRECTS)

    def test_account_view_with_groups(self) -> None:
        """Test AccountView with user groups."""
        group = Group.objects.create(name='Test Group')
        self.user.groups.add(group)

        self.client.force_login(self.user)
        url = reverse('finance_account:list')
        response = self.client.get(url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertIn('user_groups', response.context)

    def test_account_view_context_methods(self) -> None:
        """Test context data structure of AccountView."""
        view = AccountView()
        view.request = cast('AuthRequest', self.factory.get('/'))
        view.request.user = self.user
        view.request.session = self.client.session
        setup_container_for_request(view.request)

        view.object_list = view.get_queryset()
        context = view.get_context_data()

        self.assertIn('accounts', context)
        self.assertIn('user_groups', context)
        self.assertIn('add_account_form', context)
        self.assertIn('transfer_money_form', context)
        self.assertIn('transfer_money_log', context)
        self.assertIn('sum_all_accounts', context)
        self.assertIn('sum_all_accounts_in_group', context)
        self.assertIn('credit_balances_in_group', context)
        self.assertIn('deposit_balances_in_group', context)

    def test_last_operations_include_transfers(self) -> None:
        from_account = Account.objects.get(pk=1)
        to_account = Account.objects.get(pk=2)
        transfer = TransferMoneyLog.objects.create(
            user=self.user,
            from_account=from_account,
            to_account=to_account,
            amount=Decimal('125.00'),
            exchange_date=timezone.now(),
        )

        self.client.force_login(self.user)
        response = self.client.get(reverse('finance_account:list'))

        operations = [
            item
            for day in response.context['last_operations']
            for item in day.items
        ]
        transfer_operation = next(
            item for item in operations if item.key == f'transfer-{transfer.pk}'
        )
        self.assertEqual(transfer_operation.source, 'transfer')
        self.assertEqual(transfer_operation.amount, Decimal())
        self.assertEqual(transfer_operation.transfer_amount, transfer.amount)
        self.assertEqual(
            transfer_operation.transfer_from_account_name,
            from_account.name_account,
        )
        self.assertEqual(
            transfer_operation.transfer_to_account_name,
            to_account.name_account,
        )


class TestAccountPageCreditDebt(TestCase):
    """The account page reports credit debt from the account balance."""

    user: ClassVar[User]
    sberbank: ClassVar[Bank]
    card: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='creditpageuser',
            password='testpass123',  # nosec B106: test-only password
        )
        cls.sberbank = Bank.objects.get(code='SBERBANK')
        cls.card = Account.objects.create(
            user=cls.user,
            name_account='Кредитная СберКарта',
            balance=Decimal('81529.43'),
            limit_credit=Decimal('100000.00'),
            currency='RUB',
            type_account=ACCOUNT_TYPE_CREDIT_CARD,
            bank=cls.sberbank,
        )

    def test_total_credit_debt_is_limit_minus_balance(self) -> None:
        self.client.force_login(self.user)

        response = self.client.get(reverse('finance_account:list'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(
            response.context['total_credit_debt'],
            Decimal('18470.57'),
        )


class TestFinancesView(TestCase):
    """Test cases for the combined finances view."""

    user: ClassVar[User]
    account: ClassVar[Account]
    other_account: ClassVar[Account]
    expense_category: ClassVar[Category]
    receipt: ClassVar[Receipt]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='finances-user',
            password='testpass123',  # nosec B106: test-only password
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Card',
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        cls.other_account = Account.objects.create(
            user=cls.user,
            name_account='Cash',
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        cls.expense_category = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=cls.user,
            account=cls.other_account,
            category=cls.expense_category,
            amount=Decimal('50.00'),
            date=timezone.now(),
        )
        seller = Seller.objects.create(user=cls.user, name_seller='Shop')
        cls.receipt = Receipt.objects.create(
            user=cls.user,
            account=cls.account,
            seller=seller,
            receipt_date=timezone.now(),
            operation_type=1,
            total_sum=Decimal('120.00'),
        )
        product = Product.objects.create(
            user=cls.user,
            product_name='Milk',
            category=ProductCategoryRepository().get_or_create_category(
                user=cls.user,
                name='Groceries',
            ),
            price=Decimal('120.00'),
            quantity=Decimal('1.00'),
            amount=Decimal('120.00'),
        )
        cls.receipt.product.add(product)

    def setUp(self) -> None:
        self.factory = RequestFactory()

    def test_finances_include_receipt_as_single_expense(self) -> None:
        request = self.factory.get('/finance/')
        request.user = self.user
        setup_container_for_request(request)

        transactions = _finances_transactions(
            request=request,
            users=[self.user],
            finances_filter=FinancesFilter(),
        )
        receipt_transactions = [tx for tx in transactions if tx.is_receipt]

        self.assertEqual(len(receipt_transactions), 1)
        self.assertEqual(receipt_transactions[0].amount, Decimal('-120.00'))
        self.assertEqual(
            receipt_transactions[0].category_name,
            'Покупки по чекам',
        )
        self.assertEqual(
            receipt_transactions[0].category_key,
            'receipt',
        )

    def test_finances_categories_include_receipt_category(self) -> None:
        categories = _finances_categories([self.user])

        self.assertIn(
            'receipt',
            {category.key for category in categories},
        )

    def test_finances_filter_receipts_by_account_and_category(self) -> None:
        request = self.factory.get('/finance/')
        request.user = self.user
        setup_container_for_request(request)
        finances_filter = FinancesFilter(
            account_ids=[self.account.pk],
            category_keys=['receipt'],
        )

        transactions = _finances_transactions(
            request=request,
            users=[self.user],
            finances_filter=finances_filter,
        )

        self.assertEqual(len(transactions), 1)
        self.assertTrue(transactions[0].is_receipt)
        self.assertEqual(
            transactions[0].account_name,
            self.account.name_account,
        )

    def test_finances_include_transfers_as_neutral_operations(self) -> None:
        transfer = TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=self.other_account,
            amount=Decimal('75.00'),
            exchange_date=timezone.now(),
            notes='Card to cash',
        )
        request = self.factory.get('/finance/?type=transfer')
        request.user = self.user
        setup_container_for_request(request)

        transactions = _finances_transactions(
            request=request,
            users=[self.user],
            finances_filter=FinancesFilter(type='transfer'),
        )

        self.assertEqual(len(transactions), 1)
        self.assertEqual(transactions[0].key, f'transfer-{transfer.pk}')
        self.assertEqual(transactions[0].amount, Decimal())
        self.assertEqual(transactions[0].abs_amount, Decimal('75.00'))
        self.assertTrue(transactions[0].is_transfer)
        self.assertEqual(
            transactions[0].transfer_from_account_name,
            self.account.name_account,
        )
        self.assertEqual(
            transactions[0].transfer_to_account_name,
            self.other_account.name_account,
        )
        self.assertTrue(transactions[0].can_edit)
        self.assertEqual(transactions[0].detail_url, '')

    def test_finances_render_deposit_transfer_as_read_only_row(self) -> None:
        bank, _ = Bank.objects.get_or_create(
            code='SBERBANK',
            defaults={'name': 'Сбербанк', 'is_system': True},
        )
        deposit_account = Account.objects.create_deposit(
            user=self.user,
            name_account='Вклад',
            bank=bank,
            currency='RUB',
            balance=Decimal('100.00'),
        )
        deposit = Deposit.objects.create(
            account=deposit_account,
            name='Вклад',
            bank=bank,
        )
        event = DepositPrincipalEvent.objects.create(
            deposit=deposit,
            type=DepositPrincipalEvent.Type.FUNDING,
            amount=Decimal('100.00'),
            effective_on=date(2026, 1, 10),
            source_account=self.account,
        )
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=deposit_account,
            amount=Decimal('100.00'),
            exchange_date=timezone.now(),
            deposit_principal_event=event,
        )
        request = self.factory.get('/finance/?type=transfer')
        request.user = self.user
        setup_container_for_request(request)

        transactions = _finances_transactions(
            request=request,
            users=[self.user],
            finances_filter=FinancesFilter(type='transfer'),
        )

        self.assertEqual(len(transactions), 1)
        row = transactions[0]
        self.assertFalse(row.can_edit)
        self.assertEqual(
            row.detail_url,
            reverse('deposits:detail', kwargs={'pk': deposit.pk}),
        )
        request.META['CSRF_COOKIE'] = 'csrf'
        html = render_to_string(
            'finance_account/partials/_finances_row.html',
            {'tx': row, 'request': request},
            request=request,
        )
        self.assertEqual(html.count(row.detail_url), 1)
        self.assertNotIn('finances-row-actions-swipe is-danger', html)
        self.assertNotIn('transfer_delete', html)

    def test_finances_render_plain_transfer_with_actions(self) -> None:
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=self.other_account,
            amount=Decimal('75.00'),
            exchange_date=timezone.now(),
        )
        request = self.factory.get('/finance/?type=transfer')
        request.user = self.user
        setup_container_for_request(request)
        row = _finances_transactions(
            request=request,
            users=[self.user],
            finances_filter=FinancesFilter(type='transfer'),
        )[0]

        request.META['CSRF_COOKIE'] = 'csrf'
        html = render_to_string(
            'finance_account/partials/_finances_row.html',
            {'tx': row, 'request': request},
            request=request,
        )

        self.assertIn(row.delete_url, html)
        self.assertNotIn('—', html)

    def test_finances_filter_transfers_by_account(self) -> None:
        transfer = TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=self.other_account,
            amount=Decimal('80.00'),
            exchange_date=timezone.now(),
        )
        request = self.factory.get('/finance/')
        request.user = self.user
        setup_container_for_request(request)

        transactions = _finances_transactions(
            request=request,
            users=[self.user],
            finances_filter=FinancesFilter(
                type='transfer',
                account_ids=[self.other_account.pk],
            ),
        )

        self.assertEqual(len(transactions), 1)
        self.assertEqual(transactions[0].key, f'transfer-{transfer.pk}')

    def test_finances_searches_transaction_by_spaced_amount(self) -> None:
        transaction = Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=self.user,
            account=self.account,
            category=self.expense_category,
            amount=Decimal('116000.00'),
            date=timezone.now(),
        )
        request = self.factory.get('/finance/?q=116%20000')
        request.user = self.user
        setup_container_for_request(request)

        transactions = _finances_transactions(
            request=request,
            users=[self.user],
            finances_filter=FinancesFilter(q='116 000'),
        )

        self.assertEqual(
            [item.source_id for item in transactions],
            [transaction.pk],
        )

    def test_finances_searches_transfer_by_amount(self) -> None:
        transfer = TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=self.other_account,
            amount=Decimal('116000.00'),
            exchange_date=timezone.now(),
        )
        request = self.factory.get('/finance/?q=116000')
        request.user = self.user
        setup_container_for_request(request)

        transactions = _finances_transactions(
            request=request,
            users=[self.user],
            finances_filter=FinancesFilter(q='116000'),
        )

        self.assertEqual(
            [item.source_id for item in transactions],
            [transfer.pk],
        )

    def test_finances_searches_receipt_by_decimal_amount(self) -> None:
        self.receipt.total_sum = Decimal('116000.50')
        self.receipt.save(update_fields=['total_sum'])
        request = self.factory.get('/finance/?q=116%20000%2C50')
        request.user = self.user
        setup_container_for_request(request)

        transactions = _finances_transactions(
            request=request,
            users=[self.user],
            finances_filter=FinancesFilter(q='116 000,50'),
        )

        self.assertEqual(len(transactions), 1)
        self.assertTrue(transactions[0].is_receipt)

    def test_finances_search_field_has_stable_id_for_htmx_focus(self) -> None:
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('finances'),
            HTTP_HX_REQUEST='true',
        )

        self.assertContains(response, 'id="finances-search"')

    def test_transfer_delete_view_reverses_balances(self) -> None:
        transfer = TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=self.other_account,
            amount=Decimal('90.00'),
            exchange_date=timezone.now(),
        )
        self.account.balance = Decimal('910.00')
        self.account.save(update_fields=['balance'])
        self.other_account.balance = Decimal('1090.00')
        self.other_account.save(update_fields=['balance'])

        self.client.force_login(self.user)
        response = self.client.post(
            reverse('finance_account:transfer_delete', args=[transfer.pk]),
        )

        self.assertRedirects(response, reverse('finances'))
        self.account.refresh_from_db()
        self.other_account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertEqual(self.other_account.balance, Decimal('1000.00'))
        self.assertFalse(
            TransferMoneyLog.objects.filter(pk=transfer.pk).exists(),
        )

    def test_transfer_delete_view_rejects_deposit_side(self) -> None:
        """Deleting a deposit-backed transfer shows an error, not a 500."""
        deposit_account = Account.objects.create_deposit(
            user=self.user,
            name_account='Deposit',
            bank=self.account.bank,
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        transfer = TransferMoneyLog.objects.create(
            user=self.user,
            from_account=deposit_account,
            to_account=self.other_account,
            amount=Decimal('90.00'),
            exchange_date=timezone.now(),
        )

        self.client.force_login(self.user)
        response = self.client.post(
            reverse('finance_account:transfer_delete', args=[transfer.pk]),
        )

        self.assertRedirects(response, reverse('finances'))
        deposit_account.refresh_from_db()
        self.other_account.refresh_from_db()
        self.assertEqual(deposit_account.balance, Decimal('1000.00'))
        self.assertEqual(self.other_account.balance, Decimal('1000.00'))
        self.assertTrue(
            TransferMoneyLog.objects.filter(pk=transfer.pk).exists(),
        )
        stored_messages = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(
            any('вкладом' in message for message in stored_messages),
            stored_messages,
        )

    def test_finances_filter_accepts_explicit_date_range(self) -> None:
        request = self.factory.get(
            '/finance/?date_from=2026-01-01&date_to=2026-01-31',
        )

        finances_filter = FinancesFilter.from_request(request)

        self.assertEqual(
            finances_filter.date_range(),
            (date(2026, 1, 1), date(2026, 1, 31)),
        )
        self.assertIn('date_from=01%2F01%2F2026', finances_filter.query_string)
        self.assertIn('date_to=31%2F01%2F2026', finances_filter.query_string)

    def test_finances_filter_accepts_legacy_date_aliases(self) -> None:
        request = self.factory.get(
            '/finance/?date_after=2026-02-01&date_before=2026-02-28',
        )

        finances_filter = FinancesFilter.from_request(request)

        self.assertEqual(
            finances_filter.date_range(),
            (date(2026, 2, 1), date(2026, 2, 28)),
        )
        self.assertIn('date_from=01%2F02%2F2026', finances_filter.query_string)
        self.assertIn('date_to=28%2F02%2F2026', finances_filter.query_string)

    def test_finances_toolbar_renders_date_chip_with_native_date_input(
        self,
    ) -> None:
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('finances'),
            HTTP_HX_REQUEST='true',
        )

        self.assertContains(response, 'data-finances-date-native')
        self.assertContains(response, 'type="date"')
        self.assertContains(response, 'Конкретная дата')

    def test_selecting_day_shows_formatted_date_on_active_chip(self) -> None:
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('finances'),
            {'date_from': '2026-03-15', 'date_to': '2026-03-15'},
            HTTP_HX_REQUEST='true',
        )

        self.assertContains(response, '15.03.2026')

    def test_selecting_day_does_not_mark_month_preset_active(self) -> None:
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('finances'),
            {'date_from': '2026-03-15', 'date_to': '2026-03-15'},
            HTTP_HX_REQUEST='true',
        )

        self.assertNotContains(
            response,
            'finances-pop-option is-active" data-finances-set='
            '"finances-period" data-finances-value="m"',
        )

    def test_general_reset_returns_to_current_month_label(self) -> None:
        self.assertEqual(FinancesFilter().period_label, 'Текущий месяц')

    def test_invalid_date_url_falls_back_to_default_period(self) -> None:
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('finances'),
            {'date_from': 'not-a-date', 'date_to': 'also-bad'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'Текущий месяц')

    def test_selecting_day_disables_period_and_keeps_facets(self) -> None:
        request = self.factory.get(
            '/finance/?date_from=2026-03-15&date_to=2026-03-15'
            f'&period=m&type=expense&account={self.account.pk}',
        )

        finances_filter = FinancesFilter.from_request(request)

        self.assertEqual(
            finances_filter.selected_date,
            date(2026, 3, 15),
        )
        self.assertNotIn('period=', finances_filter.query_string)
        self.assertIn('type=expense', finances_filter.query_string)
        self.assertIn(
            f'account={self.account.pk}',
            finances_filter.query_string,
        )

    def test_selecting_period_disables_day(self) -> None:
        request = self.factory.get('/finance/?period=w')

        finances_filter = FinancesFilter.from_request(request)

        self.assertIsNone(finances_filter.selected_date)
        self.assertIn('period=w', finances_filter.query_string)
        self.assertNotIn('date_from', finances_filter.query_string)

    def test_finances_filter_currency_validation_and_query_string(
        self,
    ) -> None:
        valid_request = self.factory.get('/finance/?currency=USD')
        valid_filter = FinancesFilter.from_request(valid_request)
        self.assertEqual(valid_filter.currency, 'USD')
        self.assertTrue(valid_filter.is_active)
        self.assertIn('currency=USD', valid_filter.query_string)

        invalid_request = self.factory.get('/finance/?currency=INVALID')
        invalid_filter = FinancesFilter.from_request(invalid_request)
        self.assertEqual(invalid_filter.currency, '')
        self.assertFalse(invalid_filter.is_active)
        self.assertNotIn('currency=', invalid_filter.query_string)

    def test_finances_view_filters_by_currency_and_renders_chip(self) -> None:
        self.client.force_login(self.user)
        usd_account = Account.objects.create(
            user=self.user,
            name_account='USD Card',
            balance=Decimal('100.00'),
            currency='USD',
        )
        rub_tx = Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=self.user,
            account=self.account,
            category=self.expense_category,
            amount=Decimal('111.00'),
            date=timezone.now(),
        )
        usd_tx = Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=self.user,
            account=usd_account,
            category=self.expense_category,
            amount=Decimal('222.00'),
            date=timezone.now(),
        )

        response = self.client.get(
            reverse('finances'),
            {'currency': 'USD', 'type': 'expense'},
        )

        self.assertEqual(response.status_code, 200)
        row_ids = [row.source_id for row in response.context['transactions']]
        self.assertIn(usd_tx.pk, row_ids)
        self.assertNotIn(rub_tx.pk, row_ids)
        self.assertContains(
            response,
            f'href="{reverse("finances")}?type=expense"',
        )
        self.assertContains(response, 'data-finances-clear-currency')

    def test_day_filter_includes_all_sources_and_excludes_neighboring_days(
        self,
    ) -> None:
        target_day = date(2026, 3, 15)
        target_moment = datetime(2026, 3, 15, 12, 0, tzinfo=UTC)
        neighbor_moment = datetime(2026, 3, 16, 12, 0, tzinfo=UTC)

        target_tx = Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=self.user,
            account=self.account,
            category=self.expense_category,
            amount=Decimal('10.00'),
            date=target_moment,
        )
        Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=self.user,
            account=self.account,
            category=self.expense_category,
            amount=Decimal('20.00'),
            date=neighbor_moment,
        )
        self.receipt.receipt_date = target_moment
        self.receipt.save(update_fields=['receipt_date'])
        target_transfer = TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=self.other_account,
            amount=Decimal('30.00'),
            exchange_date=target_moment,
        )
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=self.other_account,
            amount=Decimal('40.00'),
            exchange_date=neighbor_moment,
        )

        request = self.factory.get('/finance/')
        request.user = self.user
        setup_container_for_request(request)

        transactions = _finances_transactions(
            request=request,
            users=[self.user],
            finances_filter=FinancesFilter(
                date_from=target_day,
                date_to=target_day,
            ),
        )

        keys = {tx.key for tx in transactions}
        self.assertEqual(
            keys,
            {
                f'expense-{target_tx.pk}',
                f'transfer-{target_transfer.pk}',
                f'receipt-{self.receipt.pk}',
            },
        )

    def test_day_filter_combines_with_facets_via_and(self) -> None:
        target_day = date(2026, 3, 15)
        target_moment = datetime(2026, 3, 15, 12, 0, tzinfo=UTC)
        matching = Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=self.user,
            account=self.account,
            category=self.expense_category,
            amount=Decimal('500.00'),
            date=target_moment,
        )
        Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=self.user,
            account=self.other_account,
            category=self.expense_category,
            amount=Decimal('500.00'),
            date=target_moment,
        )
        Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=self.user,
            account=self.account,
            category=self.expense_category,
            amount=Decimal('10.00'),
            date=target_moment,
        )

        request = self.factory.get('/finance/')
        request.user = self.user
        setup_container_for_request(request)

        transactions = _finances_transactions(
            request=request,
            users=[self.user],
            finances_filter=FinancesFilter(
                date_from=target_day,
                date_to=target_day,
                type='expense',
                account_ids=[self.account.pk],
                min_amount=Decimal('100.00'),
            ),
        )

        self.assertEqual(
            [tx.key for tx in transactions],
            [f'expense-{matching.pk}'],
        )

    def test_day_filter_or_within_accounts_and_categories(self) -> None:
        target_day = date(2026, 3, 15)
        target_moment = datetime(2026, 3, 15, 12, 0, tzinfo=UTC)
        other_category = Category.objects.create(
            user=self.user,
            name='Transport',
            type=TransactionType.EXPENSE,
        )
        first_tx = Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=self.user,
            account=self.account,
            category=self.expense_category,
            amount=Decimal('10.00'),
            date=target_moment,
        )
        second_tx = Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=self.user,
            account=self.other_account,
            category=other_category,
            amount=Decimal('10.00'),
            date=target_moment,
        )
        self.receipt.receipt_date = target_moment
        self.receipt.save(update_fields=['receipt_date'])

        request = self.factory.get('/finance/')
        request.user = self.user
        setup_container_for_request(request)

        transactions = _finances_transactions(
            request=request,
            users=[self.user],
            finances_filter=FinancesFilter(
                date_from=target_day,
                date_to=target_day,
                account_ids=[self.account.pk, self.other_account.pk],
                category_keys=[
                    f'expense-{self.expense_category.pk}',
                    f'expense-{other_category.pk}',
                    'receipt',
                ],
            ),
        )

        keys = {tx.key for tx in transactions}
        self.assertEqual(
            keys,
            {
                f'expense-{first_tx.pk}',
                f'expense-{second_tx.pk}',
                f'receipt-{self.receipt.pk}',
            },
        )

    def test_day_label_uses_active_timezone(self) -> None:
        with timezone.override(ZoneInfo('Pacific/Kiritimati')):
            today = timezone.localdate()
            self.assertEqual(_day_label(today), 'Сегодня')
            self.assertEqual(
                _day_label(today - timedelta(days=1)),
                'Вчера',
            )

    def test_transaction_near_utc_midnight_grouped_by_local_day(
        self,
    ) -> None:
        moment = datetime(2026, 3, 10, 23, 0, tzinfo=UTC)
        local_day = moment.astimezone(ZoneInfo('Pacific/Kiritimati')).date()
        self.assertNotEqual(local_day, moment.date())

        tx = Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=self.user,
            account=self.account,
            category=self.expense_category,
            amount=Decimal('15.00'),
            date=moment,
        )

        with timezone.override(ZoneInfo('Pacific/Kiritimati')):
            groups = _group_finances_by_day(
                [
                    tx_row
                    for tx_row in _finances_transactions(
                        request=self._authed_request(),
                        users=[self.user],
                        finances_filter=FinancesFilter(period='all'),
                    )
                    if tx_row.source_id == tx.pk
                ],
            )

        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].date, local_day)

    def test_dst_zone_sets_correct_local_day_boundary(self) -> None:
        berlin = ZoneInfo('Europe/Berlin')
        moment = datetime(2026, 3, 28, 23, 30, tzinfo=UTC)
        local_day = moment.astimezone(berlin).date()
        self.assertNotEqual(local_day, moment.date())

        tx = Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=self.user,
            account=self.account,
            category=self.expense_category,
            amount=Decimal('15.00'),
            date=moment,
        )

        with timezone.override(berlin):
            request = self._authed_request()
            same_day = _finances_transactions(
                request=request,
                users=[self.user],
                finances_filter=FinancesFilter(
                    date_from=local_day,
                    date_to=local_day,
                ),
            )
            previous_day = _finances_transactions(
                request=request,
                users=[self.user],
                finances_filter=FinancesFilter(
                    date_from=moment.date(),
                    date_to=moment.date(),
                ),
            )

        self.assertIn(f'expense-{tx.pk}', {t.key for t in same_day})
        self.assertNotIn(f'expense-{tx.pk}', {t.key for t in previous_day})

    def _authed_request(self) -> WSGIRequest:
        request = self.factory.get('/finance/')
        request.user = self.user
        setup_container_for_request(request)
        return request

    def _control_url(
        self,
        account: Account | None = None,
        start: date = date(2026, 3, 1),
        end: date = date(2026, 3, 31),
        group_id: str | None = None,
    ) -> str:
        url = reverse('finance_account:accounting_control')
        query = [
            f'period_start={start.isoformat()}',
            f'period_end={end.isoformat()}',
        ]
        if account is not None:
            query.append(f'account={account.pk}')
        if group_id is not None:
            query.append(f'group_id={group_id}')
        return f'{url}?{"&".join(query)}'

    def test_accounting_control_requires_login(self) -> None:
        response = self.client.get(
            reverse('finance_account:accounting_control'),
        )

        self.assertEqual(response.status_code, constants.REDIRECTS)

    def test_accounting_control_selects_account_and_period(self) -> None:
        self.client.force_login(self.user)

        response = self.client.get(
            self._control_url(self.account),
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(response.context['selected_account'], self.account)
        self.assertEqual(response.context['period_start'], date(2026, 3, 1))
        self.assertEqual(response.context['period_end'], date(2026, 3, 31))
        self.assertIsNotNone(response.context['control'])

    def test_accounting_control_shows_five_separate_measurements(self) -> None:
        self.client.force_login(self.user)

        response = self.client.get(self._control_url(self.account))

        for heading in (
            'Техническая обработка',
            'Разрешение строк',
            'Доступность банковских данных',
            'Покрытие периода',
            'Проверка остатка',
            'Исключения',
        ):
            with self.subTest(heading=heading):
                self.assertContains(response, heading)
        self.assertContains(response, 'Не проверено')

    def test_accounting_control_shows_empty_statement_period_and_diagnostic(
        self,
    ) -> None:
        self.client.force_login(self.user)
        BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='bank_statements/control-empty.pdf',
            total_transactions=0,
            statement_period_from=date(2026, 3, 1),
            statement_period_to=date(2026, 3, 31),
            status=BankStatementUpload.Status.AWAITING_CONFIRMATION,
        )

        response = self.client.get(self._control_url(self.account))

        self.assertContains(response, 'Период выписки')
        self.assertContains(response, '01.03.2026')
        self.assertContains(response, '31.03.2026')
        self.assertContains(response, 'Пустой разбор')
        self.assertEqual(response.context['control'].coverage.state, 'unknown')

    def test_accounting_control_reads_actual_balance_without_locks(
        self,
    ) -> None:
        """An actual balance check is read, never locked or rewritten."""
        self.client.force_login(self.user)

        def actual_upload(position: int) -> BankStatementUpload:
            explanation_code = (
                BankStatementUpload.ExplanationCode.BANK_POSTING_DATE_DIFFERENCE
            )
            return BankStatementUpload.objects.create(
                user=self.user,
                account=self.account,
                pdf_file=f'bank_statements/control-read-{position}.pdf',
                total_transactions=1,
                statement_period_from=date(2026, 3, 1),
                statement_period_to=date(2026, 3, 31),
                status=BankStatementUpload.Status.COMPLETED,
                statement_closing_balance=Decimal('1000.00'),
                balance_currency='RUB',
                balance_type=(BankStatementUpload.BalanceType.EXACT_MOMENT),
                balance_moment=timezone.now(),
                balance_bank_date=timezone.localdate(),
                balance_result=(BankStatementUpload.BalanceResult.DISCREPANCY),
                balance_is_actual=True,
                account_balance_after=Decimal('1000.00'),
                balance_discrepancy=Decimal('0.00'),
                balance_checked_at=timezone.now(),
                balance_explanation_code=explanation_code,
                balance_explained_at=timezone.now(),
                balance_explained_by=self.user,
            )

        actual_upload(1)
        with CaptureQueriesContext(connection) as single:
            response = self.client.get(self._control_url(self.account))
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)

        actual_upload(2)
        with CaptureQueriesContext(connection) as double:
            response = self.client.get(self._control_url(self.account))
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)

        for query in double.captured_queries:
            sql = query['sql'].upper()
            self.assertNotIn('FOR UPDATE', sql)
            self.assertFalse(sql.lstrip().startswith('UPDATE'))
        authors = 'FROM "USERS_USER"'
        self.assertEqual(
            len(
                [
                    query
                    for query in double.captured_queries
                    if authors in query['sql'].upper()
                ],
            ),
            len(
                [
                    query
                    for query in single.captured_queries
                    if authors in query['sql'].upper()
                ],
            ),
        )

    def test_accounting_control_rejects_malformed_account_id(self) -> None:
        self.client.force_login(self.user)
        malformed = '9' * 5000

        response = self.client.get(
            reverse('finance_account:accounting_control'),
            {'account': malformed},
        )
        post = self.client.post(
            reverse('finance_account:accounting_control'),
            {
                'account': malformed,
                'period_start': '2026-04-01',
                'period_end': '2026-04-30',
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertIsNone(response.context['selected_account'])
        self.assertEqual(post.status_code, 404)

    def test_accounting_control_requires_account_selection(self) -> None:
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('finance_account:accounting_control'),
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertIsNone(response.context['selected_account'])
        self.assertIsNone(response.context['control'])
        self.assertContains(response, 'Выберите счёт')

    def test_accounting_control_links_to_existing_statement_screens(
        self,
    ) -> None:
        self.client.force_login(self.user)
        upload = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='bank_statements/control-links.pdf',
            status=BankStatementUpload.Status.AWAITING_CONFIRMATION,
        )
        BankStatementRow.objects.create(
            upload=upload,
            transaction_type=BankStatementRow.TransactionType.EXPENSE,
            transaction_date=timezone.now(),
            amount=Decimal('10.00'),
            description='Кофе',
            source_ref='control-links',
            source_row_position=1,
            decision=BankStatementRow.Decision.AWAITING_MARKUP,
        )
        reviewed = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='bank_statements/control-reviewed.pdf',
            status=BankStatementUpload.Status.COMPLETED,
        )
        BankStatementRow.objects.create(
            upload=reviewed,
            transaction_type=BankStatementRow.TransactionType.EXPENSE,
            transaction_date=timezone.now(),
            amount=Decimal('20.00'),
            description='Обед',
            source_ref='control-reviewed',
            source_row_position=1,
            decision=BankStatementRow.Decision.PENDING,
        )

        response = self.client.get(
            self._control_url(
                self.account,
                timezone.localdate().replace(day=1),
                timezone.localdate(),
            ),
        )

        self.assertContains(
            response,
            reverse(
                'finance_account:bank_statement_markup',
                args=[upload.pk],
            ),
        )
        self.assertContains(
            response,
            reverse(
                'finance_account:bank_statement_reconciliation',
                args=[reviewed.pk],
            ),
        )

    def test_accounting_control_names_each_problem_statement(self) -> None:
        self.client.force_login(self.user)
        start = date(2026, 3, 1)
        end = date(2026, 3, 31)
        first = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='bank_statements/control-problem-1.pdf',
            status=BankStatementUpload.Status.COMPLETED_WITH_UNRESOLVED,
            statement_period_from=date(2026, 3, 5),
            statement_period_to=date(2026, 3, 20),
        )
        BankStatementRow.objects.create(
            upload=first,
            transaction_type=BankStatementRow.TransactionType.EXPENSE,
            transaction_date=datetime(
                2026,
                3,
                10,
                tzinfo=timezone.get_current_timezone(),
            ),
            amount=Decimal('10.00'),
            description='Кофе',
            source_ref='control-problem-1',
            source_row_position=1,
            decision=BankStatementRow.Decision.PENDING,
        )
        second = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='bank_statements/control-problem-2.pdf',
            status=BankStatementUpload.Status.COMPLETED,
            statement_period_from=date(2026, 3, 21),
            statement_period_to=date(2026, 3, 31),
        )
        BankStatementRow.objects.create(
            upload=second,
            transaction_type=BankStatementRow.TransactionType.EXPENSE,
            transaction_date=datetime(
                2026,
                3,
                25,
                tzinfo=timezone.get_current_timezone(),
            ),
            amount=Decimal('20.00'),
            description='Обед',
            source_ref='control-problem-2',
            source_row_position=1,
            decision=BankStatementRow.Decision.SKIPPED,
        )

        response = self.client.get(
            self._control_url(self.account, start, end),
        )

        for upload in (first, second):
            with self.subTest(upload=upload.pk):
                self.assertContains(
                    response,
                    reverse(
                        'finance_account:bank_statement_reconciliation',
                        args=[upload.pk],
                    ),
                )
        self.assertContains(response, '05.03.2026 — 20.03.2026')
        self.assertContains(response, '21.03.2026 — 31.03.2026')
        self.assertContains(response, 'Открытых строк: 1')
        self.assertContains(response, 'Легаси-пропуски: 1')

    def test_accounting_control_marks_missing_statement_data(
        self,
    ) -> None:
        self.client.force_login(self.user)
        BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='bank_statements/control-missing-metadata.pdf',
            status=BankStatementUpload.Status.COMPLETED,
            total_transactions=1,
            statement_period_from=date(2026, 3, 1),
            statement_period_to=date(2026, 3, 31),
        )

        response = self.client.get(
            self._control_url(
                self.account,
                start=date(2026, 3, 1),
                end=date(2026, 3, 31),
            ),
        )

        self.assertContains(response, '01.03.2026 — 31.03.2026')
        self.assertContains(response, 'Остаток не проверен')
        self.assertNotContains(response, 'В выписке нет')
        self.assertNotContains(response, 'Загрузите выписку повторно')
        self.assertContains(response, 'Открытых строк выписок нет.')
        self.assertNotContains(response, 'выписок с неполными данными')

    def test_accounting_control_flags_recorded_rows_without_a_link(
        self,
    ) -> None:
        self.client.force_login(self.user)
        upload = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='bank_statements/control-unlinked.pdf',
            status=BankStatementUpload.Status.COMPLETED,
            total_transactions=1,
        )
        BankStatementRow.objects.create(
            upload=upload,
            transaction_type=BankStatementRow.TransactionType.EXPENSE,
            transaction_date=datetime(
                2026,
                3,
                10,
                tzinfo=timezone.get_current_timezone(),
            ),
            amount=Decimal('10.00'),
            description='Кофе',
            source_ref='control-unlinked',
            source_row_position=1,
            decision=BankStatementRow.Decision.ALREADY_RECORDED,
        )

        response = self.client.get(
            self._control_url(
                self.account,
                start=date(2026, 3, 1),
                end=date(2026, 3, 31),
            ),
        )

        self.assertContains(response, 'Уже учтено без операции в учёте')
        self.assertContains(response, 'полнота по этим строкам не доказана')

    def test_accounting_control_family_viewer_reads_but_cannot_write(
        self,
    ) -> None:
        group = Group.objects.create(name='Семья')
        viewer: User = cast('User', UserFactory(username='family-viewer'))
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(
            group=group,
            user=viewer,
            role=FamilyGroupMembership.Role.VIEWER,
        )
        self.client.force_login(viewer)

        response = self.client.get(
            self._control_url(
                self.account,
                group_id=str(group.pk),
            ),
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(response.context['selected_account'], self.account)
        self.assertFalse(response.context['can_write'])
        self.assertContains(response, self.account.name_account)

        forbidden = self.client.post(
            reverse('finance_account:accounting_control'),
            {
                'account': self.account.pk,
                'period_start': '2026-04-01',
                'period_end': '2026-04-30',
            },
        )

        self.assertEqual(forbidden.status_code, 404)
        self.assertFalse(
            StatementPeriodCoverage.objects.filter(
                account=self.account,
                source=StatementPeriodCoverage.Source.MANUAL_CONFIRMATION,
            ).exists(),
        )

    def test_accounting_control_owner_confirms_manual_coverage_without_money(
        self,
    ) -> None:
        self.client.force_login(self.user)
        balance = self.account.balance

        response = self.client.post(
            reverse('finance_account:accounting_control'),
            {
                'account': self.account.pk,
                'period_start': '2026-04-01',
                'period_end': '2026-04-30',
            },
        )

        self.assertEqual(response.status_code, constants.REDIRECTS)
        coverage = StatementPeriodCoverage.objects.get(account=self.account)
        self.assertEqual(
            coverage.source,
            StatementPeriodCoverage.Source.MANUAL_CONFIRMATION,
        )
        self.assertEqual(coverage.author, self.user)
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, balance)
        self.assertFalse(
            BankStatementRow.objects.filter(
                upload__account=self.account,
            ).exists(),
        )

    def test_accounting_control_get_is_read_only_for_stale_balance(
        self,
    ) -> None:
        self.client.force_login(self.user)
        moment = timezone.now()
        BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            file_hash='stale-get-hash',
            status=BankStatementUpload.Status.COMPLETED,
            balance_currency=self.account.currency,
            balance_type=BankStatementUpload.BalanceType.CLOSING_DAY,
            balance_moment=moment,
            balance_bank_date=moment.date(),
            statement_closing_balance=Decimal('100.00'),
            account_balance_after=Decimal('999.00'),
            balance_discrepancy=Decimal('0.00'),
            balance_result=BankStatementUpload.BalanceResult.MATCHED,
            balance_is_actual=True,
        )

        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(
                self._control_url(
                    self.account,
                    start=moment.date(),
                    end=moment.date(),
                ),
            )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'Требует перепроверки')
        write_or_lock = [
            q['sql']
            for q in queries
            if 'UPDATE ' in q['sql'].upper() or 'FOR UPDATE' in q['sql'].upper()
        ]
        self.assertEqual(write_or_lock, [])

    def test_markup_view_returns_404_after_retention_cleanup(self) -> None:
        self.client.force_login(self.user)
        upload = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            file_hash='cleaned-markup-hash',
            status=BankStatementUpload.Status.AWAITING_CONFIRMATION,
            retention_cleaned_at=timezone.now(),
        )
        response = self.client.get(
            reverse(
                'finance_account:bank_statement_markup',
                args=[upload.pk],
            ),
        )
        self.assertEqual(response.status_code, 404)

    def test_owner_revokes_and_reconfirms_manual_coverage(self) -> None:
        self.client.force_login(self.user)
        url = self._control_url(self.account)
        bounds = {
            'account': self.account.pk,
            'period_start': '2026-03-01',
            'period_end': '2026-03-31',
        }
        self.client.post(url, bounds)
        original = StatementPeriodCoverage.objects.get(account=self.account)
        self.assertContains(self.client.get(url), 'Отозвать подтверждение')
        self.client.post(
            url,
            {
                **bounds,
                'action': 'revoke_coverage',
                'coverage_id': original.pk,
                'reason': 'Обнаружены пропущенные дни.',
            },
        )

        original.refresh_from_db()
        self.assertFalse(original.is_actual)
        self.assertEqual(original.author, self.user)
        self.assertEqual(original.revoked_by, self.user)
        self.assertIsNotNone(original.revoked_at)
        self.assertEqual(
            original.revocation_note,
            'Обнаружены пропущенные дни.',
        )
        self.assertEqual(
            self.client.get(url).context['control'].coverage.state,
            'unknown',
        )

        self.client.post(url, bounds)
        response = self.client.post(
            url,
            {
                **bounds,
                'action': 'revoke_coverage',
                'coverage_id': original.pk,
                'reason': 'Повторный запрос.',
            },
            follow=True,
        )
        original.refresh_from_db()
        self.assertContains(response, 'Отозванные подтверждения')
        self.assertContains(response, 'Обнаружены пропущенные дни.')
        self.assertEqual(
            original.revocation_note,
            'Обнаружены пропущенные дни.',
        )
        self.assertFalse(original.is_actual)
        self.assertEqual(
            StatementPeriodCoverage.objects.filter(
                account=self.account,
            ).count(),
            2,
        )
        self.assertEqual(
            self.client.get(url).context['control'].coverage.state,
            'covered',
        )

    def test_revoke_coverage_requires_reason_and_own_manual_record(
        self,
    ) -> None:
        self.client.force_login(self.user)
        url = self._control_url(self.account)
        start, end = date(2026, 3, 1), date(2026, 3, 31)
        own = StatementPeriodCoverage.objects.create(
            account=self.account,
            period_start=start,
            period_end=end,
            source=StatementPeriodCoverage.Source.MANUAL_CONFIRMATION,
        )
        bank = StatementPeriodCoverage.objects.create(
            account=self.account,
            period_start=start,
            period_end=end,
            source=StatementPeriodCoverage.Source.BANK_STATEMENT,
        )
        foreign_user = User.objects.create_user(username='coverage-foreign')
        foreign_account = Account.objects.create(
            user=foreign_user,
            name_account='Другой счёт',
        )
        foreign = StatementPeriodCoverage.objects.create(
            account=foreign_account,
            period_start=start,
            period_end=end,
            source=StatementPeriodCoverage.Source.MANUAL_CONFIRMATION,
        )
        for record, reason in (
            (own, '  '),
            (bank, 'Ошибка'),
            (foreign, 'Ошибка'),
        ):
            with self.subTest(record=record.pk):
                self.client.post(
                    url,
                    {
                        'action': 'revoke_coverage',
                        'account': self.account.pk,
                        'coverage_id': record.pk,
                        'reason': reason,
                    },
                )
                record.refresh_from_db()
                self.assertTrue(record.is_actual)
                self.assertIsNone(record.revoked_at)

    def test_accounting_control_does_not_block_statistics(self) -> None:
        self.client.force_login(self.user)

        control = self.client.get(self._control_url(self.account))
        statistics = self.client.get(reverse('users:statistics'))

        self.assertEqual(control.status_code, constants.SUCCESS_CODE)
        self.assertEqual(statistics.status_code, constants.SUCCESS_CODE)


class TestAccountCreateView(TestCase):
    """Test cases for AccountCreateView."""

    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='testuser',
            password='testpass123',  # nosec B106: test-only password
        )

    def setUp(self) -> None:
        """Set up test data."""
        self.factory = RequestFactory()

    def test_account_create_view_get(self) -> None:
        """Test GET request to AccountCreateView."""
        self.client.force_login(self.user)
        url = reverse('finance_account:create')
        response = self.client.get(url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertIn('add_account_form', response.context)

    def test_account_create_view_post_valid(self) -> None:
        """Test POST request with valid data."""
        self.client.force_login(self.user)
        url = reverse('finance_account:create')

        data = {
            'name_account': 'Test Account',
            'type_account': 'Debit',
            'balance': Decimal('1000.00'),
            'currency': 'RUB',
        }

        response = self.client.post(url, data, follow=True)
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)

        account = Account.objects.filter(user=self.user).first()
        self.assertIsNotNone(account)
        if account is None:
            msg = 'account should not be None'
            raise ValueError(msg)
        self.assertEqual(account.name_account, 'Test Account')

    def test_account_create_view_post_invalid(self) -> None:
        """Test POST request with invalid data."""
        self.client.force_login(self.user)
        url = reverse('finance_account:create')

        data = {
            'name_account': '',  # Invalid empty name
            'balance': Decimal('1000.00'),
        }

        response = self.client.post(url, data)
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)

    def test_account_create_view_get_context_data(self) -> None:
        """Test get_context_data method."""
        view = AccountCreateView()
        view.request = cast('AuthRequest', self.factory.get('/'))
        view.request.user = self.user
        view.object = None
        setup_container_for_request(view.request)

        context = view.get_context_data()
        self.assertIn('add_account_form', context)

    def test_account_create_view_get_success_url(self) -> None:
        """Test get_success_url method."""
        view = AccountCreateView()
        url = view.get_success_url()
        self.assertEqual(url, reverse_lazy('finance_account:list'))


class TestChangeAccountView(TestCase):
    """Test cases for ChangeAccountView."""

    user: ClassVar[User]
    account: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())
        cls.account = cast('Account', AccountFactory(user=cls.user))

    def setUp(self) -> None:
        """Set up test data."""
        self.factory = RequestFactory()

    def test_change_account_view_get(self) -> None:
        """Test GET request to ChangeAccountView."""
        self.client.force_login(self.user)
        url = reverse('finance_account:change', args=[self.account.pk])
        response = self.client.get(url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertIn('add_account_form', response.context)

    def test_change_account_view_post_valid(self) -> None:
        """Test POST request with valid data."""
        self.client.force_login(self.user)
        url = reverse('finance_account:change', args=[self.account.pk])

        data = {
            'name_account': 'Updated Account Name',
            'type_account': ACCOUNT_TYPE_CREDIT,
            'limit_credit': Decimal('1000.00'),
            'payment_due_date': timezone.now().date(),
            'grace_period_days': 30,
            'balance': Decimal('3000.00'),
            'currency': 'EUR',
        }

        response = self.client.post(url, data, follow=True)
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)

    def _post_change(self, **extra: object) -> None:
        self.client.force_login(self.user)
        self.client.post(
            reverse('finance_account:change', args=[self.account.pk]),
            {
                'name_account': 'Renamed',
                'type_account': self.account.type_account,
                **extra,
            },
        )
        self.account.refresh_from_db()

    def _add_movement(self) -> None:
        Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=self.user,
            account=self.account,
            category=Category.objects.create(
                user=self.user,
                name='Food',
                type=TransactionType.EXPENSE,
            ),
            amount=Decimal('10.00'),
            date=timezone.now(),
        )

    def test_change_account_post_keeps_balance_changed_after_get(self) -> None:
        self.client.force_login(self.user)
        url = reverse('finance_account:change', args=[self.account.pk])
        form = self.client.get(url).context['add_account_form']
        self.assertNotIn('balance', form.fields)

        Account.objects.filter(pk=self.account.pk).update(
            balance=Decimal('777.00'),
        )
        self._post_change(balance='1.00', currency='RUB')

        self.assertEqual(self.account.name_account, 'Renamed')
        self.assertEqual(self.account.balance, Decimal('777.00'))

    def test_change_account_without_movements_changes_currency(self) -> None:
        self._post_change(currency='EUR')

        self.assertEqual(self.account.currency, 'EUR')

    def test_change_account_with_movements_hides_and_keeps_currency(
        self,
    ) -> None:
        self._add_movement()
        old_currency = self.account.currency
        url = reverse('finance_account:change', args=[self.account.pk])
        self.client.force_login(self.user)
        form = self.client.get(url).context['add_account_form']
        self.assertNotIn('currency', form.fields)

        self._post_change(currency='EUR' if old_currency != 'EUR' else 'USD')

        self.assertEqual(self.account.name_account, 'Renamed')
        self.assertEqual(self.account.currency, old_currency)

    def test_change_account_view_get_context_data(self) -> None:
        """Test get_context_data method."""
        view = ChangeAccountView()
        view.request = cast('AuthRequest', self.factory.get('/'))
        view.request.user = self.user
        view.kwargs = {'pk': self.account.pk}
        view.object = self.account

        context = view.get_context_data()
        self.assertIn('add_account_form', context)


class TestTransferMoneyAccountView(TestCase):
    """Test cases for TransferMoneyAccountView."""

    user: ClassVar[User]
    account1: ClassVar[Account]
    account2: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())
        cls.account1 = cast(
            'Account',
            AccountFactory(
                user=cls.user,
                balance=Decimal('1000.00'),
            ),
        )
        cls.account2 = cast(
            'Account',
            AccountFactory(
                user=cls.user,
                balance=Decimal('500.00'),
            ),
        )

    def setUp(self) -> None:
        """Set up test data."""
        self.factory = RequestFactory()

    def test_transfer_money_view_get(self) -> None:
        """Test GET request to TransferMoneyAccountView."""
        self.client.force_login(self.user)
        url = reverse('finance_account:transfer_money')
        response = self.client.get(url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)

    def test_transfer_money_view_post_valid(self) -> None:
        """Test POST request with valid data."""
        self.client.force_login(self.user)
        url = reverse('finance_account:transfer_money')

        initial_balance1 = self.account1.balance
        initial_balance2 = self.account2.balance
        amount = Decimal('100.00')

        data = {
            'from_account': self.account1.pk,
            'to_account': self.account2.pk,
            'amount': amount,
            'exchange_date': timezone.now().strftime(
                constants.HTML5_DATETIME_LOCAL_INPUT_FORMAT,
            ),
            'notes': 'Test transfer',
        }

        response = self.client.post(url, data, follow=True)
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)

        self.account1.refresh_from_db()
        self.account2.refresh_from_db()

        self.assertEqual(self.account1.balance, initial_balance1 - amount)
        self.assertEqual(self.account2.balance, initial_balance2 + amount)

    def test_transfer_money_view_remembers_last_account_pair(self) -> None:
        """A subsequent transfer should preselect the last successful pair."""
        self.client.force_login(self.user)
        url = reverse('finance_account:transfer_money')
        data = {
            'from_account': self.account1.pk,
            'to_account': self.account2.pk,
            'amount': Decimal('100.00'),
            'exchange_date': timezone.now().strftime(
                constants.HTML5_DATETIME_LOCAL_INPUT_FORMAT,
            ),
            'notes': 'Remember this pair',
        }
        self.client.post(url, data)

        response = self.client.get(url)
        form = response.context['form']

        self.assertEqual(form.fields['from_account'].initial, self.account1)
        self.assertEqual(form.fields['to_account'].initial, self.account2)

    def test_transfer_query_source_overrides_remembered_pair(self) -> None:
        """An explicit source account should override remembered defaults."""
        self.client.force_login(self.user)
        url = reverse('finance_account:transfer_money')
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account1,
            to_account=self.account2,
            amount=Decimal('100.00'),
            exchange_date=timezone.now(),
        )

        response = self.client.get(
            url,
            {'from_account': self.account2.pk},
        )
        form = response.context['form']

        self.assertEqual(form.fields['from_account'].initial, self.account2)
        self.assertEqual(form.fields['to_account'].initial, self.account1)

    def test_transfer_money_view_post_insufficient_funds(self) -> None:
        """Test POST request with insufficient funds."""
        self.client.force_login(self.user)
        url = reverse('finance_account:transfer_money')

        amount = self.account1.balance + Decimal('1000.00')

        data = {
            'from_account': self.account1.pk,
            'to_account': self.account2.pk,
            'amount': amount,
            'exchange_date': timezone.now().strftime(
                constants.HTML5_DATETIME_LOCAL_INPUT_FORMAT,
            ),
            'notes': 'Test transfer',
        }

        response = self.client.post(url, data)
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)

    def test_transfer_money_view_get_form_kwargs(self) -> None:
        """Test get_form_kwargs method."""
        view = TransferMoneyAccountView()
        view.request = cast('AuthRequest', self.factory.get('/'))
        view.request.user = self.user
        setup_container_for_request(view.request)

        kwargs = view.get_form_kwargs()
        self.assertIn('user', kwargs)
        self.assertEqual(kwargs['user'], self.user)


class TestDeleteAccountView(TestCase):
    """Test cases for DeleteAccountView."""

    user: ClassVar[User]
    account: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())
        cls.account = cast('Account', AccountFactory(user=cls.user))

    def setUp(self) -> None:
        """Set up test data."""

    def test_delete_account_view_post(self) -> None:
        """Test POST request to DeleteAccountView."""
        self.client.force_login(self.user)
        url = reverse('finance_account:delete_account', args=[self.account.pk])

        response = self.client.post(url, follow=True)
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)

    def test_delete_account_view_success_url(self) -> None:
        """Test success_url property."""
        view = DeleteAccountView()
        url = view.success_url
        self.assertEqual(url, reverse_lazy('finance_account:list'))


class TestAjaxAccountsByGroupView(TestCase):
    """Test cases for AjaxAccountsByGroupView.

    NOTE: AjaxAccountsByGroupView has been removed and replaced with
    AccountsByGroupAPIView. These tests should be updated to test the API view.
    """

    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())

    def setUp(self) -> None:
        """Set up test data."""
        self.factory = RequestFactory()

    async def test_ajax_accounts_by_group_get(self) -> None:
        """Test GET request to AjaxAccountsByGroupView.

        NOTE: View removed - test disabled.
        """

    async def test_ajax_accounts_by_group_get_with_group_id(self) -> None:
        """Test GET request with specific group_id.

        NOTE: View removed - test disabled.
        """

    async def test_ajax_accounts_by_group_get_exception(self) -> None:
        """Test GET request handling exceptions.

        NOTE: View removed - test disabled.
        """


class TestQuickBankCreateView(TestCase):
    """Integration tests for the inline personal-bank quick-add endpoint."""

    user: ClassVar[User]
    other_user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())
        cls.other_user = cast('User', UserFactory())

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def test_creates_personal_bank_and_returns_it(self) -> None:
        response = self.client.post(
            reverse('finance_account:quick_bank'),
            {'name': 'Мой карманный банк'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        payload = response.json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['name'], 'Мой карманный банк')

        bank = Bank.objects.get(pk=payload['id'])
        self.assertEqual(bank.user, self.user)
        self.assertFalse(bank.is_system)

    def test_reuses_existing_personal_bank_with_same_name(self) -> None:
        first = self.client.post(
            reverse('finance_account:quick_bank'),
            {'name': 'Банк повторно'},
        ).json()
        second = self.client.post(
            reverse('finance_account:quick_bank'),
            {'name': 'Банк повторно'},
        ).json()

        self.assertEqual(first['id'], second['id'])
        self.assertEqual(
            Bank.objects.filter(user=self.user, name='Банк повторно').count(),
            1,
        )

    def test_rejects_blank_name(self) -> None:
        response = self.client.post(
            reverse('finance_account:quick_bank'),
            {'name': '   '},
        )

        self.assertEqual(response.status_code, 400)
        payload = response.json()
        self.assertFalse(payload['ok'])

    def test_anonymous_user_is_redirected_to_login(self) -> None:
        self.client.logout()
        response = self.client.post(
            reverse('finance_account:quick_bank'),
            {'name': 'Чужой банк'},
        )
        self.assertNotEqual(response.status_code, constants.SUCCESS_CODE)

    def test_personal_bank_is_scoped_to_its_owner(self) -> None:
        self.client.post(
            reverse('finance_account:quick_bank'),
            {'name': 'Приватный банк'},
        )
        bank = Bank.objects.get(name='Приватный банк')

        self.assertFalse(
            Bank.objects.filter(pk=bank.pk, user=self.other_user).exists(),
        )
        self.assertTrue(
            Bank.objects.filter(pk=bank.pk, user=self.user).exists(),
        )


class TestFinancesPagination(TestCase):
    """Finances page paginates mixed sources in the database."""

    user: ClassVar[User]
    account: ClassVar[Account]
    other_account: ClassVar[Account]
    income_category: ClassVar[Category]
    expense_category: ClassVar[Category]
    seller: ClassVar[Seller]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='pagination-user',
            password='testpass123',  # nosec B106: test-only password
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Card',
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        cls.other_account = Account.objects.create(
            user=cls.user,
            name_account='Cash',
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        cls.income_category = Category.objects.create(
            user=cls.user,
            name='Salary',
            type=TransactionType.INCOME,
        )
        cls.expense_category = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        cls.seller = Seller.objects.create(user=cls.user, name_seller='Shop')

    def setUp(self) -> None:
        self.base = timezone.now().replace(microsecond=0)
        self.client.force_login(self.user)

    def _populate(self, count: int) -> None:
        for index in range(count):
            moment = self.base - timedelta(minutes=index * 4)
            Transaction.objects.create(
                type=TransactionType.INCOME,
                user=self.user,
                account=self.account,
                category=self.income_category,
                amount=Decimal('100.00'),
                date=moment,
            )
            Transaction.objects.create(
                type=TransactionType.EXPENSE,
                user=self.user,
                account=self.account,
                category=self.expense_category,
                amount=Decimal('30.00'),
                date=moment - timedelta(minutes=1),
            )
            Receipt.objects.create(
                user=self.user,
                account=self.account,
                seller=self.seller,
                receipt_date=moment - timedelta(minutes=2),
                operation_type=1,
                total_sum=Decimal('20.00'),
            )
            TransferMoneyLog.objects.create(
                user=self.user,
                from_account=self.account,
                to_account=self.other_account,
                amount=Decimal('10.00'),
                exchange_date=moment - timedelta(minutes=3),
            )

    def _get(self, **params: str) -> dict[str, Any]:
        response = self.client.get(
            reverse('finances'),
            {'period': 'all', **params},
        )
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        return cast('dict[str, Any]', response.context)

    def test_pages_are_ordered_across_mixed_sources(self) -> None:
        self._populate(8)  # 32 rows -> 4 pages

        last_page = 4
        keys: list[str] = []
        for page in range(1, last_page + 1):
            context = self._get(page=str(page))
            page_keys = [tx.key for tx in context['transactions']]
            self.assertEqual(
                len(page_keys),
                constants.PAGINATE_BY_DEFAULT if page < last_page else 2,
            )
            keys.extend(page_keys)

        self.assertEqual(len(set(keys)), 32)
        sources = [key.split('-')[0] for key in keys]
        self.assertEqual(
            sources[:8],
            ['income', 'expense', 'receipt', 'transfer'] * 2,
        )

    def test_page_order_matches_full_sort_by_date(self) -> None:
        self._populate(6)
        request = RequestFactory().get('/finance/')
        request.user = self.user
        setup_container_for_request(request)
        everything = _finances_transactions(
            request=request,
            users=[self.user],
            finances_filter=FinancesFilter(period='all'),
        )
        expected = [tx.key for tx in everything]

        keys: list[str] = []
        for page in range(1, 4):
            keys.extend(
                tx.key for tx in self._get(page=str(page))['transactions']
            )

        self.assertEqual(keys, expected)
        dates = [tx.date for tx in everything]
        self.assertEqual(dates, sorted(dates, reverse=True))

    def test_summary_is_aggregated_over_all_rows(self) -> None:
        self._populate(5)

        summary = self._get()['summary']

        self.assertEqual(summary.count, 20)
        self.assertEqual(summary.income, Decimal('500.00'))
        self.assertEqual(summary.expense, Decimal('250.00'))
        self.assertEqual(summary.net, Decimal('250.00'))
        self.assertEqual(summary.avg_check, Decimal('750.00') / 15)

    def test_sparkbar_counts_recent_rows(self) -> None:
        Transaction.objects.create(
            type=TransactionType.INCOME,
            user=self.user,
            account=self.account,
            category=self.income_category,
            amount=Decimal('40.00'),
            date=timezone.now(),
        )
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=self.other_account,
            amount=Decimal('15.00'),
            exchange_date=timezone.now(),
        )

        today_bar = self._get()['summary'].spark[-1]

        self.assertEqual(today_bar.pos, Decimal('40.00'))
        self.assertEqual(today_bar.neg, Decimal('15.00'))

    def test_min_amount_filters_receipts_and_summary(self) -> None:
        self._populate(2)

        context = self._get(min_amount='25')

        keys = {tx.key.split('-')[0] for tx in context['transactions']}
        self.assertEqual(keys, {'income', 'expense'})
        self.assertEqual(context['summary'].count, 4)

    def test_out_of_range_page_returns_last_page(self) -> None:
        self._populate(3)

        context = self._get(page='99')

        self.assertEqual(context['page_obj'].number, 2)

    def test_query_count_does_not_grow_with_rows(self) -> None:
        self._populate(2)
        with CaptureQueriesContext(connection) as small:
            self._get()
        self._populate(10)
        with CaptureQueriesContext(connection) as large:
            self._get()

        self.assertEqual(len(small), len(large))


class FinancesReviewFixesTest(TestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(
            username='finances-review-user',
            password='pass',  # nosec B106: test-only password
        )
        self.account = Account.objects.create(
            user=self.user,
            name_account='USD Card',
            currency='USD',
            balance=Decimal('5000.00'),
        )
        self.category = Category.objects.create(
            user=self.user,
            name='Travel',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.category,
            type=TransactionType.EXPENSE,
            amount=Decimal('1234.50'),
            date=timezone.now(),
        )
        self.client.force_login(self.user)

    def test_period_label_for_explicit_month_and_range(self) -> None:
        month_resp = self.client.get(
            reverse('finances'),
            {'date_from': '2025-02-01', 'date_to': '2025-02-28'},
        )
        self.assertEqual(month_resp.status_code, 200)
        self.assertEqual(
            month_resp.context['finances_filter'].period_label,
            '02.2025',
        )

        range_resp = self.client.get(
            reverse('finances'),
            {'date_from': '2025-02-05', 'date_to': '2025-02-15'},
        )
        self.assertEqual(range_resp.status_code, 200)
        self.assertEqual(
            range_resp.context['finances_filter'].period_label,
            '05.02.2025 – 15.02.2025',
        )

    def test_toolbar_min_amount_uses_active_currency(self) -> None:
        response = self.client.get(reverse('finances'), {'currency': 'USD'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '≥ 500 USD')
        self.assertNotContains(response, '≥ 500 ₽')

    def test_summary_and_row_use_comma_formatting(self) -> None:
        response = self.client.get(reverse('finances'), {'currency': 'USD'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '1 234.50 USD')
