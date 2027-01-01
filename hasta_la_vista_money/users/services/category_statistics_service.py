from collections import defaultdict
from collections.abc import Iterable
from datetime import date, timedelta
from typing import Any

from django.db.models import F, Q, QuerySet, Sum, Window
from django.db.models.functions import RowNumber, TruncDate, TruncMonth
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import (
    Account,
    TransferMoneyLog,
)
from hasta_la_vista_money.receipts.models import Receipt
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
)
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.services.monthly_statistics_service import (
    StatisticsChoiceDict,
    StatisticsFilters,
    _date_to_aware,
)


def _category_ids(keys: list[str], prefix: str) -> list[int]:
    return [
        int(value.removeprefix(prefix))
        for value in keys
        if value.startswith(prefix) and value.removeprefix(prefix).isdigit()
    ]


def _filter_transaction_queryset(
    queryset: QuerySet[Transaction],
    *,
    stats_filter: StatisticsFilters,
    type_value: str,
    start: date | None = None,
    end: date | None = None,
) -> QuerySet[Transaction]:
    if start is not None:
        queryset = queryset.filter(date__gte=_date_to_aware(start))
    if end is not None:
        queryset = queryset.filter(
            date__lte=_date_to_aware(end, end_of_day=True),
        )
    if stats_filter.account_ids:
        queryset = queryset.filter(account_id__in=stats_filter.account_ids)
    if stats_filter.currency:
        queryset = queryset.filter(account__currency=stats_filter.currency)

    category_ids = _category_ids(stats_filter.category_keys, f'{type_value}-')
    if category_ids:
        queryset = queryset.filter(category_id__in=category_ids)
    elif stats_filter.category_keys:
        queryset = queryset.none()
    return queryset


def _filtered_transactions(
    type_value: str,
    users: Iterable[User],
    stats_filter: StatisticsFilters,
    start: date | None = None,
    end: date | None = None,
) -> QuerySet[Transaction]:
    queryset = Transaction.objects.without_adjustments().filter(
        user__in=users,
        type=type_value,
    )
    return _filter_transaction_queryset(
        queryset,
        stats_filter=stats_filter,
        type_value=type_value,
        start=start,
        end=end,
    )


def _filtered_receipts(
    users: Iterable[User],
    stats_filter: StatisticsFilters,
    start: date,
    end: date,
    account: Account | None = None,
    *,
    apply_search: bool = True,
) -> QuerySet[Receipt]:
    queryset = Receipt.objects.filter(
        user__in=users,
        receipt_date__gte=_date_to_aware(start),
        receipt_date__lte=_date_to_aware(end, end_of_day=True),
    )
    if account is not None:
        queryset = queryset.filter(account=account)
    if stats_filter.account_ids:
        queryset = queryset.filter(account_id__in=stats_filter.account_ids)
    if stats_filter.currency:
        queryset = queryset.filter(account__currency=stats_filter.currency)
    if apply_search and stats_filter.receipts_search:
        search = stats_filter.receipts_search
        lookup = (
            Q(seller__name_seller__icontains=search)
            | Q(account__name_account__icontains=search)
            | Q(user__username__icontains=search)
        )
        if search.isdigit():
            lookup |= Q(number_receipt=int(search))
        queryset = queryset.filter(lookup)
    if (
        stats_filter.category_keys
        and 'receipt' not in stats_filter.category_keys
    ):
        queryset = queryset.none()
    return queryset


def _receipt_amounts_by_bucket(
    users: Iterable[User],
    stats_filter: StatisticsFilters,
    start: date,
    end: date,
    *,
    monthly: bool,
) -> tuple[dict[date, float], dict[date, float]]:
    """Receipt expenses and income per bucket, signed by operation type.

    Purchases and returns of a sale are spending, a purchase return reduces
    it and a sale or win is income. Returns None-operation receipts untouched.
    """
    bucket = (
        TruncMonth('receipt_date') if monthly else TruncDate('receipt_date')
    )
    rows = (
        _filtered_receipts(users, stats_filter, start, end, apply_search=False)
        .annotate(bucket=bucket)
        .values('bucket', 'operation_type')
        .annotate(total=Sum('total_sum'))
    )
    expenses: defaultdict[date, float] = defaultdict(float)
    income: defaultdict[date, float] = defaultdict(float)
    for row in rows:
        key = row['bucket'].date() if monthly else row['bucket']
        total = float(row['total'] or 0)
        operation_type = row['operation_type']
        if operation_type in {
            constants.RECEIPT_OPERATION_PURCHASE,
            constants.RECEIPT_OPERATION_SALE_WIN_RETURN,
        }:
            expenses[key] += total
        elif operation_type == constants.RECEIPT_OPERATION_RETURN:
            expenses[key] -= total
        elif operation_type == constants.RECEIPT_OPERATION_SALE_WIN:
            income[key] += total
    return dict(expenses), dict(income)


