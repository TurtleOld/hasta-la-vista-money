from datetime import timedelta
from decimal import Decimal
from typing import ClassVar
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account, Bank
from hasta_la_vista_money.notifications.models import (
    NotificationPreference,
    TelegramConnection,
)
from hasta_la_vista_money.notifications.services.telegram_quick_entry_parser import (  # noqa: E501
    match_account_in_text,
    parse_quick_entry_text,
)
from hasta_la_vista_money.system.models import AuditLog
from hasta_la_vista_money.transactions.models import (
    Category,
    SystemCategoryKind,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import MerchantCategory, User
from hasta_la_vista_money.users.services.merchant_key import merchant_key


class TelegramQuickEntryParserTest(TestCase):
    def test_parses_supported_formats(self) -> None:
        cases = [
            ('кофе 350', Decimal('350.00'), TransactionType.EXPENSE, 'кофе'),
            ('350 кофе', Decimal('350.00'), TransactionType.EXPENSE, 'кофе'),
            (
                '+85000 зарплата',
                Decimal('85000.00'),
                TransactionType.INCOME,
                'зарплата',
            ),
            (
                '-1200 такси',
                Decimal('1200.00'),
                TransactionType.EXPENSE,
                'такси',
            ),
            (
                '1 500,50 такси',
                Decimal('1500.50'),
                TransactionType.EXPENSE,
                'такси',
            ),
            (
                'продукты пятёрочка 2 450,50',
                Decimal('2450.50'),
                TransactionType.EXPENSE,
                'продукты пятёрочка',
            ),
            (
                '2400 продукты сбер',
                Decimal('2400.00'),
                TransactionType.EXPENSE,
                'продукты сбер',
            ),
            (
                'кофе\xa01\xa0250.75',
                Decimal('1250.75'),
                TransactionType.EXPENSE,
                'кофе',
            ),
        ]
        for raw, exp_amount, exp_type, exp_text in cases:
            with self.subTest(raw=raw):
                parsed = parse_quick_entry_text(raw)
                if parsed is None:
                    self.fail(f'Expected {raw!r} to parse')
                self.assertEqual(parsed.amount, exp_amount)
                self.assertEqual(parsed.type_value, exp_type)
                self.assertEqual(parsed.text, exp_text)

    def test_rejects_invalid_inputs(self) -> None:
        for raw in ('', '   ', 'привет', '350', 'кофе 0', 'кофе -0'):
            with self.subTest(raw=raw):
                self.assertIsNone(parse_quick_entry_text(raw))

    def test_match_account_in_text(self) -> None:
        user = User.objects.create_user(
            username='parser-user',
            password='password',
        )
        sber = Account.objects.create(
            user=user,
            name_account='Сбербанк',
            balance=Decimal('1000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        tbank = Account.objects.create(
            user=user,
            name_account='Тинькофф',
            balance=Decimal('2000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        matched, desc = match_account_in_text('продукты сбер', [sber, tbank])
        self.assertEqual(matched, sber)
        self.assertEqual(desc, 'продукты')

        matched2, desc2 = match_account_in_text(
            'сбербанк кофе',
            [sber, tbank],
        )
        self.assertEqual(matched2, sber)
        self.assertEqual(desc2, 'кофе')

        matched3, desc3 = match_account_in_text('просто кофе', [sber, tbank])
        self.assertIsNone(matched3)
        self.assertEqual(desc3, 'просто кофе')


class TelegramQuickEntryIntegrationTest(TestCase):
    user: ClassVar[User]
    other_user: ClassVar[User]
    deposit: ClassVar[Account]
    other_account: ClassVar[Account]
    cat_coffee: ClassVar[Category]
    cat_groceries: ClassVar[Category]
    cat_taxi: ClassVar[Category]
    cat_salary: ClassVar[Category]
    chat_id: ClassVar[int]
    other_chat_id: ClassVar[int]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='qe-user',
            password='password',
        )
        cls.other_user = User.objects.create_user(
            username='qe-other',
            password='password',
        )
        NotificationPreference.objects.create(user=cls.user)
        bank = Bank.objects.create(name='Test Bank')
        cls.deposit = Account.objects.create_deposit(
            user=cls.user,
            name_account='Вклад',
            balance=Decimal('50000.00'),
            currency='RUB',
            bank=bank,
        )
        cls.other_account = Account.objects.create(
            user=cls.other_user,
            name_account='Чужой счёт',
            balance=Decimal('1000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        cls.cat_coffee = Category.objects.create(
            user=cls.user,
            name='Кофе',
            type=TransactionType.EXPENSE,
        )
        cls.cat_groceries = Category.objects.create(
            user=cls.user,
            name='Продукты',
            type=TransactionType.EXPENSE,
        )
        cls.cat_taxi = Category.objects.create(
            user=cls.user,
            name='Такси',
            type=TransactionType.EXPENSE,
        )
        cls.cat_salary = Category.objects.create(
            user=cls.user,
            name='Зарплата',
            type=TransactionType.INCOME,
        )
        Category.objects.get_or_create(
            user=cls.user,
            type=TransactionType.EXPENSE,
            system_kind=SystemCategoryKind.BALANCE_ADJUSTMENT,
            defaults={'name': 'Корректировка'},
        )
        cls.chat_id = 111222
        cls.other_chat_id = 333444
        TelegramConnection.objects.create(
            user=cls.other_user,
            chat_id=cls.other_chat_id,
            telegram_username='qeother',
            is_active=True,
            connected_at=timezone.now(),
        )

    def setUp(self) -> None:
        cache.clear()
        self.sber = Account.objects.create(
            user=self.user,
            name_account='Сбербанк',
            balance=Decimal('10000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        self.cash = Account.objects.create(
            user=self.user,
            name_account='Наличные',
            balance=Decimal('5000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_CASH,
        )
        self.connection = TelegramConnection.objects.create(
            user=self.user,
            chat_id=self.chat_id,
            telegram_username='qeuser',
            is_active=True,
            connected_at=timezone.now(),
            default_account=self.sber,
        )
        self.bot_client = MagicMock()
        container = ApplicationContainer()
        self.webhook_service = container.notifications.telegram_webhook_service(
            bot_client=self.bot_client,
        )

    def _send_message(self, text: str, *, chat_id: int | None = None) -> None:
        cid = self.chat_id if chat_id is None else chat_id
        self.webhook_service.handle_update(
            {
                'message': {
                    'chat': {'id': cid, 'type': 'private'},
                    'from': {'id': cid, 'username': 'qeuser'},
                    'text': text,
                },
            },
        )

    def _send_callback(
        self,
        data: str,
        *,
        callback_id: str = 'cb-1',
        chat_id: int | None = None,
        message_id: int = 10,
    ) -> None:
        cid = self.chat_id if chat_id is None else chat_id
        self.webhook_service.handle_update(
            {
                'callback_query': {
                    'id': callback_id,
                    'from': {'id': cid},
                    'data': data,
                    'message': {
                        'chat': {'id': cid, 'type': 'private'},
                        'message_id': message_id,
                    },
                },
            },
        )

    def test_exact_category_creates_transaction_and_updates_balance(
        self,
    ) -> None:
        self._send_message('кофе 350')
        tx = Transaction.objects.filter(user=self.user).first()
        if tx is None:
            self.fail('Expected transaction to be created')
        self.assertEqual(tx.amount, Decimal('350.00'))
        self.assertEqual(tx.type, TransactionType.EXPENSE)
        self.assertEqual(tx.category, self.cat_coffee)
        self.assertEqual(tx.account, self.sber)
        self.assertEqual(tx.description, 'кофе')
        self.sber.refresh_from_db()
        self.assertEqual(self.sber.balance, Decimal('9650.00'))
        self.assertTrue(
            AuditLog.objects.filter(
                user=self.user,
                object_pk=str(tx.pk),
            ).exists(),
        )
        self.bot_client.send_message.assert_called_once()

    def test_add_command_and_income_with_account_override(self) -> None:
        self._send_message('/add +85000 зарплата наличные')
        tx = Transaction.objects.filter(user=self.user).first()
        if tx is None:
            self.fail('Expected income transaction to be created')
        self.assertEqual(tx.type, TransactionType.INCOME)
        self.assertEqual(tx.amount, Decimal('85000.00'))
        self.assertEqual(tx.category, self.cat_salary)
        self.assertEqual(tx.account, self.cash)
        self.cash.refresh_from_db()
        self.assertEqual(self.cash.balance, Decimal('90000.00'))

    def test_merchant_rule_category_match(self) -> None:
        key = merchant_key('пятёрочка')
        MerchantCategory.objects.create(
            user=self.user,
            merchant_key=key,
            transaction_type=TransactionType.EXPENSE,
            category=self.cat_groceries,
            mode=MerchantCategory.Mode.REMEMBER,
        )
        self._send_message('пятёрочка 2 450,50')
        tx = Transaction.objects.filter(user=self.user).first()
        if tx is None:
            self.fail('Expected transaction via merchant rule')
        self.assertEqual(tx.category, self.cat_groceries)
        self.assertEqual(tx.amount, Decimal('2450.50'))

    def test_trigram_similarity_category_match(self) -> None:
        self._send_message('таксии 500')
        tx = Transaction.objects.filter(user=self.user).first()
        if tx is None:
            self.fail('Expected transaction via pg_trgm similarity')
        self.assertEqual(tx.category, self.cat_taxi)
        self.assertEqual(tx.amount, Decimal('500.00'))

    def test_unknown_category_creates_draft_and_selects_via_callback(
        self,
    ) -> None:
        self._send_message('непонятная покупка 420')
        self.assertEqual(Transaction.objects.filter(user=self.user).count(), 0)
        args, kwargs = self.bot_client.send_message.call_args
        del args
        keyboard = kwargs['reply_markup']['inline_keyboard']
        cat_button_data = keyboard[0][0]['callback_data']
        self.assertTrue(
            cat_button_data.startswith(
                constants.TELEGRAM_CALLBACK_PREFIX_TX_DCAT,
            ),
        )
        self._send_callback(
            cat_button_data,
            callback_id='cb-draft-other',
            chat_id=self.other_chat_id,
        )
        self.assertEqual(Transaction.objects.filter(user=self.user).count(), 0)

        self._send_callback(cat_button_data, callback_id='cb-draft-ok')
        tx = Transaction.objects.filter(user=self.user).first()
        if tx is None:
            self.fail('Expected transaction after draft category selection')
        self.assertEqual(tx.amount, Decimal('420.00'))

    def test_edit_category_account_and_delete_callbacks(self) -> None:
        self._send_message('кофе 350')
        tx = Transaction.objects.get(user=self.user)

        self._send_callback(
            f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_SETCAT}'
            f'{tx.pk}:{self.cat_taxi.pk}',
            callback_id='cb-setcat',
        )
        tx.refresh_from_db()
        self.assertEqual(tx.category, self.cat_taxi)

        self._send_callback(
            f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_SETACC}'
            f'{tx.pk}:{self.cash.pk}',
            callback_id='cb-setacc',
        )
        tx.refresh_from_db()
        self.assertEqual(tx.account, self.cash)
        self.sber.refresh_from_db()
        self.cash.refresh_from_db()
        self.assertEqual(self.sber.balance, Decimal('10000.00'))
        self.assertEqual(self.cash.balance, Decimal('4650.00'))

        self._send_callback(
            f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_DEL}{tx.pk}',
            callback_id='cb-del-other',
            chat_id=self.other_chat_id,
        )
        self.assertTrue(Transaction.objects.filter(pk=tx.pk).exists())

        self._send_callback(
            f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_DEL}{tx.pk}',
            callback_id='cb-del-owner',
        )
        self.assertFalse(Transaction.objects.filter(pk=tx.pk).exists())
        self.cash.refresh_from_db()
        self.assertEqual(self.cash.balance, Decimal('5000.00'))

    def test_rejects_expired_and_malformed_callbacks(self) -> None:
        old_tx = Transaction.objects.create(
            user=self.user,
            account=self.sber,
            category=self.cat_coffee,
            amount=Decimal('100.00'),
            type=TransactionType.EXPENSE,
            date=timezone.now() - timedelta(hours=30),
        )
        Transaction.objects.filter(pk=old_tx.pk).update(
            created_at=timezone.now() - timedelta(hours=30),
        )
        self._send_callback(
            f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_DEL}{old_tx.pk}',
            callback_id='cb-old',
        )
        self.assertTrue(Transaction.objects.filter(pk=old_tx.pk).exists())

        self._send_callback(
            f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_DEL}²',
            callback_id='cb-nonascii',
        )
        self.bot_client.answer_callback_query.assert_called()

    def test_invalid_message_returns_hint(self) -> None:
        self._send_message('просто текст без суммы')
        self.assertEqual(Transaction.objects.filter(user=self.user).count(), 0)
        args, _kwargs = self.bot_client.send_message.call_args
        self.assertIn('Не удалось распознать', args[1])

    def test_profile_default_account_view(self) -> None:
        self.client.force_login(self.user)
        url = reverse('notifications:telegram_default_account')

        resp = self.client.post(url, {'default_account': self.cash.pk})
        self.assertEqual(resp.status_code, 302)
        self.connection.refresh_from_db()
        self.assertEqual(self.connection.default_account, self.cash)

        resp_clear = self.client.post(url, {'default_account': ''})
        self.assertEqual(resp_clear.status_code, 302)
        self.connection.refresh_from_db()
        self.assertIsNone(self.connection.default_account)

        resp_foreign = self.client.post(
            url,
            {'default_account': self.other_account.pk},
        )
        self.assertEqual(resp_foreign.status_code, 200)
        self.connection.refresh_from_db()
        self.assertIsNone(self.connection.default_account)

        resp_deposit = self.client.post(
            url,
            {'default_account': self.deposit.pk},
        )
        self.assertEqual(resp_deposit.status_code, 200)
        self.connection.refresh_from_db()
        self.assertIsNone(self.connection.default_account)

    def test_archived_default_account_falls_back_to_last_used_then_first(
        self,
    ) -> None:
        self.sber.archived_at = timezone.now()
        self.sber.save(update_fields=['archived_at'])
        second_cash = Account.objects.create(
            user=self.user,
            name_account='Альфа',
            balance=Decimal('3000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        Transaction.objects.create(
            user=self.user,
            account=self.cash,
            category=self.cat_coffee,
            amount=Decimal('100.00'),
            type=TransactionType.EXPENSE,
            date=timezone.now(),
        )
        self._send_message('кофе 200')
        tx = Transaction.objects.filter(
            user=self.user,
            amount=Decimal('200.00'),
        ).first()
        if tx is None:
            self.fail('Expected fallback transaction to be created')
        self.assertEqual(tx.account, self.cash)

        Transaction.objects.filter(user=self.user).delete()
        self._send_message('кофе 250')
        tx2 = Transaction.objects.filter(user=self.user).first()
        if tx2 is None:
            self.fail('Expected first-active fallback transaction')
        self.assertEqual(tx2.account, second_cash)

    def test_income_on_credit_card_is_rejected(self) -> None:
        credit = Account.objects.create(
            user=self.user,
            name_account='Кредитка',
            balance=Decimal('10000.00'),
            limit_credit=Decimal('10000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
        )
        self._send_message('+5000 зарплата кредитка')
        self.assertFalse(
            Transaction.objects.filter(user=self.user, account=credit).exists(),
        )
        args, _kwargs = self.bot_client.send_message.call_args
        self.assertIn(str(constants.CREDIT_CARD_INCOME_BAN), args[1])

    def test_cross_currency_account_change_is_rejected(self) -> None:
        usd_account = Account.objects.create(
            user=self.user,
            name_account='USD Card',
            balance=Decimal('500.00'),
            currency='USD',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        self._send_message('кофе 350')
        tx = Transaction.objects.get(user=self.user)
        self._send_callback(
            f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_SETACC}'
            f'{tx.pk}:{usd_account.pk}',
            callback_id='cb-cross-cur',
        )
        tx.refresh_from_db()
        self.assertEqual(tx.account, self.sber)
        usd_account.refresh_from_db()
        self.assertEqual(usd_account.balance, Decimal('500.00'))

    def test_draft_double_selection_creates_single_transaction(self) -> None:
        self._send_message('непонятная покупка 420')
        args, kwargs = self.bot_client.send_message.call_args
        del args
        cat_data = kwargs['reply_markup']['inline_keyboard'][0][0][
            'callback_data'
        ]
        self._send_callback(cat_data, callback_id='cb-draft-1')
        self._send_callback(cat_data, callback_id='cb-draft-2')
        self.assertEqual(Transaction.objects.filter(user=self.user).count(), 1)

    def test_rejects_amount_exceeding_max_digits(self) -> None:
        self.assertIsNone(parse_quick_entry_text('99999999999999999999 кофе'))
        self._send_message('99999999999999999999 кофе')
        self.assertEqual(Transaction.objects.filter(user=self.user).count(), 0)
        args, _kwargs = self.bot_client.send_message.call_args
        self.assertIn('Не удалось распознать', args[1])

    def test_draft_cancel_ownership_and_subsequent_dcat(self) -> None:
        self._send_message('непонятная покупка 420')
        _args, kwargs = self.bot_client.send_message.call_args
        keyboard = kwargs['reply_markup']['inline_keyboard']
        cat_data = keyboard[0][0]['callback_data']
        cancel_data = keyboard[-1][0]['callback_data']
        self.assertTrue(
            cancel_data.startswith(
                constants.TELEGRAM_CALLBACK_PREFIX_TX_DCANCEL,
            ),
        )

        self._send_callback(
            cancel_data,
            callback_id='cb-cancel-other',
            chat_id=self.other_chat_id,
        )
        token = cancel_data.removeprefix(
            constants.TELEGRAM_CALLBACK_PREFIX_TX_DCANCEL,
        )
        self.assertIsNotNone(
            cache.get(f'{constants.TELEGRAM_DRAFT_CACHE_PREFIX}{token}'),
        )

        self._send_callback(cancel_data, callback_id='cb-cancel-owner')
        self.assertIsNone(
            cache.get(f'{constants.TELEGRAM_DRAFT_CACHE_PREFIX}{token}'),
        )

        self._send_callback(cat_data, callback_id='cb-dcat-after-cancel')
        self.assertEqual(Transaction.objects.filter(user=self.user).count(), 0)

    def test_interactive_pickers_cat_acc_back(self) -> None:
        Account.objects.create(
            user=self.user,
            name_account='USD Card',
            balance=Decimal('500.00'),
            currency='USD',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        Account.objects.create(
            user=self.user,
            name_account='Кредитка',
            balance=Decimal('10000.00'),
            limit_credit=Decimal('10000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
        )
        self._send_message('+5000 зарплата наличные')
        tx = Transaction.objects.get(user=self.user)

        self._send_callback(
            f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_CAT}{tx.pk}',
            callback_id='cb-show-cat',
        )
        _args, kwargs = self.bot_client.edit_message_text.call_args
        cat_labels = [
            row[0]['text'] for row in kwargs['reply_markup']['inline_keyboard']
        ]
        self.assertIn(f'✓ {self.cat_salary.name}', cat_labels)

        self._send_callback(
            f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_ACC}{tx.pk}',
            callback_id='cb-show-acc',
        )
        _args, kwargs = self.bot_client.edit_message_text.call_args
        acc_labels = [
            row[0]['text'] for row in kwargs['reply_markup']['inline_keyboard']
        ]
        self.assertIn(f'✓ {self.cash.name_account} (RUB)', acc_labels)
        self.assertFalse(any('USD Card' in label for label in acc_labels))
        self.assertFalse(any('Кредитка' in label for label in acc_labels))

        self._send_callback(
            f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_BACK}{tx.pk}',
            callback_id='cb-back',
        )
        _args, kwargs = self.bot_client.edit_message_text.call_args
        back_data = [
            btn['callback_data']
            for row in kwargs['reply_markup']['inline_keyboard']
            for btn in row
        ]
        self.assertIn(
            f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_CAT}{tx.pk}',
            back_data,
        )
        self.assertIn(
            f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_ACC}{tx.pk}',
            back_data,
        )

    def test_unlinked_and_inactive_chat_id_prompt_to_connect(self) -> None:
        self._send_message('кофе 350', chat_id=999888)
        self.assertEqual(Transaction.objects.filter(user=self.user).count(), 0)
        args, _kwargs = self.bot_client.send_message.call_args
        self.assertIn('подключите Telegram', args[1])

        self.connection.is_active = False
        self.connection.save(update_fields=['is_active'])
        self._send_message('кофе 350')
        self.assertEqual(Transaction.objects.filter(user=self.user).count(), 0)
        args, _kwargs = self.bot_client.send_message.call_args
        self.assertIn('подключите Telegram', args[1])

    def test_ambiguous_account_prefix_returns_none(self) -> None:
        sber_main = Account.objects.create(
            user=self.user,
            name_account='Сбербанк основной',
            balance=Decimal('1000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        sber_reserve = Account.objects.create(
            user=self.user,
            name_account='Сбербанк резерв',
            balance=Decimal('2000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        matched, desc = match_account_in_text(
            'продукты сбер',
            [sber_main, sber_reserve],
        )
        self.assertIsNone(matched)
        self.assertEqual(desc, 'продукты сбер')

    def test_trigram_similarity_without_sufficient_lead_creates_draft(
        self,
    ) -> None:
        Category.objects.create(
            user=self.user,
            name='Кафетерий',
            type=TransactionType.EXPENSE,
        )
        Category.objects.create(
            user=self.user,
            name='Кафетерии',
            type=TransactionType.EXPENSE,
        )
        self._send_message('кафетери 500')
        self.assertEqual(Transaction.objects.filter(user=self.user).count(), 0)
        _args, kwargs = self.bot_client.send_message.call_args
        first_cb = kwargs['reply_markup']['inline_keyboard'][0][0][
            'callback_data'
        ]
        self.assertTrue(
            first_cb.startswith(constants.TELEGRAM_CALLBACK_PREFIX_TX_DCAT),
        )

    def test_tx_handlers_handle_does_not_exist(self) -> None:
        cat = self.cat_coffee
        tx = Transaction.objects.create(
            user=self.user,
            account=self.sber,
            category=cat,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=timezone.now(),
        )
        service = self.webhook_service.quick_entry_service
        if service is None:
            self.fail('quick_entry_service must be configured')
        with patch.object(
            service.transaction_service,
            'update_transaction',
            side_effect=Transaction.DoesNotExist,
        ):
            cat_resp = service.handle_set_category(self.user, tx.pk, cat.pk)
            acc_resp = service.handle_set_account(
                self.user,
                tx.pk,
                self.sber.pk,
            )
        with patch.object(
            service.transaction_service,
            'delete_transaction',
            side_effect=Transaction.DoesNotExist,
        ):
            del_resp = service.handle_delete_transaction(self.user, tx.pk)
        for resp in (cat_resp, acc_resp, del_resp):
            self.assertEqual(resp.callback_answer, 'Операция не найдена.')
