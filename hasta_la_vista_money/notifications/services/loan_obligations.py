from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from hasta_la_vista_money.core.timezones import local_date

if TYPE_CHECKING:
    from hasta_la_vista_money.loan.models import (
        PaymentMakeLoan,
        PaymentSchedule,
    )


@dataclass(frozen=True)
class LoanInstallment:
    schedule: 'PaymentSchedule'
    due_date: date
    outstanding: Decimal


def build_loan_installments(
    schedules: Iterable['PaymentSchedule'],
    payments: Iterable['PaymentMakeLoan'],
    *,
    now: datetime | None = None,
    today: date,
) -> list[LoanInstallment]:
    by_loan: dict[int, list[PaymentSchedule]] = defaultdict(list)
    for schedule in schedules:
        by_loan[schedule.loan_id].append(schedule)
    payments_by_loan: dict[int, list[PaymentMakeLoan]] = defaultdict(list)
    for payment in payments:
        payments_by_loan[payment.loan_id].append(payment)

    installments: list[LoanInstallment] = []
    for loan_id, loan_schedules in by_loan.items():
        ordered = sorted(
            loan_schedules,
            key=lambda item: (item.date, item.pk),
        )
        remaining = [
            Decimal(str(schedule.monthly_payment)) for schedule in ordered
        ]
        owner = ordered[0].user
        owner_today = local_date(owner, now) if now is not None else today
        for payment in sorted(
            payments_by_loan.get(loan_id, ()),
            key=lambda item: (item.date, item.pk),
        ):
            if local_date(owner, payment.date) > owner_today:
                continue
            left = Decimal(str(payment.amount))
            for index in range(len(ordered)):
                if left <= Decimal(0):
                    break
                if remaining[index] <= Decimal(0):
                    continue
                applied = min(left, remaining[index])
                remaining[index] -= applied
                left -= applied
        for schedule, outstanding in zip(ordered, remaining, strict=True):
            installments.append(
                LoanInstallment(
                    schedule=schedule,
                    due_date=local_date(schedule.user, schedule.date),
                    outstanding=outstanding,
                ),
            )
    return installments
