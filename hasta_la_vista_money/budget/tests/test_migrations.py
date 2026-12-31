from datetime import date
from decimal import Decimal

from django.db import transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

MIGRATE_FROM = [
    (
        'budget',
        '0006_remove_datelist_budget_date_user_id_4ab954_idx_and_more',
    ),
]
MIGRATE_TO = [('budget', '0005_budget_planning_currency')]


class BudgetUnificationRollbackMigrationTest(TransactionTestCase):
    def tearDown(self) -> None:
        executor = MigrationExecutor(transaction.get_connection())
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_rollback_drops_family_budget_before_restoring_user(self) -> None:
        executor = MigrationExecutor(transaction.get_connection())
        apps = executor.migrate(MIGRATE_FROM).apps
        user = apps.get_model('users', 'User').objects.create(
            username='rollback-user',
        )
        group = apps.get_model('auth', 'Group').objects.create(
            name='Rollback family',
        )
        budget_model = apps.get_model('budget', 'Budget')
        budget_model.objects.create(
            group=group,
            user=None,
            category=None,
            period=date(2026, 1, 1),
            currency='RUB',
            amount_limit=Decimal('30000.00'),
        )
        budget_model.objects.create(
            group=None,
            user=user,
            category=None,
            period=date(2026, 1, 1),
            currency='RUB',
            amount_limit=Decimal('10000.00'),
        )

        executor = MigrationExecutor(transaction.get_connection())
        old_apps = executor.migrate(MIGRATE_TO).apps
        old_budget_model = old_apps.get_model('budget', 'Budget')

        self.assertEqual(
            list(
                old_budget_model.objects.values_list(
                    'user_id',
                    'amount_limit',
                ),
            ),
            [(user.pk, Decimal('10000.00'))],
        )
