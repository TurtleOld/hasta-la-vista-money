"""Views for the standalone receipt analytics screen."""

from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING, Any, cast

from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.models import Group
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import TemplateView

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.analytics_currency import (
    AnalyticsCurrency,
    get_analytics_currency,
)
from hasta_la_vista_money.receipts.services.receipt_analytics import (
    DEFAULT_GROUP_ID,
    PERIOD_CHOICES,
    PERIOD_RANGE,
    UNCATEGORIZED_KEY,
    ReceiptAnalyticsChoiceDict,
    ReceiptAnalyticsFilterOptionsDict,
    ReceiptAnalyticsFilters,
)
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.services.groups import (
    member_groups,
    readable_users,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.core.types import RequestWithContainer

_CONTENT_TEMPLATE = 'receipts/partials/_analytics_content.html'
_DRILLDOWN_TEMPLATE = 'receipts/partials/_analytics_category_drilldown.html'
_PRODUCT_DRILLDOWN_TEMPLATE = (
    'receipts/partials/_analytics_product_drilldown.html'
)
_HISTORY_RESTORE_HEADER = 'HX-History-Restore-Request'
_CHIP_DATE_FORMAT = '%d.%m.%Y'
_PERIOD_LABELS = {
    str(choice['value']): choice['label'] for choice in PERIOD_CHOICES
}


def _page_number(value: str | None) -> int:
    try:
        return max(int(value or constants.ONE), constants.ONE)
    except (TypeError, ValueError):
        return constants.ONE


def _analytics_filters(
    request: HttpRequest,
    user: User,
    *,
    remember: bool = True,
) -> tuple[ReceiptAnalyticsFilters, AnalyticsCurrency]:
    """Parse the query and resolve the analytics currency for its scope."""
    filters = ReceiptAnalyticsFilters.from_query(request.GET)
    analytics_currency = get_analytics_currency(
        request,
        readable_users(user, filters.group_id),
        remember=remember,
    )
    return replace(filters, currency=analytics_currency.currency), (
        analytics_currency
    )


def _option_label(
    choices: Sequence[ReceiptAnalyticsChoiceDict],
    value: int | str | None,
) -> str | None:
    if value is None or value == '':
        return None
    for choice in choices:
        if str(choice['value']) == str(value):
            return str(choice['label'])
    return None


def _chip_date(moment: date) -> str:
    return moment.strftime(_CHIP_DATE_FORMAT)


def _period_value(filters: ReceiptAnalyticsFilters) -> str:
    if filters.period != PERIOD_RANGE:
        return str(_PERIOD_LABELS[filters.period])
    start, end = filters.date_from, filters.date_to
    if start is not None and end is not None:
        return f'{_chip_date(start)} — {_chip_date(end)}'
    if start is not None:
        return str(_('С %(date)s') % {'date': _chip_date(start)})
    if end is not None:
        return str(_('По %(date)s') % {'date': _chip_date(end)})
    return str(_PERIOD_LABELS[PERIOD_RANGE])


def _scope_value(group_id: str, groups: Iterable[Group]) -> str:
    if group_id == DEFAULT_GROUP_ID:
        return str(_('Мои'))
    if group_id == constants.FAMILY_SCOPE:
        return str(_('Вся семья'))
    name = next(
        (group.name for group in groups if str(group.pk) == group_id),
        None,
    )
    return name if name is not None else str(_('Мои'))


def _category_value(
    filters: ReceiptAnalyticsFilters,
    options: ReceiptAnalyticsFilterOptionsDict,
) -> str | None:
    if filters.category_key == UNCATEGORIZED_KEY:
        return str(_('Без категории'))
    return _option_label(options['categories'], filters.category_key)


def _filter_chips(
    filters: ReceiptAnalyticsFilters,
    options: ReceiptAnalyticsFilterOptionsDict,
    groups: Iterable[Group],
) -> list[dict[str, str]]:
    """Name the filters the screen is narrowed by, for the collapsed bar.

    The read scope and the period always shape the numbers, so they are
    always named; the rest appear only while they narrow the screen.
    """
    selected = (
        (_('Счёт'), _option_label(options['accounts'], filters.account_id)),
        (_('Продавец'), _option_label(options['sellers'], filters.seller_id)),
        (_('Категория товара'), _category_value(filters, options)),
    )
    chips = [
        {
            'label': str(_('Область чтения')),
            'value': _scope_value(filters.group_id, groups),
        },
        {'label': str(_('Период')), 'value': _period_value(filters)},
    ]
    chips.extend(
        {'label': str(label), 'value': value}
        for label, value in selected
        if value is not None
    )
    return chips


class ReceiptAnalyticsView(LoginRequiredMixin, TemplateView):
    """Receipt analytics: filters, KPI, category ranking and share donut.

    HTMX requests receive the filters panel together with the results, since
    a scope or currency change also changes the selectable accounts, sellers
    and categories. A history restore always gets the full page: the screen
    keeps its numbers out of the browser history cache on purpose.
    """

    template_name: str = 'receipts/analytics.html'

    def get_template_names(self) -> list[str]:
        if self.request.headers.get(_HISTORY_RESTORE_HEADER) == 'true':
            return [self.template_name]
        if self.request.headers.get('HX-Request') == 'true':
            return [_CONTENT_TEMPLATE]
        return [self.template_name]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        request = cast('RequestWithContainer', self.request)
        user = request.user
        if not isinstance(user, User):
            return context
        requested_filters, analytics_currency = _analytics_filters(
            request,
            user,
        )
        screen = (
            request.container.receipts.receipt_analytics_service().get_screen(
                user=user,
                filters=requested_filters,
            )
        )
        filters = screen['filters']
        filters_query = filters.as_query()
        user_groups = member_groups(user)
        context.update(
            {
                'filters': filters,
                'filters_query': filters_query,
                'canonical_url': (
                    f'{request.path}?{filters_query.urlencode()}'
                ),
                'analytics_currency': analytics_currency,
                'overview': screen['overview'],
                'period_choices': PERIOD_CHOICES,
                'accounts': screen['options']['accounts'],
                'sellers': screen['options']['sellers'],
                'categories': screen['options']['categories'],
                'active_filter_chips': _filter_chips(
                    filters,
                    screen['options'],
                    user_groups,
                ),
                'selected_account': filters.account_id or '',
                'selected_seller': filters.seller_id or '',
                'selected_category': filters.category_key,
                'user_groups': user_groups,
                'selected_group_id': filters.group_id,
            },
        )
        return context

    def render_to_response(
        self,
        context: dict[str, Any],
        **response_kwargs: Any,
    ) -> HttpResponse:
        """Push the canonical URL so sanitized parameters leave the URL."""
        response = super().render_to_response(context, **response_kwargs)
        canonical_url = context.get('canonical_url')
        if canonical_url and self.request.headers.get('HX-Request') == 'true':
            response['HX-Push-Url'] = canonical_url
        return response


class ReceiptAnalyticsCategoryDrilldownView(LoginRequiredMixin, View):
    """HTMX panel with the products and the shops of one category.

    A fragment load never rewrites the remembered analytics currency: only
    page views do.
    """

    def get(
        self,
        request: HttpRequest,
        *args: Any,
        **kwargs: Any,
    ) -> HttpResponse:
        user = request.user
        if not isinstance(user, User):
            return HttpResponse(status=401)
        request_with_container = cast('RequestWithContainer', request)
        filters, _ = _analytics_filters(
            request_with_container,
            user,
            remember=False,
        )
        receipts_container = request_with_container.container.receipts
        service = receipts_container.receipt_analytics_service()
        drilldown = service.get_category_drilldown(
            user=user,
            filters=filters,
            category_key=request.GET.get('category', ''),
        )
        return render(
            request,
            _DRILLDOWN_TEMPLATE,
            {'drilldown': drilldown, 'currency': filters.currency},
        )


class ReceiptAnalyticsProductDrilldownView(LoginRequiredMixin, View):
    """HTMX panel with the individual purchases of one product."""

    def get(
        self,
        request: HttpRequest,
        *args: Any,
        **kwargs: Any,
    ) -> HttpResponse:
        user = request.user
        if not isinstance(user, User):
            return HttpResponse(status=401)
        request_with_container = cast('RequestWithContainer', request)
        filters, _ = _analytics_filters(
            request_with_container,
            user,
            remember=False,
        )
        container = request_with_container.container.receipts
        purchases = container.receipt_analytics_service().get_product_purchases(
            user=user,
            filters=filters,
            product_name=request.GET.get('product', ''),
            page=_page_number(request.GET.get('page')),
        )
        return render(
            request,
            _PRODUCT_DRILLDOWN_TEMPLATE,
            {
                'purchases': purchases,
                'currency': filters.currency,
                'filters_query': filters.as_query(),
            },
        )
