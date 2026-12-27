import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from html import escape
from typing import TYPE_CHECKING, Any

from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.notifications.models import TelegramConnection
from hasta_la_vista_money.notifications.services.telegram_command_service import (  # noqa: E501
    format_money,
)
from hasta_la_vista_money.notifications.services.telegram_quick_entry_parser import (  # noqa: E501
    match_account_in_text,
    parse_quick_entry_text,
)
from hasta_la_vista_money.transactions.commands import (
    CreateTransactionCommand,
    UpdateTransactionCommand,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.services.merchant_key import merchant_key

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.repositories.telegram_quick_entry_repository import (  # noqa: E501
        TelegramQuickEntryRepository,
    )
    from hasta_la_vista_money.transactions.protocols.services import (
        TransactionServiceProtocol,
    )


@dataclass(frozen=True)
class QuickEntryResponse:
    text: str
    reply_markup: dict[str, Any] | None = None
    callback_answer: str = ''
    edit_message: bool = False


def format_hint_text() -> str:
    return (
        f'<b>{escape(_("Не удалось распознать операцию"))}</b>\n'
        f'{escape(_("Примеры:"))}\n'
        f'• <code>кофе 350</code>\n'
        f'• <code>350 кофе</code>\n'
        f'• <code>1 500,50 такси</code>\n'
        f'• <code>2400 продукты сбер</code>\n'
        f'• <code>+85000 зарплата</code>\n'
        f'{escape(_("Без знака или «-» — расход, с «+» — доход."))}'
    )


def _type_label(type_value: str) -> str:
    if type_value == TransactionType.INCOME:
        return _('Доход')
    return _('Расход')


def _tx_summary_text(
    tx: Transaction,
    account: Account,
    *,
    author_label: str | None = None,
) -> str:
    header = (
        f'<b>{escape(_type_label(tx.type))}</b>: '
        f'{escape(format_money(tx.amount, account.currency))}'
    )
    lines: list[str] = []
    if author_label:
        lines.append(
            f'✅ <b>{escape(author_label)}</b> '
            f'{escape(_("записал:"))} {header}',
        )
    else:
        lines.append(header)
    lines.extend(
        [
            f'• {escape(_("Категория"))}: {escape(tx.category.name)}',
            f'• {escape(_("Счёт"))}: {escape(account.name_account)}',
        ],
    )
    if tx.description:
        lines.append(
            f'• {escape(_("Описание"))}: {escape(tx.description)}',
        )
    lines.append(
        f'• {escape(_("Остаток"))}: '
        f'{escape(format_money(account.balance, account.currency))}',
    )
    return '\n'.join(lines)


def _tx_actions_markup(tx_id: int) -> dict[str, Any]:
    return {
        'inline_keyboard': [
            [
                {
                    'text': _('Сменить категорию'),
                    'callback_data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_CAT}{tx_id}'
                    ),
                },
                {
                    'text': _('Сменить счёт'),
                    'callback_data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_ACC}{tx_id}'
                    ),
                },
            ],
            [
                {
                    'text': _('Отменить'),
                    'callback_data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_DEL}{tx_id}'
                    ),
                },
            ],
        ],
    }


def _draft_cache_key(token: str) -> str:
    return f'{constants.TELEGRAM_DRAFT_CACHE_PREFIX}{token}'


def _is_editable_tx(tx: Transaction) -> bool:
    reference: datetime = tx.created_at or tx.date
    cutoff = timezone.now() - timedelta(
        hours=constants.TELEGRAM_TX_EDIT_TTL_HOURS,
    )
    return reference >= cutoff


