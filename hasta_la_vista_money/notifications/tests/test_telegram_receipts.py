import io
from datetime import timedelta
from decimal import Decimal
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch

import httpx
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.notifications.models import TelegramConnection
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
    TelegramBotClient,
    TelegramFileTooLargeError,
)
from hasta_la_vista_money.notifications.services.telegram_receipt_service import (  # noqa: E501
    TelegramReceiptService,
    _receipt_card_text,
    _validate_receipt_image,
)
from hasta_la_vista_money.notifications.services.telegram_webhook_service import (  # noqa: E501
    TelegramWebhookService,
)
from hasta_la_vista_money.receipts.models import (
    Product,
    Receipt,
    ReceiptImageHash,
    ReceiptProcessingLog,
    ReceiptProcessingStatus,
    Seller,
)
from hasta_la_vista_money.receipts.services.receipt_processing_service import (
    compute_image_hash,
)
from hasta_la_vista_money.receipts.tasks import (
    _schedule_telegram_receipt_notification,
    cleanup_stale_receipt_processing_logs,
)
from hasta_la_vista_money.system.models import AuditLog
from hasta_la_vista_money.users.models import User


def _make_png_bytes() -> bytes:
    buf = io.BytesIO()
    img = Image.new('RGB', (16, 16), color='white')
    img.save(buf, format='PNG')
    return buf.getvalue()


class TelegramBotClientFileTest(TestCase):
    def setUp(self) -> None:
        self.client_api = TelegramBotClient()

    def test_get_file_calls_getfile_endpoint(self) -> None:
        expected = {'file_id': 'f-1', 'file_path': 'photos/a.jpg'}
        with patch.object(
            self.client_api,
            '_call',
            return_value=expected,
        ) as mock_call:
            result = self.client_api.get_file('f-1')
        self.assertEqual(result, expected)
        mock_call.assert_called_once_with('getFile', {'file_id': 'f-1'})

    def test_download_file_rejects_path_traversal(self) -> None:
        bad_paths = (
            '../secret.jpg',
            '../secret',
            '/etc/passwd',
            'photos\\a.jpg',
            '',
        )
        with (
            self.settings(TELEGRAM_BOT_TOKEN='123:ABC'),
            patch(
                'hasta_la_vista_money.notifications.services.'
                'telegram_client.httpx.Client',
            ) as mock_client,
        ):
            for bad_path in bad_paths:
                with (
                    self.subTest(bad_path=bad_path),
                    self.assertRaises(TelegramBotAPIError) as ctx,
                ):
                    self.client_api.download_file(bad_path)
                self.assertIn('Invalid Telegram file path', str(ctx.exception))
        mock_client.assert_not_called()

    def test_download_file_rejects_oversized_content_length(self) -> None:
        response = MagicMock()
        response.status_code = 200
        response.headers = {'content-length': '200'}
        response.__enter__.return_value = response
        response.__exit__.return_value = False

        http_client = MagicMock()
        http_client.stream.return_value = response
        http_client.__enter__.return_value = http_client
        http_client.__exit__.return_value = False

        with (
            self.settings(TELEGRAM_BOT_TOKEN='123:ABC'),
            patch(
                'hasta_la_vista_money.notifications.services.'
                'telegram_client.httpx.Client',
                return_value=http_client,
            ),
            self.assertRaises(TelegramFileTooLargeError),
        ):
            self.client_api.download_file('photos/big.jpg', max_bytes=100)

    def test_download_file_rejects_oversized_stream(self) -> None:
        response = MagicMock()
        response.status_code = 200
        response.headers = {}
        response.iter_bytes.return_value = [b'a' * 60, b'b' * 60]
        response.__enter__.return_value = response
        response.__exit__.return_value = False

        http_client = MagicMock()
        http_client.stream.return_value = response
        http_client.__enter__.return_value = http_client
        http_client.__exit__.return_value = False

        with (
            self.settings(TELEGRAM_BOT_TOKEN='123:ABC'),
            patch(
                'hasta_la_vista_money.notifications.services.'
                'telegram_client.httpx.Client',
                return_value=http_client,
            ),
            self.assertRaises(TelegramFileTooLargeError),
        ):
            self.client_api.download_file('photos/big.jpg', max_bytes=100)

    def test_download_file_returns_bytes(self) -> None:
        payload = _make_png_bytes()
        response = MagicMock()
        response.status_code = 200
        response.headers = {'content-length': str(len(payload))}
        response.iter_bytes.return_value = [payload]
        response.__enter__.return_value = response
        response.__exit__.return_value = False

        http_client = MagicMock()
        http_client.stream.return_value = response
        http_client.__enter__.return_value = http_client
        http_client.__exit__.return_value = False

        with (
            self.settings(TELEGRAM_BOT_TOKEN='123:ABC'),
            patch(
                'hasta_la_vista_money.notifications.services.'
                'telegram_client.httpx.Client',
                return_value=http_client,
            ),
        ):
            result = self.client_api.download_file(
                'photos/ok.png',
                max_bytes=len(payload) + 10,
            )
        self.assertEqual(result, payload)

    def test_download_file_maps_http_error(self) -> None:
        http_client = MagicMock()
        http_client.stream.side_effect = httpx.ReadTimeout('timeout')
        http_client.__enter__.return_value = http_client
        http_client.__exit__.return_value = False

        with (
            self.settings(TELEGRAM_BOT_TOKEN='123:ABC'),
            patch(
                'hasta_la_vista_money.notifications.services.'
                'telegram_client.httpx.Client',
                return_value=http_client,
            ),
            self.assertRaises(TelegramBotAPIError),
        ):
            self.client_api.download_file('photos/slow.png')


