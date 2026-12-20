"""Upcoming payments summary for the main accounts dashboard."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import TransactionType
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.services.forecast import (
    RecurringCalendarSource,
    build_payment_calendar,
)


class _ReadOnlyRecurringCalendarAdapter:
    """Adapter that reads already materialised planned dates without locking."""

    def __init__(self, source: Any) -> None:
        self._source = source

    def calendar_events(
        self,
        *,
        users: Iterable[User],
        today: date,
        months: int,
    ) -> list[dict[str, Any]]:
        planned_reader = getattr(self._source, 'planned_calendar_events', None)
        if callable(planned_reader):
            return list(
                planned_reader(users=users, today=today, months=months),
            )
        return list(
            self._source.calendar_events(
                users=users,
                today=today,
                months=months,
            ),
        )


def _with_query(url: str, params: dict[str, Any]) -> str:
    clean = {k: v for k, v in params.items() if v is not None and v != ''}
    if not clean:
        return url
    return f'{url}?{urlencode(clean)}'


def _action_url_and_label(
    event_type: str,
    *,
    amount: Decimal,
    card_id: int | None = None,
    owner_id: int | None = None,
    current_user_id: int | None = None,
    group_id: str | None = None,
) -> tuple[str, str]:
    if event_type == constants.PAYMENT_CALENDAR_CREDIT_CARD:
        is_own_card = card_id is not None and (
            current_user_id is None or owner_id == current_user_id
        )
        if is_own_card:
            return (
                _with_query(
                    reverse('finance_account:transfer_money'),
                    {'to_account': card_id, 'amount': amount},
                ),
                str(_('Грейс')),
            )
        return (
            _with_query(
                reverse('finance_account:list'),
                {'group_id': group_id},
            ),
            str(_('Грейс')),
        )
    if event_type == constants.PAYMENT_CALENDAR_LOAN:
        is_other_user_loan = (
            owner_id is not None
            and current_user_id is not None
            and owner_id != current_user_id
        )
        if is_other_user_loan:
            return (
                _with_query(
                    reverse('users:statistics'),
                    {'tab': 'calendar', 'group_id': group_id},
                ),
                str(_('Кредит')),
            )
        return reverse('loan:list'), str(_('Кредит'))
    return (
        _with_query(reverse('recurring:list'), {'group_id': group_id}),
        str(_('Регулярная')),
    )


def build_upcoming_credit_card_schedules(
    accounts: Iterable[Account],
    account_service: Any,
    *,
    today: date,
) -> list[dict[str, Any]]:
    """Build credit card payment schedules via existing grace obligations."""
    credit_cards = [
        acc
        for acc in accounts
        if acc.type_account in constants.CREDIT_ACCOUNT_TYPES
    ]
    if not credit_cards:
        return []

    obligations = (
        account_service.get_credit_card_grace_obligations_for_accounts(
            credit_cards,
            today=today,
        )
    )
    by_account: dict[int, list[dict[str, Any]]] = defaultdict(list)
    meta_by_account: dict[int, tuple[str, str, Account]] = {
        card.pk: (card.name_account, card.currency, card)
        for card in credit_cards
    }
    for obligation in obligations:
        if obligation.amount <= constants.ZERO:
            continue
        by_account[obligation.account_id].append(
            {
                'payment_due': obligation.due_date.strftime('%d.%m.%Y'),
                'remaining_debt': obligation.amount,
                'is_overdue': obligation.due_date < today,
            },
        )

    result: list[dict[str, Any]] = []
    for account_id, schedule_items in by_account.items():
        if account_id not in meta_by_account:
            continue
        name, currency, card_obj = meta_by_account[account_id]
        result.append(
            {
                'name': name,
                'currency': currency,
                'card_obj': card_obj,
                'payment_schedule': schedule_items,
            },
        )
    return result


def build_upcoming_payments_context(
    *,
    users: Iterable[User],
    credit_cards: Iterable[Mapping[str, Any]],
    today: date,
    recurring: RecurringCalendarSource | None = None,
    current_user_id: int | None = None,
    group_id: str | None = None,
    horizon_days: int = constants.UPCOMING_PAYMENTS_HORIZON_DAYS,
    limit: int = constants.UPCOMING_PAYMENTS_LIMIT,
    urgent_days: int = constants.UPCOMING_PAYMENTS_URGENT_DAYS,
) -> dict[str, Any]:
    """Build context for the 14-day upcoming payments sidebar card."""
    end = today + timedelta(days=horizon_days)
    card_list = list(credit_cards)

    calendar_source: RecurringCalendarSource | None = (
        _ReadOnlyRecurringCalendarAdapter(recurring)
        if recurring is not None
        else None
    )
    raw_events = build_payment_calendar(
        users=users,
        credit_cards=card_list,
        today=today,
        months=1,
        recurring=calendar_source,
        include_overdue=True,
    )

    events: list[dict[str, Any]] = []
    totals_by_currency: dict[str, Decimal] = {}

    for event in raw_events:
        event_date = event['date']
        if event_date > end:
            continue
        if (
            event['type'] == constants.PAYMENT_CALENDAR_RECURRING
            and event.get('movement_type') != TransactionType.EXPENSE
        ):
            continue

        amount = Decimal(str(event['amount']))
        currency = str(event.get('currency', ''))
        is_overdue = bool(event.get('is_overdue', False)) or event_date < today
        is_urgent = not is_overdue and (event_date - today).days <= urgent_days
        card_id = event.get('account_id')
        owner_id = event.get('owner_id')

        action_url, type_label = _action_url_and_label(
            str(event['type']),
            amount=amount,
            card_id=card_id if isinstance(card_id, int) else None,
            owner_id=owner_id if isinstance(owner_id, int) else None,
            current_user_id=current_user_id,
            group_id=group_id,
        )

        if currency:
            totals_by_currency[currency] = (
                totals_by_currency.get(currency, Decimal(0)) + amount
            )

        events.append(
            {
                'date': event_date,
                'type': event['type'],
                'type_label': type_label,
                'title': event['title'],
                'amount': amount,
                'currency': currency,
                'is_overdue': is_overdue,
                'is_urgent': is_urgent,
                'action_url': action_url,
            },
        )

    return {
        'upcoming_payments': events[:limit],
        'upcoming_payments_totals': totals_by_currency,
        'upcoming_payments_total_count': len(events),
    }