def _filtered_accounts(
    accounts: QuerySet[Account],
    stats_filter: StatisticsFilters,
) -> QuerySet[Account]:
    if stats_filter.account_ids:
        accounts = accounts.filter(pk__in=stats_filter.account_ids)
    if stats_filter.currency:
        accounts = accounts.filter(currency=stats_filter.currency)
    return accounts


def _category_choices(users: Iterable[User]) -> list[StatisticsChoiceDict]:
    choices: list[StatisticsChoiceDict] = [
        {
            'value': f'{category.type}-{category.pk}',
            'label': f'{category.name} ({category.get_type_display()})',
        }
        for category in Category.objects.filter(user__in=users).order_by(
            'type',
            'name',
        )
    ]
    choices.append({'value': 'receipt', 'label': _('Чеки')})
    return choices


def _sum_amount_for_period(
    type_value: str,
    users: Iterable[User],
    start: date,
    end: date,
    stats_filter: StatisticsFilters,
) -> float:
    queryset = _filtered_transactions(
        type_value,
        users,
        stats_filter,
        start=start,
        end=end,
    )
    return float(queryset.aggregate(total=Sum('amount'))['total'] or 0)


def _top_categories_qs(
    type_value: str,
    users: Iterable[User],
    stats_filter: StatisticsFilters,
    start: date,
    end: date,
) -> Any:
    queryset = _filtered_transactions(
        type_value,
        users,
        stats_filter,
        start=start,
        end=end,
    )
    return (
        queryset.values('category__id', 'category__name')
        .annotate(total=Sum('amount'))
        .order_by('-total')[: constants.TOP_CATEGORIES_LIMIT]
    )


def _top_categories_with_comparison(
    type_value: str,
    users: Iterable[User],
    stats_filter: StatisticsFilters,
    start: date,
    end: date,
) -> list[dict[str, Any]]:
    current = list(
        _top_categories_qs(type_value, users, stats_filter, start, end),
    )
    period_days = max(constants.ONE, (end - start).days + constants.ONE)
    previous_end = start - timedelta(days=constants.ONE)
    previous_start = previous_end - timedelta(days=period_days - constants.ONE)
    previous = {
        item['category__id']: float(item['total'] or 0)
        for item in _top_categories_qs(
            type_value,
            users,
            stats_filter,
            previous_start,
            previous_end,
        )
    }
    category_ids = [item['category__id'] for item in current]
    children = _category_children_totals(
        type_value,
        users,
        stats_filter,
        start,
        end,
        category_ids=category_ids,
    )
    transactions = _category_drilldown_transactions(
        type_value,
        users,
        stats_filter,
        start,
        end,
        category_ids=category_ids,
    )
    for item in current:
        total = float(item['total'] or 0)
        previous_total = previous.get(item['category__id'], 0.0)
        delta = total - previous_total
        item['previous_total'] = previous_total
        item['delta'] = delta
        item['delta_percent'] = (
            delta / previous_total * constants.PERCENTAGE_MULTIPLIER
            if previous_total
            else None
        )
        item['children'] = children.get(item['category__id'], [])
        item['transactions'] = transactions.get(item['category__id'], [])
    return current


def _category_children_totals(
    type_value: str,
    users: Iterable[User],
    stats_filter: StatisticsFilters,
    start: date,
    end: date,
    *,
    category_ids: list[int],
) -> dict[int, list[dict[str, Any]]]:
    if not category_ids:
        return {}
    rows = (
        _filtered_transactions(
            type_value,
            users,
            stats_filter,
            start,
            end,
        )
        .filter(
            category__parent_category_id__in=category_ids,
        )
        .values(
            'category__parent_category_id',
            'category__id',
            'category__name',
        )
        .annotate(total=Sum('amount'))
        .order_by('category__parent_category_id', '-total')
    )
    result: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        result[row['category__parent_category_id']].append(row)
    return result


