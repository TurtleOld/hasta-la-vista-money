from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, ClassVar

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.forms import GroupCreateForm, UpdateUserForm
from hasta_la_vista_money.users.models import FamilyInvite
from hasta_la_vista_money.users.services.groups import (
    accept_family_invite,
    create_group,
    get_or_create_family_invite,
)
from hasta_la_vista_money.users.services.profile import update_user_profile

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User as UserType
else:
    UserType = get_user_model()

User = get_user_model()


class UpdateUserProfileServiceTest(TestCase):
    """Tests for update_user_profile service function."""

    fixtures = ['users.yaml']

    def setUp(self) -> None:
        user = User.objects.first()
        if user is None:
            msg: str = 'No user found in fixtures'
            raise ValueError(msg)
        self.assertIsInstance(user, User)
        self.user: UserType = user

    def test_update_user_profile(self) -> None:
        form: UpdateUserForm = UpdateUserForm(
            instance=self.user,
            data={
                'username': self.user.username,
                'email': 'newemail@example.com',
                'first_name': 'NewName',
                'last_name': self.user.last_name,
                'timezone_name': self.user.timezone_name,
            },
        )
        self.assertTrue(form.is_valid())
        user: UserType = update_user_profile(form)
        self.assertEqual(user.email, 'newemail@example.com')
        self.assertEqual(user.first_name, 'NewName')

    def test_update_user_profile_rejects_unknown_timezone(self) -> None:
        form: UpdateUserForm = UpdateUserForm(
            instance=self.user,
            data={
                'username': self.user.username,
                'email': self.user.email or 'user@example.com',
                'first_name': self.user.first_name,
                'last_name': self.user.last_name,
                'timezone_name': 'Not/AZone',
            },
        )
        self.assertFalse(form.is_valid())
        self.assertIn('timezone_name', form.errors)

    def test_existing_user_defaults_to_europe_moscow(self) -> None:
        self.assertEqual(self.user.timezone_name, 'Europe/Moscow')


class ProfileTimezoneUiTest(TestCase):
    """Tests for the timezone field in the profile UI."""

    fixtures = ['users.yaml']

    def setUp(self) -> None:
        user = User.objects.first()
        if user is None:
            msg: str = 'No user found in fixtures'
            raise ValueError(msg)
        self.user: UserType = user

    def test_profile_page_offers_full_iana_timezone_list(self) -> None:
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('users:profile', kwargs={'pk': self.user.pk}),
        )

        self.assertContains(response, 'id="timezone-list"')
        self.assertContains(response, 'list="timezone-list"')
        self.assertContains(response, 'Asia/Tokyo')
        self.assertContains(response, 'Europe/Moscow')

    def test_profile_page_has_no_bank_statement_upload_link(self) -> None:
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('users:profile', kwargs={'pk': self.user.pk}),
        )

        self.assertNotContains(
            response,
            reverse('finance_account:bank_statement_upload'),
        )

    def test_ajax_save_accepts_valid_timezone(self) -> None:
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('users:update_user', kwargs={'pk': self.user.pk}),
            {
                'username': self.user.username,
                'email': self.user.email or 'user@example.com',
                'first_name': self.user.first_name,
                'last_name': self.user.last_name,
                'timezone_name': 'Asia/Tokyo',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['success'])
        self.user.refresh_from_db()
        self.assertEqual(self.user.timezone_name, 'Asia/Tokyo')

    def test_ajax_save_accepts_statement_retention_days(self) -> None:
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('users:update_user', kwargs={'pk': self.user.pk}),
            {
                'username': self.user.username,
                'email': self.user.email or 'user@example.com',
                'first_name': self.user.first_name,
                'last_name': self.user.last_name,
                'timezone_name': self.user.timezone_name,
                'statement_retention_days': 45,
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['success'])
        self.user.refresh_from_db()
        self.assertEqual(self.user.statement_retention_days, 45)

    def test_ajax_save_without_retention_keeps_existing_value(self) -> None:
        self.user.statement_retention_days = 60
        self.user.save(update_fields=['statement_retention_days'])
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('users:update_user', kwargs={'pk': self.user.pk}),
            {
                'username': self.user.username,
                'email': self.user.email or 'user@example.com',
                'first_name': self.user.first_name,
                'last_name': self.user.last_name,
                'timezone_name': self.user.timezone_name,
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['success'])
        self.user.refresh_from_db()
        self.assertEqual(self.user.statement_retention_days, 60)

    def test_ajax_save_rejects_unknown_timezone(self) -> None:
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('users:update_user', kwargs={'pk': self.user.pk}),
            {
                'username': self.user.username,
                'email': self.user.email or 'user@example.com',
                'first_name': self.user.first_name,
                'last_name': self.user.last_name,
                'timezone_name': 'Not/AZone',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload['success'])
        self.assertIn('timezone_name', payload['errors'])
        self.user.refresh_from_db()
        self.assertEqual(self.user.timezone_name, 'Europe/Moscow')


