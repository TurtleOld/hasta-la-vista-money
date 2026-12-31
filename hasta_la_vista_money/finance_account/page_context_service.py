"""Service for building page context for account views."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from django.db.models import QuerySet
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.forms import (
    AddAccountForm,
    TransferMoneyAccountForm,
)
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.finance_account.services.credit_debt import (
    card_debt_for_balance,
    compute_total_credit_debt,
)
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.services.groups import (
    member_groups,
    readable_users,
)

if TYPE_CHECKING:
    from core.protocols.services import AccountServiceProtocol
    from hasta_la_vista_money.deposits.protocols import DepositServiceProtocol
    from hasta_la_vista_money.finance_account.repositories import (
        AccountRepository,
        TransferMoneyLogRepository,
    )
    from hasta_la_vista_money.finance_account.services import (
        BalanceTrendServiceProtocol,
        TransferService,
    )


@dataclass(frozen=True, kw_only=True)
class AccountRowDetails:
    """Batch-loaded details shown inside one account row."""

    debt: Decimal | None = None
    grace_until: date | None = None
    deposit_rate: Decimal | None = None
    deposit_matures_on: date | None = None


@dataclass(frozen=True, kw_only=True)
class AccountRow:
    """Account paired with its precomputed row details."""

    account: Account
    details: AccountRowDetails


@dataclass(frozen=True, kw_only=True)
class AccountGroup:
    """One visible section of active accounts."""

    key: str
    title: str
    rows: list[AccountRow]


class AccountPageContextService:
    """Service for building context data for account list page."""

    def __init__(
        self,
        account_repository: 'AccountRepository',
        transfer_money_log_repository: 'TransferMoneyLogRepository',
        account_service: 'AccountServiceProtocol',
        transfer_service: 'TransferService',
        balance_trend_service: 'BalanceTrendServiceProtocol',
        *,
        deposit_service: 'DepositServiceProtocol',
    ) -> None:
        """Initialize service with required repositories and services.

        Args:
            account_repository: Repository for account operations.
            transfer_money_log_repository: Repository for transfer log
                operations.
            account_service: Service for account business logic.
            transfer_service: Service for transfer operations.
            balance_trend_service: Service for balance trend computation.
            deposit_service: Service for deposit term details.
        """
        self.account_repository = account_repository
        self.transfer_money_log_repository = transfer_money_log_repository
        self.account_service = account_service
        self.transfer_service = transfer_service
        self.balance_trend_service = balance_trend_service
        self.deposit_service = deposit_service

    def get_user_with_groups(self, user_pk: int) -> User:
        """Get user with prefetched groups to avoid repeated queries.

        Args:
            user_pk: Primary key of the user.

        Returns:
            User instance with prefetched groups.
        """
        return get_object_or_404(
            User.objects.prefetch_related('groups'),
            pk=user_pk,
        )

    def get_accounts_for_user_or_group(
        self,
        user: User,
        group_id: str | None,
    ) -> QuerySet[Account]:
        """Get accounts filtered by user or group.

        Args:
            user: User instance.
            group_id: Optional group ID for filtering.

        Returns:
            QuerySet of accounts.
        """
        return self.account_service.get_accounts_for_user_or_group(
            user,
            group_id,
        )

    def build_account_list_context(
        self,
        user: User,
        accounts: QuerySet[Account],
        *,
        currency: str,
        balance_trend_period: str = '30d',
        balance_trend_kind: str = constants.BALANCE_TREND_KIND_DEBIT,
    ) -> dict[str, Any]:
        """Build complete context for account list page.

        Args:
            user: User instance with prefetched groups.
            accounts: QuerySet of accounts to display.
            currency: Analytics currency of the balance trend.
            balance_trend_period: Period for balance trend ('7d', '30d', '12m').
            balance_trend_kind: Account kind of the sidebar balance trend
                ('debit', 'credit', 'deposit'); invalid values fall back to
                debit.

        Returns:
            Dictionary with all context data for the page.
        """
        account_list = list(accounts)
        context: dict[str, Any] = {
            'accounts': [
                account
                for account in account_list
                if account.archived_at is None
            ],
            'archived_accounts': [
                account
                for account in account_list
                if account.archived_at is not None
            ],
            'user_groups': member_groups(user),
        }

        context.update(self._build_forms_context(user))
        context.update(self._build_transfer_log_context(user))
        context.update(self._build_account_rows_context(account_list))
        context.update(
            self._build_sums_context(
                user,
                currency=currency,
            ),
        )
        context.update(
            self._build_balance_trend_context(
                accounts,
                currency,
                balance_trend_period,
            ),
        )
        context.update(
            self._build_balance_trend_widget_context(
                accounts,
                currency,
                balance_trend_period,
                balance_trend_kind,
            ),
        )

        return context

    def _build_forms_context(self, user: User) -> dict[str, Any]:
        """Build context with forms for adding and transferring accounts.

        Args:
            user: User instance.

        Returns:
            Dictionary with forms.
        """
        return {
            'add_account_form': AddAccountForm(),
            'transfer_money_form': TransferMoneyAccountForm(
                user=user,
                transfer_service=self.transfer_service,
                account_repository=self.account_repository,
            ),
        }

    def _build_transfer_log_context(self, user: User) -> dict[str, Any]:
        """Build context with recent transfer logs.

        Args:
            user: User instance.

        Returns:
            Dictionary with transfer logs.
        """
        transfer_money_log = (
            self.transfer_money_log_repository.get_by_user_with_related(user)
        )
        return {
            'transfer_money_log': transfer_money_log,
        }

    def _build_account_rows_context(
        self,
        account_list: list[Account],
    ) -> dict[str, Any]:
        """Group active accounts and batch-load their row details."""
        credit_accounts = [
            account
            for account in account_list
            if account.type_account in constants.CREDIT_ACCOUNT_TYPES
        ]
        obligations = (
            self.account_service.get_credit_card_grace_obligations_for_accounts(
                credit_accounts,
            )
        )
        grace_until_by_account: dict[int, date] = {}
        for obligation in obligations:
            if obligation.amount <= constants.ZERO:
                continue
            evaluation_day = obligation.evaluation_date or timezone.localdate()
            if obligation.due_date < evaluation_day:
                continue
            current = grace_until_by_account.get(obligation.account_id)
            if current is None or obligation.due_date < current:
                grace_until_by_account[obligation.account_id] = (
                    obligation.due_date
                )

        deposit_account_ids = [
            account.pk
            for account in account_list
            if account.type_account == constants.ACCOUNT_TYPE_DEPOSIT
        ]
        deposit_summaries = self.deposit_service.get_account_summaries(
            deposit_account_ids,
        )

        rows_by_account: dict[int, AccountRow] = {}
        for account in account_list:
            debt: Decimal | None = None
            grace_until: date | None = None
            if account.type_account in constants.CREDIT_ACCOUNT_TYPES:
                card_debt = card_debt_for_balance(
                    account,
                    account.balance,
                )
                if card_debt > constants.ZERO:
                    debt = card_debt
                    grace_until = grace_until_by_account.get(account.pk)
            deposit_summary = deposit_summaries.get(account.pk)
            rows_by_account[account.pk] = AccountRow(
                account=account,
                details=AccountRowDetails(
                    debt=debt,
                    grace_until=grace_until,
                    deposit_rate=(
                        deposit_summary.annual_rate
                        if deposit_summary is not None
                        else None
                    ),
                    deposit_matures_on=(
                        deposit_summary.matures_on
                        if deposit_summary is not None
                        else None
                    ),
                ),
            )

        active_accounts = [
            account for account in account_list if account.archived_at is None
        ]
        group_definitions = (
            (
                'liquid',
                str(_('Дебетовые и наличные')),
                constants.LIQUID_ACCOUNT_TYPES,
            ),
            (
                'credit',
                str(_('Кредитные карты и счета')),
                constants.CREDIT_ACCOUNT_TYPES,
            ),
            (
                'deposit',
                str(_('Вклады')),
                frozenset({constants.ACCOUNT_TYPE_DEPOSIT}),
            ),
        )
        groups: list[AccountGroup] = []
        for key, title, account_types in group_definitions:
            rows = [
                rows_by_account[account.pk]
                for account in active_accounts
                if account.type_account in account_types
            ]
            if rows:
                groups.append(AccountGroup(key=key, title=title, rows=rows))

        return {
            'account_groups': groups,
            'archived_account_rows': [
                rows_by_account[account.pk]
                for account in account_list
                if account.archived_at is not None
            ],
        }

    @staticmethod
    def _ordered_by_currency(
        totals: dict[str, Decimal],
        preferred_currency: str,
    ) -> dict[str, Decimal]:
        """Put the analytics currency first, then sort by currency code."""
        return dict(
            sorted(
                totals.items(),
                key=lambda item: (
                    0 if item[0] == preferred_currency else 1,
                    item[0],
                ),
            ),
        )

    def _build_sums_context(
        self,
        user: User,
        *,
        currency: str,
    ) -> dict[str, Any]:
        """Build context with account balance statistics.

        The hero totals every family group the user may read, independent of
        the account-list group filter.

        Args:
            user: User instance.
            currency: Analytics currency shown first in every row.

        Returns:
            Dictionary with balance statistics.
        """
        accounts = self.account_repository.get_by_user_with_related(user)
        sum_all_accounts = self.account_service.get_balances_by_currency(
            accounts,
        )

        accounts_for_summary = self.account_repository.get_by_users(
            readable_users(user, constants.FAMILY_SCOPE),
        )
        total_credit_debt = compute_total_credit_debt(accounts_for_summary)

        my_debit_balances = self.account_service.get_balances_by_currency(
            self.account_repository.get_by_users([user]).debit(),
        )

        debit_balances_in_group = self.account_service.get_balances_by_currency(
            accounts_for_summary.debit(),
        )
        credit_balances_in_group = (
            self.account_service.get_balances_by_currency(
                accounts_for_summary.credit(),
            )
        )
        credit_card_available_by_currency = (
            self.account_service.get_balances_by_currency(
                accounts_for_summary.filter(
                    type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
                    balance__gt=0,
                ),
            )
        )
        deposit_balances_in_group = (
            self.account_service.get_balances_by_currency(
                accounts_for_summary.filter(
                    type_account=constants.ACCOUNT_TYPE_DEPOSIT,
                ),
            )
        )

        return {
            'sum_all_accounts': sum_all_accounts,
            'sum_all_accounts_in_group': self._ordered_by_currency(
                debit_balances_in_group,
                currency,
            ),
            'credit_balances_in_group': credit_balances_in_group,
            'credit_card_available_by_currency': self._ordered_by_currency(
                credit_card_available_by_currency,
                currency,
            ),
            'deposit_balances_in_group': self._ordered_by_currency(
                deposit_balances_in_group,
                currency,
            ),
            'my_debit_balances': self._ordered_by_currency(
                my_debit_balances,
                currency,
            ),
            'total_credit_debt': total_credit_debt,
        }

    def _build_balance_trend_context(
        self,
        accounts: QuerySet[Account],
        currency: str,
        period: str = '30d',
    ) -> dict[str, Any]:
        """Build context with balance trend data.

        Args:
            accounts: QuerySet of accounts to compute trend for.
            currency: Currency of the trend.
            period: Period for trend ('7d', '30d', '12m').

        Returns:
            Dictionary with balance trend data.
        """
        balance_trend = self.balance_trend_service.get_balance_trend(
            accounts,
            currency,
            period,
        )

        context: dict[str, Any] = {
            'balance_trend': balance_trend,
            'selected_period': period,
        }
        if balance_trend['series']:
            first = balance_trend['series'][0]
            last = balance_trend['series'][-1]
            context.update(
                balance_trend_start_balance=first['balance'],
                balance_trend_start_date=date.fromisoformat(first['date']),
                balance_trend_end_date=date.fromisoformat(last['date']),
            )
        return context

    def _build_balance_trend_widget_context(
        self,
        accounts: QuerySet[Account],
        currency: str,
        period: str,
        kind: str,
    ) -> dict[str, Any]:
        """Build the sidebar trend filtered to one account kind.

        The upper hero keeps the mixed-type `balance_trend` context; only
        the widget shows debit, credit or deposit accounts separately.

        Args:
            accounts: QuerySet of accounts to filter.
            currency: Currency of the trend.
            period: Period for trend ('7d', '30d', '12m').
            kind: Account kind ('debit', 'credit', 'deposit').

        Returns:
            Dictionary with the widget trend and its bounds.
        """
        if kind not in constants.BALANCE_TREND_KINDS:
            kind = constants.BALANCE_TREND_KIND_DEBIT
        trend = self.balance_trend_service.get_balance_trend(
            self._accounts_of_kind(accounts, kind),
            currency,
            period,
        )

        context: dict[str, Any] = {
            'balance_trend_widget': trend,
            'balance_trend_kind': kind,
        }
        if trend['series']:
            first = trend['series'][0]
            last = trend['series'][-1]
            context.update(
                balance_trend_widget_start_balance=first['balance'],
                balance_trend_widget_start_date=date.fromisoformat(
                    first['date'],
                ),
                balance_trend_widget_end_date=date.fromisoformat(last['date']),
            )
        return context

    @staticmethod
    def _accounts_of_kind(
        accounts: QuerySet[Account],
        kind: str,
    ) -> QuerySet[Account]:
        """Filter accounts to one balance trend kind."""
        if kind == constants.BALANCE_TREND_KIND_CREDIT:
            return accounts.filter(
                type_account__in=constants.CREDIT_ACCOUNT_TYPES,
            )
        if kind == constants.BALANCE_TREND_KIND_DEPOSIT:
            return accounts.filter(
                type_account=constants.ACCOUNT_TYPE_DEPOSIT,
            )
        return accounts.filter(
            type_account__in=constants.LIQUID_ACCOUNT_TYPES,
        )