def _category_drilldown_transactions(
    type_value: str,
    users: Iterable[User],
    stats_filter: StatisticsFilters,
    start: date,
    end: date,
    *,
    category_ids: list[int],
) -> dict[int, list[dict[str, Any]]]:
    result: dict[int, list[dict[str, Any]]] = {
        category_id: [] for category_id in category_ids
    }
    if not category_ids:
        return result
    limit = constants.PAGINATE_BY_DEFAULT
    wanted = set(category_ids)
    rows = (
        _filtered_transactions(
            type_value,
            users,
            stats_filter,
            start,
            end,
        )
        .filter(
            Q(category_id__in=category_ids)
            | Q(category__parent_category_id__in=category_ids),
        )
        .annotate(
            own_rank=Window(
                RowNumber(),
                partition_by=F('category_id'),
                order_by=[F('date').desc(), F('pk').desc()],
            ),
            parent_rank=Window(
                RowNumber(),
                partition_by=F('category__parent_category_id'),
                order_by=[F('date').desc(), F('pk').desc()],
            ),
        )
        .filter(
            Q(category_id__in=category_ids, own_rank__lte=limit)
            | Q(
                category__parent_category_id__in=category_ids,
                parent_rank__lte=limit,
            ),
        )
        .values(
            'date',
            'amount',
            'account__name_account',
            'category__name',
            'user__username',
            'category_id',
            'category__parent_category_id',
            'own_rank',
            'parent_rank',
        )
        .order_by('-date', '-pk')
    )
    for row in rows:
        own_rank = row.pop('own_rank')
        parent_rank = row.pop('parent_rank')
        category_id = row.pop('category_id')
        parent_id = row.pop('category__parent_category_id')
        if category_id in wanted and own_rank <= limit:
            result[category_id].append(dict(row))
        if parent_id in wanted and parent_rank <= limit:
            result[parent_id].append(dict(row))
    # A category list merges its own rows and its children's rows, so each
    # part is limited separately above and the merge is trimmed here.
    return {category_id: items[:limit] for category_id, items in result.items()}


def _match_income_expense_search(
    item: Any,
    search_value: str,
) -> bool:
    needle = search_value.lower().strip()
    if not needle:
        return True
    values = [
        str(item.get('category__name', '')),
        str(item.get('account__name_account', '')),
        str(item.get('user__username', '')),
        str(item.get('type', '')),
        str(item.get('date', '')),
        str(item.get('amount', '')),
    ]
    haystack = ' '.join(values).lower()
    return needle in haystack


def _transfer_logs(
    users: Iterable[User],
    stats_filter: StatisticsFilters,
    start: date,
    end: date,
) -> QuerySet[TransferMoneyLog]:
    if stats_filter.category_keys:
        return TransferMoneyLog.objects.none()

    queryset = (
        TransferMoneyLog.objects.filter(
            user__in=users,
            exchange_date__gte=_date_to_aware(start),
            exchange_date__lte=_date_to_aware(end, end_of_day=True),
        )
        .select_related('to_account', 'from_account', 'user')
        .order_by('-exchange_date')
    )
    if stats_filter.account_ids:
        queryset = queryset.filter(
            Q(from_account_id__in=stats_filter.account_ids)
            | Q(to_account_id__in=stats_filter.account_ids),
        )
    if stats_filter.currency:
        queryset = queryset.filter(
            Q(from_account__currency=stats_filter.currency)
            | Q(to_account__currency=stats_filter.currency),
        )
    if stats_filter.transfers_search:
        search = stats_filter.transfers_search
        queryset = queryset.filter(
            Q(from_account__name_account__icontains=search)
            | Q(to_account__name_account__icontains=search)
            | Q(user__username__icontains=search),
        )
    return queryset


__all__ = [
    '_category_children_totals',
    '_category_choices',
    '_category_drilldown_transactions',
    '_category_ids',
    '_filter_transaction_queryset',
    '_filtered_accounts',
    '_filtered_receipts',
    '_filtered_transactions',
    '_match_income_expense_search',
    '_receipt_amounts_by_bucket',
    '_sum_amount_for_period',
    '_top_categories_qs',
    '_top_categories_with_comparison',
    '_transfer_logs',
]