class TelegramReceiptFlowTest(TestCase):
    user: ClassVar[User]
    other_user: ClassVar[User]
    usd_account: ClassVar[Account]
    deposit: ClassVar[Account]
    other_connection: ClassVar[TelegramConnection]
    seller: ClassVar[Seller]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='tg-receipt-user',
            password='password',
        )
        cls.other_user = User.objects.create_user(
            username='tg-receipt-other',
            password='password',
        )
        cls.usd_account = Account.objects.create(
            user=cls.user,
            name_account='Долларовый',
            balance=Decimal('100.00'),
            currency='USD',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        cls.deposit = Account.objects.create(
            user=cls.user,
            name_account='Вклад',
            balance=Decimal('10000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        Account.objects.filter(pk=cls.deposit.pk).update(
            type_account=constants.ACCOUNT_TYPE_DEPOSIT,
        )
        cls.deposit.refresh_from_db()
        cls.other_connection = TelegramConnection.objects.create(
            user=cls.other_user,
            chat_id=2002,
            is_active=True,
        )
        cls.seller = Seller.objects.create(
            user=cls.user,
            name_seller='Пятёрочка',
        )

    def setUp(self) -> None:
        self.sber = Account.objects.create(
            user=self.user,
            name_account='Сбербанк',
            balance=Decimal('5000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        self.tbank = Account.objects.create(
            user=self.user,
            name_account='Тинькофф',
            balance=Decimal('3000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        self.connection = TelegramConnection.objects.create(
            user=self.user,
            chat_id=1001,
            is_active=True,
            default_account=self.sber,
        )
        self.container = ApplicationContainer()
        self.bot_client = MagicMock()
        self.receipt_service = TelegramReceiptService(
            connection_repository=(
                self.container.notifications.telegram_connection_repository()
            ),
            quick_entry_repository=(
                self.container.notifications.telegram_quick_entry_repository()
            ),
            receipt_repository=(
                self.container.notifications.telegram_receipt_repository()
            ),
            receipt_processing_service=(
                self.container.receipts.receipt_processing_service()
            ),
            receipt_updater_service=(
                self.container.receipts.receipt_updater_service()
            ),
            bot_client=self.bot_client,
        )
        self.webhook_service = TelegramWebhookService(
            connection_repository=(
                self.container.notifications.telegram_connection_repository()
            ),
            callback_event_repository=(
                self.container.notifications.telegram_callback_event_repository()
            ),
            link_service=self.container.notifications.telegram_link_service(),
            notification_service=(
                self.container.notifications.notification_service()
            ),
            bot_client=self.bot_client,
            receipt_service=self.receipt_service,
        )

    def _create_receipt(
        self,
        *,
        user: User | None = None,
        account: Account | None = None,
        total: Decimal = Decimal('500.00'),
        fiscal_key: str | None = 'fk-test-1',
    ) -> Receipt:
        owner = user or self.user
        seller = (
            self.seller
            if owner == self.user
            else Seller.objects.create(
                user=owner,
                name_seller='Чужой магазин',
            )
        )
        receipt = Receipt.objects.create(
            user=owner,
            account=account or self.sber,
            seller=seller,
            receipt_date=timezone.now(),
            total_sum=total,
            operation_type=1,
            fiscal_key=fiscal_key,
        )
        product = Product.objects.create(
            user=owner,
            product_name='Молоко',
            price=total,
            quantity=Decimal('1.000'),
            amount=total,
        )
        receipt.product.add(product)
        return receipt

    def test_webhook_enqueues_largest_photo_without_blocking(self) -> None:
        update: dict[str, Any] = {
            'message': {
                'chat': {'id': 1001, 'type': 'private'},
                'from': {'id': 1001},
                'caption': 'тинькофф',
                'photo': [
                    {'file_id': 'small', 'file_size': 100},
                    {'file_id': 'large', 'file_size': 5000},
                ],
            },
        }
        with patch(
            'hasta_la_vista_money.notifications.services.'
            'telegram_webhook_service.current_app.send_task',
        ) as mock_send:
            self.webhook_service.handle_update(update)
        mock_send.assert_called_once_with(
            constants.TELEGRAM_PROCESS_RECEIPT_PHOTO_TASK_NAME,
            args=[1001, 'large', 'тинькофф', 5000],
        )

    def test_webhook_enqueues_image_document_and_ignores_pdf(self) -> None:
        img_update: dict[str, Any] = {
            'message': {
                'chat': {'id': 1001, 'type': 'private'},
                'from': {'id': 1001},
                'document': {
                    'file_id': 'doc-img',
                    'mime_type': 'image/png',
                    'file_size': 2048,
                },
            },
        }
        pdf_update: dict[str, Any] = {
            'message': {
                'chat': {'id': 1001, 'type': 'private'},
                'from': {'id': 1001},
                'document': {
                    'file_id': 'doc-pdf',
                    'mime_type': 'application/pdf',
                    'file_size': 2048,
                },
            },
        }
        with patch(
            'hasta_la_vista_money.notifications.services.'
            'telegram_webhook_service.current_app.send_task',
        ) as mock_send:
            self.webhook_service.handle_update(img_update)
            self.webhook_service.handle_update(pdf_update)
        mock_send.assert_called_once_with(
            constants.TELEGRAM_PROCESS_RECEIPT_PHOTO_TASK_NAME,
            args=[1001, 'doc-img', '', 2048],
        )

    def test_webhook_rejects_oversized_photo_before_enqueue(self) -> None:
        update: dict[str, Any] = {
            'message': {
                'chat': {'id': 1001, 'type': 'private'},
                'from': {'id': 1001},
                'photo': [
                    {
                        'file_id': 'huge',
                        'file_size': constants.MAX_RECEIPT_IMAGE_SIZE + 1,
                    },
                ],
            },
        }
        with patch(
            'hasta_la_vista_money.notifications.services.'
            'telegram_webhook_service.current_app.send_task',
        ) as mock_send:
            self.webhook_service.handle_update(update)
        mock_send.assert_not_called()
        self.bot_client.send_message.assert_called_once()
        sent_text = self.bot_client.send_message.call_args.args[1]
        self.assertIn(str(constants.MAX_RECEIPT_IMAGE_SIZE_MB), sent_text)

    def test_process_incoming_photo_uses_caption_account_and_enqueues_log(
        self,
    ) -> None:
        png = _make_png_bytes()
        self.bot_client.get_file.return_value = {
            'file_path': 'photos/../../evil.png',
            'file_size': len(png),
        }
        self.bot_client.download_file.return_value = png

        with patch(
            'hasta_la_vista_money.notifications.services.'
            'telegram_receipt_service.current_app.send_task',
        ) as mock_send:
            self.receipt_service.process_incoming_photo(
                chat_id=1001,
                file_id='f-1',
                caption='тинькофф',
                declared_size=len(png),
            )

        log = ReceiptProcessingLog.objects.get(user=self.user)
        self.assertEqual(log.account, self.tbank)
        self.assertEqual(log.telegram_chat_id, 1001)
        self.assertTrue(log.image_file.name.endswith('.png'))
        self.assertNotIn('evil', log.image_file.name)
        mock_send.assert_called_once_with(
            constants.RECEIPT_PROCESSING_LOG_TASK_NAME,
            args=[log.pk],
            task_id=log.task_id,
        )
        sent_text = self.bot_client.send_message.call_args.args[1]
        self.assertIn('Тинькофф', sent_text)

    def test_process_incoming_photo_uses_default_account_without_caption(
        self,
    ) -> None:
        png = _make_png_bytes()
        self.bot_client.get_file.return_value = {
            'file_path': 'photos/receipt.png',
            'file_size': len(png),
        }
        self.bot_client.download_file.return_value = png

        with patch(
            'hasta_la_vista_money.notifications.services.'
            'telegram_receipt_service.current_app.send_task',
        ):
            self.receipt_service.process_incoming_photo(
                chat_id=1001,
                file_id='f-2',
                caption='',
                declared_size=len(png),
            )

        log = ReceiptProcessingLog.objects.get(user=self.user)
        self.assertEqual(log.account, self.sber)

    def test_process_incoming_photo_rejects_oversized_declared_size(
        self,
    ) -> None:
        self.receipt_service.process_incoming_photo(
            chat_id=1001,
            file_id='f-huge',
            declared_size=constants.MAX_RECEIPT_IMAGE_SIZE + 1,
        )

        self.bot_client.get_file.assert_not_called()
        self.bot_client.download_file.assert_not_called()
        self.bot_client.send_message.assert_called_once()
        sent_text = self.bot_client.send_message.call_args.args[1]
        self.assertIn(str(constants.MAX_RECEIPT_IMAGE_SIZE_MB), sent_text)

    def test_process_incoming_photo_rejects_invalid_image(self) -> None:
        self.bot_client.get_file.return_value = {
            'file_path': 'photos/not_image.png',
            'file_size': 12,
        }
        self.bot_client.download_file.return_value = b'not-an-image'

        with patch(
            'hasta_la_vista_money.notifications.services.'
            'telegram_receipt_service.current_app.send_task',
        ) as mock_send:
            self.receipt_service.process_incoming_photo(
                chat_id=1001,
                file_id='f-bad',
            )

        mock_send.assert_not_called()
        self.assertFalse(
            ReceiptProcessingLog.objects.filter(user=self.user).exists(),
        )
        self.bot_client.send_message.assert_called_once()

    def test_process_incoming_photo_detects_duplicate_image(self) -> None:
        png = _make_png_bytes()
        image_hash = compute_image_hash(ContentFile(png, name='r.png'))
        receipt = self._create_receipt()
        ReceiptImageHash.objects.create(
            user=self.user,
            receipt=receipt,
            image_hash=image_hash,
        )
        self.bot_client.get_file.return_value = {
            'file_path': 'photos/dup.png',
            'file_size': len(png),
        }
        self.bot_client.download_file.return_value = png

        with patch(
            'hasta_la_vista_money.notifications.services.'
            'telegram_receipt_service.current_app.send_task',
        ) as mock_send:
            self.receipt_service.process_incoming_photo(
                chat_id=1001,
                file_id='f-dup',
            )

        mock_send.assert_not_called()
        sent_text = self.bot_client.send_message.call_args.args[1]
        self.assertIn(reverse('receipts:view', args=[receipt.pk]), sent_text)

    def test_notify_completed_sends_card_with_change_account_button(
        self,
    ) -> None:
        receipt = self._create_receipt(total=Decimal('1250.50'))
        log = ReceiptProcessingLog.objects.create(
            user=self.user,
            account=self.sber,
            status=ReceiptProcessingStatus.COMPLETED,
            receipt=receipt,
            telegram_chat_id=1001,
        )

        self.receipt_service.notify_processing_result(log.pk)

        self.bot_client.send_message.assert_called_once()
        args, kwargs = self.bot_client.send_message.call_args
        self.assertEqual(args[0], 1001)
        self.assertIn('Пятёрочка', args[1])
        self.assertIn('Сбербанк', args[1])
        self.assertIn('Позиций: 1', args[1])
        self.assertIn('1 250.50', args[1])
        self.assertIn(reverse('receipts:view', args=[receipt.pk]), args[1])
        markup = kwargs['reply_markup']
        self.assertEqual(
            markup['inline_keyboard'][0][0]['callback_data'],
            f'{constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT_ACC}{receipt.pk}',
        )

    def test_notify_duplicate_includes_existing_receipt_link(self) -> None:
        receipt = self._create_receipt(fiscal_key='fk-dup-1')
        log = ReceiptProcessingLog.objects.create(
            user=self.user,
            account=self.sber,
            status=ReceiptProcessingStatus.DUPLICATE,
            fiscal_key='fk-dup-1',
            is_duplicate=True,
            telegram_chat_id=1001,
        )

        self.receipt_service.notify_processing_result(log.pk)

        sent_text = self.bot_client.send_message.call_args.args[1]
        self.assertIn(reverse('receipts:view', args=[receipt.pk]), sent_text)

    def test_notify_failed_includes_error_and_upload_link(self) -> None:
        log = ReceiptProcessingLog.objects.create(
            user=self.user,
            account=self.sber,
            status=ReceiptProcessingStatus.FAILED,
            error_message='QR-код не распознан',
            telegram_chat_id=1001,
        )

        self.receipt_service.notify_processing_result(log.pk)

        sent_text = self.bot_client.send_message.call_args.args[1]
        self.assertIn('QR-код не распознан', sent_text)
        self.assertIn(reverse('receipts:upload'), sent_text)

    def test_callback_show_accounts_filters_same_currency_and_non_deposit(
        self,
    ) -> None:
        receipt = self._create_receipt()
        update: dict[str, Any] = {
            'callback_query': {
                'id': 'cb-show-acc',
                'from': {'id': 1001},
                'data': (
                    f'{constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT_ACC}'
                    f'{receipt.pk}'
                ),
                'message': {
                    'message_id': 77,
                    'chat': {'id': 1001, 'type': 'private'},
                },
            },
        }

        self.webhook_service.handle_update(update)

        self.bot_client.edit_message_text.assert_called_once()
        markup = self.bot_client.edit_message_text.call_args.kwargs[
            'reply_markup'
        ]
        labels = [row[0]['text'] for row in markup['inline_keyboard']]
        joined = ' '.join(labels)
        self.assertIn('Сбербанк', joined)
        self.assertIn('Тинькофф', joined)
        self.assertNotIn('Долларовый', joined)
        self.assertNotIn('Вклад', joined)

    def test_callback_set_account_updates_balances_and_audit_log(self) -> None:
        receipt = self._create_receipt(total=Decimal('400.00'))
        update: dict[str, Any] = {
            'callback_query': {
                'id': 'cb-set-acc',
                'from': {'id': 1001},
                'data': (
                    f'{constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT_SETACC}'
                    f'{receipt.pk}:{self.tbank.pk}'
                ),
                'message': {
                    'message_id': 88,
                    'chat': {'id': 1001, 'type': 'private'},
                },
            },
        }

        self.webhook_service.handle_update(update)

        receipt.refresh_from_db()
        self.sber.refresh_from_db()
        self.tbank.refresh_from_db()
        self.assertEqual(receipt.account_id, self.tbank.pk)
        self.assertEqual(self.sber.balance, Decimal('5400.00'))
        self.assertEqual(self.tbank.balance, Decimal('2600.00'))
        self.assertTrue(AuditLog.objects.filter(user=self.user).exists())
        self.bot_client.edit_message_text.assert_called_once()

    def test_callback_set_account_rejects_cross_currency(self) -> None:
        receipt = self._create_receipt(total=Decimal('400.00'))
        update: dict[str, Any] = {
            'callback_query': {
                'id': 'cb-cross-cur',
                'from': {'id': 1001},
                'data': (
                    f'{constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT_SETACC}'
                    f'{receipt.pk}:{self.usd_account.pk}'
                ),
                'message': {
                    'message_id': 89,
                    'chat': {'id': 1001, 'type': 'private'},
                },
            },
        }

        self.webhook_service.handle_update(update)

        receipt.refresh_from_db()
        self.assertEqual(receipt.account_id, self.sber.pk)
        self.bot_client.edit_message_text.assert_not_called()
        self.bot_client.answer_callback_query.assert_called_once()

    def test_foreign_chat_cannot_change_another_users_receipt(self) -> None:
        receipt = self._create_receipt(total=Decimal('400.00'))
        other_account = Account.objects.create(
            user=self.other_user,
            name_account='Чужой счёт',
            balance=Decimal('1000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        update: dict[str, Any] = {
            'callback_query': {
                'id': 'cb-idor',
                'from': {'id': 2002},
                'data': (
                    f'{constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT_SETACC}'
                    f'{receipt.pk}:{other_account.pk}'
                ),
                'message': {
                    'message_id': 90,
                    'chat': {'id': 2002, 'type': 'private'},
                },
            },
        }

        self.webhook_service.handle_update(update)

        receipt.refresh_from_db()
        other_account.refresh_from_db()
        self.assertEqual(receipt.account_id, self.sber.pk)
        self.assertEqual(other_account.balance, Decimal('1000.00'))
        self.bot_client.edit_message_text.assert_not_called()

    def test_callback_back_shows_summary(self) -> None:
        receipt = self._create_receipt(total=Decimal('750.00'))
        update: dict[str, Any] = {
            'callback_query': {
                'id': 'cb-back',
                'from': {'id': 1001},
                'data': (
                    f'{constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT_BACK}'
                    f'{receipt.pk}'
                ),
                'message': {
                    'message_id': 91,
                    'chat': {'id': 1001, 'type': 'private'},
                },
            },
        }

        self.webhook_service.handle_update(update)

        self.bot_client.edit_message_text.assert_called_once()
        args, kwargs = self.bot_client.edit_message_text.call_args
        self.assertEqual(args[0], 1001)
        self.assertEqual(args[1], 91)
        self.assertIn('Пятёрочка', args[2])
        self.assertIn('Позиций: 1', args[2])
        markup = kwargs['reply_markup']
        self.assertEqual(
            markup['inline_keyboard'][0][0]['callback_data'],
            f'{constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT_ACC}{receipt.pk}',
        )

    def test_webhook_unlinked_or_inactive_chat_photo_prompts_connect(
        self,
    ) -> None:
        TelegramConnection.objects.create(
            user=User.objects.create_user(
                username='tg-inactive-user',
                password='password',
            ),
            chat_id=3003,
            is_active=False,
        )
        for chat_id in (9999, 3003):
            with self.subTest(chat_id=chat_id):
                self.bot_client.reset_mock()
                update: dict[str, Any] = {
                    'message': {
                        'chat': {'id': chat_id, 'type': 'private'},
                        'from': {'id': chat_id},
                        'photo': [{'file_id': 'f-x', 'file_size': 100}],
                    },
                }
                with patch(
                    'hasta_la_vista_money.notifications.services.'
                    'telegram_webhook_service.current_app.send_task',
                ) as mock_send:
                    self.webhook_service.handle_update(update)
                mock_send.assert_not_called()
                self.bot_client.send_message.assert_called_once()
                sent_text = self.bot_client.send_message.call_args.args[1]
                self.assertIn('подключите Telegram', sent_text)

    def test_resolve_account_for_photo_fallback_chain(self) -> None:
        self.connection.default_account = None
        self.connection.save(update_fields=['default_account'])

        with patch.object(
            self.receipt_service.quick_entry_repository,
            'get_last_used_account_id',
            return_value=self.tbank.pk,
        ):
            resolved = self.receipt_service.resolve_account_for_photo(
                self.user,
                self.connection,
                '',
            )
        self.assertEqual(resolved, self.tbank)

        with patch.object(
            self.receipt_service.quick_entry_repository,
            'get_last_used_account_id',
            return_value=None,
        ):
            resolved = self.receipt_service.resolve_account_for_photo(
                self.user,
                self.connection,
                '',
            )
        self.assertIn(resolved, (self.sber, self.tbank, self.usd_account))

        empty_user = User.objects.create_user(
            username='tg-no-accounts-user',
            password='password',
        )
        empty_conn = TelegramConnection.objects.create(
            user=empty_user,
            chat_id=4004,
            is_active=True,
        )
        self.assertIsNone(
            self.receipt_service.resolve_account_for_photo(
                empty_user,
                empty_conn,
                '',
            ),
        )

    def test_container_resolves_telegram_receipt_and_webhook_services(
        self,
    ) -> None:
        container = ApplicationContainer()
        self.assertIsInstance(
            container.notifications.telegram_receipt_service(),
            TelegramReceiptService,
        )
        self.assertIsInstance(
            container.notifications.telegram_webhook_service(),
            TelegramWebhookService,
        )

    def test_schedule_telegram_receipt_notification_on_commit(self) -> None:
        log_with_chat = ReceiptProcessingLog.objects.create(
            user=self.user,
            account=self.sber,
            status=ReceiptProcessingStatus.COMPLETED,
            telegram_chat_id=1001,
        )
        log_without_chat = ReceiptProcessingLog.objects.create(
            user=self.user,
            account=self.sber,
            status=ReceiptProcessingStatus.COMPLETED,
            telegram_chat_id=None,
        )

        with (
            patch(
                'hasta_la_vista_money.receipts.tasks.current_app.send_task',
            ) as mock_send,
            self.captureOnCommitCallbacks(execute=True),
        ):
            _schedule_telegram_receipt_notification(log_with_chat)
            _schedule_telegram_receipt_notification(log_without_chat)

        mock_send.assert_called_once_with(
            constants.TELEGRAM_NOTIFY_RECEIPT_RESULT_TASK_NAME,
            args=[log_with_chat.pk],
        )

    def test_change_account_unit_cases(self) -> None:
        updater = self.container.receipts.receipt_updater_service()
        receipt = self._create_receipt(total=Decimal('300.00'))

        with patch.object(
            updater.statement_row_links,
            'release_receipt_rows',
        ) as mock_release:
            same = updater.change_account(
                user=self.user,
                receipt=receipt,
                account=self.sber,
            )
            self.assertEqual(same.account_id, self.sber.pk)
            mock_release.assert_not_called()

        with patch.object(
            updater.statement_row_links,
            'release_receipt_rows',
        ) as mock_release:
            changed = updater.change_account(
                user=self.user,
                receipt=receipt,
                account=self.tbank,
            )
            self.assertEqual(changed.account_id, self.tbank.pk)
            mock_release.assert_called_once_with(receipt.pk, self.user.pk)

        other_account = Account.objects.create(
            user=self.other_user,
            name_account='Другой',
            balance=Decimal('1000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        with self.assertRaises(PermissionDenied):
            updater.change_account(
                user=self.other_user,
                receipt=receipt,
                account=other_account,
            )
        with self.assertRaises(PermissionDenied):
            updater.change_account(
                user=self.user,
                receipt=receipt,
                account=other_account,
            )
        with self.assertRaises(ValidationError) as ctx:
            updater.change_account(
                user=self.user,
                receipt=receipt,
                account=self.usd_account,
            )
        self.assertIn('другой валюте', str(ctx.exception))
        receipt.refresh_from_db()
        self.assertEqual(receipt.account_id, self.tbank.pk)
        with self.assertRaises(ValidationError) as ctx:
            updater.change_account(
                user=self.user,
                receipt=receipt,
                account=self.deposit,
            )
        self.assertIn('депозитный', str(ctx.exception))

    def test_handle_set_account_rejects_foreign_receipt_or_account(
        self,
    ) -> None:
        own_receipt = self._create_receipt(total=Decimal('200.00'))
        other_account = Account.objects.create(
            user=self.other_user,
            name_account='Чужой банк',
            balance=Decimal('1000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        other_receipt = self._create_receipt(
            user=self.other_user,
            account=other_account,
            total=Decimal('200.00'),
            fiscal_key='fk-other-1',
        )

        with patch.object(
            self.receipt_service.receipt_updater_service,
            'change_account',
        ) as mock_change:
            foreign_receipt_resp = self.receipt_service.handle_set_account(
                self.user,
                other_receipt.pk,
                self.tbank.pk,
            )
            foreign_account_resp = self.receipt_service.handle_set_account(
                self.user,
                own_receipt.pk,
                other_account.pk,
            )

        mock_change.assert_not_called()
        self.assertEqual(
            foreign_receipt_resp.callback_answer,
            'Чек не найден.',
        )
        self.assertEqual(
            foreign_account_resp.callback_answer,
            'Счёт не найден.',
        )
        self.assertFalse(foreign_receipt_resp.edit_message)
        self.assertFalse(foreign_account_resp.edit_message)

    def test_notify_processing_result_skips_unlinked_or_rebound_chat(
        self,
    ) -> None:
        chat_id = 1001
        receipt = self._create_receipt(total=Decimal('120.00'))
        log = ReceiptProcessingLog.objects.create(
            user=self.user,
            account=self.sber,
            status=ReceiptProcessingStatus.COMPLETED,
            receipt=receipt,
            telegram_chat_id=chat_id,
        )
        TelegramConnection.objects.filter(user=self.user).update(
            is_active=False,
        )
        self.receipt_service.notify_processing_result(log.pk)
        self.bot_client.send_message.assert_not_called()

        TelegramConnection.objects.filter(user=self.user).update(
            is_active=True,
            chat_id=chat_id + 1,
        )
        self.receipt_service.notify_processing_result(log.pk)
        self.bot_client.send_message.assert_not_called()

    @override_settings(BASE_URL='javascript:alert(1)')
    def test_receipt_card_omits_anchor_for_invalid_base_url(self) -> None:
        receipt = self._create_receipt(total=Decimal('120.00'))
        text = _receipt_card_text(receipt, item_count=1)
        self.assertNotIn('<a href=', text)

    def test_validate_receipt_image_handles_decompression_bomb(self) -> None:
        with patch(
            'hasta_la_vista_money.notifications.services.'
            'telegram_receipt_service.Image.open',
            side_effect=Image.DecompressionBombError('too big'),
        ):
            self.assertIsNone(_validate_receipt_image(b'fake'))

    def test_safe_send_deactivates_personal_connection_on_permanent_block(
        self,
    ) -> None:
        self.bot_client.send_message.side_effect = TelegramBotAPIError(
            'Forbidden: bot was blocked by the user',
            status_code=403,
            is_permanent_blocked=True,
        )
        self.receipt_service._safe_send(1001, 'hi')
        conn = TelegramConnection.objects.get(user=self.user)
        self.assertFalse(conn.is_active)

    def test_cleanup_stale_receipt_processing_logs_schedules_telegram_notify(
        self,
    ) -> None:
        stale_log = ReceiptProcessingLog.objects.create(
            user=self.user,
            account=self.sber,
            status=ReceiptProcessingStatus.PROCESSING,
            processing_started_at=timezone.now() - timedelta(hours=2),
            telegram_chat_id=1001,
        )
        with (
            patch(
                'hasta_la_vista_money.receipts.tasks.'
                '_schedule_telegram_receipt_notification',
            ) as mock_schedule,
        ):
            result = cleanup_stale_receipt_processing_logs()
        self.assertEqual(result['recovered'], 1)
        mock_schedule.assert_called_once()
        self.assertEqual(mock_schedule.call_args.args[0].pk, stale_log.pk)

    def test_handle_set_account_remembers_last_receipt_account(self) -> None:
        receipt = self._create_receipt(
            account=self.sber,
            total=Decimal('400.00'),
        )
        self.receipt_service.handle_set_account(
            self.user,
            receipt.pk,
            self.tbank.pk,
        )
        self.connection.refresh_from_db()
        self.assertEqual(self.connection.last_receipt_account_id, self.tbank.pk)

        resolved = self.receipt_service.resolve_account_for_photo(
            self.user,
            self.connection,
            '',
        )
        self.assertEqual(resolved, self.tbank)

    def test_caption_match_remembers_last_receipt_account(self) -> None:
        resolved_first = self.receipt_service.resolve_account_for_photo(
            self.user,
            self.connection,
            'тинькофф',
        )
        self.assertEqual(resolved_first, self.tbank)
        self.connection.refresh_from_db()
        self.assertEqual(self.connection.last_receipt_account_id, self.tbank.pk)

        resolved_next = self.receipt_service.resolve_account_for_photo(
            self.user,
            self.connection,
            '',
        )
        self.assertEqual(resolved_next, self.tbank)

    def test_resolve_account_falls_back_when_last_receipt_account_archived(
        self,
    ) -> None:
        self.connection.last_receipt_account = self.tbank
        self.connection.default_account = self.sber
        self.connection.save(
            update_fields=['last_receipt_account', 'default_account'],
        )
        Account.objects.filter(pk=self.tbank.pk).update(
            archived_at=timezone.now(),
        )

        resolved = self.receipt_service.resolve_account_for_photo(
            self.user,
            self.connection,
            '',
        )
        self.assertEqual(resolved, self.sber)

        self.connection.default_account = None
        self.connection.save(update_fields=['default_account'])
        with patch.object(
            self.receipt_service.quick_entry_repository,
            'get_last_used_account_id',
            return_value=self.usd_account.pk,
        ):
            resolved = self.receipt_service.resolve_account_for_photo(
                self.user,
                self.connection,
                '',
            )
        self.assertEqual(resolved, self.usd_account)

        with patch.object(
            self.receipt_service.quick_entry_repository,
            'get_last_used_account_id',
            return_value=None,
        ):
            resolved = self.receipt_service.resolve_account_for_photo(
                self.user,
                self.connection,
                '',
            )
        self.assertIn(resolved, (self.sber, self.usd_account))