class TelegramQuickEntryService:
    def __init__(
        self,
        *,
        quick_entry_repository: 'TelegramQuickEntryRepository',
        transaction_service: 'TransactionServiceProtocol',
    ) -> None:
        self.quick_entry_repository = quick_entry_repository
        self.transaction_service = transaction_service

    def _resolve_account(
        self,
        user: User,
        connection: TelegramConnection,
        accounts: list[Account],
        *,
        type_value: str,
        description_text: str,
    ) -> tuple[Account | None, str]:
        matched, clean_desc = match_account_in_text(description_text, accounts)
        if matched is not None:
            return matched, clean_desc

        exclude_credit = type_value == TransactionType.INCOME
        eligible = (
            [
                a
                for a in accounts
                if a.type_account not in constants.CREDIT_ACCOUNT_TYPES
            ]
            if exclude_credit
            else accounts
        )
        if not eligible:
            return None, clean_desc

        eligible_by_id = {a.pk: a for a in eligible}
        default_id = connection.default_account_id
        if default_id is not None and default_id in eligible_by_id:
            return eligible_by_id[default_id], clean_desc

        last_used_id = self.quick_entry_repository.get_last_used_account_id(
            user,
            exclude_credit=exclude_credit,
        )
        if last_used_id is not None and last_used_id in eligible_by_id:
            return eligible_by_id[last_used_id], clean_desc

        return eligible[0], clean_desc

    def _match_category(
        self,
        user: User,
        *,
        type_value: str,
        description: str,
    ) -> Category | None:
        exact = self.quick_entry_repository.get_category_by_exact_name(
            user,
            type_value=type_value,
            name=description,
        )
        if exact is not None:
            return exact

        normalized_key = merchant_key(description)
        if normalized_key:
            rule_cat = self.quick_entry_repository.get_merchant_rule_category(
                user,
                type_value=type_value,
                key=normalized_key,
            )
            if rule_cat is not None:
                return rule_cat

        similar = self.quick_entry_repository.get_similar_categories(
            user,
            type_value=type_value,
            query=description,
            limit=2,
        )
        if not similar:
            return None
        top_cat, top_score = similar[0]
        if top_score < constants.TELEGRAM_CATEGORY_SIMILARITY_CONFIDENT:
            return None
        if len(similar) > 1:
            lead = top_score - similar[1][1]
            if lead < constants.TELEGRAM_CATEGORY_SIMILARITY_LEAD:
                return None
        return top_cat

    def _create_and_format(
        self,
        *,
        user: User,
        account: Account,
        category: Category,
        amount: Decimal,
        type_value: str,
        description: str,
        edit_message: bool = False,
        author_label: str | None = None,
    ) -> QuickEntryResponse:
        safe_desc = description[: constants.TELEGRAM_DESCRIPTION_MAX_LENGTH]
        try:
            tx = self.transaction_service.add_transaction(
                CreateTransactionCommand(
                    user=user,
                    account=account,
                    category=category,
                    amount=amount,
                    transaction_date=timezone.now(),
                    type_value=type_value,
                    description=safe_desc,
                ),
            )
        except (ValidationError, PermissionDenied, ValueError) as exc:
            return QuickEntryResponse(
                text=escape(str(exc)),
                callback_answer=_('Не удалось записать операцию.'),
                edit_message=edit_message,
            )
        refreshed = self.quick_entry_repository.get_account_for_user(
            user,
            account.pk,
        )
        return QuickEntryResponse(
            text=_tx_summary_text(
                tx,
                refreshed or account,
                author_label=author_label,
            ),
            reply_markup=_tx_actions_markup(tx.pk),
            callback_answer=_('Операция записана.'),
            edit_message=edit_message,
        )

    def _send_draft_response(
        self,
        *,
        user: User,
        chat_id: int | None,
        account: Account,
        amount: Decimal,
        type_value: str,
        description: str,
        author_label: str | None = None,
    ) -> QuickEntryResponse:
        top_categories = self.quick_entry_repository.get_frequent_categories(
            user,
            type_value=type_value,
            limit=constants.TELEGRAM_DRAFT_TOP_CATEGORIES,
        )
        if not top_categories:
            return QuickEntryResponse(
                text=escape(
                    _(
                        'Не найдено категорий нужного типа. '
                        'Создайте категорию в приложении.',
                    ),
                ),
            )

        draft_token = secrets.token_urlsafe(8)
        cache.set(
            _draft_cache_key(draft_token),
            {
                'user_id': user.pk,
                'chat_id': chat_id,
                'account_id': account.pk,
                'type_value': type_value,
                'amount': str(amount),
                'description': description[
                    : constants.TELEGRAM_DESCRIPTION_MAX_LENGTH
                ],
                'author_label': author_label or '',
            },
            timeout=constants.TELEGRAM_DRAFT_TTL_SECONDS,
        )

        rows: list[list[dict[str, str]]] = [
            [
                {
                    'text': cat.name,
                    'callback_data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_DCAT}'
                        f'{draft_token}:{cat.pk}'
                    ),
                },
            ]
            for cat in top_categories
        ]
        rows.append(
            [
                {
                    'text': _('Отмена'),
                    'callback_data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_DCANCEL}'
                        f'{draft_token}'
                    ),
                },
            ],
        )
        prompt = (
            f'<b>{escape(_type_label(type_value))}</b>: '
            f'{escape(format_money(amount, account.currency))} '
            f'({escape(account.name_account)})\n'
            f'• {escape(description)}\n\n'
            f'{escape(_("Выберите категорию:"))}'
        )
        return QuickEntryResponse(
            text=prompt,
            reply_markup={'inline_keyboard': rows},
        )

    def handle_text_entry(
        self,
        user: User,
        connection: TelegramConnection,
        text: str,
        *,
        chat_id: int | None = None,
        author_label: str | None = None,
    ) -> QuickEntryResponse:
        parsed = parse_quick_entry_text(text)
        if parsed is None:
            return QuickEntryResponse(text=format_hint_text())

        accounts = self.quick_entry_repository.get_regular_accounts(user)
        if not accounts:
            return QuickEntryResponse(
                text=escape(
                    _('Нет активных не-депозитных счетов для операции.'),
                ),
            )

        account, description = self._resolve_account(
            user,
            connection,
            accounts,
            type_value=parsed.type_value,
            description_text=parsed.text,
        )
        if account is None:
            return QuickEntryResponse(
                text=escape(_('Нет подходящего счёта для этой операции.')),
            )

        if (
            parsed.type_value == TransactionType.INCOME
            and account.type_account in constants.CREDIT_ACCOUNT_TYPES
        ):
            return QuickEntryResponse(
                text=escape(str(constants.CREDIT_CARD_INCOME_BAN)),
            )

        category = self._match_category(
            user,
            type_value=parsed.type_value,
            description=description,
        )
        if category is not None:
            return self._create_and_format(
                user=user,
                account=account,
                category=category,
                amount=parsed.amount,
                type_value=parsed.type_value,
                description=description,
                author_label=author_label,
            )

        return self._send_draft_response(
            user=user,
            chat_id=chat_id if chat_id is not None else connection.chat_id,
            account=account,
            amount=parsed.amount,
            type_value=parsed.type_value,
            description=description,
            author_label=author_label,
        )

    def _claim_draft(
        self,
        user: User,
        chat_id: int,
        draft_token: str,
        *,
        missing_text: str,
        missing_answer: str,
    ) -> tuple[str, dict[str, Any]] | QuickEntryResponse:
        key = _draft_cache_key(draft_token)
        lock_key = f'{key}:lock'
        draft = cache.get(key)
        if not isinstance(draft, dict):
            return QuickEntryResponse(
                text=escape(missing_text),
                callback_answer=missing_answer,
                edit_message=True,
            )
        if draft.get('user_id') != user.pk or draft.get('chat_id') != chat_id:
            return QuickEntryResponse(
                text=escape(_('Действие недоступно.')),
                callback_answer=_('Действие недоступно.'),
            )
        if not cache.add(
            lock_key,
            1,
            timeout=constants.TELEGRAM_DRAFT_TTL_SECONDS,
        ):
            return QuickEntryResponse(
                text=escape(_('Черновик уже обработан.')),
                callback_answer=_('Черновик уже обработан.'),
                edit_message=True,
            )
        return key, draft

    def handle_draft_category(
        self,
        user: User,
        chat_id: int,
        draft_token: str,
        category_id: int,
    ) -> QuickEntryResponse:
        claimed = self._claim_draft(
            user,
            chat_id,
            draft_token,
            missing_text=_('Черновик устарел или уже обработан.'),
            missing_answer=_('Черновик устарел.'),
        )
        if isinstance(claimed, QuickEntryResponse):
            return claimed
        key, draft = claimed
        account = self.quick_entry_repository.get_account_for_user(
            user,
            int(draft['account_id']),
        )
        type_value = str(draft['type_value'])
        category = self.quick_entry_repository.get_category_for_user(
            user,
            category_id=category_id,
            type_value=type_value,
        )
        if account is None or category is None:
            cache.delete(key)
            return QuickEntryResponse(
                text=escape(_('Счёт или категория недоступны.')),
                callback_answer=_('Счёт или категория недоступны.'),
                edit_message=True,
            )
        cache.delete(key)
        return self._create_and_format(
            user=user,
            account=account,
            category=category,
            amount=Decimal(str(draft['amount'])),
            type_value=type_value,
            description=str(draft.get('description') or ''),
            edit_message=True,
            author_label=str(draft.get('author_label') or '') or None,
        )

    def handle_draft_cancel(
        self,
        user: User,
        chat_id: int,
        draft_token: str,
    ) -> QuickEntryResponse:
        claimed = self._claim_draft(
            user,
            chat_id,
            draft_token,
            missing_text=_('Операция отменена.'),
            missing_answer=_('Черновик уже удалён.'),
        )
        if isinstance(claimed, QuickEntryResponse):
            return claimed
        key, _draft = claimed
        cache.delete(key)
        return QuickEntryResponse(
            text=escape(_('Операция отменена.')),
            callback_answer=_('Операция отменена.'),
            edit_message=True,
        )

    def _get_editable_tx(
        self,
        user: User,
        transaction_id: int,
    ) -> tuple[Transaction | None, str]:
        tx = self.quick_entry_repository.get_transaction_for_user(
            user,
            transaction_id=transaction_id,
        )
        if tx is None:
            return None, _('Операция не найдена.')
        if not _is_editable_tx(tx):
            return None, _('Операция старше 24 часов и недоступна.')
        return tx, ''

    def handle_show_summary(
        self,
        user: User,
        transaction_id: int,
        *,
        author_label: str | None = None,
    ) -> QuickEntryResponse:
        tx, err = self._get_editable_tx(user, transaction_id)
        if tx is None:
            return QuickEntryResponse(text=escape(err), callback_answer=err)
        return QuickEntryResponse(
            text=_tx_summary_text(tx, tx.account, author_label=author_label),
            reply_markup=_tx_actions_markup(tx.pk),
            edit_message=True,
        )

    def handle_show_categories(
        self,
        user: User,
        transaction_id: int,
    ) -> QuickEntryResponse:
        tx, err = self._get_editable_tx(user, transaction_id)
        if tx is None:
            return QuickEntryResponse(text=escape(err), callback_answer=err)
        categories = self.quick_entry_repository.get_frequent_categories(
            user,
            type_value=tx.type,
            limit=constants.TELEGRAM_EDIT_CATEGORY_LIMIT,
        )
        rows = [
            [
                {
                    'text': (
                        f'✓ {cat.name}'
                        if cat.pk == tx.category_id
                        else cat.name
                    ),
                    'callback_data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_SETCAT}'
                        f'{tx.pk}:{cat.pk}'
                    ),
                },
            ]
            for cat in categories
        ]
        rows.append(
            [
                {
                    'text': _('Назад'),
                    'callback_data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_BACK}{tx.pk}'
                    ),
                },
            ],
        )
        return QuickEntryResponse(
            text=escape(_('Выберите новую категорию:')),
            reply_markup={'inline_keyboard': rows},
            edit_message=True,
        )

    def handle_set_category(
        self,
        user: User,
        transaction_id: int,
        category_id: int,
        *,
        author_label: str | None = None,
    ) -> QuickEntryResponse:
        tx, err = self._get_editable_tx(user, transaction_id)
        if tx is None:
            return QuickEntryResponse(text=escape(err), callback_answer=err)
        category = self.quick_entry_repository.get_category_for_user(
            user,
            category_id=category_id,
            type_value=tx.type,
        )
        if category is None:
            msg = _('Категория не найдена.')
            return QuickEntryResponse(text=escape(msg), callback_answer=msg)
        try:
            updated = self.transaction_service.update_transaction(
                UpdateTransactionCommand(
                    user=user,
                    transaction_obj=tx,
                    account=tx.account,
                    category=category,
                    amount=tx.amount,
                    transaction_date=tx.date,
                    type_value=tx.type,
                ),
            )
        except Transaction.DoesNotExist:
            msg = _('Операция не найдена.')
            return QuickEntryResponse(text=escape(msg), callback_answer=msg)
        except (ValidationError, PermissionDenied, ValueError) as exc:
            return QuickEntryResponse(
                text=escape(str(exc)),
                callback_answer=str(exc),
            )
        updated.category = category
        refreshed_account = self.quick_entry_repository.get_account_for_user(
            user,
            updated.account_id,
        )
        return QuickEntryResponse(
            text=_tx_summary_text(
                updated,
                refreshed_account or tx.account,
                author_label=author_label,
            ),
            reply_markup=_tx_actions_markup(updated.pk),
            callback_answer=_('Категория обновлена.'),
            edit_message=True,
        )

    def handle_show_accounts(
        self,
        user: User,
        transaction_id: int,
    ) -> QuickEntryResponse:
        tx, err = self._get_editable_tx(user, transaction_id)
        if tx is None:
            return QuickEntryResponse(text=escape(err), callback_answer=err)
        accounts = [
            a
            for a in self.quick_entry_repository.get_regular_accounts(user)
            if a.currency == tx.account.currency
        ]
        if tx.type == TransactionType.INCOME:
            accounts = [
                a
                for a in accounts
                if a.type_account not in constants.CREDIT_ACCOUNT_TYPES
            ]
        rows = [
            [
                {
                    'text': (
                        f'{"✓ " if acc.pk == tx.account_id else ""}'
                        f'{acc.name_account} ({acc.currency})'
                    ),
                    'callback_data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_SETACC}'
                        f'{tx.pk}:{acc.pk}'
                    ),
                },
            ]
            for acc in accounts
        ]
        rows.append(
            [
                {
                    'text': _('Назад'),
                    'callback_data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_BACK}{tx.pk}'
                    ),
                },
            ],
        )
        return QuickEntryResponse(
            text=escape(_('Выберите новый счёт:')),
            reply_markup={'inline_keyboard': rows},
            edit_message=True,
        )

    def handle_set_account(
        self,
        user: User,
        transaction_id: int,
        account_id: int,
        *,
        author_label: str | None = None,
    ) -> QuickEntryResponse:
        tx, err = self._get_editable_tx(user, transaction_id)
        if tx is None:
            return QuickEntryResponse(text=escape(err), callback_answer=err)
        account = self.quick_entry_repository.get_account_for_user(
            user,
            account_id,
        )
        if account is None:
            msg = _('Счёт не найден.')
            return QuickEntryResponse(text=escape(msg), callback_answer=msg)
        if account.currency != tx.account.currency:
            msg = _('Нельзя перенести операцию на счёт в другой валюте.')
            return QuickEntryResponse(text=escape(msg), callback_answer=msg)
        try:
            updated = self.transaction_service.update_transaction(
                UpdateTransactionCommand(
                    user=user,
                    transaction_obj=tx,
                    account=account,
                    category=tx.category,
                    amount=tx.amount,
                    transaction_date=tx.date,
                    type_value=tx.type,
                ),
            )
        except Transaction.DoesNotExist:
            msg = _('Операция не найдена.')
            return QuickEntryResponse(text=escape(msg), callback_answer=msg)
        except (ValidationError, PermissionDenied, ValueError) as exc:
            return QuickEntryResponse(
                text=escape(str(exc)),
                callback_answer=str(exc),
            )
        updated.category = tx.category
        refreshed_account = self.quick_entry_repository.get_account_for_user(
            user,
            account.pk,
        )
        return QuickEntryResponse(
            text=_tx_summary_text(
                updated,
                refreshed_account or account,
                author_label=author_label,
            ),
            reply_markup=_tx_actions_markup(updated.pk),
            callback_answer=_('Счёт обновлён.'),
            edit_message=True,
        )

    def handle_delete_transaction(
        self,
        user: User,
        transaction_id: int,
    ) -> QuickEntryResponse:
        tx, err = self._get_editable_tx(user, transaction_id)
        if tx is None:
            return QuickEntryResponse(text=escape(err), callback_answer=err)
        try:
            self.transaction_service.delete_transaction(
                user=user,
                transaction_obj=tx,
            )
        except Transaction.DoesNotExist:
            msg = _('Операция не найдена.')
            return QuickEntryResponse(text=escape(msg), callback_answer=msg)
        except (ValidationError, PermissionDenied, ValueError) as exc:
            return QuickEntryResponse(
                text=escape(str(exc)),
                callback_answer=str(exc),
            )
        return QuickEntryResponse(
            text=escape(_('Операция отменена.')),
            callback_answer=_('Операция отменена.'),
            edit_message=True,
        )
