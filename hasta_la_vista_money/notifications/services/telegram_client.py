import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final
from urllib.parse import urlsplit

import httpx
from django.conf import settings

from hasta_la_vista_money import constants

_BOT_TOKEN_URL_RE: Final = re.compile(r'/bot[^/\s]+/')
_REDACTED_BOT_SEGMENT: Final = '/bot<redacted>/'


class TelegramTokenRedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if '/bot' in message:
            record.msg = _BOT_TOKEN_URL_RE.sub(_REDACTED_BOT_SEGMENT, message)
            record.args = ()
        return True


def _install_log_redaction() -> None:
    for logger_name in ('httpx', 'httpcore'):
        target = logging.getLogger(logger_name)
        if not any(
            isinstance(flt, TelegramTokenRedactionFilter)
            for flt in target.filters
        ):
            target.addFilter(TelegramTokenRedactionFilter())


_install_log_redaction()

_HTTP_TOO_MANY_REQUESTS: Final = 429
_HTTP_FORBIDDEN: Final = 403
_HTTP_BAD_REQUEST: Final = 400
_HTTP_SERVER_ERROR_MIN: Final = 500
_PERMANENT_BLOCK_MARKERS: Final = (
    'chat not found',
    'bot was blocked',
    'user is deactivated',
    'bot was kicked',
)


class TelegramBotAPIError(Exception):
    def __init__(
        self,
        description: str,
        *,
        status_code: int | None = None,
        retry_after: int | None = None,
        retryable: bool = False,
        is_permanent_blocked: bool = False,
        is_uncertain: bool = False,
        migrate_to_chat_id: int | None = None,
    ) -> None:
        super().__init__(description)
        self.description = description
        self.status_code = status_code
        self.retry_after = retry_after
        self.retryable = retryable
        self.is_permanent_blocked = is_permanent_blocked
        self.is_uncertain = is_uncertain
        self.migrate_to_chat_id = migrate_to_chat_id


class TelegramFileTooLargeError(TelegramBotAPIError):
    pass


def format_delivery_error(exc: TelegramBotAPIError) -> str:
    if exc.is_permanent_blocked:
        return f'blocked: {exc.description}'
    if exc.retryable:
        suffix = (
            f' retry_after={exc.retry_after}'
            if exc.retry_after is not None
            else ''
        )
        return f'retryable:{suffix} {exc.description}'.strip()
    if exc.is_uncertain:
        return f'uncertain: {exc.description}'
    return exc.description


def _bot_token() -> str:
    return str(getattr(settings, 'TELEGRAM_BOT_TOKEN', '') or '').strip()


def _api_base_url() -> str:
    raw = str(
        getattr(
            settings,
            'TELEGRAM_API_BASE_URL',
            'https://api.telegram.org',
        )
        or 'https://api.telegram.org',
    ).strip()
    return raw.rstrip('/')


def _timeout_seconds() -> float:
    return float(getattr(settings, 'TELEGRAM_TIMEOUT_SECONDS', 10.0))


def _proxy_url() -> str | None:
    raw = str(getattr(settings, 'TELEGRAM_PROXY_URL', '') or '').strip()
    if not raw:
        return None
    if '://' not in raw:
        msg = (
            'Unsupported Telegram proxy URL scheme. '
            'Allowed: http, https, socks5, socks5h'
        )
        raise TelegramBotAPIError(msg)
    try:
        parsed = urlsplit(raw)
        scheme = parsed.scheme.lower()
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError:
        msg = 'Invalid Telegram proxy URL'
        raise TelegramBotAPIError(msg) from None
    if scheme not in constants.TELEGRAM_PROXY_ALLOWED_SCHEMES:
        msg = (
            'Unsupported Telegram proxy URL scheme. '
            'Allowed: http, https, socks5, socks5h'
        )
        raise TelegramBotAPIError(msg)
    if not hostname:
        msg = 'Invalid Telegram proxy URL'
        raise TelegramBotAPIError(msg) from None
    return raw


def _is_permanent_block(status_code: int, description: str) -> bool:
    if status_code == _HTTP_FORBIDDEN:
        return True
    if status_code == _HTTP_BAD_REQUEST:
        lowered = description.lower()
        return any(marker in lowered for marker in _PERMANENT_BLOCK_MARKERS)
    return False


