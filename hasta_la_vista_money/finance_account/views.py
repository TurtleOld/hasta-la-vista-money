"""Views for finance account management.

This module provides Django views for managing financial accounts including
listing, creation, editing, deletion, and money transfer operations. Includes
comprehensive error handling, user authentication, and AJAX support.
"""

from calendar import monthrange
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, cast, overload
from urllib.parse import urlencode

import structlog
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.messages.views import SuccessMessageMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import models, transaction
from django.db.models import Model, QuerySet
from django.db.models.functions import Abs, Coalesce, TruncDate
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.utils.html import format_html
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.decorators.http import require_POST
from django.views.generic import (
    CreateView,
    DeleteView,
    FormView,
    ListView,
    TemplateView,
    UpdateView,
)
from django_stubs_ext import StrOrPromise

from hasta_la_vista_money import constants
from hasta_la_vista_money.constants import (
    RECEIPT_CATEGORY_NAME,
    RECEIPT_OPERATION_PURCHASE,
)
from hasta_la_vista_money.core.ids import positive_int
from hasta_la_vista_money.core.timezones import (
    local_date,
    user_month_bounds,
    user_timezone,
)
from hasta_la_vista_money.custom_mixin import (
    get_category_choices,
    get_category_display_list,
)
from hasta_la_vista_money.deposits.models import (
    Deposit,
    DepositCapitalizationEvent,
    InterestPayoutDestination,
)
from hasta_la_vista_money.finance_account.analytics_currency import (
    get_analytics_currency,
)
from hasta_la_vista_money.finance_account.currencies import currency_choices
from hasta_la_vista_money.finance_account.forms import (
    AddAccountForm,
    BalanceAdjustmentForm,
    ComposerTransferForm,
    TransactionUpdateForm,
    TransferMoneyAccountForm,
)
from hasta_la_vista_money.finance_account.merchant_rule_views import (
    merchant_rules_context,
)
from hasta_la_vista_money.finance_account.mixins import GroupAccountMixin
from hasta_la_vista_money.finance_account.models import (
    Account,
    TransferMoneyLog,
)
from hasta_la_vista_money.finance_account.services.upcoming_payments import (
    build_upcoming_credit_card_schedules,
    build_upcoming_payments_context,
)
from hasta_la_vista_money.receipts.models import Receipt
from hasta_la_vista_money.system.models import AuditOperationKind
from hasta_la_vista_money.system.services.audit_context import audit_operation
from hasta_la_vista_money.transactions.commands import (
    CreateTransactionCommand,
    UpdateTransactionCommand,
)
from hasta_la_vista_money.transactions.forms import TransactionForm
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.services.bank_statement_reconciliation import (
    ReconciliationExpiredError,
)
from hasta_la_vista_money.users.services.groups import readable_users
from hasta_la_vista_money.users.services.merchant_key import (
    is_person_transfer,
    row_merchant_key,
)

if TYPE_CHECKING:
    from django.forms import ModelChoiceField

    from hasta_la_vista_money.core.types import (
        RequestWithContainer,
        WSGIRequestWithContainer,
    )

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class FinancesCategoryChoice:
    """Category option used by the combined finances page."""

    key: str
    name: str
    type: str


@dataclass(frozen=True)
class FinancesTransaction:
    """Normalized income or expense row for finances rendering."""

    key: str
    source: str
    source_id: int | str
    date: Any
    amount: Decimal
    category_name: str
    category_key: str
    account_name: str
    user_name: str
    edit_url: str
    copy_url: str
    delete_url: str
    can_edit: bool
    detail_url: str = ''
    is_receipt: bool = False
    transfer_amount: Decimal | None = None
    transfer_from_account_name: str = ''
    transfer_to_account_name: str = ''
    recurring_name: str = ''
    recurring_url: str = ''

    @property
    def abs_amount(self) -> Decimal:
        """Return amount without sign."""

        if self.is_transfer and self.transfer_amount is not None:
            return self.transfer_amount
        return abs(self.amount)

    @property
    def type(self) -> str:
        """Return transaction type for UI state."""

        if self.is_transfer:
            return 'transfer'
        return 'income' if self.amount >= 0 else 'expense'

    @property
    def is_transfer(self) -> bool:
        """Return whether this row represents an account transfer."""

        return self.source == 'transfer'


@dataclass(frozen=True)
class FinancesDayGroup:
    """Transactions grouped by calendar day."""

    date: date
    label: str
    items: list[FinancesTransaction]
    total: Decimal


@dataclass(frozen=True)
class FinancesCategoryGroup:
    """Transactions grouped by category."""

    key: str
    name: str
    type: str
    items: list[FinancesTransaction]
    total: Decimal
    average: Decimal
    share_pct: float
    bar_pct: float


@dataclass(frozen=True)
class FinancesSparkBar:
    """Daily positive and negative totals for the sparkbar."""

    label: str
    pos: Decimal
    neg: Decimal
    pos_pct: float
    neg_pct: float


@dataclass(frozen=True)
class FinancesSummary:
    """Aggregated values for the finances summary bar."""

    income: Decimal
    expense: Decimal
    net: Decimal
    avg_check: Decimal
    count: int
    spark: list[FinancesSparkBar]


