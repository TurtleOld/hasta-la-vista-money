from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from html import escape
from typing import TYPE_CHECKING, Any

from django.utils import timezone
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.finance_account.services.upcoming_payments import (
    build_upcoming_credit_card_schedules,
    build_upcoming_payments_context,
)
from hasta_la_vista_money.users.services.dashboard_kpis import (
    get_dashboard_month_kpis,
)
from hasta_la_vista_money.users.services.groups import readable_users

if TYPE_CHECKING:
    from core.protocols.services import AccountServiceProtocol
    from hasta_la_vista_money.budget.protocols.services import (
        BudgetServiceProtocol,
    )
    from hasta_la_vista_money.notifications.repositories.telegram_repository import (  # noqa: E501
        TelegramCommandRepository,
    )
    from hasta_la_vista_money.recurring.protocols import (
        RecurringOperationServiceProtocol,
    )
    from hasta_la_vista_money.users.models import User


def format_money(amount: Decimal, currency: str) -> str:
    formatted = f'{amount:,.2f}'.replace(',', ' ')
    return f'{formatted} {currency}'.strip()


def _join_html_lines(
    header_and_body: Sequence[str],
    *,
    footer: Sequence[str] = (),
) -> str:
    max_len = constants.TELEGRAM_MAX_MESSAGE_LENGTH
    if not footer:
        return _truncate_lines(header_and_body, max_len)
    footer_text = '\n'.join(footer)
    reserved = len(footer_text) + 1
    if reserved >= max_len:
        return _truncate_lines(footer, max_len)
    body_text = _truncate_lines(header_and_body, max_len - reserved)
    return f'{body_text}\n{footer_text}' if body_text else footer_text


def _truncate_lines(lines: Sequence[str], max_len: int) -> str:
    suffix = '\n…'
    kept: list[str] = []
    used = 0
    truncated = False
    for line in lines:
        extra = len(line) if not kept else len(line) + 1
        if used + extra <= max_len:
            kept.append(line)
            used += extra
        else:
            truncated = True
            break
    if not truncated:
        return '\n'.join(kept)
    while kept and used + len(suffix) > max_len:
        removed = kept.pop()
        used -= len(removed) + (1 if kept else 0)
    if not kept:
        return '…'
    return f'{"\n".join(kept)}{suffix}'


def _credit_card_debt(account: Account) -> Decimal:
    limit = account.limit_credit or Decimal(0)
    return max(Decimal(0), limit - account.balance)


def _format_account_line(
    acc: Account,
    *,
    grace_due_by_account: dict[int, date] | None = None,
) -> str:
    item = (
        f'• {escape(acc.name_account)}: '
        f'{escape(format_money(acc.balance, acc.currency))}'
    )
    if grace_due_by_account is not None:
        debt = _credit_card_debt(acc)
        if debt > Decimal(0):
            parts = [
                (
                    f'{escape(str(_("долг")))}: '
                    f'{escape(format_money(debt, acc.currency))}'
                ),
            ]
            due_date = grace_due_by_account.get(acc.pk)
            if due_date is not None:
                parts.append(
                    f'{escape(str(_("грейс до")))} '
                    f'{due_date.strftime("%d.%m.%Y")}',
                )
            item += f' ({", ".join(parts)})'
    return item


def _append_account_section(
    lines: list[str],
    title: str,
    accounts: Sequence[Account],
    *,
    grace_due_by_account: dict[int, date] | None = None,
) -> None:
    if not accounts:
        return
    lines.append('')
    lines.append(f'<b>{escape(title)}</b>')
    lines.extend(
        _format_account_line(acc, grace_due_by_account=grace_due_by_account)
        for acc in accounts
    )


def _scope_reply_markup(
    command: str,
    current_scope: str,
) -> dict[str, Any]:
    target_scope = 'family' if current_scope == 'my' else 'my'
    label = (
        str(_('Показать: Семья'))
        if current_scope == 'my'
        else str(_('Показать: Мои'))
    )
    return {
        'inline_keyboard': [
            [
                {
                    'text': label,
                    'callback_data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_SCOPE}'
                        f'{command}:{target_scope}'
                    ),
                },
            ],
        ],
    }


def _scope_label(scope: str) -> str:
    return str(_('Семья')) if scope == 'family' else str(_('Мои'))