def _read_stream_with_limit(response: httpx.Response, limit: int) -> bytes:
    if response.status_code >= _HTTP_BAD_REQUEST:
        msg = f'HTTP {response.status_code}'
        raise TelegramBotAPIError(
            msg,
            status_code=response.status_code,
            retryable=response.status_code >= _HTTP_SERVER_ERROR_MIN,
        )
    content_length = response.headers.get('content-length')
    if content_length:
        try:
            declared = int(content_length)
        except ValueError:
            declared = 0
        if declared > limit:
            msg = 'Telegram file exceeds size limit'
            raise TelegramFileTooLargeError(msg)
    buffer = bytearray()
    for chunk in response.iter_bytes(
        chunk_size=constants.TELEGRAM_RECEIPT_DOWNLOAD_CHUNK_SIZE,
    ):
        buffer.extend(chunk)
        if len(buffer) > limit:
            msg = 'Telegram file exceeds size limit'
            raise TelegramFileTooLargeError(msg)
    return bytes(buffer)


class TelegramBotClient:
    def is_configured(self) -> bool:
        return bool(_bot_token())

    def _call(
        self,
        method: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        token = _bot_token()
        if not token:
            msg = 'Telegram bot token is not configured'
            raise TelegramBotAPIError(msg)
        url = f'{_api_base_url()}/bot{token}/{method}'
        proxy_url = _proxy_url()
        try:
            with httpx.Client(
                timeout=_timeout_seconds(),
                proxy=proxy_url,
            ) as client:
                response = client.post(url, json=payload)
        except (httpx.ConnectTimeout, httpx.ConnectError) as exc:
            msg_0 = f'connect_error: {type(exc).__name__}'
            raise TelegramBotAPIError(
                msg_0,
                retryable=True,
                is_uncertain=False,
            ) from exc
        except (
            httpx.ReadTimeout,
            httpx.WriteTimeout,
            httpx.PoolTimeout,
            httpx.RemoteProtocolError,
        ) as exc:
            msg_0 = f'uncertain_timeout: {type(exc).__name__}'
            raise TelegramBotAPIError(
                msg_0,
                retryable=False,
                is_uncertain=True,
            ) from exc
        except httpx.HTTPError as exc:
            msg_0 = f'http_error: {type(exc).__name__}'
            raise TelegramBotAPIError(
                msg_0,
                retryable=False,
                is_uncertain=True,
            ) from exc

        try:
            data = response.json()
        except ValueError as exc:
            msg_0 = f'invalid_json_status_{response.status_code}'
            raise TelegramBotAPIError(
                msg_0,
                status_code=response.status_code,
                retryable=response.status_code >= _HTTP_SERVER_ERROR_MIN,
            ) from exc

        if isinstance(data, dict) and data.get('ok') is True:
            result = data.get('result')
            return result if isinstance(result, dict) else {}

        description = (
            str(data.get('description') or f'HTTP {response.status_code}')
            if isinstance(data, dict)
            else f'HTTP {response.status_code}'
        )
        raw_parameters = (
            data.get('parameters') if isinstance(data, dict) else None
        )
        parameters = raw_parameters if isinstance(raw_parameters, dict) else {}
        self._raise_for_api_error(
            status_code=response.status_code,
            description=description,
            parameters=parameters,
        )
        raise AssertionError('unreachable')

    @staticmethod
    def _raise_for_api_error(
        *,
        status_code: int,
        description: str,
        parameters: dict[str, Any],
    ) -> None:
        raw_retry_after = parameters.get('retry_after')
        retry_after = (
            raw_retry_after
            if isinstance(raw_retry_after, int)
            and not isinstance(raw_retry_after, bool)
            else None
        )
        raw_migrate_to = parameters.get('migrate_to_chat_id')
        migrate_to_chat_id = (
            raw_migrate_to
            if isinstance(raw_migrate_to, int)
            and not isinstance(raw_migrate_to, bool)
            and raw_migrate_to < 0
            else None
        )

        if migrate_to_chat_id is not None:
            raise TelegramBotAPIError(
                description,
                status_code=status_code,
                migrate_to_chat_id=migrate_to_chat_id,
            )
        if status_code == _HTTP_TOO_MANY_REQUESTS:
            raise TelegramBotAPIError(
                description,
                status_code=status_code,
                retry_after=retry_after,
                retryable=True,
            )
        if _is_permanent_block(status_code, description):
            raise TelegramBotAPIError(
                description,
                status_code=status_code,
                is_permanent_blocked=True,
            )
        if status_code >= _HTTP_SERVER_ERROR_MIN:
            raise TelegramBotAPIError(
                description,
                status_code=status_code,
                retryable=True,
            )
        raise TelegramBotAPIError(
            description,
            status_code=status_code,
        )

    def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str | None = 'HTML',
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {'chat_id': chat_id, 'text': text}
        if parse_mode:
            payload['parse_mode'] = parse_mode
        if reply_markup is not None:
            payload['reply_markup'] = reply_markup
        return self._call('sendMessage', payload)

    def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str = '',
        show_alert: bool = False,
    ) -> None:
        payload: dict[str, Any] = {
            'callback_query_id': callback_query_id,
            'show_alert': show_alert,
        }
        if text:
            payload['text'] = text
        self._call('answerCallbackQuery', payload)

    def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str | None = 'HTML',
    ) -> None:
        payload: dict[str, Any] = {
            'chat_id': chat_id,
            'message_id': message_id,
            'text': text,
        }
        if parse_mode:
            payload['parse_mode'] = parse_mode
        if reply_markup is not None:
            payload['reply_markup'] = reply_markup
        self._call('editMessageText', payload)

    def edit_message_reply_markup(
        self,
        chat_id: int,
        message_id: int,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            'chat_id': chat_id,
            'message_id': message_id,
            'reply_markup': (
                reply_markup
                if reply_markup is not None
                else {'inline_keyboard': []}
            ),
        }
        self._call('editMessageReplyMarkup', payload)

    def set_my_commands(
        self,
        commands: Sequence[Mapping[str, str]],
    ) -> bool:
        self._call(
            'setMyCommands',
            {
                'commands': [
                    {
                        'command': str(item['command']),
                        'description': str(item['description']),
                    }
                    for item in commands
                ],
            },
        )
        return True

    def set_webhook(self, url: str, *, secret_token: str) -> bool:
        self._call(
            'setWebhook',
            {
                'url': url,
                'secret_token': secret_token,
                'allowed_updates': ['message', 'callback_query'],
            },
        )
        return True

    def get_webhook_info(self) -> dict[str, Any]:
        return self._call('getWebhookInfo', {})

    def delete_webhook(self) -> bool:
        self._call('deleteWebhook', {})
        return True

    def get_file(self, file_id: str) -> dict[str, Any]:
        return self._call('getFile', {'file_id': file_id})

    def download_file(
        self,
        file_path: str,
        *,
        max_bytes: int | None = None,
    ) -> bytes:
        token = _bot_token()
        if not token:
            msg = 'Telegram bot token is not configured'
            raise TelegramBotAPIError(msg)
        limit = (
            max_bytes
            if max_bytes is not None
            else constants.MAX_RECEIPT_IMAGE_SIZE
        )
        normalized = file_path.strip()
        if (
            not normalized
            or normalized.startswith('/')
            or '..' in normalized.split('/')
            or '\\' in normalized
        ):
            msg = 'Invalid Telegram file path'
            raise TelegramBotAPIError(msg)
        url = f'{_api_base_url()}/file/bot{token}/{normalized}'
        proxy_url = _proxy_url()
        try:
            with (
                httpx.Client(
                    timeout=constants.TELEGRAM_RECEIPT_DOWNLOAD_TIMEOUT_SECONDS,
                    proxy=proxy_url,
                ) as client,
                client.stream('GET', url) as response,
            ):
                return _read_stream_with_limit(response, limit)
        except TelegramBotAPIError:
            raise
        except (httpx.ConnectTimeout, httpx.ConnectError) as exc:
            msg_0 = f'connect_error: {type(exc).__name__}'
            raise TelegramBotAPIError(
                msg_0,
                retryable=True,
                is_uncertain=False,
            ) from exc
        except httpx.HTTPError as exc:
            msg_0 = f'http_error: {type(exc).__name__}'
            raise TelegramBotAPIError(
                msg_0,
                retryable=False,
                is_uncertain=True,
            ) from exc
