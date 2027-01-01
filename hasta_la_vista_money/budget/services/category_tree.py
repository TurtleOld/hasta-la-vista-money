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


def subtree_height(
    category_id: int,
    children_by_id: dict[int, set[int]],
) -> int:
    heights: dict[int, int] = {}

    def height(current_id: int, visiting: set[int]) -> int:
        cached = heights.get(current_id)
        if cached is not None:
            return cached
        next_visiting = visiting | {current_id}
        child_heights = [
            height(child_id, next_visiting)
            for child_id in children_by_id.get(current_id, set())
            if child_id not in next_visiting
        ]
        result = 1 + max(child_heights, default=0)
        heights[current_id] = result
        return result

    return height(category_id, set())


def category_depths(
    parent_by_id: dict[int, int | None],
) -> dict[int, int]:
    children_by_id: dict[int, set[int]] = defaultdict(set)
    roots: list[int] = []
    for category_id, parent_id in parent_by_id.items():
        if parent_id is None:
            roots.append(category_id)
        elif parent_id in parent_by_id:
            children_by_id[parent_id].add(category_id)
    depths: dict[int, int] = {}
    stack = [(root_id, 1) for root_id in roots]
    while stack:
        current_id, depth = stack.pop()
        if current_id in depths:
            continue
        depths[current_id] = depth
        stack.extend(
            (child_id, depth + 1)
            for child_id in children_by_id.get(current_id, set())
            if child_id not in depths
        )
    fallback = len(parent_by_id) + 1
    for category_id in parent_by_id:
        depths.setdefault(category_id, fallback)
    return depths


def category_parent_error_kind(
    *,
    category_id: int | None,
    parent_id: int | None,
    rows: Iterable[tuple[int, int | None]],
    max_depth: int,
) -> str | None:
    parent_by_id, children_by_id = build_category_maps(rows)
    if (
        category_id is not None
        and parent_id is not None
        and parent_id in subtree_ids(category_id, children_by_id)
    ):
        return 'cycle'
    subtree_size = (
        subtree_height(category_id, children_by_id)
        if category_id is not None
        else 1
    )
    if parent_id is None:
        return 'depth' if subtree_size > max_depth else None
    parent_depth = category_depths(parent_by_id).get(parent_id, max_depth + 1)
    if parent_depth + subtree_size > max_depth:
        return 'depth'
    return None


def available_parent_ids(
    *,
    category_id: int | None,
    rows: Iterable[tuple[int, int | None, str]],
    max_depth: int,
) -> set[int]:
    row_list = list(rows)
    parent_by_id = {
        category_pk: parent_pk
        for category_pk, parent_pk, _system_kind in row_list
    }
    _parent_by_id, children_by_id = build_category_maps(parent_by_id.items())
    subtree_size = (
        subtree_height(category_id, children_by_id)
        if category_id is not None
        else 1
    )
    excluded = (
        subtree_ids(category_id, children_by_id)
        if category_id is not None
        else set()
    )
    depths = category_depths(parent_by_id)
    return {
        category_pk
        for category_pk, _parent_pk, system_kind in row_list
        if not system_kind
        and category_pk not in excluded
        and depths.get(category_pk, max_depth + 1) + subtree_size <= max_depth
    }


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
