from typing import ClassVar

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from hasta_la_vista_money import constants
from hasta_la_vista_money.users.models import User


class ReceiptListMobileActionsTests(TestCase):
    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = get_user_model().objects.create_user(
            username='receipts-mobile-user',
            password='test-pass-123',
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def test_mobile_scan_action_points_to_scanner(self) -> None:
        response = self.client.get(reverse('receipts:list'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'data-scan-action', count=1)
        self.assertContains(
            response,
            f'{reverse("receipts:upload")}?mode=scan',
        )
        self.assertContains(response, 'Сканировать QR')

    def _block(self, html: str, start: str, end: str) -> str:
        return html.split(start, 1)[1].split(end, 1)[0]

    def _action_blocks(self) -> tuple[str, str]:
        html = self.client.get(reverse('receipts:list')).content.decode()
        return (
            self._block(
                html,
                'receipts-actions-desktop',
                'receipts-actions-mobile',
            ),
            self._block(html, 'receipts-actions-mobile', '</header>'),
        )

    def test_more_menu_collects_secondary_actions(self) -> None:
        _desktop, mobile = self._action_blocks()

        self.assertEqual(mobile.count('data-receipts-more-link'), 3)
        for url in (
            reverse('receipts:category_twins'),
            reverse('receipts:analytics'),
            reverse('receipts:create_seller'),
        ):
            self.assertIn(f'href="{url}"', mobile)

    def test_frequently_bought_products_item_is_gone(self) -> None:
        response = self.client.get(reverse('receipts:list'))

        self.assertNotContains(response, 'Часто покупаемые товары')
        self.assertNotContains(response, reverse('receipts:products'))

    def test_navigation_leads_to_receipt_analytics(self) -> None:
        desktop, mobile = self._action_blocks()

        for block in (desktop, mobile):
            self.assertIn(f'href="{reverse("receipts:analytics")}"', block)
            self.assertIn('Аналитика чеков', block)
            self.assertNotIn('Детальная статистика', block)
            self.assertNotIn(reverse('receipts:products'), block)

    def test_more_menu_is_native_disclosure(self) -> None:
        response = self.client.get(reverse('receipts:list'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, '<details class="receipts-menu">')
        self.assertContains(
            response,
            'aria-label="Дополнительные действия"',
        )

    def test_desktop_actions_are_kept(self) -> None:
        desktop, _mobile = self._action_blocks()

        for url in (
            reverse('receipts:create'),
            reverse('receipts:category_twins'),
            reverse('receipts:analytics'),
        ):
            self.assertIn(f'href="{url}"', desktop)
        self.assertNotIn('Детальная статистика', desktop)
