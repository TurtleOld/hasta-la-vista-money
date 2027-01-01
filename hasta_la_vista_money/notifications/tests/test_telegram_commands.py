from datetime import timedelta
from decimal import Decimal
from typing import ClassVar
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.finance_account.models import Account, Bank
from hasta_la_vista_money.notifications.models import (
    NotificationPreference,
    TelegramConnection,
)
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotClient,
)
from hasta_la_vista_money.notifications.services.telegram_webhook_admin_service import (  # noqa: E501
    TelegramWebhookAdminService,
)
from hasta_la_vista_money.recurring.models import (
    FrequencyUnit,
    PlannedOperation,
    PlannedOperationStatus,
    RecurringOperation,
    RecurringOperationStatus,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership, User


class TelegramCommandsTestCase(TestCase):
    user: ClassVar[User]
    chat_id: ClassVar[int]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='tg-cmd-user',
            password='password',
        )
        NotificationPreference.objects.create(
            user=cls.user,
            hide_amounts_external=True,
        )
        cls.chat_id = 123456
        TelegramConnection.objects.create(
            user=cls.user,
            chat_id=cls.chat_id,
            telegram_username='tgcmduser',
            is_active=True,
            connected_at=timezone.now(),
        )

    def setUp(self) -> None:
        self.bot_client = MagicMock()
        container = ApplicationContainer()
        self.webhook_service = container.notifications.telegram_webhook_service(
            bot_client=self.bot_client,
        )

    def _send_command(self, text: str, *, chat_id: int | None = None) -> None:
        cid = self.chat_id if chat_id is None else chat_id
        self.webhook_service.handle_update(
            {
                'message': {
                    'chat': {'id': cid, 'type': 'private'},
                    'from': {'id': cid, 'username': 'tgcmduser'},
                    'text': text,
                },
            },
        )

    def _send_callback(
        self,
        data: str,
        *,
        chat_id: int | None = None,
        from_id: int | None = None,
        message_id: int = 42,
    ) -> None:
        cid = self.chat_id if chat_id is None else chat_id
        fid = cid if from_id is None else from_id
        self.webhook_service.handle_update(
            {
                'callback_query': {
                    'id': 'cbq-1',
                    'from': {'id': fid},
                    'data': data,
                    'message': {
                        'chat': {'id': cid, 'type': 'private'},
                        'message_id': message_id,
                    },
                },
            },
        )

    def test_unlinked_chat_gets_polite_prompt(self) -> None:
        self._send_command('/balance', chat_id=999999)
        self.bot_client.send_message.assert_called_once()
        text = self.bot_client.send_message.call_args.args[1]
        self.assertIn('подключите Telegram', text)

    def test_help_command(self) -> None:
        self._send_command('/help')
        self.bot_client.send_message.assert_called_once()
        text = self.bot_client.send_message.call_args.args[1]
        self.assertIn('/balance', text)
        self.assertIn('/upcoming', text)
        self.assertIn('/budget', text)
        self.assertIn('/month', text)
        self.assertIn('кофе 350', text)

    def test_balance_multicurrency_html_escape_and_hide_amounts_ignored(
        self,
    ) -> None:
        Account.objects.create(
            user=self.user,
            name_account='<script>Card</script>',
            balance=Decimal('1000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT,
        )
        Account.objects.create(
            user=self.user,
            name_account='USD Cash',
            balance=Decimal('50.00'),
            currency='USD',
            type_account=constants.ACCOUNT_TYPE_CASH,
        )
        self._send_command('/balance')
        self.bot_client.send_message.assert_called_once()
        text = self.bot_client.send_message.call_args.args[1]
        self.assertIn('&lt;script&gt;Card&lt;/script&gt;', text)
        self.assertNotIn('<script>Card</script>', text)
        self.assertIn('1 000.00 RUB', text)
        self.assertIn('50.00 USD', text)
        self.assertIsNone(
            self.bot_client.send_message.call_args.kwargs.get('reply_markup'),
        )

    def test_family_scope_argument_and_toggle_both_ways(self) -> None:
        partner = User.objects.create_user(
            username='tg-cmd-partner',
            password='password',
        )
        group = Group.objects.create(name='TG Family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(
            group=group,
            user=partner,
            role=FamilyGroupMembership.Role.VIEWER,
        )
        Account.objects.create(
            user=self.user,
            name_account='My RUB',
            balance=Decimal('1000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT,
        )
        Account.objects.create(
            user=partner,
            name_account='Partner RUB',
            balance=Decimal('2500.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT,
        )

        self._send_command('/balance family')
        initial_text = self.bot_client.send_message.call_args.args[1]
        initial_markup = self.bot_client.send_message.call_args.kwargs[
            'reply_markup'
        ]
        self.assertIn('Partner RUB', initial_text)
        self.assertIn('3 500.00 RUB', initial_text)

        to_my_data = initial_markup['inline_keyboard'][0][0]['callback_data']
        self._send_callback(to_my_data, message_id=42)
        self.assertEqual(
            self.bot_client.edit_message_text.call_args.args[:2],
            (self.chat_id, 42),
        )
        my_text = self.bot_client.edit_message_text.call_args.args[2]
        my_markup = self.bot_client.edit_message_text.call_args.kwargs[
            'reply_markup'
        ]
        self.assertNotIn('Partner RUB', my_text)
        self.assertIn('1 000.00 RUB', my_text)

        to_family_data = my_markup['inline_keyboard'][0][0]['callback_data']
        self.bot_client.edit_message_text.reset_mock()
        self._send_callback(to_family_data, message_id=42)
        self.assertEqual(
            self.bot_client.edit_message_text.call_args.args[:2],
            (self.chat_id, 42),
        )
        family_text = self.bot_client.edit_message_text.call_args.args[2]
        self.assertIn('Partner RUB', family_text)
        self.assertIn('3 500.00 RUB', family_text)

    def test_scope_callback_rejected_without_family_or_foreign_sender(
        self,
    ) -> None:
        self._send_callback(
            f'{constants.TELEGRAM_CALLBACK_PREFIX_SCOPE}balance:family',
        )
        self.bot_client.edit_message_text.assert_not_called()
        self.bot_client.answer_callback_query.assert_called_once()

        self.bot_client.answer_callback_query.reset_mock()
        self._send_callback(
            f'{constants.TELEGRAM_CALLBACK_PREFIX_SCOPE}balance:my',
            from_id=777777,
        )
        self.bot_client.edit_message_text.assert_not_called()

    def test_budget_command_current_month_only(self) -> None:
        acc = Account.objects.create(
            user=self.user,
            name_account='Main RUB',
            balance=Decimal('5000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT,
        )
        cat = Category.objects.create(
            user=self.user,
            name='<b>Food</b>',
            type=TransactionType.EXPENSE,
        )
        current_month = timezone.localdate().replace(day=1)
        prev_month = (current_month - timedelta(days=1)).replace(day=1)
        Budget.objects.create(
            user=self.user,
            category=cat,
            period=current_month,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
            alert_threshold=80,
        )
        Budget.objects.create(
            user=self.user,
            category=None,
            period=prev_month,
            currency='USD',
            amount_limit=Decimal('500.00'),
        )
        Transaction.objects.create(
            user=self.user,
            account=acc,
            category=cat,
            type=TransactionType.EXPENSE,
            amount=Decimal('900.00'),
            date=timezone.now(),
        )
        self._send_command('/budget')
        self.bot_client.send_message.assert_called_once()
        text = self.bot_client.send_message.call_args.args[1]
        self.assertIn('&lt;b&gt;Food&lt;/b&gt;', text)
        self.assertIn('900.00 RUB / 1 000.00 RUB', text)
        self.assertIn('90%', text)
        self.assertNotIn('USD', text)

    def test_month_command(self) -> None:
        acc = Account.objects.create(
            user=self.user,
            name_account='Main RUB',
            balance=Decimal('5000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT,
        )
        inc_cat = Category.objects.create(
            user=self.user,
            name='Salary',
            type=TransactionType.INCOME,
        )
        exp_cat = Category.objects.create(
            user=self.user,
            name='Rent',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=self.user,
            account=acc,
            category=inc_cat,
            type=TransactionType.INCOME,
            amount=Decimal('10000.00'),
            date=timezone.now(),
        )
        Transaction.objects.create(
            user=self.user,
            account=acc,
            category=exp_cat,
            type=TransactionType.EXPENSE,
            amount=Decimal('3000.00'),
            date=timezone.now(),
        )
        self._send_command('/month')
        self.bot_client.send_message.assert_called_once()
        text = self.bot_client.send_message.call_args.args[1]
        self.assertIn('10 000.00 RUB', text)
        self.assertIn('3 000.00 RUB', text)
        self.assertIn('7 000.00 RUB', text)
        self.assertIn('Rent', text)

    def test_upcoming_command_with_recurring_payment(self) -> None:
        acc = Account.objects.create(
            user=self.user,
            name_account='Main RUB',
            balance=Decimal('5000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT,
        )
        cat = Category.objects.create(
            user=self.user,
            name='Internet',
            type=TransactionType.EXPENSE,
        )
        today = timezone.localdate()
        recurring = RecurringOperation.objects.create(
            user=self.user,
            account=acc,
            category=cat,
            type=TransactionType.EXPENSE,
            name='Home Internet',
            amount=Decimal('1200.00'),
            start_date=today - timedelta(days=2),
            interval=1,
            frequency_unit=FrequencyUnit.MONTHS,
            status=RecurringOperationStatus.ACTIVE,
        )
        PlannedOperation.objects.create(
            recurring=recurring,
            anchor_date=today - timedelta(days=2),
            due_date=today - timedelta(days=2),
            amount=Decimal('500.00'),
            account=acc,
            category=cat,
            currency='RUB',
            status=PlannedOperationStatus.EXPECTED,
        )
        PlannedOperation.objects.create(
            recurring=recurring,
            anchor_date=today + timedelta(days=3),
            due_date=today + timedelta(days=3),
            amount=Decimal('1200.00'),
            account=acc,
            category=cat,
            currency='RUB',
            status=PlannedOperationStatus.EXPECTED,
        )
        self._send_command('/upcoming')
        self.bot_client.send_message.assert_called_once()
        text = self.bot_client.send_message.call_args.args[1]
        self.assertIn('14 дней', text)
        self.assertIn('Home Internet', text)
        self.assertIn('500.00 RUB', text)
        self.assertIn('1 200.00 RUB', text)
        self.assertIn('1 700.00 RUB', text)
        self.assertIn('К оплате за 14 дней', text)

    @override_settings(
        TELEGRAM_BOT_TOKEN='test-token',
        TELEGRAM_WEBHOOK_SECRET='test-secret',
        BASE_URL='https://example.com',
    )
    def test_register_webhook_sets_my_commands(self) -> None:
        bot = MagicMock()
        admin_service = TelegramWebhookAdminService(bot_client=bot)
        admin_service.register_webhook()
        bot.set_webhook.assert_called_once()
        bot.set_my_commands.assert_called_once_with(
            constants.TELEGRAM_BOT_COMMANDS,
        )

    def test_balance_with_credit_card_grace_and_deposit(self) -> None:
        credit_card = Account.objects.create(
            user=self.user,
            name_account='Gold Credit',
            balance=Decimal('40000.00'),
            limit_credit=Decimal('100000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_CREDIT,
            grace_period_days=55,
        )
        bank = Bank.objects.create(name='Test Bank')
        Account.objects.create_deposit(
            user=self.user,
            name_account='Savings Deposit',
            balance=Decimal('200000.00'),
            currency='RUB',
            bank=bank,
        )
        purchase_dt = timezone.now() - timedelta(days=45)
        cat = Category.objects.create(
            user=self.user,
            name='Shopping',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=self.user,
            account=credit_card,
            category=cat,
            type=TransactionType.EXPENSE,
            amount=Decimal('60000.00'),
            date=purchase_dt,
        )
        obligations = (
            ApplicationContainer()
            .finance_account.account_service()
            .get_credit_card_grace_obligations_for_accounts(
                [credit_card],
                today=timezone.localdate(),
            )
        )
        expected_due = min(ob.due_date for ob in obligations)
        self._send_command('/balance')
        self.bot_client.send_message.assert_called_once()
        text = self.bot_client.send_message.call_args.args[1]
        self.assertIn('Кредитные карты', text)
        self.assertIn('Вклады', text)
        self.assertIn('60 000.00 RUB', text)
        self.assertIn('грейс до', text)
        self.assertIn(expected_due.strftime('%d.%m.%Y'), text)
        footer_part = text.split('Итого по валютам', maxsplit=1)[1]
        self.assertIn('200 000.00 RUB', footer_part)
        self.assertNotIn('240 000.00 RUB', footer_part)
        self.assertIn(
            'долг: 60 000.00 RUB, доступно: 40 000.00 RUB',
            footer_part,
        )

    def test_budget_includes_subcategory_expense_in_root_limit(self) -> None:
        acc = Account.objects.create(
            user=self.user,
            name_account='Main RUB',
            balance=Decimal('5000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT,
        )
        root_cat = Category.objects.create(
            user=self.user,
            name='Еда',
            type=TransactionType.EXPENSE,
        )
        child_cat = Category.objects.create(
            user=self.user,
            name='Кофе',
            type=TransactionType.EXPENSE,
            parent_category=root_cat,
        )
        current_month = timezone.localdate().replace(day=1)
        Budget.objects.create(
            user=self.user,
            category=root_cat,
            period=current_month,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
            alert_threshold=80,
        )
        Transaction.objects.create(
            user=self.user,
            account=acc,
            category=child_cat,
            type=TransactionType.EXPENSE,
            amount=Decimal('450.00'),
            date=timezone.now(),
        )
        self._send_command('/budget')
        self.bot_client.send_message.assert_called_once()
        text = self.bot_client.send_message.call_args.args[1]
        self.assertIn('Еда', text)
        self.assertIn('450.00 RUB / 1 000.00 RUB (45%)', text)

    def test_balance_truncates_long_message_and_keeps_footer(self) -> None:
        for i in range(150):
            Account.objects.create(
                user=self.user,
                name_account=f'Account {i:03d} ' + ('X' * 30),
                balance=Decimal('10.00'),
                currency='RUB',
                type_account=constants.ACCOUNT_TYPE_DEBIT,
            )
        self._send_command('/balance')
        self.bot_client.send_message.assert_called_once()
        text = self.bot_client.send_message.call_args.args[1]
        self.assertLessEqual(len(text), constants.TELEGRAM_MAX_MESSAGE_LENGTH)
        self.assertIn('…', text)
        self.assertIn('Итого по валютам', text)

    def test_empty_states_for_all_readonly_commands(self) -> None:
        for cmd, expected in (
            ('/balance', 'Активных счетов пока нет.'),
            ('/upcoming', 'Платежей на ближайшие 14 дней нет.'),
            ('/budget', 'Лимиты бюджета не заданы.'),
            ('/month', 'Активных счетов пока нет.'),
        ):
            self.bot_client.send_message.reset_mock()
            self._send_command(cmd)
            self.bot_client.send_message.assert_called_once()
            text = self.bot_client.send_message.call_args.args[1]
            self.assertIn(expected, text)

    def test_budget_zero_limit_returns_empty_state_without_currency_header(
        self,
    ) -> None:
        current_month = timezone.localdate().replace(day=1)
        Budget.objects.create(
            user=self.user,
            category=None,
            period=current_month,
            currency='EUR',
            amount_limit=Decimal('0.00'),
        )
        self._send_command('/budget')
        self.bot_client.send_message.assert_called_once()
        text = self.bot_client.send_message.call_args.args[1]
        self.assertIn('Лимиты бюджета не заданы.', text)
        self.assertNotIn('<b>EUR</b>', text)

    def test_bot_client_edit_message_text_and_set_my_commands(self) -> None:
        client = TelegramBotClient()
        markup = {'inline_keyboard': [[{'text': 'OK', 'callback_data': 'x'}]]}
        with patch.object(client, '_call', return_value={}) as mock_call:
            client.edit_message_text(
                123,
                456,
                '<b>Updated</b>',
                reply_markup=markup,
            )
            mock_call.assert_called_once_with(
                'editMessageText',
                {
                    'chat_id': 123,
                    'message_id': 456,
                    'text': '<b>Updated</b>',
                    'parse_mode': 'HTML',
                    'reply_markup': markup,
                },
            )

        with patch.object(client, '_call', return_value={}) as mock_call:
            result = client.set_my_commands(constants.TELEGRAM_BOT_COMMANDS)
            self.assertTrue(result)
            mock_call.assert_called_once_with(
                'setMyCommands',
                {
                    'commands': [
                        {
                            'command': item['command'],
                            'description': item['description'],
                        }
                        for item in constants.TELEGRAM_BOT_COMMANDS
                    ],
                },
            )