@dataclass
class FinancesFilter:
    """GET parameters for the combined finances page."""

    type: str = 'all'
    period: str = 'm'
    account_ids: list[int] = field(default_factory=list)
    category_keys: list[str] = field(default_factory=list)
    min_amount: Decimal | None = None
    date_from: date | None = None
    date_to: date | None = None
    q: str = ''
    group_id: str = 'my'
    currency: str = ''
    owner_tz: bool = False
    page: int = 1

    @classmethod
    def from_request(cls, request: Any) -> 'FinancesFilter':
        """Build filter object from request query parameters."""

        query = request.GET
        date_from_raw = query.get('date_from') or query.get('date_after')
        date_to_raw = query.get('date_to') or query.get('date_before')
        min_amount = None
        if query.get('min_amount'):
            try:
                min_amount = Decimal(query['min_amount'])
            except InvalidOperation:
                min_amount = None

        date_from = _parse_filter_date(date_from_raw)
        date_to = _parse_filter_date(date_to_raw)
        currency_raw = query.get('currency', '').strip().upper()
        valid_currencies = {code for code, _ in currency_choices()}
        currency = currency_raw if currency_raw in valid_currencies else ''

        return cls(
            type=query.get('type', 'all'),
            period=query.get('period', 'm'),
            account_ids=[
                int(value)
                for value in query.getlist('account')
                if value.isdigit()
            ],
            category_keys=list(query.getlist('category')),
            min_amount=min_amount,
            date_from=date_from,
            date_to=date_to,
            q=query.get('q', '').strip(),
            group_id=query.get('group_id', 'my'),
            currency=currency,
            owner_tz=query.get('owner_tz') == '1',
            page=int(query.get('page', '1') or 1),
        )

    @property
    def selected_date(self) -> date | None:
        """Return the single calendar day selected via the date chip.

        A specific day is encoded as equal ``date_from``/``date_to``
        bounds, reusing the existing range contract instead of a new
        parameter.
        """

        if self.date_from and self.date_to and self.date_from == self.date_to:
            return self.date_from
        return None

    @property
    def is_active(self) -> bool:
        """Return whether at least one optional filter is active."""

        return bool(
            self.type != 'all'
            or self.period != 'm'
            or self.account_ids
            or self.category_keys
            or self.min_amount
            or self.date_from
            or self.date_to
            or self.q
            or self.group_id != 'my'
            or bool(self.currency),
        )

    def _query_params(
        self,
        *,
        include_currency: bool = True,
    ) -> list[tuple[str, str | int | Decimal]]:
        params: list[tuple[str, str | int | Decimal]] = []
        if self.type != 'all':
            params.append(('type', self.type))
        if self.period != 'm':
            params.append(('period', self.period))
        if self.group_id != 'my':
            params.append(('group_id', self.group_id))
        if include_currency and self.currency:
            params.append(('currency', self.currency))
        if self.owner_tz:
            params.append(('owner_tz', '1'))
        params.extend(
            ('account', account_id) for account_id in self.account_ids
        )
        params.extend(
            ('category', category_key) for category_key in self.category_keys
        )
        if self.min_amount:
            params.append(('min_amount', self.min_amount))
        if self.date_from:
            params.append(
                (
                    'date_from',
                    self.date_from.strftime(
                        constants.HTML5_DATE_INPUT_FORMAT,
                    ),
                ),
            )
        if self.date_to:
            params.append(
                (
                    'date_to',
                    self.date_to.strftime(
                        constants.HTML5_DATE_INPUT_FORMAT,
                    ),
                ),
            )
        if self.q:
            params.append(('q', self.q))
        return params

    @property
    def query_string(self) -> str:
        """Return URL-encoded filter parameters without page."""

        return urlencode(self._query_params(include_currency=True))

    @property
    def query_string_without_currency(self) -> str:
        """Return URL-encoded filter parameters without currency and page."""

        return urlencode(self._query_params(include_currency=False))

    @property
    def period_label(self) -> str:
        """Return human readable selected period label."""

        if self.selected_date:
            return self.selected_date.strftime('%d.%m.%Y')
        if self.date_from is not None or self.date_to is not None:
            today = timezone.localdate()
            month_start = today.replace(day=1)
            month_end = today.replace(
                day=monthrange(today.year, today.month)[1],
            )
            if self.date_from != month_start or self.date_to != month_end:
                if (
                    self.date_from is not None
                    and self.date_to is not None
                    and self.date_from.day == 1
                    and self.date_to.year == self.date_from.year
                    and self.date_to.month == self.date_from.month
                    and self.date_to.day
                    == monthrange(self.date_from.year, self.date_from.month)[1]
                ):
                    return self.date_from.strftime('%m.%Y')
                start = (
                    self.date_from.strftime('%d.%m.%Y')
                    if self.date_from is not None
                    else '…'
                )
                end = (
                    self.date_to.strftime('%d.%m.%Y')
                    if self.date_to is not None
                    else '…'
                )
                return f'{start} – {end}'

        labels = {
            'd': _('Сегодня'),
            'w': _('Неделя'),
            'm': _('Текущий месяц'),
            'pm': _('Прошлый'),
            'q': _('Квартал'),
            'y': _('Год'),
            'all': _('Всё время'),
        }
        return str(labels.get(self.period, labels['m']))

    @property
    def period_choices(self) -> list[tuple[str, str, str]]:
        """Return available period presets for the toolbar."""

        today = timezone.localdate()
        quarter = ((today.month - 1) // 3) + 1
        previous_month_start = _previous_month_range(today)[0]
        return [
            ('d', str(_('Сегодня')), today.strftime('%d.%m')),
            ('w', str(_('Неделя')), str(_('пн-вс'))),
            ('m', str(_('Месяц')), today.strftime('%m.%Y')),
            (
                'pm',
                str(_('Прошлый')),
                previous_month_start.strftime('%m.%Y'),
            ),
            (
                'q',
                str(_('{quarter} квартал')).format(quarter=quarter),
                str(_('3 мес.')),
            ),
            ('y', str(today.year), str(_('год'))),
            ('all', str(_('Всё время')), str(_('архив'))),
        ]

    def date_range(self) -> tuple[date, date] | None:
        """Return selected date range or None for all time."""

        if self.date_from or self.date_to:
            return self.date_from or date.min, self.date_to or date.max

        today = timezone.localdate()
        ranges = {
            'd': (today, today),
            'w': _week_range(today),
            'm': (today.replace(day=1), _end_of_month(today)),
            'pm': _previous_month_range(today),
            'q': _quarter_range(today),
            'y': (date(today.year, 1, 1), date(today.year, 12, 31)),
        }
        return ranges.get(self.period)


def _parse_filter_date(value: str | None) -> date | None:
    if not value:
        return None

    normalized_value = value.strip()
    try:
        if '/' in normalized_value:
            day, month, year = normalized_value.split('/')
            return date(int(year), int(month), int(day))
        return date.fromisoformat(normalized_value)
    except (TypeError, ValueError):
        return None


def _parse_search_amount(value: str) -> Decimal | None:
    """Parse a complete search query as a localized monetary amount."""

    normalized_value = (
        ''.join(value.split()).removesuffix('₽').replace(',', '.')
    )
    if not normalized_value:
        return None
    try:
        amount = abs(Decimal(normalized_value))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() else None


def _week_range(value: date) -> tuple[date, date]:
    start = value - timedelta(days=value.weekday())
    return start, start + timedelta(days=6)


def _quarter_range(value: date) -> tuple[date, date]:
    quarter = (value.month - 1) // 3
    start = date(value.year, quarter * 3 + 1, 1)
    return start, _end_of_month(date(value.year, quarter * 3 + 3, 1))


def _previous_month_range(value: date) -> tuple[date, date]:
    december = 12
    if value.month == 1:
        start = date(value.year - 1, december, 1)
    else:
        start = date(value.year, value.month - 1, 1)
    return start, _end_of_month(start)


class FinancesView(LoginRequiredMixin, TemplateView):
    """Combined income and expense page."""

    template_name = 'finance_account/finances.html'

    def get_template_names(self) -> list[str]:
        """Use a partial template for HTMX list refreshes."""

        if self.request.headers.get('HX-Request') == 'true':
            return ['finance_account/partials/_finances_results.html']
        return [self.template_name]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """Build combined finances context."""

        context = super().get_context_data(**kwargs)
        request = cast('WSGIRequestWithContainer', self.request)
        finances_filter = FinancesFilter.from_request(request)
        group_users = readable_users(
            cast('User', request.user),
            finances_filter.group_id,
        )
        users = group_users
        accounts = Account.objects.filter(user__in=users).order_by(
            'name_account',
        )
        categories = _finances_categories(users)
        feed = _finances_feed(
            request=request,
            users=users,
            finances_filter=finances_filter,
        )
        paginator = constants.PAGINATE_BY_DEFAULT
        page_obj = Paginator(feed, paginator).get_page(
            finances_filter.page,
        )
        page_transactions = list(page_obj.object_list)

        context.update(
            {
                'finances_filter': finances_filter,
                'accounts': accounts,
                'finances_categories': categories,
                'transactions': page_transactions,
                'page_obj': page_obj,
                'summary': _finances_summary(feed),
                'by_day': _group_finances_by_day(page_transactions),
                'by_category': _group_finances_by_category(
                    page_transactions,
                ),
                'selected_group_id': finances_filter.group_id,
                'base_querystring': finances_filter.query_string,
            },
        )
        return context


class FinancesCreateView(LoginRequiredMixin, TemplateView):
    """Combined create view for income and expense operations."""

    template_name = 'finance_account/create.html'

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """Build context with both income and expense forms."""
        context = super().get_context_data(**kwargs)
        request = cast('WSGIRequestWithContainer', self.request)
        if not isinstance(request.user, User):
            raise TypeError('User must be authenticated')
        current_user = request.user
        income_categories = Category.objects.filter(
            user=current_user,
            type=TransactionType.INCOME,
            system_kind='',
        )
        expense_categories = Category.objects.filter(
            user=current_user,
            type=TransactionType.EXPENSE,
            system_kind='',
        )
        accounts = (
            Account.objects.available_for_operations()
            .filter(user=current_user)
            .exclude(type_account=constants.ACCOUNT_TYPE_DEPOSIT)
            .order_by('name_account')
        )
        context.update(
            {
                'income_categories': get_category_display_list(
                    income_categories,
                ),
                'expense_categories': get_category_display_list(
                    expense_categories,
                ),
                'accounts': accounts,
                'server_today_iso': timezone.localdate().isoformat(),
            },
        )
        return context

    def post(self, request: Any, *args: Any, **kwargs: Any) -> HttpResponse:
        """Handle POST: create income, expense, or transfer."""
        operation_type = request.POST.get('operation_type', 'expense')
        if operation_type == 'transfer':
            response = self._create_transfer(request)
        elif operation_type == 'income':
            response = self._create_transaction(
                request,
                TransactionType.INCOME,
            )
        else:
            response = self._create_transaction(
                request,
                TransactionType.EXPENSE,
            )
        if request.headers.get('HX-Request') == 'true':
            return self._quick_add_response(response)
        return response

    def _create_transfer(self, request: Any) -> HttpResponse:
        typed_request = cast('RequestWithContainer', request)
        accounts = Account.objects.filter(user=request.user).order_by(
            'name_account',
        )
        form_data = request.POST.copy()
        form_data['notes'] = request.POST.get('description', '')
        form = ComposerTransferForm(form_data, account_queryset=accounts)
        if not form.is_valid():
            messages.error(request, self._transfer_form_error(form))
            return self._transfer_error_redirect()
        cleaned = form.cleaned_data
        try:
            typed_request.container.finance_account.transfer_service().transfer_money(
                from_account=cleaned['from_account'],
                to_account=cleaned['to_account'],
                amount=cleaned['amount'],
                user=request.user,
                exchange_date=cleaned['date'],
                notes=cleaned.get('notes') or '',
            )
            messages.success(request, constants.SUCCESS_MESSAGE_TRANSFER_MONEY)
        except (
            ValidationError,
            ValueError,
            TypeError,
            PermissionDenied,
        ) as error:
            messages.error(request, _error_text(error))
            return self._transfer_error_redirect()
        return self._transfer_success_redirect(request, cleaned)

    @staticmethod
    def _transfer_form_error(form: ComposerTransferForm) -> str:
        for field_errors in form.errors.values():
            for error in field_errors:
                return str(error)
        return str(_('Пожалуйста, исправьте ошибки в форме.'))

    @staticmethod
    def _transfer_error_redirect() -> HttpResponseRedirect:
        return HttpResponseRedirect(
            f'{reverse("finances_create")}?{urlencode({"type": "transfer"})}',
        )

    @staticmethod
    def _transfer_success_redirect(
        request: Any,
        cleaned: dict[str, Any],
    ) -> HttpResponseRedirect:
        if request.POST.get('action') != 'save_and_add':
            return HttpResponseRedirect(reverse('finances'))
        params = {
            'type': 'transfer',
            'from_account': cleaned['from_account'].pk,
            'to_account': cleaned['to_account'].pk,
        }
        params.update(_date_query_params(cleaned.get('date')))
        return HttpResponseRedirect(
            f'{reverse("finances_create")}?{urlencode(params)}',
        )

    @staticmethod
    def _quick_add_response(response: HttpResponse) -> HttpResponse:
        """Return a lightweight 200/400 response for the quick-add drawer.

        The drawer issues a `fetch()` from the accounts dashboard and only
        needs to know whether the operation succeeded — full template
        rendering happens after the JS reloads the page.
        """
        if isinstance(response, HttpResponseRedirect):
            target = response['Location']
            ok = reverse('finances_create') not in target
            return HttpResponse(status=204 if ok else 400)
        return response

    def _success_redirect(
        self,
        request: Any,
        operation_type: str,
        cleaned: dict[str, Any],
    ) -> HttpResponse:
        """Redirect after successful create.

        If the user pressed «Сохранить и добавить ещё», return to the composer
        page with type/category/account/date/time preserved via query string.
        Otherwise return to the finances list.
        """
        if request.POST.get('action') != 'save_and_add':
            return HttpResponseRedirect(reverse('finances'))
        params = {
            'type': operation_type,
            'category': cleaned['category'].pk,
            'account': cleaned['account'].pk,
        }
        params.update(_date_query_params(cleaned.get('date')))
        return HttpResponseRedirect(
            f'{reverse("finances_create")}?{urlencode(params)}',
        )

    def _create_transaction(
        self,
        request: Any,
        type_value: str,
    ) -> HttpResponse:
        typed_request = cast('RequestWithContainer', request)
        category_queryset = Category.objects.filter(
            user=request.user,
            type=type_value,
        )
        accounts = (
            Account.objects.available_for_operations()
            .filter(user=request.user)
            .exclude(type_account=constants.ACCOUNT_TYPE_DEPOSIT)
        )
        form_data = request.POST.copy()
        form_data['type'] = type_value
        form = TransactionForm(
            form_data,
            category_queryset=category_queryset,
            account_queryset=accounts,
        )
        if not form.is_valid():
            if form.credit_card_transfer_url:
                messages.error(
                    request,
                    format_html(
                        '{} <a href="{}">{}</a>',
                        constants.CREDIT_CARD_INCOME_BAN,
                        form.credit_card_transfer_url,
                        _('Сделать перевод'),
                    ),
                )
            else:
                messages.error(
                    request,
                    _('Пожалуйста, исправьте ошибки в форме.'),
                )
            return HttpResponseRedirect(reverse('finances_create'))
        cd = form.cleaned_data
        planned_id, planned_error = self._chosen_planned(request)
        if planned_error is not None:
            messages.error(request, planned_error)
            return HttpResponseRedirect(reverse('finances_create'))
        try:
            if planned_id is None:
                typed_request.container.transactions.transaction_service().add_transaction(
                    CreateTransactionCommand(
                        user=request.user,
                        account=cd['account'],
                        category=cd['category'],
                        amount=cd['amount'],
                        transaction_date=cd['date'],
                        type_value=type_value,
                    ),
                )
                success_message = (
                    constants.SUCCESS_INCOME_ADDED
                    if type_value == TransactionType.INCOME
                    else constants.SUCCESS_EXPENSE_ADDED
                )
            else:
                typed_request.container.recurring.planned_operation_action_service().confirm_matching(
                    request.user,
                    planned_id,
                    {
                        'account': cd['account'],
                        'category': cd['category'],
                        'amount': cd['amount'],
                        'date': cd['date'],
                        'description': cd.get('description') or '',
                    },
                )
                success_message = (
                    constants.SUCCESS_MESSAGE_RECURRING_MATCH_LINKED
                )
            messages.success(request, success_message)
        except (
            ValueError,
            TypeError,
            PermissionDenied,
            ValidationError,
        ) as error:
            if planned_id is not None:
                messages.error(request, _error_text(error))
                return HttpResponseRedirect(reverse('finances_create'))
            error_message = (
                _('Ошибка при создании дохода.')
                if type_value == TransactionType.INCOME
                else _('Ошибка при создании расхода.')
            )
            messages.error(request, error_message)
            return HttpResponseRedirect(reverse('finances'))
        return self._success_redirect(request, type_value, cd)

    @staticmethod
    def _chosen_planned(
        request: Any,
    ) -> 'tuple[int | None, str | None]':
        """The planned date the user asked to close, or the reason he didn't.

        An empty field means the operation is a plain one. A filled-in one
        that is not a number is a broken form, not a request to forget the
        choice: answering it with a silent plain operation would create the
        very duplicate the linking exists to prevent.
        """
        chosen = request.POST.get('planned_operation', '').strip()
        if not chosen:
            return None, None
        planned_id = positive_int(chosen)
        if planned_id is None:
            return None, str(
                _(
                    'Выберите плановую операцию из предложенных '
                    'или снимите выбор.',
                ),
            )
        return planned_id, None


def _error_text(error: Exception) -> str:
    """One readable line out of the error a service raised."""
    if isinstance(error, ValidationError):
        return ' '.join(str(message) for message in error.messages)
    return str(error)


def _date_query_params(op_date: Any) -> dict[str, str]:
    if isinstance(op_date, datetime):
        return {
            'date': op_date.date().isoformat(),
            'time': op_date.time().strftime('%H:%M'),
        }
    if isinstance(op_date, date):
        return {'date': op_date.isoformat()}
    return {}


def _finances_return_url(request: HttpRequest) -> str:
    """Return the finances list URL the user came from, keeping filters."""
    next_url = request.POST.get('next') or request.GET.get('next') or ''
    if url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return next_url
    return reverse('finances')


class TransactionUpdateView(
    LoginRequiredMixin,
    UpdateView[Transaction, TransactionUpdateForm],
):
    """Update a unified transaction from the finances list."""

    model = Transaction
    form_class = TransactionUpdateForm
    template_name = 'finance_account/update_transaction.html'

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """Expose the filtered finances URL for cancel and breadcrumb."""
        context = super().get_context_data(**kwargs)
        context['return_url'] = _finances_return_url(self.request)
        return context

    def get_object(self, queryset: Any = None) -> Transaction:
        """Return a transaction owned by the current user."""
        if not isinstance(self.request.user, User):
            raise TypeError('User must be authenticated')
        return get_object_or_404(
            Transaction.objects.select_related('user', 'category', 'account'),
            pk=self.kwargs['pk'],
            user=self.request.user,
        )

    def get_form_kwargs(self) -> dict[str, Any]:
        """Offer categories of both types; the chosen one sets the type."""
        if not isinstance(self.request.user, User):
            raise TypeError('User must be authenticated')
        kwargs = super().get_form_kwargs()
        transaction_obj = self.get_object()
        categories = Category.objects.filter(user=self.request.user)
        kwargs['category_queryset'] = categories
        if 'data' in kwargs:
            data = kwargs['data'].copy()
            category_id = str(data.get('category', ''))
            category = (
                categories.filter(pk=category_id).first()
                if category_id.isdigit()
                else None
            )
            if category is not None:
                data['type'] = category.type
            kwargs['data'] = data
        kwargs['account_queryset'] = (
            Account.objects.available_for_operations()
            .filter(user=self.request.user)
            .exclude(type_account=constants.ACCOUNT_TYPE_DEPOSIT)
        )
        kwargs.setdefault('initial', {})['type'] = transaction_obj.type
        kwargs['offer_merchant_rule'] = bool(self.get_merchant_key())
        kwargs['build_category_choices'] = False
        return kwargs

    def get_merchant_key(self) -> str:
        """Return the merchant key the edited operation belongs to.

        An imported row already decided whether the operation names a
        merchant, so its stored key is trusted as it is: a row the parser
        left without a key never gets one from the raw text of the row.
        """
        transaction_obj = self.get_object()
        row = transaction_obj.statement_rows.values_list(
            'merchant_key',
            'description',
            'kind',
            'suggested_category',
        ).first()
        if row is None:
            return row_merchant_key(transaction_obj.description)
        stored_key, description, kind, bank_hint = row
        if kind in constants.BANK_STATEMENT_ROW_KINDS_WITHOUT_MERCHANT:
            return ''
        if is_person_transfer(description) or is_person_transfer(bank_hint):
            return ''
        return str(stored_key or '')

    def get_form(self, form_class: Any = None) -> TransactionUpdateForm:
        """Group category choices by type."""
        form = super().get_form(form_class)
        field = cast('ModelChoiceField[Category]', form.fields['category'])
        categories = (
            Category.objects.none()
            if field.queryset is None
            else field.queryset.filter(system_kind='')
        )
        field.choices = [
            ('', '---------'),
            *(
                (
                    label,
                    get_category_choices(
                        categories.filter(type=kind),
                        max_level=3,
                    ),
                )
                for kind, label in (
                    (TransactionType.EXPENSE, _('Расходы')),
                    (TransactionType.INCOME, _('Доходы')),
                )
            ),
        ]
        return form

    def form_valid(self, form: TransactionUpdateForm) -> HttpResponse:
        """Persist changes through TransactionService for balance safety."""
        request = cast('RequestWithContainer', self.request)
        if not isinstance(request.user, User):
            raise TypeError('User must be authenticated')
        cd = form.cleaned_data
        transaction_obj = self.get_object()
        try:
            with transaction.atomic():
                request.container.transactions.transaction_service().update_transaction(
                    UpdateTransactionCommand(
                        user=request.user,
                        transaction_obj=transaction_obj,
                        account=cd['account'],
                        category=cd['category'],
                        amount=cd['amount'],
                        transaction_date=cd['date'],
                        type_value=cd['type'],
                    ),
                )
                self._remember_merchant_rule(request, form)
            messages.success(request, _('Операция успешно обновлена.'))
            return HttpResponseRedirect(_finances_return_url(request))
        except (
            ValueError,
            TypeError,
            PermissionDenied,
            ValidationError,
        ) as error:
            # str(ValidationError) renders as a Python list.
            form.add_error(
                None,
                error if isinstance(error, ValidationError) else str(error),
            )
            return self.form_invalid(form)

    def _remember_merchant_rule(
        self,
        request: 'RequestWithContainer',
        form: TransactionUpdateForm,
    ) -> None:
        """Store the chosen category as the future rule of the merchant.

        Only the memory of the merchant changes here, so the operations
        already posted keep their own categories and the account balances
        stay untouched.
        """
        category = form.cleaned_data['category']
        if not form.cleaned_data.get('update_merchant_rule'):
            return
        if category is None:
            return
        merchant = self.get_merchant_key()
        if not merchant:
            return
        request.container.users.merchant_categorization_service().remember_category(
            user_id=request.user.pk,
            merchant_key=merchant,
            transaction_type=form.cleaned_data['type'],
            category_id=category.pk,
        )


class TransactionCopyView(LoginRequiredMixin, View):
    """Open a prefilled creation form without posting a transaction."""

    def post(
        self,
        request: 'RequestWithContainer',
        *args: Any,
        **kwargs: Any,
    ) -> HttpResponse:
        original = get_object_or_404(
            Transaction,
            pk=kwargs['pk'],
            user=request.user,
        )
        params = {
            'type': original.type,
            'category': original.category_id,
            'account': original.account_id,
            'amount': str(original.amount),
        }
        return HttpResponseRedirect(
            f'{reverse("finances_create")}?{urlencode(params)}',
        )


class TransactionDeleteView(LoginRequiredMixin, View):
    """Delete a unified transaction and return to finances."""

    def post(
        self,
        request: 'RequestWithContainer',
        *args: Any,
        **kwargs: Any,
    ) -> HttpResponse:
        transaction_id = kwargs.get('pk')
        if transaction_id is None:
            messages.error(request, _('Некорректный идентификатор операции.'))
            return redirect('finances')
        transaction_obj = get_object_or_404(
            Transaction.objects.select_related('user', 'account'),
            pk=transaction_id,
            user=request.user,
        )
        try:
            request.container.transactions.transaction_service().delete_transaction(
                user=request.user,
                transaction_obj=transaction_obj,
            )
            messages.success(request, _('Операция успешно удалена.'))
        except (ValueError, TypeError, PermissionDenied) as error:
            messages.error(request, str(error))
        return HttpResponseRedirect(_finances_return_url(request))


class TransferDeleteView(LoginRequiredMixin, View):
    """Delete a transfer and return to finances."""

    def post(
        self,
        request: 'RequestWithContainer',
        *args: Any,
        **kwargs: Any,
    ) -> HttpResponse:
        transfer_id = kwargs.get('pk')
        if transfer_id is None:
            messages.error(request, _('Некорректный идентификатор перевода.'))
            return redirect('finances')
        try:
            (
                request.container.finance_account.transfer_service().delete_transfer(
                    transfer_id=int(transfer_id),
                    user=request.user,
                )
            )
            messages.success(request, _('Перевод успешно удалён.'))
        except (
            ValidationError,
            ValueError,
            TypeError,
            PermissionDenied,
        ) as error:
            messages.error(request, str(error))
        return HttpResponseRedirect(_finances_return_url(request))


class FinancesCategoryView(LoginRequiredMixin, TemplateView):
    """Combined category settings page for finance operations."""

    template_name = 'finance_account/categories.html'
    depth = 3

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """Build context with user income and expense category trees."""
        context = super().get_context_data(**kwargs)
        user = cast('User', self.request.user)
        request = cast('RequestWithContainer', self.request)
        category_service = request.container.transactions.category_service()
        context.update(
            {
                'income_categories': category_service.get_category_tree(
                    user,
                    TransactionType.INCOME,
                    depth=self.depth,
                ),
                'expense_categories': category_service.get_category_tree(
                    user,
                    TransactionType.EXPENSE,
                    depth=self.depth,
                ),
                **merchant_rules_context(self.request),
            },
        )
        return context


def _end_of_month(value: date) -> date:
    december = 12
    if value.month == december:
        return date(value.year, december, 31)
    return date(value.year, value.month + 1, 1) - timedelta(days=1)


def _finances_categories(users: Iterable[User]) -> list[FinancesCategoryChoice]:
    categories = [
        FinancesCategoryChoice(
            key=f'{category.type}-{category.pk}',
            name=category.name,
            type=category.type,
        )
        for category in Category.objects.filter(user__in=users)
    ]
    categories.extend(
        [
            FinancesCategoryChoice(
                key='receipt',
                name=str(RECEIPT_CATEGORY_NAME),
                type='expense',
            ),
            FinancesCategoryChoice(
                key='transfer',
                name=str(_('Перевод')),
                type='transfer',
            ),
            FinancesCategoryChoice(
                key='deposit-interest',
                name=str(_('Проценты по вкладу')),
                type='income',
            ),
        ],
    )
    return sorted(categories, key=lambda item: (item.type, item.name))


def _category_ids(keys: list[str], prefix: str) -> list[int]:
    return [
        int(value.removeprefix(prefix))
        for value in keys
        if value.startswith(prefix) and value.removeprefix(prefix).isdigit()
    ]


def _apply_date_filter[ModelType: Model](
    queryset: QuerySet[ModelType],
    field: str,
    f: FinancesFilter,
) -> QuerySet[ModelType]:
    date_range = f.date_range()
    if date_range is None:
        return queryset
    start, end = date_range
    return queryset.filter(
        **{
            f'{field}__date__gte': start,
            f'{field}__date__lte': end,
        },
    )


@dataclass(frozen=True)
class _DbSource:
    """Filtered queryset that contributes rows to the finances page."""

    queryset: QuerySet[Any]
    date_field: str
    signed: Any
    magnitude: Any
    related: tuple[str, ...]
    build: Callable[[Any], FinancesTransaction]


@dataclass
class _Totals:
    income: Decimal = field(default_factory=Decimal)
    expense: Decimal = field(default_factory=Decimal)
    count: int = 0
    money_count: int = 0


class _FinancesFeed(Sequence[FinancesTransaction]):
    """Lazy, DB-paginated sequence of finances rows.

    Totals and the sparkbar come from DB aggregates. For a page slice only
    lightweight ``(pk, date)`` pairs are read from every source; full rows
    are loaded for the page items alone.
    """

    def __init__(
        self,
        sources: list[_DbSource],
        interest_rows: list[FinancesTransaction],
    ) -> None:
        self.sources = sources
        self.interest_rows = interest_rows
        self._totals: _Totals | None = None

    def totals(self) -> _Totals:
        """Return aggregated income, expense and counts over all sources."""

        if self._totals is None:
            totals = _Totals()
            for source in self.sources:
                annotated = _annotate_source(source)
                aggregated = annotated.aggregate(
                    income=models.Sum(
                        'signed_value',
                        filter=models.Q(signed_value__gt=0),
                    ),
                    expense=models.Sum(
                        'magnitude_value',
                        filter=models.Q(signed_value__lt=0),
                    ),
                    count=models.Count('pk'),
                    money_count=models.Count(
                        'pk',
                        filter=~models.Q(signed_value=0),
                    ),
                )
                totals.income += aggregated['income'] or Decimal()
                totals.expense += aggregated['expense'] or Decimal()
                totals.count += aggregated['count']
                totals.money_count += aggregated['money_count']
            for row in self.interest_rows:
                if row.amount > 0:
                    totals.income += row.amount
                elif row.amount < 0:
                    totals.expense += row.abs_amount
                totals.count += 1
                if row.amount != 0:
                    totals.money_count += 1
            self._totals = totals
        return self._totals

    def spark_buckets(
        self,
        days: list[date],
    ) -> dict[date, dict[str, Decimal]]:
        """Return daily positive and negative totals for the given days."""

        buckets = {day: {'pos': Decimal(), 'neg': Decimal()} for day in days}
        for source in self.sources:
            rows = (
                _annotate_source(source)
                .filter(
                    **{
                        f'{source.date_field}__date__gte': days[0],
                        f'{source.date_field}__date__lte': days[-1],
                    },
                )
                .order_by()
                .annotate(day=TruncDate(source.date_field))
                .values('day')
                .annotate(
                    pos=models.Sum(
                        'signed_value',
                        filter=models.Q(signed_value__gt=0),
                    ),
                    neg=models.Sum(
                        'magnitude_value',
                        filter=models.Q(signed_value__lte=0),
                    ),
                )
            )
            for row in rows:
                bucket = buckets.get(row['day'])
                if bucket is not None:
                    bucket['pos'] += row['pos'] or Decimal()
                    bucket['neg'] += row['neg'] or Decimal()
        for row in self.interest_rows:
            bucket = buckets.get(_to_date(row.date))
            if bucket is None:
                continue
            if row.amount > 0:
                bucket['pos'] += row.amount
            else:
                bucket['neg'] += row.abs_amount
        return buckets

    def __len__(self) -> int:
        return self.totals().count

    @overload
    def __getitem__(self, item: int) -> FinancesTransaction: ...

    @overload
    def __getitem__(self, item: slice) -> list[FinancesTransaction]: ...

    def __getitem__(
        self,
        item: int | slice,
    ) -> FinancesTransaction | list[FinancesTransaction]:
        if isinstance(item, int):
            index = item if item >= 0 else len(self) + item
            if not 0 <= index < len(self):
                raise IndexError(item)
            return self[index : index + 1][0]
        start, stop, _step = item.indices(len(self))
        if start >= stop:
            return []
        # Entries are collected in source order so that the stable sort
        # keeps ties ordered by source, then by position inside a source.
        entries: list[tuple[Any, int, Any]] = []
        for index, source in enumerate(self.sources):
            light = source.queryset.order_by(
                f'-{source.date_field}',
                '-pk',
            ).values_list('pk', source.date_field)[:stop]
            entries.extend((date_, index, pk) for pk, date_ in light)
        entries.extend(
            (row.date, len(self.sources), row) for row in self.interest_rows
        )
        page = sorted(entries, key=lambda entry: entry[0], reverse=True)[
            start:stop
        ]

        pks_by_source: dict[int, list[int]] = {}
        for _date, index, ref in page:
            if index < len(self.sources):
                pks_by_source.setdefault(index, []).append(ref)
        built: dict[tuple[int, int], FinancesTransaction] = {}
        for index, pks in pks_by_source.items():
            source = self.sources[index]
            objects = source.queryset.select_related(*source.related).in_bulk(
                pks,
            )
            built.update(
                {(index, pk): source.build(obj) for pk, obj in objects.items()},
            )
        return [
            ref if index == len(self.sources) else built[(index, ref)]
            for _date, index, ref in page
        ]


def _annotate_source(source: _DbSource) -> QuerySet[Any]:
    return cast(
        'QuerySet[Any]',
        source.queryset.annotate(
            signed_value=source.signed,
            magnitude_value=source.magnitude,
        ),
    )


def _finances_feed(
    *,
    request: HttpRequest,
    users: list[User],
    finances_filter: FinancesFilter,
) -> _FinancesFeed:
    if not isinstance(request.user, User):
        raise TypeError('User must be authenticated')
    current_user = request.user
    sources: list[_DbSource] = []
    if finances_filter.type in {'all', TransactionType.INCOME}:
        sources.extend(
            _typed_sources(
                current_user=current_user,
                users=users,
                finances_filter=finances_filter,
                type_value=TransactionType.INCOME,
            ),
        )
    if finances_filter.type in {'all', TransactionType.EXPENSE}:
        sources.extend(
            _typed_sources(
                current_user=current_user,
                users=users,
                finances_filter=finances_filter,
                type_value=TransactionType.EXPENSE,
            ),
        )
        sources.extend(
            _receipt_sources(current_user, users, finances_filter),
        )
    if finances_filter.type in {'all', 'transfer'}:
        sources.extend(
            _transfer_sources(
                current_user=current_user,
                users=users,
                finances_filter=finances_filter,
            ),
        )
    interest_rows: list[FinancesTransaction] = []
    if finances_filter.type in {
        'all',
        TransactionType.INCOME,
        TransactionType.EXPENSE,
    }:
        interest_rows = _deposit_interest_transactions(
            users=users,
            finances_filter=finances_filter,
        )
        if finances_filter.type == TransactionType.INCOME:
            interest_rows = [row for row in interest_rows if row.amount >= 0]
        elif finances_filter.type == TransactionType.EXPENSE:
            interest_rows = [row for row in interest_rows if row.amount < 0]
    return _FinancesFeed(sources, interest_rows)


def _finances_transactions(
    *,
    request: HttpRequest,
    users: list[User],
    finances_filter: FinancesFilter,
) -> list[FinancesTransaction]:
    feed = _finances_feed(
        request=request,
        users=users,
        finances_filter=finances_filter,
    )
    return feed[: len(feed)]


def _apply_owner_month_filter(
    queryset: QuerySet[Transaction],
    users: list[User],
    month: date,
) -> QuerySet[Transaction]:
    users_by_tz: dict[Any, list[User]] = defaultdict(list)
    for member in users:
        users_by_tz[user_timezone(member)].append(member)
    date_q = models.Q()
    for members in users_by_tz.values():
        start, end = user_month_bounds(members[0], month)
        date_q |= models.Q(
            user_id__in=[member.pk for member in members],
            date__gte=start,
            date__lt=end,
        )
    return queryset.filter(date_q)


def _typed_sources(
    current_user: User,
    users: list[User],
    finances_filter: FinancesFilter,
    type_value: str,
) -> list[_DbSource]:
    queryset: QuerySet[Transaction] = Transaction.objects.filter(
        user__in=users,
        type=type_value,
    )
    if finances_filter.currency:
        queryset = queryset.filter(account__currency=finances_filter.currency)
    if finances_filter.account_ids:
        queryset = queryset.filter(account_id__in=finances_filter.account_ids)
    category_ids = _category_ids(
        finances_filter.category_keys,
        f'{type_value}-',
    )
    if category_ids:
        queryset = queryset.filter(category_id__in=category_ids)
    elif finances_filter.category_keys:
        return []
    date_from = finances_filter.date_from
    date_to = finances_filter.date_to
    is_full_month = (
        date_from is not None
        and date_to is not None
        and date_from.day == 1
        and date_to.year == date_from.year
        and date_to.month == date_from.month
        and date_to.day == monthrange(date_from.year, date_from.month)[1]
    )
    if (
        finances_filter.owner_tz
        and category_ids
        and is_full_month
        and date_from is not None
    ):
        queryset = _apply_owner_month_filter(queryset, users, date_from)
    else:
        queryset = _apply_date_filter(queryset, 'date', finances_filter)
    if finances_filter.min_amount:
        queryset = queryset.filter(amount__gte=finances_filter.min_amount)
    if finances_filter.q:
        query = finances_filter.q
        search_filter = (
            models.Q(category__name__icontains=query)
            | models.Q(account__name_account__icontains=query)
            | models.Q(description__icontains=query)
            | models.Q(user__username__icontains=query)
        )
        search_amount = _parse_search_amount(query)
        if search_amount is not None:
            search_filter |= models.Q(amount=search_amount)
        queryset = queryset.filter(search_filter)

    signed = (
        -models.F('amount')
        if type_value == TransactionType.EXPENSE
        else models.F('amount')
    )
    return [
        _DbSource(
            queryset=queryset,
            date_field='date',
            signed=signed,
            magnitude=Abs('amount'),
            related=(
                'account',
                'category',
                'user',
                'planned_operation__recurring',
            ),
            build=lambda obj: _build_transaction_row(obj, current_user),
        ),
    ]


def _build_transaction_row(
    transaction_obj: Transaction,
    current_user: User,
) -> FinancesTransaction:
    amount = transaction_obj.amount
    if transaction_obj.type == TransactionType.EXPENSE:
        amount = -amount
    planned = getattr(transaction_obj, 'planned_operation', None)
    recurring_name = ''
    recurring_url = ''
    if planned is not None:
        recurring_name = planned.recurring.name
        recurring_url = (
            f'{reverse("recurring:list")}?{urlencode({"q": recurring_name})}'
        )
    return FinancesTransaction(
        key=f'{transaction_obj.type}-{transaction_obj.pk}',
        source=transaction_obj.type,
        source_id=transaction_obj.pk,
        date=transaction_obj.date,
        amount=amount,
        category_name=transaction_obj.category.name,
        category_key=f'{transaction_obj.type}-{transaction_obj.category_id}',
        account_name=transaction_obj.account.name_account,
        user_name=transaction_obj.user.username,
        edit_url=reverse(
            'finance_account:transaction_change',
            kwargs={'pk': transaction_obj.pk},
        ),
        copy_url=reverse(
            'finance_account:transaction_copy',
            kwargs={'pk': transaction_obj.pk},
        ),
        delete_url=reverse(
            'finance_account:transaction_delete',
            kwargs={'pk': transaction_obj.pk},
        ),
        can_edit=transaction_obj.user_id == current_user.pk,
        recurring_name=recurring_name,
        recurring_url=recurring_url,
    )


def _build_transfer_row(
    transfer: TransferMoneyLog,
    current_user: User,
) -> FinancesTransaction:
    from_account_name = str(_('Удалённый счёт'))
    to_account_name = str(_('Удалённый счёт'))
    if transfer.from_account is not None:
        from_account_name = transfer.from_account.name_account
    if transfer.to_account is not None:
        to_account_name = transfer.to_account.name_account
    deposit = _deposit_of_transfer(transfer)
    return FinancesTransaction(
        key=f'transfer-{transfer.pk}',
        source='transfer',
        source_id=transfer.pk,
        date=transfer.exchange_date,
        amount=Decimal(),
        category_name=str(_('Перевод')),
        category_key='transfer',
        account_name=from_account_name,
        user_name=transfer.user.username,
        edit_url=reverse('finance_account:transfer_money'),
        copy_url='',
        delete_url=reverse(
            'finance_account:transfer_delete',
            kwargs={'pk': transfer.pk},
        ),
        can_edit=transfer.user_id == current_user.pk and deposit is None,
        detail_url=('' if deposit is None else deposit.get_absolute_url()),
        transfer_amount=transfer.amount,
        transfer_from_account_name=from_account_name,
        transfer_to_account_name=to_account_name,
    )


def _deposit_of_transfer(transfer: TransferMoneyLog) -> Deposit | None:
    """Return the deposit whose principal this transfer moved, if any."""
    event = transfer.deposit_principal_event
    if event is None:
        return None
    return event.deposit


def _transfer_sources(
    current_user: User,
    users: list[User],
    finances_filter: FinancesFilter,
) -> list[_DbSource]:
    queryset: QuerySet[TransferMoneyLog] = TransferMoneyLog.objects.filter(
        user__in=users,
    )
    queryset = _apply_date_filter(queryset, 'exchange_date', finances_filter)
    if finances_filter.currency:
        queryset = queryset.filter(
            models.Q(from_account__currency=finances_filter.currency)
            | models.Q(to_account__currency=finances_filter.currency),
        )
    if finances_filter.account_ids:
        queryset = queryset.filter(
            models.Q(from_account_id__in=finances_filter.account_ids)
            | models.Q(to_account_id__in=finances_filter.account_ids),
        )
    if finances_filter.category_keys and 'transfer' not in (
        finances_filter.category_keys
    ):
        return []
    if finances_filter.min_amount:
        queryset = queryset.filter(amount__gte=finances_filter.min_amount)
    if finances_filter.q:
        query = finances_filter.q
        search_filter = (
            models.Q(from_account__name_account__icontains=query)
            | models.Q(to_account__name_account__icontains=query)
            | models.Q(notes__icontains=query)
        )
        search_amount = _parse_search_amount(query)
        if search_amount is not None:
            search_filter |= models.Q(amount=search_amount)
        transfer_name = str(_('Перевод'))
        if query.casefold() not in transfer_name.casefold():
            queryset = queryset.filter(search_filter)

    return [
        _DbSource(
            queryset=queryset,
            date_field='exchange_date',
            signed=models.Value(
                Decimal(),
                output_field=models.DecimalField(),
            ),
            magnitude=models.F('amount'),
            related=(
                'from_account',
                'to_account',
                'user',
                'deposit_principal_event__deposit',
            ),
            build=lambda obj: _build_transfer_row(obj, current_user),
        ),
    ]


def _deposit_interest_transactions(
    users: list[User],
    finances_filter: FinancesFilter,
) -> list[FinancesTransaction]:
    """Surface confirmed interest payouts as read-only ledger rows.

    Deliberately reads DepositCapitalizationEvent directly rather than
    creating a Transaction — the dashboard KPI totals already derive
    income/expense from these events (see reporting.signed_interest), so
    mirroring them into Transaction would double-count there. This page
    computes its own summary from the returned rows, so no double count
    happens here.
    """
    if finances_filter.category_keys and 'deposit-interest' not in (
        finances_filter.category_keys
    ):
        return []
    queryset: QuerySet[DepositCapitalizationEvent] = (
        DepositCapitalizationEvent.objects.filter(
            deposit__account__user__in=users,
            destination__in=(
                InterestPayoutDestination.CAPITALIZATION,
                InterestPayoutDestination.INTERNAL_ACCOUNT,
            ),
        ).select_related(
            'deposit__account__user',
            'destination_account',
        )
    )
    date_range = finances_filter.date_range()
    if date_range is not None:
        start, end = date_range
        queryset = queryset.filter(value_on__gte=start, value_on__lte=end)
    if finances_filter.currency:
        queryset = queryset.filter(
            models.Q(
                destination=InterestPayoutDestination.CAPITALIZATION,
                deposit__account__currency=finances_filter.currency,
            )
            | models.Q(
                destination_account__currency=finances_filter.currency,
            ),
        )
    if finances_filter.account_ids:
        queryset = queryset.filter(
            models.Q(
                destination=InterestPayoutDestination.CAPITALIZATION,
                deposit__account_id__in=finances_filter.account_ids,
            )
            | models.Q(
                destination_account_id__in=finances_filter.account_ids,
            ),
        )

    rows = [_build_interest_row(event) for event in queryset]
    if finances_filter.min_amount:
        rows = [
            row for row in rows if row.abs_amount >= finances_filter.min_amount
        ]
    if finances_filter.q:
        query = finances_filter.q.casefold()
        rows = [
            row
            for row in rows
            if query in row.account_name.casefold()
            or query in row.category_name.casefold()
        ]
    return rows


def _build_interest_row(
    event: DepositCapitalizationEvent,
) -> FinancesTransaction:
    account = (
        event.deposit.account
        if event.destination == InterestPayoutDestination.CAPITALIZATION
        else event.destination_account
    )
    is_reversal = event.reversal_of_id is not None
    amount = -event.net if is_reversal else event.net
    category_name = (
        _('Аннулирование выплаты процентов')
        if is_reversal
        else _('Проценты по вкладу')
    )
    return FinancesTransaction(
        key=f'deposit-interest-{event.pk}',
        source='deposit-interest',
        source_id=event.pk,
        date=timezone.make_aware(datetime.combine(event.value_on, time.min)),
        amount=amount,
        category_name=str(category_name),
        category_key='deposit-interest',
        account_name=account.name_account if account else '',
        user_name=event.deposit.account.user.username,
        edit_url=reverse('deposits:detail', kwargs={'pk': event.deposit_id}),
        copy_url='',
        delete_url='',
        can_edit=False,
        detail_url=reverse(
            'deposits:detail',
            kwargs={'pk': event.deposit_id},
        ),
    )


def _receipt_sources(
    current_user: User,
    users: list[User],
    finances_filter: FinancesFilter,
) -> list[_DbSource]:
    queryset = Receipt.objects.filter(
        user__in=users,
        operation_type=RECEIPT_OPERATION_PURCHASE,
    ).annotate(
        receipt_total=Coalesce(
            'total_sum',
            models.Value(Decimal()),
            output_field=models.DecimalField(),
        ),
    )

    queryset = _apply_date_filter(queryset, 'receipt_date', finances_filter)
    if finances_filter.currency:
        queryset = queryset.filter(account__currency=finances_filter.currency)
    if finances_filter.account_ids:
        queryset = queryset.filter(account_id__in=finances_filter.account_ids)

    if finances_filter.category_keys and 'receipt' not in (
        finances_filter.category_keys
    ):
        return []
    category_name = str(RECEIPT_CATEGORY_NAME)
    if finances_filter.q:
        query = finances_filter.q
        if query.casefold() not in category_name.casefold():
            search_filter = models.Q(
                account__name_account__icontains=query,
            ) | models.Q(user__username__icontains=query)
            search_amount = _parse_search_amount(query)
            if search_amount is not None:
                search_filter |= models.Q(total_sum=search_amount)
            queryset = queryset.filter(search_filter)
    if finances_filter.min_amount:
        queryset = queryset.filter(
            receipt_total__gte=finances_filter.min_amount,
        )

    return [
        _DbSource(
            queryset=queryset,
            date_field='receipt_date',
            signed=-models.F('receipt_total'),
            magnitude=Abs('receipt_total'),
            related=('account', 'user'),
            build=lambda receipt: _build_receipt_transaction(
                key=f'receipt-{receipt.pk}',
                source_id=receipt.pk,
                receipt=receipt,
                current_user=current_user,
                amount=receipt.total_sum or Decimal(),
                category_name=category_name,
                category_key='receipt',
            ),
        ),
    ]


def _build_receipt_transaction(
    *,
    key: str,
    source_id: int | str,
    receipt: Receipt,
    current_user: User,
    amount: Decimal,
    category_name: str,
    category_key: str,
) -> FinancesTransaction:
    return FinancesTransaction(
        key=key,
        source='receipt',
        source_id=source_id,
        date=receipt.receipt_date,
        amount=-amount,
        category_name=category_name,
        category_key=category_key,
        account_name=receipt.account.name_account,
        user_name=receipt.user.username,
        edit_url=reverse('receipts:view', kwargs={'pk': receipt.pk}),
        copy_url='',
        delete_url='',
        can_edit=receipt.user_id == current_user.pk,
        is_receipt=True,
    )


def _finances_summary(feed: _FinancesFeed) -> FinancesSummary:
    totals = feed.totals()
    total_abs = totals.income + totals.expense
    avg_check = (
        total_abs / totals.money_count if totals.money_count else Decimal()
    )
    return FinancesSummary(
        income=totals.income,
        expense=totals.expense,
        net=totals.income - totals.expense,
        avg_check=avg_check,
        count=totals.count,
        spark=_finances_spark(feed),
    )


def _finances_spark(feed: _FinancesFeed) -> list[FinancesSparkBar]:
    today = timezone.localdate()
    days = [today - timedelta(days=offset) for offset in range(13, -1, -1)]
    buckets = feed.spark_buckets(days)
    maximum = max(
        [Decimal(1)]
        + [value for bucket in buckets.values() for value in bucket.values()],
    )
    return [
        FinancesSparkBar(
            label=day.strftime('%d.%m'),
            pos=bucket['pos'],
            neg=bucket['neg'],
            pos_pct=float(bucket['pos'] / maximum * 50),
            neg_pct=float(bucket['neg'] / maximum * 50),
        )
        for day, bucket in buckets.items()
    ]


def _group_finances_by_day(
    transactions: list[FinancesTransaction],
) -> list[FinancesDayGroup]:
    groups: dict[date, list[FinancesTransaction]] = {}
    for tx in transactions:
        groups.setdefault(_to_date(tx.date), []).append(tx)
    return [
        FinancesDayGroup(
            date=group_date,
            label=_day_label(group_date),
            items=items,
            total=sum((item.amount for item in items), Decimal()),
        )
        for group_date, items in sorted(groups.items(), reverse=True)
    ]


def _group_finances_by_category(
    transactions: list[FinancesTransaction],
) -> list[FinancesCategoryGroup]:
    groups: dict[str, list[FinancesTransaction]] = {}
    for tx in transactions:
        groups.setdefault(tx.category_key, []).append(tx)
    totals = [_category_group_abs_total(items) for items in groups.values()]
    total_abs = sum(totals, Decimal()) or Decimal(1)
    max_abs = max(totals) if totals else Decimal(1)
    result = []
    for key, items in groups.items():
        total = _category_group_total(items)
        abs_total = abs(total)
        result.append(
            FinancesCategoryGroup(
                key=key,
                name=items[0].category_name,
                type=items[0].type,
                items=items,
                total=total,
                average=abs_total / len(items),
                share_pct=float(abs_total / total_abs * 100),
                bar_pct=float(abs_total / max_abs * 100),
            ),
        )
    return sorted(result, key=lambda item: abs(item.total), reverse=True)


def _category_group_total(items: list[FinancesTransaction]) -> Decimal:
    if items and items[0].is_transfer:
        return sum((item.abs_amount for item in items), Decimal())
    return sum((item.amount for item in items), Decimal())


def _category_group_abs_total(items: list[FinancesTransaction]) -> Decimal:
    if items and items[0].is_transfer:
        return sum((item.abs_amount for item in items), Decimal())
    return abs(sum((item.amount for item in items), Decimal()))


def _day_label(value: date) -> str:
    today = timezone.localdate()
    if value == today:
        return str(_('Сегодня'))
    if value == today - timedelta(days=1):
        return str(_('Вчера'))
    return value.strftime('%d.%m.%Y')


def _recent_transactions(
    current_user: User,
    users: Iterable[User],
    limit: int = 12,
) -> list[FinancesDayGroup]:
    """Return latest transactions and transfers grouped by day.

    Used by the accounts dashboard to show the "last operations" widget
    without applying any date/category filters.
    """
    user_list = list(users)
    transaction_qs = (
        Transaction.objects.filter(user__in=user_list)
        .select_related(
            'account',
            'category',
            'user',
            'planned_operation__recurring',
        )
        .order_by('-date')[:limit]
    )
    transfer_qs = (
        TransferMoneyLog.objects.filter(user__in=user_list)
        .select_related(
            'from_account',
            'to_account',
            'user',
            'deposit_principal_event__deposit',
        )
        .order_by('-exchange_date')[:limit]
    )
    interest_qs = (
        DepositCapitalizationEvent.objects.filter(
            deposit__account__user__in=user_list,
            destination__in=(
                InterestPayoutDestination.CAPITALIZATION,
                InterestPayoutDestination.INTERNAL_ACCOUNT,
            ),
        )
        .select_related('deposit__account__user', 'destination_account')
        .order_by('-value_on')[:limit]
    )

    transactions = [
        _build_transaction_row(transaction_obj, current_user)
        for transaction_obj in transaction_qs
    ]
    transactions.extend(
        _build_transfer_row(transfer, current_user) for transfer in transfer_qs
    )
    transactions.extend(_build_interest_row(event) for event in interest_qs)
    transactions.sort(key=lambda item: item.date, reverse=True)
    return _group_finances_by_day(transactions[:limit])


def _to_date(value: Any) -> date:
    if isinstance(value, datetime):
        if timezone.is_aware(value):
            return timezone.localtime(value).date()
        return value.date()
    if isinstance(value, date):
        return value
    return cast('date', value.date())


class BaseView:
    """Base view class with common template and success URL configuration."""

    def get_template_name(self) -> str:
        """Get the template name to render."""
        return 'finance_account/account.html'

    def get_success_url(self) -> str | StrOrPromise | None:
        """Get the URL to redirect to after successful operation."""
        return reverse_lazy('finance_account:list')


class AccountBaseView(BaseView):
    """Base view class for account-related operations."""

    def get_queryset(self) -> QuerySet[Account]:
        """Get the queryset of accounts for the current user."""
        request_obj = getattr(self, 'request', None)
        if request_obj is None:
            raise AttributeError('request attribute is required')
        request = cast('WSGIRequestWithContainer', request_obj)
        if not isinstance(request.user, User):
            msg = 'User must be authenticated'
            raise TypeError(msg)
        return Account.objects.by_user(request.user)


class AccountView(
    LoginRequiredMixin,
    GroupAccountMixin,
    SuccessMessageMixin[Any],
    ListView[Account],
    AccountBaseView,
):
    """Display a list of user or group accounts with related forms
    and statistics.

    Shows all accounts for the current user or selected group, provides
    forms for adding and transferring accounts,
    and displays recent transfer logs and account balances. Supports
    group-based filtering and comprehensive
    financial data presentation.
    """

    context_object_name = 'finance_account'
    template_name = 'finance_account/account.html'

    def get_template_names(self) -> list[str]:
        """Return partial template for HTMX requests (group filter)."""
        if self.request.headers.get('HX-Request') == 'true':
            return ['finance_account/_account_dashboard_partial.html']
        return [self.template_name]

    def get_queryset(self) -> QuerySet[Account]:
        """Get the queryset of accounts for the current user or group.

        Uses GroupAccountMixin to get group_id and account_service
        to filter accounts by user or group.
        """
        request = cast('WSGIRequestWithContainer', self.request)
        account_service = request.container.core.account_service()
        group_id = self.get_group_id()
        return cast(
            'QuerySet[Account, Account]',
            account_service.get_accounts_for_user_or_group(
                request.user,
                group_id,
            ),
        )

    def get_context_data(
        self,
        *,
        object_list: Any = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Build the context for the account list page.

        Delegates context building to AccountPageContextService.

        Args:
            **kwargs: Additional context parameters.

        Returns:
            dict: Context for rendering the account list template.
        """
        context = super().get_context_data(
            object_list=object_list,
            **kwargs,
        )

        request = cast('WSGIRequestWithContainer', self.request)
        if not isinstance(request.user, User):
            raise TypeError('User must be authenticated')
        current_user = request.user
        container = request.container.finance_account
        page_context_service = container.account_page_context_service()

        user = page_context_service.get_user_with_groups(
            current_user.pk,
        )
        group_id = self.get_group_id()
        accounts = page_context_service.get_accounts_for_user_or_group(
            user,
            group_id,
        )

        users_in_group = readable_users(current_user, group_id) or [
            current_user,
        ]
        analytics_currency = get_analytics_currency(request, users_in_group)
        balance_trend_period = request.GET.get('balance_trend_period', '30d')
        balance_trend_kind = request.GET.get(
            'balance_trend_kind',
            constants.BALANCE_TREND_KIND_DEBIT,
        )

        page_context = page_context_service.build_account_list_context(
            user,
            accounts,
            currency=analytics_currency.currency,
            balance_trend_period=balance_trend_period,
            balance_trend_kind=balance_trend_kind,
        )

        context.update(page_context)
        context['analytics_currency'] = analytics_currency
        context['month_pulse'] = container.month_pulse_service().build_context(
            current_user,
            users_in_group,
            analytics_currency.currency,
            group_id=group_id,
        )
        context['last_operations'] = _recent_transactions(
            current_user,
            users_in_group,
            limit=12,
        )
        today = local_date(current_user)
        credit_cards_data = build_upcoming_credit_card_schedules(
            accounts,
            container.account_service(),
            today=today,
        )
        context.update(
            build_upcoming_payments_context(
                users=users_in_group,
                credit_cards=credit_cards_data,
                today=today,
                recurring=request.container.recurring.recurring_operation_service(),
                current_user_id=current_user.pk,
                group_id=group_id,
            ),
        )
        context['drawer_accounts'] = (
            Account.objects.available_for_operations()
            .filter(
                user=current_user,
                type_account__in=constants.MANUALLY_CREATABLE_ACCOUNT_TYPES,
            )
            .order_by('name_account')
        )
        context['drawer_income_categories'] = get_category_display_list(
            Category.objects.filter(
                user=current_user,
                type=TransactionType.INCOME,
                system_kind='',
            ),
        )
        context['drawer_expense_categories'] = get_category_display_list(
            Category.objects.filter(
                user=current_user,
                type=TransactionType.EXPENSE,
                system_kind='',
            ),
        )
        reconciliation_service = (
            request.container.users.bank_statement_reconciliation_service()
        )
        link_service = request.container.users.statement_row_link_service()
        pending_rows = list(
            reconciliation_service.pending_transfers_for_user(current_user),
        )
        candidates = link_service.repayment_candidates(pending_rows)
        now = timezone.now()
        grouped_transfers: dict[int, dict[str, Any]] = {}
        for row in pending_rows:
            account = row.upload.account
            group = grouped_transfers.setdefault(
                account.pk,
                {'account': account, 'rows': []},
            )
            group['rows'].append(
                {
                    'row': row,
                    'days_left': max((row.upload.expires_at - now).days, 0),
                    'candidates': candidates[row.pk],
                },
            )
        context['pending_card_transfers'] = list(grouped_transfers.values())
        return context


class AccountCreateView(
    LoginRequiredMixin,
    CreateView[Account, AddAccountForm],
    AccountBaseView,
):
    """
    Handles creation of a new account for the current user.

    Presents a form for account creation, validates and saves the
    account, and provides user feedback.
    """

    form_class = AddAccountForm
    template_name = 'finance_account/add_account.html'
    no_permission_url = reverse_lazy('login')
    success_message = constants.SUCCESS_MESSAGE_ADDED_ACCOUNT

    def get_context_data(
        self,
        *,
        object_list: Any = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """
        Add the account creation form to the context.

        Args:
            **kwargs: Additional context parameters.

        Returns:
            dict: Context with the account creation form.
        """
        context = super().get_context_data(
            object_list=object_list,
            **kwargs,
        )
        context['add_account_form'] = context.get(
            'form',
            self.get_form(),
        )
        return context

    def get_success_url(self) -> str:
        """
        Get the URL to redirect to after successful account creation.

        Returns:
            str: Success redirect URL.
        """
        return str(reverse_lazy('finance_account:list'))

    def form_valid(self, form: AddAccountForm) -> HttpResponse:
        """
        Save the new account and handle success or error feedback.

        Args:
            form (AddAccountForm): The validated account creation form.

        Returns:
            HttpResponseRedirect: Redirect response after processing the form.
        """
        request = cast('WSGIRequestWithContainer', self.request)
        try:
            account = form.save(commit=False)
            if not isinstance(request.user, User):
                raise TypeError('User must be authenticated')
            account.user = request.user
            with audit_operation(kind=AuditOperationKind.ACCOUNT_EDIT):
                account.save()
            messages.success(request, self.success_message)
            return HttpResponseRedirect(self.get_success_url())
        except Exception:
            logger.exception(
                'Ошибка при создании счета',
                user_id=getattr(request.user, 'id', None),
            )
            form.add_error(
                None,
                _('Не удалось создать счет. Пожалуйста, попробуйте позже.'),
            )
            messages.error(
                request,
                _('Не удалось создать счет. Пожалуйста, попробуйте позже.'),
            )
            return self.form_invalid(form)


class ChangeAccountView(
    LoginRequiredMixin,
    SuccessMessageMixin[AddAccountForm],
    UpdateView[Account, AddAccountForm],
    AccountBaseView,
):
    """
    Handles editing of an existing account.

    Presents a form for editing account details and provides user
    feedback on success or error.
    """

    model = Account
    form_class = AddAccountForm
    template_name = 'finance_account/change_account.html'
    success_message = constants.SUCCESS_MESSAGE_CHANGED_ACCOUNT

    def get_queryset(self) -> QuerySet[Account]:
        return (
            super()
            .get_queryset()
            .exclude(
                type_account=constants.ACCOUNT_TYPE_DEPOSIT,
            )
        )

    def get_context_data(
        self,
        *,
        object_list: Any = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """
        Add the account edit form to the context.

        Args:
            **kwargs: Additional context parameters.

        Returns:
            dict: Context with the account edit form.
        """
        try:
            context = super().get_context_data(
                object_list=object_list,
                **kwargs,
            )
            form_class = self.get_form_class()
            form = form_class(**self.get_form_kwargs())
            context['add_account_form'] = form
        except Exception:
            request = cast('WSGIRequestWithContainer', self.request)
            logger.exception(
                'Ошибка при формировании контекста изменения счета',
                user_id=getattr(request.user, 'id', None),
            )
            messages.error(
                request,
                _(
                    'Произошла ошибка при загрузке формы изменения счета. '
                    'Пожалуйста, попробуйте позже.',
                ),
            )
            return super().get_context_data(
                object_list=object_list,
                **kwargs,
            )
        else:
            return context

    def form_valid(self, form: AddAccountForm) -> HttpResponse:
        request = cast('WSGIRequestWithContainer', self.request)
        try:
            account = form.save(commit=False)
            if not isinstance(request.user, User):
                raise TypeError('User must be authenticated')
            account.user = request.user
            with audit_operation(kind=AuditOperationKind.ACCOUNT_EDIT):
                # Only form fields: a concurrent balance change must survive.
                account.save(update_fields=[*form.fields, 'updated_at'])
            messages.success(request, self.success_message)
            return HttpResponseRedirect(str(self.get_success_url()))
        except ValidationError as e:
            form.add_error(None, str(e))
            messages.error(request, str(e))
            return cast('HttpResponse', self.form_invalid(form))
        except Exception:
            logger.exception(
                'Ошибка при изменении счета',
                user_id=getattr(request.user, 'id', None),
            )
            form.add_error(
                None,
                _('Не удалось изменить счет. Пожалуйста, попробуйте позже.'),
            )
            messages.error(
                request,
                _('Не удалось изменить счет. Пожалуйста, попробуйте позже.'),
            )
            return cast('HttpResponse', self.form_invalid(form))

    def form_invalid(self, form: AddAccountForm) -> Any:
        context = self.get_context_data()
        context['add_account_form'] = form
        return self.render_to_response(context)


class BalanceAdjustmentView(
    LoginRequiredMixin,
    FormView[BalanceAdjustmentForm],
):
    """Align an own account balance with the actual one."""

    form_class = BalanceAdjustmentForm
    template_name = 'finance_account/adjust_balance.html'
    success_url = reverse_lazy('finance_account:list')

    @cached_property
    def account(self) -> Account:
        return get_object_or_404(
            Account,
            pk=self.kwargs['pk'],
            user=self.request.user,
        )

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context['account'] = self.account
        return context

    def form_valid(self, form: BalanceAdjustmentForm) -> HttpResponse:
        request = cast('WSGIRequestWithContainer', self.request)
        service = request.container.transactions.balance_adjustment_service()
        try:
            movement = service.adjust_balance(
                user=cast('User', request.user),
                account_id=self.account.pk,
                actual_balance=form.cleaned_data['actual_balance'],
            )
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
        else:
            if movement is None:
                messages.info(request, _('Остаток уже совпадает с введённым.'))
            else:
                messages.success(request, _('Остаток счёта скорректирован.'))
        return HttpResponseRedirect(str(self.get_success_url()))


class TransferMoneyAccountView(
    LoginRequiredMixin,
    SuccessMessageMixin[TransferMoneyAccountForm],
    FormView[TransferMoneyAccountForm],
    AccountBaseView,
):
    """
    Handles money transfers between user accounts.

    Validates and processes money transfer requests, providing user
    feedback and error handling.
    """

    form_class = TransferMoneyAccountForm
    success_message = constants.SUCCESS_MESSAGE_TRANSFER_MONEY
    template_name = 'finance_account/transfer_money.html'

    def get_form_kwargs(self) -> dict[str, Any]:
        """Get form kwargs including user for account filtering."""
        request = cast('WSGIRequestWithContainer', self.request)
        kwargs = super().get_form_kwargs()
        kwargs['user'] = request.user
        kwargs['transfer_service'] = (
            request.container.finance_account.transfer_service()
        )
        kwargs['account_repository'] = (
            request.container.finance_account.account_repository()
        )
        return kwargs

    def get_initial(self) -> dict[str, Any]:
        """Prefill transfer fields from query parameters.

        The accounts page lets users start a transfer from a specific card
        via swipe action (``?from_account=<id>``). Pending statement
        repayments pass ``to_account``, ``amount`` and ``datetime``/``date``
        so the repayment can be conducted from the reminder.
        """
        initial = super().get_initial()
        request = cast('WSGIRequestWithContainer', self.request)
        account_repository = (
            request.container.finance_account.account_repository()
        )
        self._apply_account_initial(
            initial,
            request,
            account_repository,
            'from_account',
        )
        self._apply_account_initial(
            initial,
            request,
            account_repository,
            'to_account',
        )
        self._apply_amount_initial(initial, request)
        initial['statement_row'] = request.GET.get('statement_row')
        self._apply_exchange_date_initial(initial, request)
        return initial

    @staticmethod
    def _apply_account_initial(
        initial: dict[str, Any],
        request: 'WSGIRequestWithContainer',
        account_repository: Any,
        param: str,
    ) -> None:
        value = request.GET.get(param)
        if value and value.isdigit():
            account = (
                account_repository.get_by_user_with_related(request.user)
                .filter(pk=int(value))
                .first()
            )
            if account is not None:
                initial[param] = account

    @staticmethod
    def _apply_amount_initial(
        initial: dict[str, Any],
        request: 'WSGIRequestWithContainer',
    ) -> None:
        value = request.GET.get('amount')
        if value:
            with suppress(InvalidOperation):
                initial['amount'] = Decimal(value)

    @staticmethod
    def _apply_exchange_date_initial(
        initial: dict[str, Any],
        request: 'WSGIRequestWithContainer',
    ) -> None:
        datetime_value = request.GET.get('datetime')
        parsed = parse_datetime(datetime_value) if datetime_value else None
        if parsed is None:
            date_value = request.GET.get('date')
            parsed_date = parse_date(date_value) if date_value else None
            if parsed_date is not None:
                parsed = datetime.combine(parsed_date, time.min)
        if parsed is not None:
            if timezone.is_naive(parsed):
                parsed = timezone.make_aware(parsed)
            initial['exchange_date'] = parsed

    def form_valid(
        self,
        form: TransferMoneyAccountForm,
    ) -> HttpResponseRedirect:
        """
        Process valid form submission.

        Args:
            form: Validated form instance.

        Returns:
            HttpResponseRedirect: Redirect to account list with success message.
        """
        request = cast('WSGIRequestWithContainer', self.request)
        try:
            cleaned_data = form.cleaned_data
            transfer_service = (
                request.container.finance_account.transfer_service()
            )
            transfer_service.transfer_money(
                from_account=cleaned_data['from_account'],
                to_account=cleaned_data['to_account'],
                amount=cleaned_data['amount'],
                user=cleaned_data['from_account'].user,
                exchange_date=cleaned_data.get('exchange_date'),
                notes=cleaned_data.get('notes'),
                statement_row_id=cleaned_data.get('statement_row'),
            )
            messages.success(request, self.success_message)
            return HttpResponseRedirect(reverse('finance_account:list'))
        except ReconciliationExpiredError:
            messages.error(
                request,
                _('Срок хранения выписки истёк.'),
            )
            return self.form_invalid(form)  # type: ignore[return-value]
        except ValidationError as e:
            form.add_error(None, e)
            return self.form_invalid(form)  # type: ignore[return-value]
        except Exception:
            logger.exception(
                'Ошибка при переводе средств между счетами',
                user_id=getattr(request.user, 'id', None),
            )
            messages.error(
                request,
                _(
                    'Произошла ошибка при переводе средств. '
                    'Пожалуйста, попробуйте позже.',
                ),
            )
            return self.form_invalid(form)  # type: ignore[return-value]


class DeleteAccountView(LoginRequiredMixin, DeleteView[Account, Any]):
    """Deletes an own account that has no movements."""

    model = Account
    success_url = reverse_lazy('finance_account:list')

    def get_queryset(self) -> QuerySet[Account]:
        request = cast('WSGIRequestWithContainer', self.request)
        if not isinstance(request.user, User):
            raise TypeError('User must be authenticated')
        return Account.objects.filter(
            user=request.user,
        ).exclude(type_account=constants.ACCOUNT_TYPE_DEPOSIT)

    def form_valid(self, form: Any) -> HttpResponse:
        request = cast('WSGIRequestWithContainer', self.request)
        service = request.container.core.account_service()
        try:
            service.delete_account(
                user=cast('User', request.user),
                account_id=self.object.pk,
            )
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
        else:
            messages.success(request, constants.SUCCESS_MESSAGE_DELETE_ACCOUNT)
        return HttpResponseRedirect(str(self.get_success_url()))


@method_decorator(require_POST, name='dispatch')
class AccountArchiveView(LoginRequiredMixin, View):
    """Send an own account to the archive or bring it back."""

    archive = True

    def post(self, request: Any, pk: int) -> HttpResponse:
        account = get_object_or_404(Account, pk=pk, user=request.user)
        service = request.container.core.account_service()
        action = (
            service.archive_account
            if self.archive
            else service.unarchive_account
        )
        try:
            action(user=request.user, account_id=account.pk)
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
        else:
            messages.success(
                request,
                constants.SUCCESS_MESSAGE_ARCHIVE_ACCOUNT
                if self.archive
                else constants.SUCCESS_MESSAGE_UNARCHIVE_ACCOUNT,
            )
        return redirect('finance_account:list')


@method_decorator(require_POST, name='dispatch')
class QuickCategoryCreateView(LoginRequiredMixin, View):
    """Lightweight JSON endpoint for the accounts dashboard drawer.

    Creates an income or expense category for the current user (no parent,
    no extra fields) and returns its id+name. Used by the quick-add drawer
    to let users add a missing category without leaving the page.
    """

    def post(self, request: Any, *args: Any, **kwargs: Any) -> JsonResponse:
        category_type = request.POST.get('type', 'expense')
        name = (request.POST.get('name') or '').strip()
        if not name:
            return JsonResponse(
                {'ok': False, 'error': str(_('Введите название категории'))},
                status=400,
            )

        if category_type not in {
            TransactionType.INCOME,
            TransactionType.EXPENSE,
        }:
            return JsonResponse(
                {'ok': False, 'error': 'Invalid category type'},
                status=400,
            )

        if len(name) > constants.TWO_HUNDRED_FIFTY:
            return JsonResponse(
                {'ok': False, 'error': str(_('Слишком длинное название'))},
                status=400,
            )

        existing = Category.objects.filter(
            user=request.user,
            name=name,
            type=category_type,
        ).first()
        if existing is not None and existing.system_kind:
            return JsonResponse(
                {
                    'ok': False,
                    'error': str(_('Это название зарезервировано системой')),
                },
                status=400,
            )
        if existing is not None:
            return JsonResponse(
                {'ok': True, 'id': existing.pk, 'name': existing.name},
            )

        category = Category.objects.create(
            user=request.user,
            name=name,
            type=category_type,
        )
        return JsonResponse(
            {'ok': True, 'id': category.pk, 'name': category.name},
        )


class QuickBankCreateView(LoginRequiredMixin, View):
    """Lightweight JSON endpoint for adding a personal bank inline.

    Lets the deposit creation form add a personal bank without leaving
    the page, so the contract terms already entered stay intact.
    """

    def post(self, request: Any, *args: Any, **kwargs: Any) -> JsonResponse:
        name = (request.POST.get('name') or '').strip()
        bank_service = request.container.finance_account.bank_service()
        try:
            bank = bank_service.get_or_create_user_bank(request.user, name)
        except ValidationError as error:
            return JsonResponse(
                {'ok': False, 'error': error.message},
                status=400,
            )
        return JsonResponse({'ok': True, 'id': bank.pk, 'name': bank.name})
