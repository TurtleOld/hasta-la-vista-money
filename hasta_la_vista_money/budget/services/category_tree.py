"""Shared category tree traversal helpers."""

from collections import defaultdict
from collections.abc import Iterable
from typing import TYPE_CHECKING

from hasta_la_vista_money.transactions.models import Category

if TYPE_CHECKING:
    from datetime import date

    from hasta_la_vista_money.budget.models import Budget
    from hasta_la_vista_money.users.models import User

CategoryMapsTuple = tuple[dict[int, int | None], dict[int, set[int]]]


def build_category_maps(
    rows: Iterable[tuple[int, int | None]],
) -> CategoryMapsTuple:
    parent_by_id: dict[int, int | None] = {}
    children_by_id: dict[int, set[int]] = defaultdict(set)
    for category_id, parent_id in rows:
        parent_by_id[category_id] = parent_id
        if parent_id is not None:
            children_by_id[parent_id].add(category_id)
    return parent_by_id, dict(children_by_id)


def category_tree_maps(users: Iterable['User']) -> CategoryMapsTuple:
    users_list = list(users)
    if not users_list:
        return {}, {}
    rows = Category.objects.filter(user__in=users_list).values_list(
        'id',
        'parent_category_id',
    )
    return build_category_maps(rows)


def category_tree_maps_from_categories(
    categories: Iterable[Category],
) -> CategoryMapsTuple:
    return build_category_maps(
        (category.pk, category.parent_category_id) for category in categories
    )


def subtree_ids(
    category_id: int,
    children_by_id: dict[int, set[int]],
) -> set[int]:
    result = {category_id}
    stack = [category_id]
    while stack:
        current = stack.pop()
        for child_id in children_by_id.get(current, set()):
            if child_id not in result:
                result.add(child_id)
                stack.append(child_id)
    return result


def ancestor_ids(
    category_id: int,
    parent_by_id: dict[int, int | None],
) -> set[int]:
    result = {category_id}
    current = parent_by_id.get(category_id)
    while current is not None and current not in result:
        result.add(current)
        current = parent_by_id.get(current)
    return result


def branch_root_id(
    category_id: int,
    parent_by_id: dict[int, int | None],
) -> int:
    visited = {category_id}
    current = category_id
    while True:
        parent_id = parent_by_id.get(current)
        if parent_id is None:
            return current
        if parent_id in visited:
            return min(visited)
        visited.add(parent_id)
        current = parent_id


def drop_shadowed_category_budgets(
    budgets: Iterable['Budget'],
    children_by_id: dict[int, set[int]],
) -> list['Budget']:
    budget_list = list(budgets)
    positive_by_period: dict[date, set[int]] = defaultdict(set)
    for budget in budget_list:
        if budget.category_id is not None and budget.amount_limit > 0:
            positive_by_period[budget.period.replace(day=1)].add(
                budget.category_id,
            )
    effective: list[Budget] = []
    for budget in budget_list:
        category_id = budget.category_id
        if category_id is None or budget.amount_limit <= 0:
            effective.append(budget)
            continue
        descendants = subtree_ids(category_id, children_by_id) - {category_id}
        if descendants & positive_by_period[budget.period.replace(day=1)]:
            continue
        effective.append(budget)
    return effective
