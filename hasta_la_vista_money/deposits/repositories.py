from collections.abc import Iterable
from decimal import Decimal
from typing import TYPE_CHECKING

from django.db.models import Q, QuerySet

from hasta_la_vista_money.deposits.models import (
    Deposit,
    DepositAuditEvent,
    DepositCapitalizationEvent,
    DepositInterestForecast,
    DepositPayoutScheduleDate,
    DepositPrincipalEvent,
    DepositRatePeriod,
    DepositRenewalEvent,
    DepositTerm,
)
from hasta_la_vista_money.users.models import User

if TYPE_CHECKING:
    from datetime import date

    from hasta_la_vista_money.deposits.interest_forecast import ForecastLine


class DepositRepository:
    def create_deposit(self, **kwargs: object) -> Deposit:
        return Deposit.objects.create(**kwargs)

    def create_term(self, **kwargs: object) -> DepositTerm:
        return DepositTerm.objects.create(**kwargs)

    def create_rate_period(self, **kwargs: object) -> DepositRatePeriod:
        return DepositRatePeriod.objects.create(**kwargs)

    def create_renewal_event(self, **kwargs: object) -> DepositRenewalEvent:
        return DepositRenewalEvent.objects.create(**kwargs)

    def create_payout_schedule_date(
        self,
        **kwargs: object,
    ) -> DepositPayoutScheduleDate:
        return DepositPayoutScheduleDate.objects.create(**kwargs)

    def create_principal_event(
        self,
        **kwargs: object,
    ) -> DepositPrincipalEvent:
        """Persist a new immutable deposit principal event.

        Args:
            **kwargs: Fields for the DepositPrincipalEvent instance.

        Returns:
            The persisted DepositPrincipalEvent.
        """
        return DepositPrincipalEvent.objects.create(**kwargs)

    def get_by_user(self, user: User) -> QuerySet[Deposit]:
        return self.get_by_users([user])

    def get_by_users(self, users: list[User]) -> QuerySet[Deposit]:
        return (
            Deposit.objects.filter(account__user__in=users)
            .select_related('account', 'bank')
            .prefetch_related(
                'terms__rate_periods',
                'terms__payout_schedule_dates',
                'terms__interest_forecasts',
            )
        )

    def get_by_id_and_user(self, deposit_id: int, user: User) -> Deposit:
        return self.get_by_user(user).get(pk=deposit_id)

    def get_by_id_and_user_for_update(
        self,
        deposit_id: int,
        user: User,
    ) -> Deposit:
        return (
            Deposit.objects.select_for_update()
            .select_related('account')
            .get(pk=deposit_id, account__user=user)
        )

    def get_principal_event_for_update(
        self,
        event_id: int,
        user: User,
    ) -> DepositPrincipalEvent:
        """Lock the owning deposit before the principal event row.

        All deposit write paths take the deposit row lock first; locking
        the event first would invert that order and risk a deadlock with
        forecast recalculation or confirmation.
        """
        event_deposit_id = (
            DepositPrincipalEvent.objects.filter(
                pk=event_id,
                deposit__account__user=user,
            )
            .values_list('deposit_id', flat=True)
            .first()
        )
        if event_deposit_id is None:
            raise DepositPrincipalEvent.DoesNotExist
        Deposit.objects.select_for_update().get(pk=event_deposit_id)
        return (
            DepositPrincipalEvent.objects.select_for_update(of=('self',))
            .select_related(
                'deposit__account',
                'source_account',
                'destination_account',
                'reversal_of',
            )
            .get(pk=event_id)
        )

    def get_interest_event_for_update(
        self,
        event_id: int,
        user: User,
    ) -> DepositCapitalizationEvent:
        event_deposit_id = (
            DepositCapitalizationEvent.objects.filter(
                pk=event_id,
                deposit__account__user=user,
            )
            .values_list('deposit_id', flat=True)
            .first()
        )
        if event_deposit_id is None:
            raise DepositCapitalizationEvent.DoesNotExist
        Deposit.objects.select_for_update().get(pk=event_deposit_id)
        return (
            DepositCapitalizationEvent.objects.select_for_update(
                of=('self',),
            )
            .select_related(
                'deposit__account',
                'destination_account',
                'forecast',
                'reversal_of',
            )
            .get(pk=event_id)
        )

    def get_renewal_event_for_update(
        self,
        event_id: int,
        user: User,
    ) -> DepositRenewalEvent:
        event_deposit_id = (
            DepositRenewalEvent.objects.filter(
                pk=event_id,
                deposit__account__user=user,
            )
            .values_list('deposit_id', flat=True)
            .first()
        )
        if event_deposit_id is None:
            raise DepositRenewalEvent.DoesNotExist
        Deposit.objects.select_for_update().get(pk=event_deposit_id)
        return (
            DepositRenewalEvent.objects.select_for_update(of=('self',))
            .select_related(
                'deposit__account',
                'previous_term',
                'renewed_term',
                'reversal_of',
            )
            .get(pk=event_id)
        )

    def set_current_term(self, term_id: int, *, is_current: bool) -> None:
        DepositTerm.objects.filter(pk=term_id).update(is_current=is_current)

    def update_term_schedule(
        self,
        term_id: int,
        *,
        payout_schedule_kind: str,
        interest_payout_destination: str,
        interest_accrual_starts_on: 'date | None' = None,
        update_accrual_starts_on: bool = False,
    ) -> None:
        fields: dict[str, object] = {
            'payout_schedule_kind': payout_schedule_kind,
            'interest_payout_destination': interest_payout_destination,
        }
        if update_accrual_starts_on:
            fields['interest_accrual_starts_on'] = interest_accrual_starts_on
        DepositTerm.objects.filter(pk=term_id).update(**fields)

    def get_term_by_id_and_user(
        self,
        term_id: int,
        user: User,
    ) -> DepositTerm:
        return DepositTerm.objects.select_related('deposit__account').get(
            pk=term_id,
            deposit__account__user=user,
        )

    def get_term_by_id_and_user_for_update(
        self,
        term_id: int,
        user: User,
    ) -> DepositTerm:
        return (
            DepositTerm.objects.select_for_update(of=('self',))
            .select_related('deposit__account')
            .get(
                pk=term_id,
                deposit__account__user=user,
            )
        )

    def get_term_for_forecast_write(
        self,
        term_id: int,
        user: User,
    ) -> DepositTerm:
        """Lock a term's deposit before the term itself.

        Forecast writes and interest confirmations both take the deposit
        row lock first, so this ordering serializes them and avoids
        deadlocks between concurrent forecast operations.
        """
        term = DepositTerm.objects.select_related('deposit__account').get(
            pk=term_id,
            deposit__account__user=user,
        )
        Deposit.objects.select_for_update().get(pk=term.deposit_id)
        return (
            DepositTerm.objects.select_for_update(of=('self',))
            .select_related('deposit__account')
            .get(pk=term_id)
        )

    def get_term_for_preparation(
        self,
        term_id: int,
        user: User,
    ) -> DepositTerm | None:
        """Read a term's forecast dates without locking anything.

        Write paths warm the calendar with these dates before they enter
        the transaction that locks the deposit and its accounts.
        """
        return (
            DepositTerm.objects.filter(
                pk=term_id,
                deposit__account__user=user,
            )
            .only(
                'opened_on',
                'matures_on',
                'business_day_convention',
                'payout_schedule_kind',
                'interest_accrual_starts_on',
            )
            .first()
        )

    def get_custom_payout_dates_for_preparation(
        self,
        term_id: int,
    ) -> list['date']:
        """Read a term's custom payout dates without locking anything."""
        return list(
            DepositPayoutScheduleDate.objects.filter(term_id=term_id)
            .order_by('payout_on')
            .values_list('payout_on', flat=True),
        )

    def get_paid_periods_for_preparation(
        self,
        term_id: int,
    ) -> list[tuple['date', 'date']]:
        """Read the paid intervals of confirmed payouts without locking.

        The forecast subtracts these intervals and rolls the end of every
        remaining one, so each of those ends is a date the calendar needs.
        """
        rows = DepositInterestForecast.objects.filter(
            term_id=term_id,
            confirmed=True,
        ).values_list(
            'paid_starts_on',
            'paid_ends_on',
            'period_starts_on',
            'period_ends_on',
        )
        return [
            (
                paid_starts_on or period_starts_on,
                paid_ends_on or period_ends_on,
            )
            for (
                paid_starts_on,
                paid_ends_on,
                period_starts_on,
                period_ends_on,
            ) in rows
        ]

    def get_current_term_for_preparation(
        self,
        deposit_id: int,
        user: User,
    ) -> DepositTerm | None:
        """Read a deposit's current term without locking anything."""
        return (
            DepositTerm.objects.filter(
                deposit_id=deposit_id,
                deposit__account__user=user,
                is_current=True,
            )
            .only(
                'opened_on',
                'matures_on',
                'business_day_convention',
                'payout_schedule_kind',
                'interest_accrual_starts_on',
            )
            .first()
        )

    def get_current_terms_for_accounts(
        self,
        account_ids: Iterable[int],
    ) -> dict[int, DepositTerm]:
        """Current terms with prefetched rate periods by account ID."""
        ids = list(account_ids)
        if not ids:
            return {}
        terms = (
            DepositTerm.objects.filter(
                deposit__account_id__in=ids,
                is_current=True,
            )
            .select_related('deposit')
            .prefetch_related('rate_periods')
        )
        return {term.deposit.account_id: term for term in terms}

    def get_overlapping_terms(
        self,
        deposit_id: int,
        opened_on: 'date',
        matures_on: 'date',
    ) -> QuerySet[DepositTerm]:
        return DepositTerm.objects.filter(
            deposit_id=deposit_id,
            opened_on__lte=matures_on,
            matures_on__gte=opened_on,
        )

    def mark_term_not_current(self, term_id: int) -> DepositTerm:
        term = DepositTerm.objects.get(pk=term_id)
        term.is_current = False
        term.save(update_fields=['is_current'])
        return term

    def get_rate_periods_for_update(
        self,
        term_id: int,
    ) -> list[DepositRatePeriod]:
        return list(
            DepositRatePeriod.objects.select_for_update()
            .filter(
                term_id=term_id,
            )
            .order_by('starts_on'),
        )

    def trim_rate_period_end(
        self,
        period_id: int,
        new_ends_on: 'date',
    ) -> None:
        DepositRatePeriod.objects.filter(pk=period_id).update(
            ends_on=new_ends_on,
        )

    def delete_future_unconfirmed_forecasts(
        self,
        term_id: int,
        effective_on: 'date',
    ) -> None:
        DepositInterestForecast.objects.filter(
            term_id=term_id,
            confirmed=False,
            capitalization_event__isnull=True,
            period_ends_on__gte=effective_on,
        ).delete()

    def create_forecast_lines(
        self,
        term: DepositTerm,
        lines: list['ForecastLine'],
        manually_adjusted_periods: set[tuple['date', 'date']] | None = None,
        skipped_periods: set[tuple['date', 'date']] | None = None,
    ) -> list[DepositInterestForecast]:
        preserved = manually_adjusted_periods or set()
        skipped = skipped_periods or set()
        return DepositInterestForecast.objects.bulk_create(
            [
                DepositInterestForecast(
                    term=term,
                    payout_on=line.payout_on,
                    amount=line.amount,
                    period_starts_on=line.period_starts_on,
                    period_ends_on=line.period_ends_on,
                    is_rate_undefined=line.is_rate_undefined,
                    is_date_tentative=line.is_date_tentative,
                    amount_adjusted_manually=(
                        line.period_starts_on,
                        line.period_ends_on,
                    )
                    in preserved,
                    skipped=(
                        line.period_starts_on,
                        line.period_ends_on,
                    )
                    in skipped,
                )
                for line in lines
            ],
        )

    def create_capitalization_event(
        self,
        **kwargs: object,
    ) -> DepositCapitalizationEvent:
        return DepositCapitalizationEvent.objects.create(**kwargs)

    def get_latest_interest_event(
        self,
        deposit_id: int,
        term: DepositTerm,
        before: 'date',
    ) -> DepositCapitalizationEvent | None:
        return (
            DepositCapitalizationEvent.objects.filter(
                deposit_id=deposit_id,
                value_on__lte=term.matures_on,
                value_on__lt=before,
                is_final=False,
                reversal_of__isnull=True,
                reversal__isnull=True,
            )
            .filter(
                Q(forecast__term=term)
                | Q(
                    forecast__isnull=True,
                    value_on__gte=term.accrual_date,
                ),
            )
            .filter(value_on__gte=term.accrual_date)
            .order_by('-value_on')
            .first()
        )

    def get_planned_closure_event(
        self,
        deposit_id: int,
    ) -> DepositPrincipalEvent | None:
        return DepositPrincipalEvent.objects.filter(
            deposit_id=deposit_id,
            type=DepositPrincipalEvent.Type.PLANNED_CLOSURE,
            reversal_of__isnull=True,
            reversal__isnull=True,
        ).first()

    def get_final_interest_event(
        self,
        deposit_id: int,
    ) -> DepositCapitalizationEvent | None:
        return DepositCapitalizationEvent.objects.filter(
            deposit_id=deposit_id,
            is_final=True,
            reversal_of__isnull=True,
            reversal__isnull=True,
        ).first()

    def get_closure_interest_event_for_update(
        self,
        principal_event: DepositPrincipalEvent,
    ) -> DepositCapitalizationEvent:
        if principal_event.posting_on is None:
            raise DepositCapitalizationEvent.DoesNotExist
        # `reversal__isnull` filters through the reverse OneToOne to
        # `reversal_of`, which PostgreSQL implements as a LEFT OUTER
        # JOIN; FOR UPDATE cannot lock the nullable side of that join,
        # so the row lock is restricted to this table with of=('self',).
        return DepositCapitalizationEvent.objects.select_for_update(
            of=('self',),
        ).get(
            deposit=principal_event.deposit,
            is_final=True,
            posting_on=principal_event.posting_on,
            value_on=principal_event.effective_on,
            reversal_of__isnull=True,
            reversal__isnull=True,
        )

    def close_term(self, term_id: int, closed_on: 'date') -> None:
        DepositTerm.objects.filter(pk=term_id).update(closed_on=closed_on)

    def reopen_term(self, term_id: int) -> None:
        DepositTerm.objects.filter(pk=term_id).update(closed_on=None)

    def get_forecast_for_update(
        self,
        forecast_id: int,
        term_id: int,
    ) -> DepositInterestForecast:
        return DepositInterestForecast.objects.select_for_update().get(
            pk=forecast_id,
            term_id=term_id,
        )

    def update_forecast_amount(
        self,
        forecast_id: int,
        amount: Decimal,
    ) -> DepositInterestForecast:
        """Persist a manual amount correction on an unconfirmed row."""
        DepositInterestForecast.objects.filter(pk=forecast_id).update(
            amount=amount,
            amount_adjusted_manually=True,
        )
        return DepositInterestForecast.objects.get(pk=forecast_id)

    def set_forecast_skipped(
        self,
        forecast_id: int,
        *,
        skipped: bool,
    ) -> DepositInterestForecast:
        """Mark or unmark an unconfirmed forecast row as skipped."""
        DepositInterestForecast.objects.filter(pk=forecast_id).update(
            skipped=skipped,
        )
        return DepositInterestForecast.objects.get(pk=forecast_id)

    def confirm_forecast(
        self,
        forecast_id: int,
        paid_bounds: tuple['date', 'date'],
    ) -> None:
        starts_on, ends_on = paid_bounds
        DepositInterestForecast.objects.filter(pk=forecast_id).update(
            confirmed=True,
            paid_starts_on=starts_on,
            paid_ends_on=ends_on,
        )

    def unconfirm_forecast(self, forecast_id: int) -> None:
        DepositInterestForecast.objects.filter(pk=forecast_id).update(
            confirmed=False,
            paid_starts_on=None,
            paid_ends_on=None,
        )

    def update_forecast_from_line(
        self,
        forecast_id: int,
        line: 'ForecastLine',
    ) -> None:
        """Refresh a projection row in place without changing confirmation."""
        DepositInterestForecast.objects.filter(pk=forecast_id).update(
            payout_on=line.payout_on,
            amount=line.amount,
            period_starts_on=line.period_starts_on,
            period_ends_on=line.period_ends_on,
            is_rate_undefined=line.is_rate_undefined,
            is_date_tentative=line.is_date_tentative,
        )

    def delete_forecast(self, forecast_id: int) -> None:
        DepositInterestForecast.objects.filter(pk=forecast_id).delete()

    def release_reversed_forecast_links(self, forecast_id: int) -> None:
        """Detach only annulled capitalization events from a forecast.

        Historical compensation rows keep pointing at the projection they
        freed until the projection is rebuilt. This clears those links; it
        never touches active financial events or their monetary fields.
        """
        QuerySet.update(
            DepositCapitalizationEvent.objects.filter(
                forecast_id=forecast_id,
            ).filter(
                Q(reversal_of__isnull=False) | Q(reversal__isnull=False),
            ),
            forecast=None,
        )

    def forecast_has_active_event(self, forecast_id: int) -> bool:
        return DepositCapitalizationEvent.objects.filter(
            forecast_id=forecast_id,
            reversal_of__isnull=True,
            reversal__isnull=True,
        ).exists()

    def detach_forecast(self, event_id: int) -> None:
        """Clear an annulled event's projection link.

        The forecast pointer is projection metadata, not a monetary fact;
        monetary columns remain immutable. Only an event that is itself a
        compensation row, or already has a compensation row, may be
        detached, so an active payout can never lose its projection link.
        """
        QuerySet.update(
            DepositCapitalizationEvent.objects.filter(pk=event_id).filter(
                Q(reversal_of__isnull=False) | Q(reversal__isnull=False),
            ),
            forecast=None,
        )

    def delete_unconfirmed_forecasts(self, term_id: int) -> None:
        DepositInterestForecast.objects.filter(
            term_id=term_id,
            confirmed=False,
            capitalization_event__isnull=True,
        ).delete()

    def get_principal_event_by_external_id(
        self,
        deposit_id: int,
        external_id: str,
    ) -> DepositPrincipalEvent | None:
        return DepositPrincipalEvent.objects.filter(
            deposit_id=deposit_id,
            external_id=external_id,
        ).first()

    def get_capitalization_event_by_external_id(
        self,
        deposit_id: int,
        external_id: str,
    ) -> DepositCapitalizationEvent | None:
        return DepositCapitalizationEvent.objects.filter(
            deposit_id=deposit_id,
            external_id=external_id,
        ).first()

    def create_audit_event(self, **kwargs: object) -> DepositAuditEvent:
        return DepositAuditEvent.objects.create(**kwargs)
