import io
import uuid
from html import escape
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import structlog
from celery import current_app
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.urls import reverse
from django.utils.translation import gettext as _
from PIL import Image, UnidentifiedImageError

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.notifications.models import TelegramConnection
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
    TelegramFileTooLargeError,
)
from hasta_la_vista_money.notifications.services.telegram_command_service import (  # noqa: E501
    format_money,
)
from hasta_la_vista_money.notifications.services.telegram_quick_entry_parser import (  # noqa: E501
    match_account_in_text,
)
from hasta_la_vista_money.notifications.services.telegram_quick_entry_service import (  # noqa: E501
    QuickEntryResponse,
)
from hasta_la_vista_money.receipts.models import (
    Receipt,
    ReceiptProcessingStatus,
)
from hasta_la_vista_money.receipts.services.receipt_processing_service import (
    compute_image_hash,
)
from hasta_la_vista_money.users.models import User

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.protocols.telegram import (
        TelegramBotClientProtocol,
    )
    from hasta_la_vista_money.notifications.repositories.telegram_quick_entry_repository import (  # noqa: E501
        TelegramQuickEntryRepository,
    )
    from hasta_la_vista_money.notifications.repositories.telegram_receipt_repository import (  # noqa: E501
        TelegramReceiptRepository,
    )
    from hasta_la_vista_money.notifications.repositories.telegram_repository import (  # noqa: E501
        TelegramConnectionRepository,
    )
    from hasta_la_vista_money.receipts.protocols.services import (
        ReceiptProcessingServiceProtocol,
        ReceiptUpdaterServiceProtocol,
    )

logger = structlog.get_logger(__name__)


def _absolute_url(path: str) -> str:
    base = str(getattr(settings, 'BASE_URL', '') or '').strip().rstrip('/')
    if not base:
        return ''
    try:
        parsed = urlsplit(base)
    except ValueError:
        return ''
    if parsed.scheme.lower() not in {'http', 'https'} or not parsed.netloc:
        return ''
    return f'{base}{path}'


def _receipt_url(receipt_id: int) -> str:
    return _absolute_url(reverse('receipts:view', args=[receipt_id]))


def _upload_url() -> str:
    return _absolute_url(reverse('receipts:upload'))


def _validate_receipt_image(data: bytes) -> str | None:
    try:
        with Image.open(io.BytesIO(data)) as img:
            img_format = (img.format or '').upper()
            img.verify()
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        ValueError,
    ):
        return None
    if img_format not in constants.TELEGRAM_RECEIPT_ALLOWED_FORMATS:
        return None
    return constants.TELEGRAM_RECEIPT_IMAGE_EXTENSIONS[img_format]


def _receipt_actions_markup(receipt_id: int) -> dict[str, Any]:
    return {
        'inline_keyboard': [
            [
                {
                    'text': _('Сменить счёт'),
                    'callback_data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT_ACC}'
                        f'{receipt_id}'
                    ),
                },
            ],
        ],
    }


def _receipt_card_text(
    receipt: Receipt,
    *,
    item_count: int,
) -> str:
    seller_name = receipt.seller.name_seller if receipt.seller else ''
    if not seller_name:
        seller_name = _('Неизвестный продавец')
    account = receipt.account
    lines = [
        f'<b>{escape(_("Чек добавлен"))}</b>',
        f'• {escape(_("Продавец"))}: {escape(seller_name)}',
        (
            f'• {escape(_("Сумма"))}: '
            f'{escape(format_money(receipt.total_sum, account.currency))}'
        ),
        f'• {escape(_("Счёт"))}: {escape(account.name_account)}',
        f'• {escape(_("Позиций"))}: {item_count}',
    ]
    url = _receipt_url(receipt.pk)
    if url:
        lines.append(
            f'<a href="{escape(url)}">{escape(_("Открыть чек"))}</a>',
        )
    return '\n'.join(lines)


def _duplicate_message(existing: Receipt | None) -> str:
    text = escape(_('Этот чек уже был добавлен ранее.'))
    if existing is not None:
        url = _receipt_url(existing.pk)
        if url:
            label = escape(_('Открыть существующий чек'))
            return f'{text}\n<a href="{escape(url)}">{label}</a>'
    return text


def receipt_size_limit_message() -> str:
    return escape(
        _(
            'Файл слишком большой. Максимальный размер — %(limit)s МБ.',
        )
        % {'limit': constants.MAX_RECEIPT_IMAGE_SIZE_MB},
    )


