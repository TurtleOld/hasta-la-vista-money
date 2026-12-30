"""Tests for safe, actionable FNS HTTP diagnostics."""

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import httpx
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from hasta_la_vista_money.receipts.services.fns_client import (
    FNSClient,
    FNSCredentials,
    FNSRateLimitError,
    FNSReceiptNotReadyError,
    FNSTemporaryUnavailableError,
    FNSTimeoutError,
)

TEST_CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
    },
}


def _http_client_factory(
    handler: Callable[[httpx.Request], httpx.Response],
) -> Callable[..., httpx.Client]:
    transport = httpx.MockTransport(handler)

    def factory(**kwargs: Any) -> httpx.Client:
        return httpx.Client(transport=transport, **kwargs)

    return factory


@override_settings(CACHES=TEST_CACHES)
class FNSClientDiagnosticTests(SimpleTestCase):
    """HTTP failures explain the stage without leaking credentials."""

    def setUp(self) -> None:
        cache.clear()
        self.credentials = FNSCredentials(
            inn='123456789012',
            password='super-secret-password',
            client_secret='client-secret-value',
        )

    def _client(
        self,
        handler: Callable[[httpx.Request], httpx.Response],
        *,
        poll_attempts: int = 1,
    ) -> FNSClient:
        return FNSClient(
            http_client_factory=_http_client_factory(handler),
            base_url='https://fns.example/v2',
            credentials=self.credentials,
            timeout_seconds=1,
            poll_attempts=poll_attempts,
            poll_interval_seconds=0,
        )

    def test_auth_http_error_logs_actionable_safe_diagnostics(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                status_code=500,
                json={
                    'code': 'AUTH_FAILED',
                    'message': 'Client fingerprint is no longer accepted',
                    'inn': self.credentials.inn,
                    'password': self.credentials.password,
                    'client_secret': self.credentials.client_secret,
                },
                headers={
                    'content-type': 'application/json',
                    'retry-after': '30',
                    'x-request-id': 'fns-request-123',
                },
                request=request,
            )

        with (
            patch(
                'hasta_la_vista_money.receipts.services.fns_client.'
                'logger.warning',
            ) as warning,
            self.assertRaises(FNSTemporaryUnavailableError),
        ):
            self._client(handler).fetch_receipt('qr')

        warning.assert_called_once()
        event = warning.call_args.args[0]
        context = warning.call_args.kwargs
        self.assertEqual(event, 'fns_http_request_failed')
        self.assertEqual(context['failure_stage'], 'authentication')
        self.assertEqual(
            context['failure_category'],
            'authentication_endpoint_error',
        )
        self.assertEqual(context['status_code'], 500)
        self.assertEqual(
            context['response_headers'],
            {
                'retry-after': '30',
                'x-request-id': 'fns-request-123',
            },
        )
        self.assertEqual(
            context['response_diagnostics'],
            {
                'code': 'AUTH_FAILED',
                'message': 'Client fingerprint is no longer accepted',
            },
        )
        serialized_context = repr(context)
        self.assertNotIn(self.credentials.inn, serialized_context)
        self.assertNotIn(self.credentials.password, serialized_context)
        self.assertNotIn(self.credentials.client_secret, serialized_context)

    def test_plain_text_error_redacts_configured_secrets(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            body = (
                f'Auth failed for {self.credentials.inn}; '
                f'password={self.credentials.password}; '
                f'client_secret={self.credentials.client_secret}'
            )
            return httpx.Response(
                status_code=502,
                text=body,
                headers={'content-type': 'text/plain'},
                request=request,
            )

        with (
            patch(
                'hasta_la_vista_money.receipts.services.fns_client.'
                'logger.warning',
            ) as warning,
            self.assertRaises(FNSTemporaryUnavailableError),
        ):
            self._client(handler).fetch_receipt('qr')

        context = warning.call_args.kwargs
        self.assertEqual(context['response_type'], 'text')
        self.assertEqual(
            context['response_excerpt'].count('[REDACTED]'),
            3,
        )
        serialized_context = repr(context)
        self.assertNotIn(self.credentials.inn, serialized_context)
        self.assertNotIn(self.credentials.password, serialized_context)
        self.assertNotIn(self.credentials.client_secret, serialized_context)

    def test_timeout_logs_endpoint_stage_and_duration(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout('FNS read timed out', request=request)

        with (
            patch(
                'hasta_la_vista_money.receipts.services.fns_client.'
                'logger.warning',
            ) as warning,
            self.assertRaises(FNSTimeoutError),
        ):
            self._client(handler).fetch_receipt('qr')

        warning.assert_called_once()
        event = warning.call_args.args[0]
        context = warning.call_args.kwargs
        self.assertEqual(event, 'fns_http_timeout')
        self.assertEqual(context['failure_stage'], 'authentication')
        self.assertEqual(context['exception_type'], 'ReadTimeout')
        self.assertGreaterEqual(context['duration_ms'], 0)

    def test_exhausted_poll_logs_safe_metadata_and_raises_not_ready(
        self,
    ) -> None:
        poll_requests = 0
        secret_message = (
            f'Receipt not found for {self.credentials.inn}; '
            'sum 12345.00; item Secret product; ' + ('detail ' * 300)
        )

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal poll_requests
            if request.url.path.endswith('/mobile/users/lkfl/auth'):
                return httpx.Response(
                    200,
                    json={'sessionId': 'session-secret-id'},
                    request=request,
                )
            if request.url.path.endswith('/ticket'):
                return httpx.Response(
                    200,
                    json={'id': 'ticket-42'},
                    request=request,
                )
            poll_requests += 1
            return httpx.Response(
                200,
                json={
                    'status': 2,
                    'code': 'DOCUMENT_NOT_FOUND',
                    'message': secret_message,
                    'id': 'secret-ticket-id',
                    'error': {'message': secret_message},
                    'ticket': {
                        'status': 'pending',
                        'document': {'status': 'not_found'},
                    },
                    'document': {'status': 'not_found'},
                    'userInn': '7700000000',
                    'totalSum': 12345,
                    'items': [{'name': 'Secret product'}],
                    'unsafe key': 'ignored',
                    'ключ': 'ignored',
                    'k' * 41: 'ignored',
                },
                request=request,
            )

        with (
            patch(
                'hasta_la_vista_money.receipts.services.fns_client.'
                'logger.warning',
            ) as warning,
            self.assertRaises(FNSReceiptNotReadyError),
        ):
            self._client(handler, poll_attempts=3).fetch_receipt('qr')

        self.assertEqual(poll_requests, 3)
        warning.assert_called_once()
        event = warning.call_args.args[0]
        context = warning.call_args.kwargs
        self.assertEqual(event, 'fns_ticket_poll_exhausted')
        self.assertEqual(context['status'], 2)
        self.assertEqual(context['code'], 'document_not_found')
        self.assertTrue(context['has_message'])
        self.assertNotIn('message', context)
        self.assertEqual(
            context['payload_keys'],
            sorted(
                [
                    'id',
                    'error',
                    'status',
                    'code',
                    'message',
                    'ticket',
                    'document',
                ],
            ),
        )
        self.assertEqual(
            context['ticket_keys'],
            ['document', 'status'],
        )
        self.assertEqual(context['document_keys'], ['status'])
        serialized_context = repr(context)
        self.assertNotIn(self.credentials.inn, serialized_context)
        self.assertNotIn('secret-ticket-id', serialized_context)
        self.assertNotIn('7700000000', serialized_context)
        self.assertNotIn('12345.00', serialized_context)
        self.assertNotIn('Secret product', serialized_context)
        self.assertNotIn('detail', serialized_context)
        self.assertNotIn('unsafe key', serialized_context)
        self.assertNotIn('ключ', serialized_context)

    def test_exhausted_poll_blocks_unsafe_values_and_keys(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith('/mobile/users/lkfl/auth'):
                return httpx.Response(
                    200,
                    json={'sessionId': 'session-secret-id'},
                    request=request,
                )
            if request.url.path.endswith('/ticket'):
                return httpx.Response(
                    200,
                    json={'id': 'ticket-42'},
                    request=request,
                )
            return httpx.Response(
                200,
                json={
                    'status': 7701234567,
                    'code': 123456,
                    'message': 'Secret sum 999.00',
                    'Secret product': 'unknown-key-value',
                    'ticket': {'Secret product': 'nested'},
                    'document': {'another_secret': 'nested'},
                },
                request=request,
            )

        with (
            patch(
                'hasta_la_vista_money.receipts.services.fns_client.'
                'logger.warning',
            ) as warning,
            self.assertRaises(FNSReceiptNotReadyError),
        ):
            self._client(handler).fetch_receipt('qr')

        context = warning.call_args.kwargs
        self.assertEqual(context['status'], 'other')
        self.assertEqual(context['code'], 'other')
        self.assertTrue(context['has_message'])
        self.assertEqual(
            context['payload_keys'],
            ['code', 'document', 'message', 'status', 'ticket'],
        )
        self.assertEqual(context['ticket_keys'], [])
        self.assertEqual(context['document_keys'], [])
        serialized_context = repr(context)
        self.assertNotIn('7701234567', serialized_context)
        self.assertNotIn('123456', serialized_context)
        self.assertNotIn('Secret product', serialized_context)
        self.assertNotIn('Secret sum', serialized_context)
        self.assertNotIn('another_secret', serialized_context)

    def test_exhausted_poll_rejects_unknown_numeric_status_and_code(
        self,
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith('/mobile/users/lkfl/auth'):
                return httpx.Response(
                    200,
                    json={'sessionId': 'session-secret-id'},
                    request=request,
                )
            if request.url.path.endswith('/ticket'):
                return httpx.Response(
                    200,
                    json={'id': 'ticket-42'},
                    request=request,
                )
            return httpx.Response(
                200,
                json={'status': 42, 'code': 137},
                request=request,
            )

        with (
            patch(
                'hasta_la_vista_money.receipts.services.fns_client.'
                'logger.warning',
            ) as warning,
            self.assertRaises(FNSReceiptNotReadyError),
        ):
            self._client(handler).fetch_receipt('qr')

        context = warning.call_args.kwargs
        self.assertEqual(context['status'], 'other')
        self.assertEqual(context['code'], 'other')
        self.assertFalse(context['has_message'])
        self.assertNotIn('137', repr(context))

    def test_rate_limit_carries_retry_after_seconds(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                status_code=429,
                headers={'retry-after': '45'},
                request=request,
            )

        with self.assertRaises(FNSRateLimitError) as raised:
            self._client(handler).fetch_receipt('qr')

        self.assertEqual(raised.exception.retry_after, 45)
