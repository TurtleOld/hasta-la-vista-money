from typing import TYPE_CHECKING

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from hasta_la_vista_money import constants

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User as UserType
else:
    UserType = get_user_model()

User = get_user_model()

BUDGET_LINK = f'href="{reverse("budget:list")}" data-mobile-menu-link'


class MobileMenuBudgetLinkTests(TestCase):
    def _mobile_menu_html(self, user: UserType) -> str:
        self.client.force_login(user)
        response = self.client.get(reverse('receipts:list'))
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        return response.content.decode()

    def test_regular_user_sees_budget_link(self) -> None:
        user: UserType = User.objects.create_user(
            username='mobile-menu-user',
            password='test-pass-123',
        )

        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertIn(BUDGET_LINK, self._mobile_menu_html(user))

    def test_staff_user_sees_budget_link(self) -> None:
        user: UserType = User.objects.create_user(
            username='mobile-menu-staff',
            password='test-pass-123',
            is_staff=True,
        )

        self.assertIn(BUDGET_LINK, self._mobile_menu_html(user))

    def test_superuser_sees_budget_link(self) -> None:
        user: UserType = User.objects.create_superuser(
            username='mobile-menu-superuser',
            password='test-pass-123',
        )

        self.assertIn(BUDGET_LINK, self._mobile_menu_html(user))

    def test_anonymous_user_has_no_mobile_menu(self) -> None:
        response = self.client.get(reverse('login'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertNotContains(response, BUDGET_LINK)
        self.assertNotContains(response, 'id="mobileMenu"')