def _format_budget_row(
    label: str,
    fact: Decimal,
    limit: Decimal,
    currency: str,
    alert_threshold: int,
) -> str:
    pct = (
        int((fact / limit) * constants.ONE_HUNDRED) if limit > Decimal(0) else 0
    )
    marker = ''
    if pct >= constants.ONE_HUNDRED:
        marker = ' 🔴'
    elif pct >= alert_threshold:
        marker = ' 🟡'
    return (
        f'• {escape(label)}: '
        f'{escape(format_money(fact, currency))} / '
        f'{escape(format_money(limit, currency))} '
        f'({pct}%){marker}'
    )


def _budget_limit_rows(
    items: Sequence[Mapping[str, Any]],
    currency: str,
    *,
    default_label: str,
    use_category: bool,
) -> list[str]:
    rows: list[str] = []
    for item in items:
        limit = Decimal(str(item['limit']))
        if item.get('status') == 'empty' or limit <= Decimal(0):
            continue
        label = (
            str(item.get('category') or default_label)
            if use_category
            else default_label
        )
        rows.append(
            _format_budget_row(
                label,
                Decimal(str(item['fact'])),
                limit,
                currency,
                int(item.get('alert_threshold', constants.EIGHTY)),
            ),
        )
    return rows


class TelegramCommandService:
    def __init__(
        self,
        *,
        command_repository: 'TelegramCommandRepository',
        account_service: 'AccountServiceProtocol',
        budget_service: 'BudgetServiceProtocol',
        recurring_service: 'RecurringOperationServiceProtocol',
    ) -> None:
        self.command_repository = command_repository
        self.account_service = account_service
        self.budget_service = budget_service
        self.recurring_service = recurring_service

    def has_family_group(self, user: 'User') -> bool:
        return self.command_repository.has_family_group(user)

    def _resolve_scope_users(
        self,
        user: 'User',
        scope: str,
    ) -> tuple[str, list['User'], bool]:
        normalized = (
            scope if scope in constants.TELEGRAM_SUPPORTED_SCOPES else 'my'
        )
        has_family = self.command_repository.has_family_group(user)
        if normalized == 'family' and has_family:
            family_users = readable_users(user, 'family')
            if family_users:
                return 'family', family_users, True
        return 'my', [user], has_family

    def _render_scoped(
        self,
        user: 'User',
        clean_cmd: str,
        users: list['User'],
        resolved_scope: str,
        markup: dict[str, Any] | None,
    ) -> tuple[str, dict[str, Any] | None]:
        renderers = {
            'balance': lambda: self._render_balance(users, resolved_scope),
            'upcoming': lambda: self._render_upcoming(users, resolved_scope),
            'budget': lambda: self._render_budget(user, users, resolved_scope),
            'month': lambda: self._render_month(user, users, resolved_scope),
        }
        renderer = renderers.get(clean_cmd)
        if renderer is None:
            return self._render_help(), None
        return renderer(), markup

    def render_command(
        self,
        user: 'User',
        command: str,
        *,
        scope: str = 'my',
        group_id: int | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        clean_cmd = command.lstrip('/').lower()
        if clean_cmd == 'help':
            return self._render_help(), None

        if group_id is not None:
            group_users = readable_users(user, str(group_id))
            if not group_users:
                return (
                    escape(
                        str(_('У вас нет доступа к этой семейной группе.')),
                    ),
                    None,
                )
            return self._render_scoped(
                user,
                clean_cmd,
                group_users,
                'family',
                None,
            )
        resolved_scope, users, has_family = self._resolve_scope_users(
            user,
            scope,
        )
        markup = (
            _scope_reply_markup(clean_cmd, resolved_scope)
            if has_family and clean_cmd in constants.TELEGRAM_SCOPE_COMMANDS
            else None
        )
        return self._render_scoped(
            user,
            clean_cmd,
            users,
            resolved_scope,
            markup,
        )

    def _render_help(self) -> str:
        lines = [f'<b>{escape(str(_("Команды бота")))}</b>', '']
        for item in constants.TELEGRAM_BOT_COMMANDS:
            cmd = item['command']
            desc = escape(str(_(item['description'])))
            suffix = (
                ' [my|family]'
                if cmd in constants.TELEGRAM_SCOPE_COMMANDS
                else ''
            )
            lines.append(f'/{cmd}{suffix} — {desc}')
        lines.append(
            f'/stop — {escape(str(_("отключить уведомления в Telegram")))}',
        )
        lines.append('')
        help_example = _(
            '«кофе 350», «350 кофе», «2400 продукты сбер», '
            '«+85000 зарплата» или /add ...',
        )
        lines.append(
            f'<b>{escape(str(_("Быстрый ввод")))}</b>: '
            f'{escape(str(help_example))}',
        )
        lines.append(
            escape(str(_('Без знака или «-» — расход, с «+» — доход.'))),
        )
        return _join_html_lines(lines)

    def _render_balance(
        self,
        users: list['User'],
        scope: str,
    ) -> str:
        accounts = list(self.command_repository.get_active_accounts(users))
        header = (
            f'<b>{escape(str(_("Балансы счетов")))} '
            f'({escape(_scope_label(scope))})</b>'
        )
        if not accounts:
            return _join_html_lines(
                [header, escape(str(_('Активных счетов пока нет.')))],
            )

        debits: list[Account] = []
        credit_cards: list[Account] = []
        deposits: list[Account] = []
        totals: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
        credit_debt_totals: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
        credit_available_totals: dict[str, Decimal] = defaultdict(
            lambda: Decimal(0),
        )

        for account in accounts:
            if account.type_account in constants.CREDIT_ACCOUNT_TYPES:
                credit_cards.append(account)
                credit_debt_totals[account.currency] += _credit_card_debt(
                    account,
                )
                credit_available_totals[account.currency] += account.balance
            elif account.type_account == constants.ACCOUNT_TYPE_DEPOSIT:
                deposits.append(account)
                totals[account.currency] += account.balance
            else:
                debits.append(account)
                totals[account.currency] += account.balance

        grace_due_by_account: dict[int, date] = {}
        if credit_cards:
            today = timezone.localdate()
            obligations = self.account_service.get_credit_card_grace_obligations_for_accounts(  # noqa: E501
                credit_cards,
                today=today,
            )
            for ob in obligations:
                existing = grace_due_by_account.get(ob.account_id)
                if existing is None or ob.due_date < existing:
                    grace_due_by_account[ob.account_id] = ob.due_date

        lines: list[str] = [header]
        _append_account_section(lines, str(_('Дебетовые и наличные')), debits)
        _append_account_section(
            lines,
            str(_('Кредитные карты')),
            credit_cards,
            grace_due_by_account=grace_due_by_account,
        )
        _append_account_section(lines, str(_('Вклады')), deposits)

        footer: list[str] = []
        if totals:
            footer.extend(
                [
                    '',
                    f'<b>{escape(str(_("Итого по валютам")))}</b>',
                    *(
                        f'• {escape(format_money(totals[currency], currency))}'
                        for currency in sorted(totals)
                    ),
                ],
            )
        if credit_cards:
            credit_currencies = sorted(
                set(credit_debt_totals) | set(credit_available_totals),
            )
            debt_label = escape(str(_('долг')))
            avail_label = escape(str(_('доступно')))
            footer.extend(
                [
                    '',
                    f'<b>{escape(str(_("Кредитные карты")))}</b>',
                    *(
                        (
                            f'• {debt_label}: '
                            f'{escape(format_money(credit_debt_totals[currency], currency))}, '  # noqa: E501
                            f'{avail_label}: '
                            f'{escape(format_money(credit_available_totals[currency], currency))}'  # noqa: E501
                        )
                        for currency in credit_currencies
                    ),
                ],
            )
        return _join_html_lines(lines, footer=footer)

    def _render_upcoming(
        self,
        users: list['User'],
        scope: str,
    ) -> str:
        today = timezone.localdate()
        header = (
            f'<b>{escape(str(_("Ближайшие платежи (14 дней)")))} '
            f'({escape(_scope_label(scope))})</b>'
        )
        accounts = list(self.command_repository.get_active_accounts(users))
        credit_cards = build_upcoming_credit_card_schedules(
            accounts,
            self.account_service,
            today=today,
        )
        context = build_upcoming_payments_context(
            users=users,
            credit_cards=credit_cards,
            today=today,
            recurring=self.recurring_service,
            horizon_days=constants.TELEGRAM_UPCOMING_HORIZON_DAYS,
            limit=constants.TWENTY,
        )
        events = context.get('upcoming_payments') or []
        totals_by_currency: dict[str, Decimal] = (
            context.get('upcoming_payments_totals') or {}
        )
        if not events:
            return _join_html_lines(
                [header, escape(str(_('Платежей на ближайшие 14 дней нет.')))],
            )

        lines: list[str] = [header]
        for event in events:
            event_date = event['date'].strftime('%d.%m')
            title = escape(str(event.get('title') or ''))
            amount = escape(
                format_money(
                    Decimal(str(event['amount'])),
                    str(event.get('currency') or ''),
                ),
            )
            prefix = '⚠️ ' if event.get('is_overdue') else '• '
            lines.append(f'{prefix}{event_date} — {title}: {amount}')

        footer: list[str] = []
        if totals_by_currency:
            footer = [
                '',
                f'<b>{escape(str(_("К оплате за 14 дней")))}</b>',
                *(
                    f'• {escape(format_money(Decimal(str(total)), cur))}'
                    for cur, total in sorted(totals_by_currency.items())
                ),
            ]
        return _join_html_lines(lines, footer=footer)

    def _render_budget(
        self,
        user: 'User',
        users: list['User'],
        scope: str,
    ) -> str:
        current_month = timezone.localdate().replace(day=1)
        currencies = self.command_repository.get_budget_currencies(
            users,
            period=current_month,
        )
        header = (
            f'<b>{escape(str(_("Бюджет за текущий месяц")))} '
            f'({escape(_scope_label(scope))})</b>'
        )
        if not currencies:
            return _join_html_lines(
                [header, escape(str(_('Лимиты бюджета не заданы.')))],
            )

        expense_categories = self.command_repository.get_expense_categories(
            users,
        )
        lines: list[str] = [header]
        has_rows = False
        for currency in currencies:
            overview = self.budget_service.aggregate_budget_limit_overview(
                user,
                [current_month],
                expense_categories,
                currency=currency,
                users=users,
            )
            rows = _budget_limit_rows(
                overview.get('monthly_limits') or [],
                currency,
                default_label=str(_('Общий лимит')),
                use_category=False,
            ) + _budget_limit_rows(
                overview.get('category_limits') or [],
                currency,
                default_label=str(_('Без категории')),
                use_category=True,
            )
            if not rows:
                continue

            has_rows = True
            lines.append('')
            lines.append(f'<b>{escape(currency)}</b>')
            lines.extend(rows)
        if not has_rows:
            return _join_html_lines(
                [header, escape(str(_('Лимиты бюджета не заданы.')))],
            )
        return _join_html_lines(lines)

    def _render_month(
        self,
        user: 'User',
        users: list['User'],
        scope: str,
    ) -> str:
        currencies = self.command_repository.get_active_currencies(users)
        header = (
            f'<b>{escape(str(_("Итоги месяца")))} '
            f'({escape(_scope_label(scope))})</b>'
        )
        if not currencies:
            return _join_html_lines(
                [header, escape(str(_('Активных счетов пока нет.')))],
            )

        lines: list[str] = [header]
        for currency in currencies:
            kpis = get_dashboard_month_kpis(
                user,
                users=users,
                currency=currency,
            )
            income = Decimal(str(kpis['income']))
            expenses = Decimal(str(kpis['expenses']))
            net = Decimal(str(kpis['net_result']))
            lines.append('')
            lines.append(f'<b>{escape(currency)}</b>')
            lines.append(
                f'• {escape(str(_("Доходы")))}: '
                f'{escape(format_money(income, currency))}',
            )
            lines.append(
                f'• {escape(str(_("Расходы")))}: '
                f'{escape(format_money(expenses, currency))}',
            )
            lines.append(
                f'• {escape(str(_("Чистый итог")))}: '
                f'{escape(format_money(net, currency))}',
            )
            top_name = kpis.get('top_expense_category_name')
            top_total = Decimal(
                str(kpis.get('top_expense_category_total') or 0),
            )
            if top_name and top_total > Decimal(0):
                lines.append(
                    f'• {escape(str(_("Топ категория")))}: '
                    f'{escape(str(top_name))} '
                    f'({escape(format_money(top_total, currency))})',
                )
        return _join_html_lines(lines)
