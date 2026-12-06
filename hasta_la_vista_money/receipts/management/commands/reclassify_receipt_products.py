"""Re-run the product categorization chain over unclassified rows."""

from argparse import ArgumentParser
from typing import Any, cast

from django.core.management.base import BaseCommand, CommandError
from django.db.models import QuerySet

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.receipts.protocols.services import (
    ProductReclassificationServiceProtocol,
)
from hasta_la_vista_money.receipts.services.product_reclassification import (
    ReclassificationDecision,
    ReclassificationReport,
)
from hasta_la_vista_money.users.models import User

_NO_TARGET: str = '—'
_ERROR_MARKER: str = 'ОШИБКА'


class Command(BaseCommand):
    """Re-run categorization on products stuck in the default category."""

    help = (
        'Re-run the product categorization chain (pinned mapping, writing '
        'match, semantic match, external model) over products left in the '
        'default category or without one. Dry-run by default.'
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        """Register the command flags."""
        parser.add_argument(
            '--username',
            default=None,
            help='Restrict the run to one username.',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Preview the result without writing to the database.',
        )
        parser.add_argument(
            '--apply',
            action='store_true',
            help='Write the reclassification to the database.',
        )
        parser.add_argument(
            '--category',
            default=None,
            help=(
                'Source category to reclassify. Defaults to '
                f'«{constants.DEFAULT_PRODUCT_CATEGORY}» plus rows '
                'without a category.'
            ),
        )
        parser.add_argument(
            '--include-uncategorized',
            action='store_true',
            help='Also select rows without a category.',
        )
        parser.add_argument(
            '--save-mapping',
            action='store_true',
            help=(
                'Pin every moved product name to its new category. '
                'Existing pins are never replaced.'
            ),
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Run the reclassification and report it."""
        if options['apply'] and options['dry_run']:
            raise CommandError('--dry-run and --apply are mutually exclusive')

        category_name = options['category']
        report = self._service().reclassify(
            users=self._resolve_users(options['username']),
            source_category_names=(
                (category_name,)
                if category_name
                else (constants.DEFAULT_PRODUCT_CATEGORY,)
            ),
            include_uncategorized=(
                bool(options['include_uncategorized']) or not category_name
            ),
            apply=bool(options['apply']),
            save_mapping=bool(options['save_mapping']),
        )
        self._write_decisions(report)
        self._write_summary(report)

    @staticmethod
    def _service() -> ProductReclassificationServiceProtocol:
        """Resolve the reclassification service through the DI container."""
        return cast(
            'ProductReclassificationServiceProtocol',
            ApplicationContainer().receipts.product_reclassification_service(),
        )

    @staticmethod
    def _resolve_users(username: str | None) -> QuerySet[User] | None:
        """Return the owner selection for the run, or ``None`` for all."""
        if username is None:
            return None
        users = User.objects.filter(username=username)
        if not users.exists():
            message = f'Пользователь {username!r} не найден'
            raise CommandError(message)
        return users

    def _write_decisions(self, report: ReclassificationReport) -> None:
        """Print one line per classified product name."""
        prefix = '[dry-run]' if report.dry_run else '[apply]'
        for decision in report.decisions:
            self.stdout.write(f'{prefix} {self._decision_line(decision)}')

    def _decision_line(self, decision: ReclassificationDecision) -> str:
        """Describe what the chain decided for one product name."""
        target = decision.target_name or _NO_TARGET
        line = (
            f'{decision.user.username}: «{decision.product_name}» -> '
            f'«{target}» [{decision.stage_label}] '
            f'({len(decision.product_ids)} шт.)'
        )
        if decision.failed:
            return f'{line}: {_ERROR_MARKER}: {decision.error}'
        return line

    def _write_summary(self, report: ReclassificationReport) -> None:
        """Print the run totals, stage and category breakdowns."""
        stage_counts = ', '.join(
            f'{stage}={count}'
            for stage, count in report.moved_rows_by_stage().items()
        )
        category_counts = ', '.join(
            f'«{name}»={count}'
            for name, count in report.moved_rows_by_category().items()
        )
        self.stdout.write('')
        self.stdout.write(
            f'Обработано товаров: {report.processed_rows} '
            f'({len(report.decisions)} названий)',
        )
        self.stdout.write(f'Перенесено товаров: {report.moved_rows}')
        self.stdout.write(f'  по стадиям: {stage_counts}')
        self.stdout.write(f'  по категориям: {category_counts or _NO_TARGET}')
        self.stdout.write(f'Осталось без переноса: {report.stayed_rows}')
        self.stdout.write(f'Ошибок: {report.error_rows}')
        if report.dry_run:
            self.stdout.write(
                'Режим: dry-run, база данных не изменялась. '
                'Для записи запустите с --apply.',
            )
        else:
            self.stdout.write('Режим: изменения записаны в базу данных.')
