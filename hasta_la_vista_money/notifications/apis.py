import hmac
from typing import TYPE_CHECKING, Any, cast

from django.conf import settings
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from hasta_la_vista_money import constants

if TYPE_CHECKING:
    from hasta_la_vista_money.core.types import RequestWithContainer
    from hasta_la_vista_money.notifications.protocols import (
        TelegramWebhookServiceProtocol,
    )


class TelegramWebhookView(APIView):
    authentication_classes = ()
    permission_classes = (AllowAny,)
    throttle_classes = ()

    def post(self, request: Request) -> Response:
        bot_token = str(
            getattr(settings, 'TELEGRAM_BOT_TOKEN', '') or '',
        ).strip()
        if not bot_token:
            return Response(status=status.HTTP_404_NOT_FOUND)

        expected_secret = str(
            getattr(settings, 'TELEGRAM_WEBHOOK_SECRET', '') or '',
        ).strip()
        received_secret = str(
            request.headers.get(constants.TELEGRAM_WEBHOOK_AUTH_HEADER, ''),
        ).strip()
        if not expected_secret or not hmac.compare_digest(
            received_secret.encode('utf-8'),
            expected_secret.encode('utf-8'),
        ):
            return Response(status=status.HTTP_403_FORBIDDEN)

        payload: Any = request.data
        if not isinstance(payload, dict):
            return Response(
                {'error': 'invalid_payload'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        request_with_container = cast('RequestWithContainer', request)
        webhook_service = cast(
            'TelegramWebhookServiceProtocol',
            request_with_container.container.notifications.telegram_webhook_service(),
        )
        webhook_service.handle_update(payload)
        return Response({'ok': True}, status=status.HTTP_200_OK)