class ProfileTimezoneAffectsLocalDateTest(TestCase):
    """The saved timezone must apply to the very next request."""

    fixtures = ['users.yaml']

    user: ClassVar[UserType]
    account: ClassVar[Account]
    category: ClassVar[Category]
    moment: ClassVar[datetime]
    transaction: ClassVar[Transaction]

    @classmethod
    def setUpTestData(cls) -> None:
        user = User.objects.first()
        if user is None:
            msg: str = 'No user found in fixtures'
            raise ValueError(msg)
        cls.user = user
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Card',
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        cls.category = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        # 2026-03-10 20:00 UTC is still 2026-03-10 in Europe/Moscow (+3,
        # 23:00) but already 2026-03-11 in Asia/Tokyo (+9, 05:00).
        cls.moment = datetime(2026, 3, 10, 20, 0, tzinfo=UTC)
        cls.transaction = Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=cls.user,
            account=cls.account,
            category=cls.category,
            amount=Decimal('42.00'),
            date=cls.moment,
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def _includes_transaction(self, local_day: str) -> bool:
        response = self.client.get(
            reverse('finances'),
            {'date_from': local_day, 'date_to': local_day},
            HTTP_HX_REQUEST='true',
        )
        marker = reverse(
            'finance_account:transaction_change',
            kwargs={'pk': self.transaction.pk},
        )
        return marker in response.content.decode()

    def test_new_timezone_applies_right_after_profile_save(self) -> None:
        self.assertFalse(self._includes_transaction('2026-03-11'))

        response = self.client.post(
            reverse('users:update_user', kwargs={'pk': self.user.pk}),
            {
                'username': self.user.username,
                'email': self.user.email or 'user@example.com',
                'first_name': self.user.first_name,
                'last_name': self.user.last_name,
                'timezone_name': 'Asia/Tokyo',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertTrue(response.json()['success'])

        self.assertTrue(self._includes_transaction('2026-03-11'))

    def test_timezone_change_does_not_rewrite_saved_timestamps(self) -> None:
        self.client.post(
            reverse('users:update_user', kwargs={'pk': self.user.pk}),
            {
                'username': self.user.username,
                'email': self.user.email or 'user@example.com',
                'first_name': self.user.first_name,
                'last_name': self.user.last_name,
                'timezone_name': 'Asia/Tokyo',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.transaction.refresh_from_db()
        self.assertEqual(self.transaction.date, self.moment)


class ProfileFamilyAccessTest(TestCase):
    """Profile family controls follow the user's role in family groups."""

    user: ClassVar[UserType]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='profile-user',
            password='testpass123',  # nosec B106: test-only password
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def _profile_url(self, user: UserType | None = None) -> str:
        target = user or self.user
        return reverse('users:profile', kwargs={'pk': target.pk})

    def _create_group(
        self,
        owner: UserType,
        name: str = 'Family',
    ) -> Group:
        form = GroupCreateForm(data={'name': name})
        form.current_user = owner
        if not form.is_valid():
            self.fail(f'GroupCreateForm is invalid: {form.errors}')
        return create_group(form)

    def test_user_without_groups_sees_create_and_empty_state(self) -> None:
        response = self.client.get(self._profile_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('users:groups:create'))
        self.assertContains(response, 'Вы не состоите ни в одной группе')
        self.assertNotContains(response, reverse('users:groups:delete'))
        self.assertNotContains(response, reverse('users:groups:delete_user'))
        self.assertNotContains(response, reverse('users:groups:rename'))
        self.assertNotContains(response, 'Выйти из группы')

    def test_owner_sees_invite_and_group_management(self) -> None:
        group = self._create_group(self.user)

        response = self.client.get(self._profile_url())

        invite = FamilyInvite.objects.get(group=group)
        self.assertContains(response, group.name)
        self.assertContains(
            response,
            reverse('users:groups:join', kwargs={'token': invite.token}),
        )
        self.assertContains(response, reverse('users:groups:create'))
        self.assertContains(response, reverse('users:groups:delete'))
        self.assertContains(response, reverse('users:groups:delete_user'))
        self.assertContains(response, reverse('users:groups:rename'))

    def test_viewer_sees_group_and_create_without_owner_actions(self) -> None:
        group = self._create_group(self.user)
        invite = get_or_create_family_invite(group, self.user)
        viewer: UserType = User.objects.create_user(
            username='family-viewer',
            password='testpass123',  # nosec B106: test-only password
        )
        accept_family_invite(viewer, invite.token)
        self.client.force_login(viewer)

        response = self.client.get(self._profile_url(viewer))

        self.assertContains(response, group.name)
        self.assertContains(response, reverse('users:groups:create'))
        self.assertContains(response, reverse('users:groups:delete_user'))
        self.assertContains(response, 'Выйти из группы')
        self.assertNotContains(response, reverse('users:groups:delete'))
        self.assertNotContains(response, reverse('users:groups:rename'))
        self.assertNotContains(response, 'Удалить пользователя из семьи')
        self.assertNotContains(response, 'Удалить группу')
        self.assertNotContains(response, 'Переименовать группу')

    def test_mixed_roles_keep_owner_actions(self) -> None:
        own_group = self._create_group(self.user, 'Own family')
        other_owner: UserType = User.objects.create_user(
            username='other-owner',
            password='testpass123',  # nosec B106: test-only password
        )
        other_group = self._create_group(other_owner, 'Other family')
        invite = get_or_create_family_invite(other_group, other_owner)
        accept_family_invite(self.user, invite.token)

        response = self.client.get(self._profile_url())

        self.assertContains(response, own_group.name)
        self.assertContains(response, other_group.name)
        self.assertContains(response, reverse('users:groups:delete'))
        self.assertContains(response, reverse('users:groups:delete_user'))
        self.assertContains(response, reverse('users:groups:rename'))
        self.assertContains(response, 'Удалить пользователя из семьи')
        self.assertNotContains(response, 'Выйти из группы')

    def test_personal_tab_does_not_render_legacy_user_groups(self) -> None:
        legacy_group = Group.objects.create(name='Legacy user groups')
        self.user.groups.add(legacy_group)

        response = self.client.get(self._profile_url())

        self.assertNotContains(response, 'Мои группы')
        self.assertNotContains(response, legacy_group.name)
