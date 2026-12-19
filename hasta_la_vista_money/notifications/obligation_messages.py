"""Shared wording of obligation alerts for statistics and notifications."""

from decimal import Decimal

from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.notifications.models import Notification


def format_money(amount: Decimal, currency: str) -> str:
    return f'{amount:.2f} {currency}'.strip()


def credit_card_grace_level(
    days_until_due: int,
    overdue: bool,
    remind_days: int,
) -> str | None:
    if overdue:
        return Notification.Severity.DANGER
    if days_until_due <= constants.CREDIT_CARD_GRACE_CRITICAL_REMIND_DAYS:
        return Notification.Severity.DANGER
    if days_until_due <= remind_days:
        return Notification.Severity.WARNING
    return None


def credit_card_grace_message(
    card_name: str,
    *,
    days_until_due: int,
    overdue: bool,
    amount: Decimal,
    currency: str,
) -> str:
    money = format_money(amount, currency)
    if overdue:
        return _('%(card)s: грейс просрочен. Задолженность: %(amount)s.') % {
            'card': card_name,
            'amount': money,
        }
    return _(
        '%(card)s: до конца грейса %(days)s дн. Задолженность: %(amount)s.',
    ) % {'card': card_name, 'days': days_until_due, 'amount': money}


def credit_card_grace_masked_message(
    card_name: str,
    *,
    days_until_due: int,
    overdue: bool,
) -> str:
    if overdue:
        return _('%(card)s: грейс просрочен.') % {'card': card_name}
    return _('%(card)s: до конца грейса %(days)s дн.') % {
        'card': card_name,
        'days': days_until_due,
    }