class TelegramReceiptService:
    def __init__(
        self,
        *,
        connection_repository: 'TelegramConnectionRepository',
        quick_entry_repository: 'TelegramQuickEntryRepository',
        receipt_repository: 'TelegramReceiptRepository',
        receipt_processing_service: 'ReceiptProcessingServiceProtocol',
        receipt_updater_service: 'ReceiptUpdaterServiceProtocol',
        bot_client: 'TelegramBotClientProtocol',
    ) -> None:
        self.connection_repository = connection_repository
        self.quick_entry_repository = quick_entry_repository
        self.receipt_repository = receipt_repository
        self.receipt_processing_service = receipt_processing_service
        self.receipt_updater_service = receipt_updater_service
        self.bot_client = bot_client

    def _safe_send(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        try:
            self.bot_client.send_message(
                chat_id,
                text,
                reply_markup=reply_markup,
            )
        except TelegramBotAPIError as exc:
            if chat_id > 0 and exc.is_permanent_blocked:
                self.connection_repository.deactivate_by_chat_id(chat_id)
            logger.warning('telegram_receipt_send_failed', chat_id=chat_id)

    def resolve_account_for_photo(
        self,
        user: User,
        connection: TelegramConnection,
        caption: str,
    ) -> Account | None:
        accounts = self.receipt_repository.get_regular_accounts(user)
        if not accounts:
            return None
        if caption.strip():
            matched, _rest = match_account_in_text(caption, accounts)
            if matched is not None:
                self.connection_repository.set_last_receipt_account(
                    user,
                    matched.pk,
                )
                return matched
        by_id = {account.pk: account for account in accounts}
        last_receipt_id = connection.last_receipt_account_id
        if last_receipt_id is not None and last_receipt_id in by_id:
            return by_id[last_receipt_id]
        default_id = connection.default_account_id
        if default_id is not None and default_id in by_id:
            return by_id[default_id]
        last_used_id = self.quick_entry_repository.get_last_used_account_id(
            user,
            exclude_credit=False,
        )
        if last_used_id is not None and last_used_id in by_id:
            return by_id[last_used_id]
        return accounts[0]

    def process_incoming_photo(
        self,
        *,
        chat_id: int,
        file_id: str,
        caption: str = '',
        declared_size: int | None = None,
    ) -> None:
        connection = self.connection_repository.get_by_chat_id(chat_id)
        if connection is None or not connection.is_active:
            return
        if (
            declared_size is not None
            and declared_size > constants.MAX_RECEIPT_IMAGE_SIZE
        ):
            self._safe_send(chat_id, receipt_size_limit_message())
            return

        user = connection.user
        account = self.resolve_account_for_photo(user, connection, caption)
        if account is None:
            self._safe_send(
                chat_id,
                escape(_('Нет активных не-депозитных счетов для чека.')),
            )
            return

        raw_bytes = self._download_photo(chat_id, file_id)
        if raw_bytes is None:
            return

        extension = _validate_receipt_image(raw_bytes)
        if extension is None:
            self._safe_send(
                chat_id,
                escape(
                    _(
                        'Не удалось прочитать изображение. Отправьте фото '
                        'в формате JPG, PNG или WEBP.',
                    ),
                ),
            )
            return

        safe_name = f'{uuid.uuid4().hex}{extension}'
        upload = ContentFile(raw_bytes, name=safe_name)
        image_hash = compute_image_hash(upload)
        duplicate = self.receipt_processing_service.find_duplicate(
            user=user,
            image_hash=image_hash,
        )
        if duplicate is not None:
            existing = duplicate if isinstance(duplicate, Receipt) else None
            self._safe_send(chat_id, _duplicate_message(existing))
            return

        log = self.receipt_processing_service.create_image_job(
            user=user,
            account=account,
            image_file=upload,
            image_hash=image_hash,
            telegram_chat_id=chat_id,
        )
        task_id = str(uuid.uuid4())
        self.receipt_processing_service.attach_task_id(
            log=log,
            task_id=task_id,
        )
        current_app.send_task(
            constants.RECEIPT_PROCESSING_LOG_TASK_NAME,
            args=[log.pk],
            task_id=task_id,
        )
        self._safe_send(
            chat_id,
            escape(
                _(
                    'Чек принят в обработку (счёт: %(account)s). '
                    'Сообщу результат, как только ФНС ответит.',
                )
                % {'account': account.name_account},
            ),
        )

    def _download_photo(self, chat_id: int, file_id: str) -> bytes | None:
        try:
            file_info = self.bot_client.get_file(file_id)
        except TelegramBotAPIError:
            logger.warning(
                'telegram_receipt_get_file_failed',
                chat_id=chat_id,
            )
            self._safe_send(
                chat_id,
                escape(_('Не удалось получить файл из Telegram.')),
            )
            return None

        raw_size = file_info.get('file_size')
        if (
            isinstance(raw_size, int)
            and not isinstance(raw_size, bool)
            and raw_size > constants.MAX_RECEIPT_IMAGE_SIZE
        ):
            self._safe_send(chat_id, receipt_size_limit_message())
            return None

        file_path = str(file_info.get('file_path') or '').strip()
        if not file_path:
            self._safe_send(
                chat_id,
                escape(_('Не удалось получить файл из Telegram.')),
            )
            return None

        try:
            return self.bot_client.download_file(
                file_path,
                max_bytes=constants.MAX_RECEIPT_IMAGE_SIZE,
            )
        except TelegramFileTooLargeError:
            self._safe_send(chat_id, receipt_size_limit_message())
            return None
        except TelegramBotAPIError:
            logger.warning(
                'telegram_receipt_download_failed',
                chat_id=chat_id,
            )
            self._safe_send(
                chat_id,
                escape(_('Не удалось скачать фото чека из Telegram.')),
            )
            return None

    def notify_processing_result(self, processing_log_id: int) -> None:
        log = self.receipt_repository.get_processing_log_with_details(
            processing_log_id,
        )
        if log is None or log.telegram_chat_id is None:
            return
        connection = self.connection_repository.get_active_personal_by_user(
            log.user,
        )
        if connection is None or connection.chat_id != log.telegram_chat_id:
            return
        chat_id = log.telegram_chat_id
        if (
            log.status == ReceiptProcessingStatus.COMPLETED
            and log.receipt is not None
        ):
            item_count = self.receipt_repository.get_receipt_product_count(
                log.receipt.pk,
            )
            self._safe_send(
                chat_id,
                _receipt_card_text(log.receipt, item_count=item_count),
                reply_markup=_receipt_actions_markup(log.receipt.pk),
            )
            return
        if log.status == ReceiptProcessingStatus.DUPLICATE:
            existing = (
                self.receipt_repository.find_existing_receipt_by_fiscal_key(
                    log.user,
                    log.fiscal_key or '',
                )
            )
            self._safe_send(chat_id, _duplicate_message(existing))
            return
        if log.status == ReceiptProcessingStatus.FAILED:
            reason = log.error_message or str(_('Неизвестная ошибка.'))
            lines = [
                f'<b>{escape(_("Не удалось обработать чек"))}</b>',
                escape(reason),
            ]
            upload_url = _upload_url()
            if upload_url:
                lines.append(
                    f'<a href="{escape(upload_url)}">'
                    f'{escape(_("Загрузить вручную"))}</a>',
                )
            self._safe_send(chat_id, '\n'.join(lines))

    def handle_show_summary(
        self,
        user: User,
        receipt_id: int,
    ) -> QuickEntryResponse:
        receipt = self.receipt_repository.get_receipt_for_user(
            user,
            receipt_id,
        )
        if receipt is None:
            msg = _('Чек не найден.')
            return QuickEntryResponse(text=escape(msg), callback_answer=msg)
        item_count = getattr(receipt, 'product_count', 0)
        return QuickEntryResponse(
            text=_receipt_card_text(receipt, item_count=item_count),
            reply_markup=_receipt_actions_markup(receipt.pk),
            edit_message=True,
        )

    def handle_show_accounts(
        self,
        user: User,
        receipt_id: int,
    ) -> QuickEntryResponse:
        receipt = self.receipt_repository.get_receipt_for_user(
            user,
            receipt_id,
        )
        if receipt is None:
            msg = _('Чек не найден.')
            return QuickEntryResponse(text=escape(msg), callback_answer=msg)
        accounts = [
            account
            for account in self.receipt_repository.get_regular_accounts(user)
            if account.currency == receipt.account.currency
        ]
        rows = [
            [
                {
                    'text': (
                        f'{"✓ " if account.pk == receipt.account_id else ""}'
                        f'{account.name_account} ({account.currency})'
                    ),
                    'callback_data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT_SETACC}'
                        f'{receipt.pk}:{account.pk}'
                    ),
                },
            ]
            for account in accounts
        ]
        rows.append(
            [
                {
                    'text': _('Назад'),
                    'callback_data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT_BACK}'
                        f'{receipt.pk}'
                    ),
                },
            ],
        )
        return QuickEntryResponse(
            text=escape(_('Выберите новый счёт для чека:')),
            reply_markup={'inline_keyboard': rows},
            edit_message=True,
        )

    def handle_set_account(
        self,
        user: User,
        receipt_id: int,
        account_id: int,
    ) -> QuickEntryResponse:
        receipt = self.receipt_repository.get_receipt_for_user(
            user,
            receipt_id,
        )
        if receipt is None:
            msg = _('Чек не найден.')
            return QuickEntryResponse(text=escape(msg), callback_answer=msg)
        account = self.receipt_repository.get_account_for_user(
            user,
            account_id,
        )
        if account is None:
            msg = _('Счёт не найден.')
            return QuickEntryResponse(text=escape(msg), callback_answer=msg)
        if account.currency != receipt.account.currency:
            msg = _('Нельзя перенести чек на счёт в другой валюте.')
            return QuickEntryResponse(text=escape(msg), callback_answer=msg)
        try:
            self.receipt_updater_service.change_account(
                user=user,
                receipt=receipt,
                account=account,
            )
        except Receipt.DoesNotExist:
            msg = _('Чек не найден.')
            return QuickEntryResponse(text=escape(msg), callback_answer=msg)
        except (ValidationError, PermissionDenied, ValueError) as exc:
            return QuickEntryResponse(
                text=escape(str(exc)),
                callback_answer=str(exc),
            )
        self.connection_repository.set_last_receipt_account(user, account.pk)
        refreshed = self.receipt_repository.get_receipt_for_user(
            user,
            receipt.pk,
        )
        target = refreshed or receipt
        item_count = getattr(target, 'product_count', 0)
        return QuickEntryResponse(
            text=_receipt_card_text(target, item_count=item_count),
            reply_markup=_receipt_actions_markup(target.pk),
            callback_answer=_('Счёт чека обновлён.'),
            edit_message=True,
        )
