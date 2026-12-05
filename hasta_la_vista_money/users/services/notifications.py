from typing import Literal, TypedDict, cast

from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import User


class NotificationDict(TypedDict):
    """Notification dictionary.

    Attributes:
        type: Notification type ('warning', 'danger', 'success').
        title: Notification title.
        message: Notification message.
        icon: Icon name from partials/_icon.html.
    """

    type: Literal['warning', 'danger', 'success']
    title: str
    message: str
    icon: str


def get_user_notifications(user: User) -> list[NotificationDict]:
    """Get notifications for user.

    Checks for low balance, expense over income, and high savings.

    Args:
        user: User to get notifications for.

    Returns:
        List of NotificationDict with user notifications.
    """
    today = timezone.now().date()
    month_start = today.replace(day=1)
    notifications = []
    accounts = Account.objects.filter(user=user)
    low_balance_accounts = [
        acc
        for acc in accounts
        if float(acc.balance) < constants.LOW_BALANCE_THRESHOLD
    ]
    if low_balance_accounts:
        notifications.append(
            {
                'type': 'warning',
                'title': _('Низкий баланс на счетах'),
                'message': _('На следующих счетах низкий баланс: %(accounts)s')
                % {
                    'accounts': ', '.join(
                        [acc.name_account for acc in low_balance_accounts],
                    ),
                },
                'icon': 'exclamation',
            },
        )
    current_month_expenses = (
        Transaction.objects.without_adjustments()
        .filter(
            user=user,
            type=TransactionType.EXPENSE,
            date__gte=month_start,
        )
        .aggregate(total=Sum('amount'))['total']
        or 0
    )
    current_month_income = (
        Transaction.objects.without_adjustments()
        .filter(
            user=user,
            type=TransactionType.INCOME,
            date__gte=month_start,
        )
        .aggregate(total=Sum('amount'))['total']
        or 0
    )
    if current_month_expenses > current_month_income:
        notifications.append(
            {
                'type': 'danger',
                'title': _('Превышение расходов'),
                'message': (
                    _(
                        'В текущем месяце расходы превышают доходы на '
                        '%(amount).2f ₽',
                    )
                    % {'amount': current_month_expenses - current_month_income}
                ),
                'icon': 'arrow-circle-down',
            },
        )
    if (
        current_month_income > 0
        and (current_month_income - current_month_expenses)
        / current_month_income
        > constants.SAVINGS_THRESHOLD
    ):
        notifications.append(
            {
                'type': 'success',
                'title': _('Отличные сбережения'),
                'message': (
                    _('Вы сэкономили более 20% от доходов в текущем месяце')
                ),
                'icon': 'check-circle',
            },
        )
    return [cast('NotificationDict', n) for n in notifications]
