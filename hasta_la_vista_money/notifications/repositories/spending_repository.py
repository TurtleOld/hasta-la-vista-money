from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime
from typing import TYPE_CHECKING

from django.contrib.auth.models import Group
from django.db.models import Q, QuerySet

from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.transactions.models import (
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User


class SpendingRuleRepository:
    def budgets(
        self,
        users: Iterable['User'],
        periods: Iterable[date],
    ) -> QuerySet[Budget]:
        return (
            Budget.objects.filter(
                user__in=list(users),
                period__in=list(periods),
            )
            .filter(
                Q(category__isnull=True)
                | Q(category__type=TransactionType.EXPENSE),
            )
            .select_related('category', 'user', 'group')
            .order_by('pk')
        )

    def groups_for_users(self, users: Iterable['User']) -> QuerySet[Group]:
        return (
            Group.objects.filter(
                family_memberships__user__in=list(users),
            )
            .distinct()
            .order_by('pk')
        )

    def group_member_ids(
        self,
        group_ids: Iterable[int],
    ) -> dict[int, tuple[int, ...]]:
        group_id_list = list(group_ids)
        if not group_id_list:
            return {}
        rows = (
            FamilyGroupMembership.objects.filter(group_id__in=group_id_list)
            .values_list('group_id', 'user_id')
            .order_by('group_id', 'user_id')
        )
        grouped: dict[int, list[int]] = defaultdict(list)
        for group_id, user_id in rows:
            grouped[group_id].append(user_id)
        return {
            group_id: tuple(member_ids)
            for group_id, member_ids in grouped.items()
        }

    def family_budgets(
        self,
        users: Iterable['User'],
        groups: Iterable[Group],
        periods: Iterable[date],
    ) -> QuerySet[Budget]:
        return (
            Budget.objects.filter(
                Q(user__in=list(users), category__isnull=False)
                | Q(
                    group__in=list(groups),
                    user__isnull=True,
                    category__isnull=True,
                ),
                period__in=list(periods),
            )
            .filter(
                Q(category__isnull=True)
                | Q(category__type=TransactionType.EXPENSE),
            )
            .select_related('category', 'user', 'group')
            .order_by('pk')
        )

    def expense_transactions(
        self,
        users: Iterable['User'],
        start: datetime,
        end: datetime,
    ) -> QuerySet[Transaction]:
        return (
            Transaction.objects.without_adjustments()
            .filter(
                user__in=list(users),
                type=TransactionType.EXPENSE,
                date__gte=start,
                date__lt=end,
            )
            .select_related(
                'account',
                'category',
                'category__parent_category',
                'user',
            )
            .order_by('date', 'pk')
        )
