"""Managing the merchant rules of a user from the category settings page."""

import re
from decimal import Decimal
from typing import ClassVar, cast

from django.contrib.auth.models import Group
from django.http import HttpResponse
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hasta_la_vista_money.constants import ACCOUNT_TYPE_DEBIT_CARD
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import (
    BankStatementRow,
    BankStatementUpload,
    FamilyGroupMembership,
    MerchantCategory,
    User,
)

SEARCH_INPUT = re.compile(r'<input[^>]*type="search"[^>]*>')
FILTER_FORM = re.compile(r'<form[^>]*id="merchant-rules-filter"[^>]*>')
RULE_CHECKBOX = re.compile(
    r'<input[^>]*name="update_merchant_rule"[^>]*>',
)


class MerchantRulesPageTest(TestCase):
    """The category page lists, filters and edits the rules of its owner."""

    user: ClassVar[User]
    other: ClassVar[User]
    account: ClassVar[Account]
    groceries: ClassVar[Category]
    pharmacy: ClassVar[Category]
    salary: ClassVar[Category]
    foreign_category: ClassVar[Category]
    rule: ClassVar[MerchantCategory]
    ask_rule: ClassVar[MerchantCategory]
    foreign_rule: ClassVar[MerchantCategory]
    movement: ClassVar[Transaction]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username='rules-owner')
        cls.other = User.objects.create_user(username='rules-other')
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Debit',
            type_account=ACCOUNT_TYPE_DEBIT_CARD,
            balance=Decimal('900.00'),
            currency='RUB',
        )
        cls.groceries = Category.objects.create(
            user=cls.user,
            name='Продукты',
            type=TransactionType.EXPENSE,
        )
        cls.pharmacy = Category.objects.create(
            user=cls.user,
            name='Аптека',
            type=TransactionType.EXPENSE,
        )
        cls.salary = Category.objects.create(
            user=cls.user,
            name='Зарплата',
            type=TransactionType.INCOME,
        )
        cls.foreign_category = Category.objects.create(
            user=cls.other,
            name='Чужие продукты',
            type=TransactionType.EXPENSE,
        )
        cls.rule = MerchantCategory.objects.create(
            user=cls.user,
            merchant_key='PYATEROCHKA',
            transaction_type=TransactionType.EXPENSE,
            category=cls.groceries,
            mode=MerchantCategory.Mode.REMEMBER,
        )
        cls.ask_rule = MerchantCategory.objects.create(
            user=cls.user,
            merchant_key='OZON',
            transaction_type=TransactionType.EXPENSE,
            mode=MerchantCategory.Mode.ALWAYS_ASK,
        )
        cls.foreign_rule = MerchantCategory.objects.create(
            user=cls.other,
            merchant_key='MAGNIT',
            transaction_type=TransactionType.EXPENSE,
            category=cls.foreign_category,
        )
        cls.movement = Transaction.objects.create(
            user=cls.user,
            account=cls.account,
            category=cls.groceries,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=timezone.now(),
        )

    def setUp(self) -> None:
        self.page_url = reverse('finances_categories')
        self.list_url = reverse('finance_account:merchant_rules')
        self.client.force_login(self.user)

    def _post_update(
        self,
        rule: MerchantCategory,
        **data: object,
    ) -> HttpResponse:
        return cast(
            'HttpResponse',
            self.client.post(
                reverse(
                    'finance_account:merchant_rule_update',
                    args=[rule.pk],
                ),
                data,
                headers={'HX-Request': 'true'},
            ),
        )

    def _rule(self, rule: MerchantCategory) -> MerchantCategory:
        rule.refresh_from_db()
        return rule

    def _assert_movements_intact(self) -> None:
        self.movement.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(self.movement.amount, Decimal('100.00'))
        self.assertEqual(self.movement.category_id, self.groceries.pk)
        self.assertEqual(self.account.balance, Decimal('900.00'))

    def test_page_shows_the_rules_section_of_the_owner(self) -> None:
        response = self.client.get(self.page_url)

        self.assertContains(response, 'Правила продавцов из выписок')
        self.assertContains(response, 'PYATEROCHKA')
        self.assertContains(response, 'OZON')
        self.assertContains(response, 'Всегда спрашивать')
        self.assertContains(response, 'Продукты')
        self.assertContains(response, 'Расход')
        self.assertNotContains(response, 'MAGNIT')

    def test_filter_panel_sits_outside_the_swapped_list(self) -> None:
        html = self.client.get(self.page_url).content.decode()

        form_tag = FILTER_FORM.search(html)
        self.assertIsNotNone(form_tag)
        if form_tag is None:
            return
        self.assertIn('hx-history="false"', form_tag.group(0))
        self.assertIn(self.list_url, form_tag.group(0))
        self.assertIn('hx-target="#merchant-rules"', form_tag.group(0))
        trigger = re.search(r'hx-trigger="([^"]*)"', form_tag.group(0))
        self.assertIsNotNone(trigger)
        if trigger is None:
            return
        self.assertNotIn('js:', trigger.group(1))
        self.assertNotIn('add', trigger.group(1))
        self.assertNotIn('"', trigger.group(1))
        self.assertLess(
            html.index(form_tag.group(0)),
            html.index('id="merchant-rules"'),
        )
        search_input = SEARCH_INPUT.search(html)
        self.assertIsNotNone(search_input)
        if search_input is None:
            return
        self.assertIn('name="q"', search_input.group(0))
        self.assertLess(
            html.index(search_input.group(0)),
            html.index('id="merchant-rules"'),
        )

    def test_list_endpoint_filters_by_key_and_type(self) -> None:
        by_key = self.client.get(self.list_url, {'q': 'pyat'})
        self.assertContains(by_key, 'PYATEROCHKA')
        self.assertNotContains(by_key, 'OZON')

        by_type = self.client.get(
            self.list_url,
            {'type': TransactionType.INCOME},
        )
        self.assertNotContains(by_type, 'PYATEROCHKA')
        self.assertContains(by_type, 'Правил пока нет')

    def test_owner_changes_the_category_of_a_rule(self) -> None:
        response = self._post_update(
            self.rule,
            mode=MerchantCategory.Mode.REMEMBER,
            category=self.pharmacy.pk,
        )

        self.assertEqual(response.status_code, 200)
        rule = self._rule(self.rule)
        self.assertEqual(rule.category_id, self.pharmacy.pk)
        self.assertEqual(rule.mode, MerchantCategory.Mode.REMEMBER)
        self.assertContains(response, 'Аптека')
        self._assert_movements_intact()

    def test_rule_category_of_another_type_is_refused(self) -> None:
        response = self._post_update(
            self.rule,
            mode=MerchantCategory.Mode.REMEMBER,
            category=self.salary.pk,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'не соответствует типу')
        self.assertEqual(self._rule(self.rule).category_id, self.groceries.pk)
        self._assert_movements_intact()

    def test_rule_category_of_another_user_is_refused(self) -> None:
        response = self._post_update(
            self.rule,
            mode=MerchantCategory.Mode.REMEMBER,
            category=self.foreign_category.pk,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Категория не найдена')
        self.assertEqual(self._rule(self.rule).category_id, self.groceries.pk)

    def test_owner_switches_a_rule_to_always_ask(self) -> None:
        response = self._post_update(
            self.rule,
            mode=MerchantCategory.Mode.ALWAYS_ASK,
        )

        self.assertEqual(response.status_code, 200)
        rule = self._rule(self.rule)
        self.assertEqual(rule.mode, MerchantCategory.Mode.ALWAYS_ASK)
        self.assertIsNone(rule.category_id)
        self._assert_movements_intact()

    def test_owner_switches_always_ask_back_to_a_category(self) -> None:
        response = self._post_update(
            self.ask_rule,
            mode=MerchantCategory.Mode.REMEMBER,
            category=self.pharmacy.pk,
        )

        self.assertEqual(response.status_code, 200)
        rule = self._rule(self.ask_rule)
        self.assertEqual(rule.mode, MerchantCategory.Mode.REMEMBER)
        self.assertEqual(rule.category_id, self.pharmacy.pk)

    def test_owner_deletes_a_rule(self) -> None:
        response = self.client.post(
            reverse(
                'finance_account:merchant_rule_delete',
                args=[self.rule.pk],
            ),
            headers={'HX-Request': 'true'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            MerchantCategory.objects.filter(pk=self.rule.pk).exists(),
        )
        self.assertTrue(
            MerchantCategory.objects.filter(pk=self.foreign_rule.pk).exists(),
        )
        self._assert_movements_intact()

    def test_plain_post_redirects_to_the_category_page(self) -> None:
        response = self.client.post(
            reverse(
                'finance_account:merchant_rule_update',
                args=[self.rule.pk],
            ),
            {
                'mode': MerchantCategory.Mode.REMEMBER,
                'category': self.pharmacy.pk,
            },
        )

        self.assertRedirects(response, self.page_url)
        self.assertEqual(self._rule(self.rule).category_id, self.pharmacy.pk)

    def test_foreign_rule_is_not_updated_without_a_category(self) -> None:
        self.client.force_login(self.other)

        response = self._post_update(
            self.rule,
            mode=MerchantCategory.Mode.REMEMBER,
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            self._rule(self.rule).category_id,
            self.groceries.pk,
        )

    def test_zero_rule_id_is_not_found(self) -> None:
        for name in ('merchant_rule_update', 'merchant_rule_delete'):
            with self.subTest(view=name):
                response = self.client.post(
                    reverse(f'finance_account:{name}', args=[0]),
                    headers={'HX-Request': 'true'},
                )

                self.assertEqual(response.status_code, 404)

    def test_another_user_cannot_touch_a_rule(self) -> None:
        self.client.force_login(self.other)

        update = self._post_update(
            self.rule,
            mode=MerchantCategory.Mode.ALWAYS_ASK,
        )
        delete = self.client.post(
            reverse(
                'finance_account:merchant_rule_delete',
                args=[self.rule.pk],
            ),
            headers={'HX-Request': 'true'},
        )

        self.assertEqual(update.status_code, 404)
        self.assertEqual(delete.status_code, 404)
        rule = self._rule(self.rule)
        self.assertEqual(rule.mode, MerchantCategory.Mode.REMEMBER)
        self.assertEqual(rule.category_id, self.groceries.pk)

    def test_family_member_cannot_touch_a_rule(self) -> None:
        group = Group.objects.create(name='Family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.other,
            role=FamilyGroupMembership.Role.VIEWER,
        )
        self.client.force_login(self.other)

        page = self.client.get(self.page_url)
        update = self._post_update(
            self.rule,
            mode=MerchantCategory.Mode.ALWAYS_ASK,
        )

        self.assertNotContains(page, 'PYATEROCHKA')
        self.assertEqual(update.status_code, 404)
        self.assertEqual(
            self._rule(self.rule).mode,
            MerchantCategory.Mode.REMEMBER,
        )


class TransactionRuleUpdateTest(TestCase):
    """The operation edit form changes a rule only when asked to."""

    user: ClassVar[User]
    account: ClassVar[Account]
    groceries: ClassVar[Category]
    pharmacy: ClassVar[Category]
    upload: ClassVar[BankStatementUpload]
    movement: ClassVar[Transaction]
    earlier: ClassVar[Transaction]
    url: ClassVar[str]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username='rule-editor')
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Debit',
            type_account=ACCOUNT_TYPE_DEBIT_CARD,
            balance=Decimal('900.00'),
            currency='RUB',
        )
        cls.groceries = Category.objects.create(
            user=cls.user,
            name='Продукты',
            type=TransactionType.EXPENSE,
        )
        cls.pharmacy = Category.objects.create(
            user=cls.user,
            name='Аптека',
            type=TransactionType.EXPENSE,
        )
        cls.upload = BankStatementUpload.objects.create(
            user=cls.user,
            account=cls.account,
            pdf_file='statement.pdf',
        )
        cls.movement = Transaction.objects.create(
            user=cls.user,
            account=cls.account,
            category=cls.groceries,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=timezone.now(),
            description='PYATEROCHKA 1234 MOSCOW',
        )
        BankStatementRow.objects.create(
            upload=cls.upload,
            transaction=cls.movement,
            transaction_type=TransactionType.EXPENSE,
            transaction_date=cls.movement.date,
            amount=Decimal('100.00'),
            description='PYATEROCHKA 1234 MOSCOW',
            merchant_key='PYATEROCHKA',
        )
        cls.earlier = Transaction.objects.create(
            user=cls.user,
            account=cls.account,
            category=cls.groceries,
            type=TransactionType.EXPENSE,
            amount=Decimal('55.00'),
            date=timezone.now(),
            description='PYATEROCHKA 1234 MOSCOW',
        )
        cls.url = reverse(
            'finance_account:transaction_change',
            args=[cls.movement.pk],
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def _post(self, category: Category, **extra: object) -> HttpResponse:
        return cast(
            'HttpResponse',
            self.client.post(
                self.url,
                {
                    'type': self.movement.type,
                    'category': category.pk,
                    'account': self.account.pk,
                    'date': timezone.localtime().strftime('%Y-%m-%dT%H:%M'),
                    'amount': '100.00',
                    **extra,
                },
            ),
        )

    def _checkbox(self, response: HttpResponse) -> str:
        checkbox = RULE_CHECKBOX.search(response.content.decode())
        self.assertIsNotNone(checkbox)
        return '' if checkbox is None else checkbox.group(0)

    def test_page_offers_an_unchecked_rule_checkbox(self) -> None:
        response = cast('HttpResponse', self.client.get(self.url))

        checkbox = self._checkbox(response)
        self.assertIn('Обновить правило', response.content.decode())
        self.assertNotIn('checked', checkbox)

    def test_page_hides_the_checkbox_without_a_merchant(self) -> None:
        self.movement.description = ''
        self.movement.save(update_fields=['description'])
        BankStatementRow.objects.filter(transaction=self.movement).delete()

        response = self.client.get(self.url)

        self.assertNotIn('update_merchant_rule', response.content.decode())

    def test_page_hides_the_checkbox_for_a_sber_transfer_hint(self) -> None:
        self.movement.description = 'ИВАНОВ ИВАН ИВАНОВИЧ'
        self.movement.save(update_fields=['description'])
        BankStatementRow.objects.filter(transaction=self.movement).update(
            merchant_key='',
            description='ИВАНОВ ИВАН ИВАНОВИЧ',
            suggested_category='Перевод по номеру телефона',
        )

        response = self.client.get(self.url)

        self.assertNotIn('update_merchant_rule', response.content.decode())

    def test_page_hides_the_checkbox_for_a_rosdorbank_transfer(self) -> None:
        self.movement.description = 'ИВАНОВ ИВАН'
        self.movement.save(update_fields=['description'])
        for kind in ('c2c', 'own_c2c'):
            with self.subTest(kind=kind):
                BankStatementRow.objects.filter(
                    transaction=self.movement,
                ).update(
                    merchant_key='',
                    description='ИВАНОВ ИВАН',
                    kind=kind,
                )

                response = self.client.get(self.url)

                self.assertNotIn(
                    'update_merchant_rule',
                    response.content.decode(),
                )

    def test_page_hides_the_checkbox_for_an_imported_transfer(self) -> None:
        self.movement.description = 'ИВАНОВ ИВАН ИВАНОВИЧ'
        self.movement.save(update_fields=['description'])
        BankStatementRow.objects.filter(transaction=self.movement).update(
            merchant_key='',
            description='ИВАНОВ ИВАН ИВАНОВИЧ',
        )

        response = self.client.get(self.url)

        self.assertNotIn('update_merchant_rule', response.content.decode())

    def test_checked_box_does_not_remember_a_person_transfer(self) -> None:
        self.movement.description = 'ИВАНОВ ИВАН'
        self.movement.save(update_fields=['description'])
        BankStatementRow.objects.filter(transaction=self.movement).update(
            merchant_key='',
            description='ИВАНОВ ИВАН',
            kind='c2c',
        )

        response = self._post(
            self.pharmacy,
            update_merchant_rule='on',
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(MerchantCategory.objects.exists())

    def test_page_hides_the_checkbox_for_person_transfers(self) -> None:
        self.movement.description = 'Перевод СБП Ивану И.'
        self.movement.save(update_fields=['description'])
        BankStatementRow.objects.filter(transaction=self.movement).update(
            merchant_key='ИВАН ИВАНОВ',
            description='Перевод СБП Ивану И.',
        )

        response = self.client.get(self.url)

        self.assertNotIn('update_merchant_rule', response.content.decode())

    def test_unchecked_box_keeps_the_rules(self) -> None:
        response = self._post(self.pharmacy)

        self.assertEqual(response.status_code, 302)
        self.assertFalse(MerchantCategory.objects.exists())
        self.movement.refresh_from_db()
        self.assertEqual(self.movement.category_id, self.pharmacy.pk)

    def test_checked_box_updates_the_rule_for_the_future(self) -> None:
        response = self._post(
            self.pharmacy,
            update_merchant_rule='on',
        )

        self.assertEqual(response.status_code, 302)
        rule = MerchantCategory.objects.get(
            user=self.user,
            merchant_key='PYATEROCHKA',
            transaction_type=TransactionType.EXPENSE,
        )
        self.assertEqual(rule.mode, MerchantCategory.Mode.REMEMBER)
        self.assertEqual(rule.category_id, self.pharmacy.pk)
        self.movement.refresh_from_db()
        self.assertEqual(self.movement.category_id, self.pharmacy.pk)
        self.earlier.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(self.earlier.category_id, self.groceries.pk)
        self.assertEqual(self.account.balance, Decimal('900.00'))

    def test_checked_box_updates_the_rule_without_a_category_change(
        self,
    ) -> None:
        response = self._post(
            self.groceries,
            update_merchant_rule='on',
        )

        self.assertEqual(response.status_code, 302)
        rule = MerchantCategory.objects.get(
            user=self.user,
            merchant_key='PYATEROCHKA',
            transaction_type=TransactionType.EXPENSE,
        )
        self.assertEqual(rule.mode, MerchantCategory.Mode.REMEMBER)
        self.assertEqual(rule.category_id, self.groceries.pk)
