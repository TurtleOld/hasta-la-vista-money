"""Application-wide constants grouped by domain."""

import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from django.utils.translation import gettext_lazy as _

GROUPED_DECIMAL_PATTERN: Final = (
    r'[+-]?[0-9]{1,3}(?:[ \xa0\u202f][0-9]{3})+(?:[.,][0-9]*)?'
)
DECIMAL_INPUT_PATTERN: Final = r'[+-]?(?:[0-9]+(?:[.,][0-9]*)?|[.,][0-9]+)'
DECIMAL_GROUPING_TRANSLATION: Final = str.maketrans('', '', ' \xa0\u202f')

NAME_SELLER: Final = 'user'
RETAIL_PLACE_ADDRESS: Final = 'retailPlaceAddress'
RETAIL_PLACE: Final = 'retailPlace'
RECEIPT_DATE_TIME: Final = 'dateTime'
NUMBER_RECEIPT: Final = 'fiscalDocumentNumber'
NUMBER_RECEIPT_ID: Final = 'documentId'
OPERATION_TYPE: Final = 'operationType'
TOTAL_SUM: Final = 'totalSum'
PRODUCT_NAME: Final = 'name'
PRICE: Final = 'price'
QUANTITY: Final = 'quantity'
AMOUNT: Final = 'sum'
NDS_TYPE: Final = 'nds'
NDS_SUM: Final = 'ndsSum'
NDS10: Final = 'nds10'
NDS20: Final = 'nds18'
ITEMS_PRODUCT: Final = 'items'

RECEIPT_OPERATION_PURCHASE: Final = 1
RECEIPT_OPERATION_RETURN: Final = 2
RECEIPT_OPERATION_SALE_WIN: Final = 3
RECEIPT_OPERATION_SALE_WIN_RETURN: Final = 4

RECEIPT_ALREADY_EXISTS: Final = _('Такой чек уже существует!')
RECEIPT_BE_ADDED: Final = _('Чек успешно добавлен!')
RECEIPT_CANNOT_BE_ADDED: Final = _(
    'Чек не корректен, перепроверьте в приложении налоговой!',
)
SUCCESS_MESSAGE_UPDATE_RECEIPT: Final = _('Чек успешно обновлен!')
RECEIPT_NOT_ACCEPTED: Final = _(
    'Чек не прошёл валидацию! '
    'Вероятно он ещё не попал в базу данных налоговой! '
    'Обычно чек попадает в базу не позже суток. '
    'Попробуйте позже или внесите данные вручную на сайте.',
)
RECEIPT_ATTENTION_REASON_TOTAL_MISMATCH: Final = _(
    'Сумма товарных строк не совпадает с итоговой суммой чека.',
)
QR_CODE_NOT_CONSIDERED: Final = _(
    'QR-код не считался, попробуйте ещё раз или воспользуйтесь '
    'сторонним приложением и передайте текст из QR-кода боту',
)
SUCCESS_MESSAGE_CREATE_RECEIPT: Final = _('Чек успешно добавлен!')
SUCCESS_MESSAGE_DELETE_RECEIPT: Final = _('Чек успешно удален!')
ERROR_PROCESSING_RECEIPT: Final = _('Ошибка обработки чека, попробуйте позже')
ERROR_MODEL_UNAVAILABLE: Final = _(
    'Сервис распознавания чеков недоступен. '
    'Проверьте настройки RECEIPT_INFERENCE_URL.',
)

RECEIPT_CATEGORY_NAME: Final = _('Покупки по чекам')
BALANCE_ADJUSTMENT_CATEGORY_NAME: Final = 'Корректировка остатка'
CATEGORY_TREE_MAX_DEPTH: Final = 3
RECEIPT_ADJUSTMENT_WARNING_AMOUNT: Final = Decimal('1.00')
RECEIPT_ADJUSTMENT_WARNING_RATIO: Final = Decimal('0.01')
RECEIPT_PROCESSING_POLL_INTERVAL: Final = '5s'
FNS_DIAGNOSTIC_BODY_MAX_LENGTH: Final = 1000
FNS_DIAGNOSTIC_LIST_ITEM_LIMIT: Final = 10
FNS_DIAGNOSTIC_FIELDS: Final = frozenset(
    {
        'code',
        'detail',
        'error',
        'errorcode',
        'errormessage',
        'message',
        'path',
        'reason',
        'requestid',
        'status',
        'timestamp',
        'traceid',
    },
)
FNS_DIAGNOSTIC_RESPONSE_HEADERS: Final = (
    'retry-after',
    'x-correlation-id',
    'x-request-id',
    'x-trace-id',
)
FNS_REDACTED_VALUE: Final = '[REDACTED]'
DEFAULT_PRODUCT_CATEGORY: Final = 'Прочее'
PRODUCT_NAME_EMBEDDING_DIMENSIONS: Final = 384
RECEIPT_PROCESSING_LOG_TASK_NAME: Final = (
    'receipts.process_receipt_processing_log'
)
RECEIPT_EXTERNAL_CATEGORY_TASK_NAME: Final = (
    'receipts.categorize_receipt_product'
)
RECEIPT_CATEGORY_MAX_RESPONSE_TOKENS: Final = 1000
RECEIPT_CATEGORY_RESPONSE_FORMAT: Final[dict[str, Any]] = {
    'type': 'json_schema',
    'json_schema': {
        'name': 'receipt_product_category',
        'strict': True,
        'schema': {
            'type': 'object',
            'properties': {
                'action': {
                    'type': 'string',
                    'enum': ['existing', 'new'],
                },
                'category': {'type': 'string'},
            },
            'required': ['action', 'category'],
            'additionalProperties': False,
        },
    },
}
RECEIPT_CATEGORY_TWIN_TASK_NAME: Final = (
    'receipts.find_category_merge_proposals'
)
RECEIPT_CATEGORY_TWIN_MAX_RESPONSE_TOKENS: Final = 4000
RECEIPT_CATEGORY_TWIN_RESPONSE_FORMAT: Final[dict[str, Any]] = {
    'type': 'json_schema',
    'json_schema': {
        'name': 'category_merge_pairs',
        'strict': True,
        'schema': {
            'type': 'object',
            'properties': {
                'pairs': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'properties': {
                            'first': {'type': 'string'},
                            'second': {'type': 'string'},
                        },
                        'required': ['first', 'second'],
                        'additionalProperties': False,
                    },
                },
            },
            'required': ['pairs'],
            'additionalProperties': False,
        },
    },
}
STARTER_PRODUCT_CATEGORIES: Final = (
    'Молочные продукты и яйца',
    'Мясо и птица',
    'Колбасы и деликатесы',
    'Рыба и морепродукты',
    'Овощи и фрукты',
    'Хлеб и выпечка',
    'Сладости и десерты',
    'Бакалея',
    'Снеки',
    'Напитки',
    'Алкоголь',
    'Готовая еда',
    'Бытовая химия',
    'Гигиена и косметика',
    'Лекарства',
    'Одежда и аксессуары',
    'Дом и хозтовары',
    'Техника и электроника',
    'Книги и досуг',
    'Услуги',
    'Прочее',
)

SUCCESS_MESSAGE_LOGIN: Final = _('Вы успешно авторизовались!')
SUCCESS_MESSAGE_REGISTRATION: Final = _('Регистрация прошла успешно!')
SUCCESS_MESSAGE_LOGOUT: Final = _(
    'Вы успешно вышли из своей учётной записи!',
)
USER_MUST_BE_AUTHENTICATED: Final = _('Пользователь должен быть авторизован')

SUCCESS_MESSAGE_ADDED_ACCOUNT: Final = _('Счёт успешно создан!')
SUCCESS_MESSAGE_CHANGED_ACCOUNT: Final = _('Счёт успешно изменён!')
SUCCESS_MESSAGE_DELETE_ACCOUNT: Final = _('Счёт успешно удалён!')
UNSUCCESSFULLY_MESSAGE_DELETE_ACCOUNT: Final = _(
    'Счёт не может быть удалён!',
)
ACCOUNT_HAS_MOVEMENTS_MESSAGE: Final = _(
    'Счёт не может быть удалён: по нему есть движения. '
    'Вместо удаления отправьте счёт в архив.',
)
ACCOUNT_ARCHIVE_NONZERO_BALANCE_MESSAGE: Final = _(
    'Архивировать можно только счёт с нулевым остатком. '
    'Сначала сделайте корректировку остатка до нуля.',
)
ACCOUNT_DEPOSIT_MANAGED_BY_DEPOSIT_MESSAGE: Final = _(
    'Счётом вклада можно управлять только через вклад.',
)
ACCOUNT_CLOSED_DEPOSIT_UNARCHIVE_MESSAGE: Final = _(
    'Счёт закрытого вклада нельзя вернуть из архива вручную. '
    'Аннулируйте закрытие вклада.',
)
SUCCESS_MESSAGE_ARCHIVE_ACCOUNT: Final = _('Счёт отправлен в архив.')
SUCCESS_MESSAGE_UNARCHIVE_ACCOUNT: Final = _('Счёт возвращён из архива.')
ANOTHER_ACCRUAL_ACCOUNT: Final = _(
    'Нельзя выбирать одинаковые счета для перевода.',
)
SUCCESS_MESSAGE_TRANSFER_MONEY: Final = _('Средства успешно переведены')
SUCCESS_MESSAGE_INSUFFICIENT_FUNDS: Final = _('Недостаточно средств')
ACCOUNT_FORM_NOTES: Final = _(
    'Введите заметку не более 250 символов. Поле необязательное!',
)

SUCCESS_CATEGORY_ADDED: Final = _('Категория добавлена!')
SUCCESS_EXPENSE_ADDED: Final = _('Операция расхода успешно добавлена!')
SUCCESS_INCOME_ADDED: Final = _('Операция дохода успешно добавлена!')

SUCCESS_MESSAGE_LOAN_CREATE: Final = _('Кредит успешно добавлен')
SUCCESS_MESSAGE_LOAN_DELETE: Final = _('Кредит успешно удалён')
UNSUCCESSFULLY_MESSAGE_LOAN_DELETE: Final = _(
    'Кредит не может быть удалён: его счёт используется в операциях.',
)
SUCCESS_MESSAGE_PAYMENT_MAKE: Final = _('Платеж успешно внесён')
SUCCESS_MESSAGE_PAYMENT_DELETE: Final = _('Платёж успешно удалён')
UNSUCCESSFULLY_MESSAGE_LOAN_DELETE_POSTED: Final = _(
    'Кредит нельзя удалить: сначала удалите проведённые платежи.',
)

FAMILY_INVITE_TTL: Final = timedelta(days=7)
FAMILY_SCOPE: Final = 'family'
GROUP_SCOPE_PREFIX: Final = 'group:'

SUCCESS_MESSAGE_CHANGED_PROFILE: Final = _('Профиль успешно обновлён!')
SUCCESS_MESSAGE_CHANGED_PASSWORD: Final = _(
    'Новый пароль успешно установлен!',
)

PASSWORD_RESET_EMAIL_SUBJECT: Final = _('Восстановление пароля')
PASSWORD_RESET_EMAIL_BODY: Final = _(
    'Здравствуйте!\n\n'
    'Вы запросили восстановление пароля в приложении '
    'Hasta La Vista, Money!\n'
    'Чтобы установить новый пароль, перейдите по ссылке:\n'
    '%(reset_url)s\n\n'
    'Если вы не запрашивали восстановление пароля, '
    'просто проигнорируйте это письмо.',
)
PASSWORD_RESET_TELEGRAM_BODY: Final = _(
    'Здравствуйте!\n\n'
    'Вы запросили восстановление пароля в приложении '
    'Hasta La Vista, Money!\n'
    'Чтобы установить новый пароль, перейдите по ссылке:\n'
    '%(reset_url)s\n\n'
    'Ссылка одноразовая и действует %(timeout_hours)s ч.\n\n'
    'Если вы не запрашивали сброс пароля — '
    'просто проигнорируйте это сообщение.',
)
PASSWORD_RESET_NEUTRAL_MESSAGE: Final = _(
    'Мы проверим данные, и если аккаунт существует, '
    'направим ссылку для сброса пароля.',
)
PASSWORD_RESET_RATE_LIMIT_MESSAGE: Final = _(
    'Слишком много попыток восстановления пароля. Попробуйте позже.',
)
PASSWORD_RESET_INVALID_LINK_MESSAGE: Final = _(
    'Ссылка для восстановления пароля недействительна или устарела.',
)
PASSWORD_RESET_UNAVAILABLE_MESSAGE: Final = _(
    'Восстановление пароля недоступно.',
)
RESET_LINK_FROM_EMAIL_FALLBACK: Final = 'noreply@localhost'
RESET_RATE_LIMIT_CACHE_KEY_PREFIX: Final = 'password_reset'
PASSWORD_RESET_URL_SCHEMES: Final = ('http', 'https')
PASSWORD_RESET_DELIVERY_WORKERS: Final = 2
PASSWORD_RESET_FAILURE_LIMIT: Final = 5
PASSWORD_RESET_COOLOFF_HOURS: Final = 1
PASSWORD_RESET_DEFAULT_TIMEOUT_SECONDS: Final = 259200
SECONDS_PER_HOUR: Final = 3600

SUCCESS_MESSAGE_CREATE_SELLER: Final = _(
    'Новый продавец успешно добавлен!',
)

SUCCESS_MESSAGE_UPDATE_SELLER: Final = _(
    'Данные продавца успешно обновлены!',
)

INVALID_FILE_FORMAT: Final = _('Неверный формат файла или пустые данные')

CREDIT_CARD_INCOME_BAN: Final = _(
    'На кредитную карту нельзя внести доход. Погашение проводите переводом '
    'со своего счёта, возврат покупки — чеком-возвратом.',
)
CREDIT_CARD_HAS_INCOME_BAN: Final = _(
    'Сначала перенесите доходы на другой счёт или удалите их — на кредитной '
    'карте доходов быть не может.',
)

ACCOUNT_TYPE_CREDIT: Final = 'Credit'
ACCOUNT_TYPE_CREDIT_CARD: Final = 'CreditCard'
ACCOUNT_TYPE_DEBIT: Final = 'Debit'
ACCOUNT_TYPE_DEBIT_CARD: Final = 'DebitCard'
ACCOUNT_TYPE_CASH: Final = 'CASH'
ACCOUNT_TYPE_DEPOSIT: Final = 'Deposit'
MIN_ANNUAL_RATE: Final = Decimal('0.01')
MIN_MONEY_AMOUNT: Final = Decimal('0.01')

ACCOUNT_TYPE_CHOICES: Final = (
    (ACCOUNT_TYPE_CREDIT, _('Кредитный счёт')),
    (ACCOUNT_TYPE_DEBIT, _('Дебетовый счёт')),
    (ACCOUNT_TYPE_CREDIT_CARD, _('Кредитная карта')),
    (ACCOUNT_TYPE_DEBIT_CARD, _('Дебетовая карта')),
    (ACCOUNT_TYPE_CASH, _('Наличные')),
    (ACCOUNT_TYPE_DEPOSIT, _('Вклад')),
)
CREDIT_ACCOUNT_TYPES: Final = frozenset(
    {ACCOUNT_TYPE_CREDIT, ACCOUNT_TYPE_CREDIT_CARD},
)
LIQUID_ACCOUNT_TYPES: Final = frozenset(
    {ACCOUNT_TYPE_DEBIT, ACCOUNT_TYPE_DEBIT_CARD, ACCOUNT_TYPE_CASH},
)
ASSET_ACCOUNT_TYPES: Final = LIQUID_ACCOUNT_TYPES | {ACCOUNT_TYPE_DEPOSIT}
MANUALLY_CREATABLE_ACCOUNT_TYPES: Final = (
    CREDIT_ACCOUNT_TYPES | LIQUID_ACCOUNT_TYPES
)

BALANCE_TREND_KIND_DEBIT: Final = 'debit'
BALANCE_TREND_KIND_CREDIT: Final = 'credit'
BALANCE_TREND_KIND_DEPOSIT: Final = 'deposit'
BALANCE_TREND_KINDS: Final = (
    BALANCE_TREND_KIND_DEBIT,
    BALANCE_TREND_KIND_CREDIT,
    BALANCE_TREND_KIND_DEPOSIT,
)

SUCCESS_CODE: Final = 200
REDIRECTS: Final = 302
NOT_FOUND: Final = 404
TOO_MANY_REQUESTS: Final = 429
SERVER_ERROR: Final = 500

ACCOUNT_SERVICE_PROVIDER: Final = 'ApplicationContainer.core.account_service'

ZERO: Final = 0
ONE: Final = 1
TWO: Final = 2
THREE: Final = 3
FIVE: Final = 5
SIX: Final = 6
TEN: Final = 10
TWELVE: Final = 12
TWENTY: Final = 20
THIRTY: Final = 30
THIRTY_ONE: Final = 31
THIRTY_TWO: Final = 32
FORTY: Final = 40
FIFTY: Final = 50
SIXTY: Final = 60
SEVENTY: Final = 70
EIGHTY: Final = 80
NINTY: Final = 90
ONE_HUNDRED: Final = 100
ONE_HUNDRED_TEN: Final = 110
ONE_HUNDRED_FIFTY: Final = 150
TWO_HUNDRED: Final = 200
TWO_HUNDRED_FIFTY: Final = 250
THREE_HUNDRED_SIXTY_FIVE: Final = 365

NUMBER_FIRST_MONTH_YEAR: Final = 1
NUMBER_SECOND_MONTH_YEAR: Final = 2
NUMBER_THIRD_MONTH_YEAR: Final = 3
NUMBER_FOURTH_MONTH_YEAR: Final = 4
NUMBER_FIFTH_MONTH_YEAR: Final = 5
NUMBER_SIXTH_MONTH_YEAR: Final = 6
NUMBER_SEVENTH_MONTH_YEAR: Final = 7
NUMBER_EIGHTH_MONTH_YEAR: Final = 8
NUMBER_NINTH_MONTH_YEAR: Final = 9
NUMBER_TENTH_MONTH_YEAR: Final = 10
NUMBER_ELEVENTH_MONTH_YEAR: Final = 11
NUMBER_TWELFTH_MONTH_YEAR: Final = 12

DAY_MINUS_HOUR: Final = 23
MINUTE_MINUS_ONE: Final = 59
SECOND_MINUS_ONE: Final = 59
ONE_SECOND: Final = 1
TODAY_MINUS_FIVE_YEARS: Final = 23

PERCENT_TO_DECIMAL: Final = 100
PERCENTAGE_MULTIPLIER: Final = 100
MONEY_PLUS_SIGN: Final = '+'
MONEY_MINUS_SIGN: Final = '\u2212'
MONTHS_IN_YEAR: Final = 12
EXPENSE_MOVING_AVERAGE_WINDOW_MONTHS: Final = 3

GRACE_PERIOD_MONTHS_SBERBANK: Final = 3
GRACE_PERIOD_DAYS_RAIFFEISENBANK: Final = 110
RAIFFEISEN_GRACE_CASH_LIMIT: Final = Decimal(50000)
STATEMENT_DAY_NUMBER: Final = 2
MIN_PAYMENT_PERCENTAGE: Final = 0.03
PAYMENT_DUE_DAYS: Final = 20
STATEMENT_DATES_COUNT: Final = 3

NDS_RATE_10_PERCENT: Final = 10
NDS_RATE_20_PERCENT: Final = 20

AI_TEMPERATURE: Final = 0.6

RECENT_ITEMS_LIMIT: Final = 5
PAGINATE_BY_DEFAULT: Final = 10
STATEMENT_RECONCILIATION_PAGE_SIZE: Final = 25
STATEMENT_OUTCOME_ALL: Final = 'all'
STATEMENT_RETENTION_DAYS: Final = 30
STATEMENT_RETENTION_DAYS_MIN: Final = 1
STATEMENT_RETENTION_DAYS_MAX: Final = 365
STATEMENT_TRANSFER_DATE_WINDOW_DAYS: Final = 1
STATEMENT_MANUAL_LINK_WINDOW_DAYS: Final = 7
STATEMENT_UPLOAD_STALE_MINUTES: Final = 30
STATEMENT_IMPORT_MAX_RETRIES: Final = 3
STATEMENT_IMPORT_RETRY_DELAY_SECONDS: Final = 60
STATEMENT_AUDIT_SCAN_CHUNK_SIZE: Final = 500
TOP_CATEGORIES_LIMIT: Final = 10
RECEIPTS_DISTINCT_LIMIT: Final = 10
TRANSFER_MONEY_LOG_LIMIT: Final = 10
RECEIPT_ANALYTICS_TREND_TOP_CATEGORIES: Final = 5
RECEIPT_ANALYTICS_TOP_LIMIT: Final = 10
RECEIPT_ANALYTICS_PURCHASES_LIMIT: Final = 50
RECENT_RECEIPTS_LIMIT: Final = 20
TRANSFER_LOG_LIMIT: Final = 20
DASHBOARD_CACHE_TIMEOUT: Final = 300
DASHBOARD_COMPARISON_CACHE_TIMEOUT: Final = 120
DASHBOARD_DEFAULT_WIDGET_WIDTH: Final = 6
DASHBOARD_DEFAULT_WIDGET_HEIGHT: Final = 320
DEFAULT_DASHBOARD_WIDGET_TYPES: Final[tuple[str, ...]] = (
    'expenses_chart',
    'hot_budget_categories',
    'comparison',
    'top_categories',
)
STATISTICS_CACHE_TIMEOUT: Final = 600

STATISTICS_MONTHS_COUNT: Final = 6
STATISTICS_YEAR_MONTHS_COUNT: Final = 12
DAYS_IN_MONTH_APPROXIMATE: Final = 30
DAYS_FOR_NEXT_MONTH_CALC: Final = 32

MAX_DIGITS_DECIMAL_FIELD: Final = 10
FORMSET_EXTRA_DEFAULT: Final = 1

MAX_FILE_SIZE_MB: Final = 5
BYTES_IN_KB: Final = 1024
KB_IN_MB: Final = 1024
MAX_FILE_SIZE_BYTES: Final = MAX_FILE_SIZE_MB * KB_IN_MB * BYTES_IN_KB

TOLERANCE_SMALL: Final = 0.01
TOLERANCE_MEDIUM: Final = 0.1
DECIMAL_PLACES_PRECISION: Final = 2
DECIMAL_PLACES_ROUNDING: Final = 1

ANNUITY_MONTHLY_PAYMENT_100K_12M: Final = 8884.88
ANNUITY_TOTAL_PAYMENT_100K_12M: Final = 106618.53
ANNUITY_OVERPAYMENT_100K_12M: Final = 6618.53
ANNUITY_FIRST_PAYMENT_100K_12M: Final = 8884.88
ANNUITY_FIRST_INTEREST_100K_12M: Final = 1000.0
ANNUITY_FIRST_PRINCIPAL_100K_12M: Final = 7884.88

DIFF_PRINCIPAL_PAYMENT_100K_12M: Final = 8333.33
DIFF_FIRST_INTEREST_100K_12M: Final = 1000.0
DIFF_FIRST_PAYMENT_100K_12M: Final = 9333.33
DIFF_LAST_INTEREST_100K_12M: Final = 83.33
DIFF_LAST_PAYMENT_100K_12M: Final = 8416.67

HTML5_DATE_INPUT_FORMAT: Final = '%d/%m/%Y'
HTML5_DATE_INPUT_VALUE_FORMAT: Final = '%Y-%m-%d'
HTML5_DATE_INPUT_FORMATS: Final[tuple[str, ...]] = (
    '%d/%m/%Y',
    '%Y-%m-%d',
)
HTML5_DATETIME_LOCAL_INPUT_FORMAT: Final = '%Y-%m-%dT%H:%M'
HTML5_DATETIME_LOCAL_INPUT_FORMATS: Final[tuple[str, ...]] = (
    '%Y-%m-%dT%H:%M',
    '%Y-%m-%dT%H:%M:%S',
)
STATEMENT_DATE_FORMAT: Final = '%d.%m.%Y'

DEFAULT_TIMEZONE_NAME: Final = 'Europe/Moscow'

TODAY: Final = datetime.now(tz=UTC).date()
CURRENT_YEAR: Final = datetime.now(tz=UTC).year

MONTH_NUMBERS: Final = {
    'Январь': 1,
    'Февраль': 2,
    'Март': 3,
    'Апрель': 4,
    'Май': 5,
    'Июнь': 6,
    'Июль': 7,
    'Август': 8,
    'Сентябрь': 9,
    'Октябрь': 10,
    'Ноябрь': 11,
    'Декабрь': 12,
}

MONTH_NAMES: Final = {
    1: _('Январь'),
    2: _('Февраль'),
    3: _('Март'),
    4: _('Апрель'),
    5: _('Май'),
    6: _('Июнь'),
    7: _('Июль'),
    8: _('Август'),
    9: _('Сентябрь'),
    10: _('Октябрь'),
    11: _('Ноябрь'),
    12: _('Декабрь'),
}

SESSION_COOKIE_AGE: Final = 60 * 60 * 24 * 30
ANALYTICS_CURRENCY_SESSION_KEY: Final = 'analytics_currency'
ANALYTICS_CURRENCY_PARAM: Final = 'currency'
BUDGET_SCOPE_SESSION_KEY: Final = 'budget_scope'
SESSION_KEY_TELEGRAM_LINK: Final = 'telegram_link_data'
SESSION_KEY_FAMILY_TELEGRAM_LINK: Final = 'family_telegram_link_data'
SESSION_KEY_TELEGRAM_WEBHOOK_INFO: Final = 'telegram_webhook_status'

SUCCESS_WEBHOOKS: Final = 'Webhook processed successfully'

TEST_DATE_STRING: Final = '2023-10-01'

TEST_LOAN_AMOUNT_SMALL: Final = 1000
TEST_LOAN_AMOUNT_MEDIUM: Final = 10000
TEST_LOAN_AMOUNT_LARGE: Final = 100000
TEST_INTEREST_RATE_LOW: Final = 5.0
TEST_INTEREST_RATE_MEDIUM: Final = 5.5
TEST_INTEREST_RATE_HIGH: Final = 12.0
TEST_INTEREST_RATE_EXTRA_HIGH: Final = 12.5
TEST_PERIOD_SHORT: Final = 1
TEST_PERIOD_MEDIUM: Final = 6
TEST_PERIOD_LONG: Final = 12
TEST_ACCOUNT_BALANCE: Final = 5000
TEST_PAYMENT_AMOUNT: Final = 1000
TEST_PAYMENT_INTEREST: Final = 100
TEST_PAYMENT_PRINCIPAL: Final = 900
TEST_PAYMENT_BALANCE: Final = 9000

ISSUE_TRACKER_URL: Final = (
    'https://github.com/TurtleOld/hasta-la-vista-money/issues'
)
RECEIPT_PROCESSING_MAX_RETRIES: Final = 3
RECEIPT_PROCESSING_RETRY_BASE_SECONDS: Final = 60
RECEIPT_PROCESSING_RETRY_JITTER_SECONDS: Final = 30
RECEIPT_PROCESSING_RETRY_MAX_COUNTDOWN_SECONDS: Final = 600
RECEIPT_PROCESSING_LOG_ID_MAX_DIGITS: Final = 18

BANK_STATEMENT_UPLOAD_DIR: Final = 'bank_statements'
RECEIPT_PROCESSING_UPLOAD_DIR: Final = 'receipt_processing_logs'

CSV_FORMULA_PREFIXES: Final = ('=', '+', '-', '@', '\t', '\r')
PDF_SIGNATURE: Final = b'%PDF-'

CBR_ACCOUNT_DIGITS: Final = 20
CBR_CURRENCY_ACCOUNT_SLICE: Final = slice(5, 8)
CBR_CURRENCY_CODES: Final[dict[str, str]] = {
    '810': 'RUB',
    '840': 'USD',
    '978': 'EUR',
}
STATEMENT_CURRENCY_LABEL: Final[re.Pattern[str]] = re.compile(
    r'валюта\s*(?::\s*|\n\s*)',
    re.IGNORECASE,
)
STATEMENT_CURRENCY_WINDOW: Final = 400
STATEMENT_CURRENCY_NAMES: Final[tuple[tuple[str, str], ...]] = (
    ('российский рубль', 'RUB'),
    ('рубль', 'RUB'),
    ('rub', 'RUB'),
    ('rur', 'RUB'),
    ('доллар сша', 'USD'),
    ('доллар', 'USD'),
    ('usd', 'USD'),
    ('евро', 'EUR'),
    ('eur', 'EUR'),
)
OZON_PERIOD_PATTERN: Final[re.Pattern[str]] = re.compile(
    r'Период выписки:\s*(\d{2}\.\d{2}\.\d{4})'
    r'\s*[–—-]\s*(\d{2}\.\d{2}\.\d{4})',
)
OZON_ACCOUNT_PATTERN: Final[re.Pattern[str]] = re.compile(
    r'Номер лицевого сч[её]та:[\s\S]{0,40}?(\d{20})',
)
OZON_CLOSING_PATTERN: Final[re.Pattern[str]] = re.compile(
    r'Исходящий остаток:\s*([+-]?\s*\d[\d\s\xa0]*[.,]\d{2})',
)

MERCHANT_KEY_WRAPPER_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r'\bоплата покупки(?: по карте)?\b', re.IGNORECASE),
    re.compile(r'\bоплата по карте\b', re.IGNORECASE),
    re.compile(r'\bоперация по карте\b', re.IGNORECASE),
    re.compile(r'\bсо сч[её]та\s*:\s*\S*', re.IGNORECASE),
    re.compile(r'\bосуществл[её]н\s+через\s+сбп\b', re.IGNORECASE),
    re.compile(r'\bчерез\s+сбп\b', re.IGNORECASE),
    re.compile(r'\bбез\s+ндс\b', re.IGNORECASE),
)
MERCHANT_KEY_TECHNICAL_TOKENS: Final[frozenset[str]] = frozenset(
    {'PMP', '3DI2', 'SBP', 'NO3DS', 'NOCVC'},
)
MERCHANT_KEY_CURRENCY_TOKENS: Final[frozenset[str]] = frozenset(
    {'RUB', 'RUR', 'USD', 'EUR', 'KZT', 'BYN', 'UAH', 'РУБ', 'Р'},
)
MERCHANT_KEY_STORE_TYPE_TOKENS: Final[frozenset[str]] = frozenset(
    {
        'SUPERMARKET',
        'MINIMARKET',
        'ГИПЕРМАРКЕТ',
        'СУПЕРМАРКЕТ',
        'МИНИМАРКЕТ',
        'УНИВЕРСАМ',
    },
)
MERCHANT_KEY_CITY_TOKENS: Final[frozenset[str]] = frozenset(
    {
        'MOSCOW',
        'MOSKVA',
        'МОСКВА',
        'SPB',
        'SANKT',
        'PETERSBURG',
        'САНКТ',
        'ПЕТЕРБУРГ',
        'NOVOSIBIRSK',
        'НОВОСИБИРСК',
        'EKATERINBURG',
        'ЕКАТЕРИНБУРГ',
        'KAZAN',
        'КАЗАНЬ',
        'NIZHNY',
        'NOVGOROD',
        'НИЖНИЙ',
        'НОВГОРОД',
        'SAMARA',
        'САМАРА',
        'OMSK',
        'ОМСК',
        'ROSTOV',
        'РОСТОВ',
        'UFA',
        'УФА',
        'KRASNOYARSK',
        'КРАСНОЯРСК',
        'VORONEZH',
        'ВОРОНЕЖ',
        'PERM',
        'ПЕРМЬ',
        'VOLGOGRAD',
        'ВОЛГОГРАД',
        'CHELYABINSK',
        'ЧЕЛЯБИНСК',
        'KOROLYOV',
        'KOROLEV',
        'КОРОЛЁВ',
        'KRASNODAR',
        'КРАСНОДАР',
        'SOCHI',
        'СОЧИ',
        'TYUMEN',
        'ТЮМЕНЬ',
        'IRKUTSK',
        'ИРКУТСК',
        'SARATOV',
        'САРАТОВ',
        'TOLYATTI',
        'ТОЛЬЯТТИ',
        'IZHEVSK',
        'ИЖЕВСК',
        'ULYANOVSK',
        'УЛЬЯНОВСК',
        'TVER',
        'ТВЕРЬ',
        'YAROSLAVL',
        'ЯРОСЛАВЛЬ',
        'VLADIVOSTOK',
        'ВЛАДИВОСТОК',
        'KHABAROVSK',
        'ХАБАРОВСК',
    },
)
MERCHANT_KEY_COUNTRY_TOKENS: Final[frozenset[str]] = frozenset(
    {
        'RU',
        'RUS',
        'RUSSIA',
        'РФ',
        'РОССИЯ',
        'USA',
        'US',
        'UAE',
        'ОАЭ',
        'TURKEY',
        'TUR',
        'KAZAKHSTAN',
        'KZ',
        'BELARUS',
        'BY',
        'CYPRUS',
        'GERMANY',
        'DE',
        'GEORGIA',
        'ARMENIA',
    },
)
MERCHANT_KEY_PERSON_TRANSFER_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r'\bc2c\b', re.IGNORECASE),
    re.compile(r'\bown_c2c\b', re.IGNORECASE),
    re.compile(r'\bперевод\w*', re.IGNORECASE),
    re.compile(r'\bмежду\s+(?:своими\s+)?сч[её]тами\b', re.IGNORECASE),
    re.compile(
        r'(?<!\d)(?:\+7|8)[\s\-()]*\d{3}[\s\-()]*\d{3}[\s\-()]*\d{2}'
        r'[\s\-()]*\d{2}(?!\d)',
    ),
)
MERCHANT_KEY_MARKETPLACE_ALIASES: Final[dict[str, str]] = {
    'OZONRU': 'OZON',
}
MERCHANT_KEY_MARKETPLACES: Final[frozenset[str]] = frozenset(
    {
        'OZON',
        'OZONRU',
        'WILDBERRIES',
        'WB',
        'YANDEX MARKET',
        'YANDEXMARKET',
        'ALIEXPRESS',
        'KUPERVIP',
        'SAMOKAT',
        'MEGAMARKET',
        'SBERMARKET',
        'AVITO',
        'DETMIR',
    },
)
MERCHANT_KEY_MIN_LETTERS: Final = 4
BANK_STATEMENT_ROW_KINDS_WITHOUT_MERCHANT: Final = frozenset(
    {'c2c', 'own_c2c'},
)

MERCHANT_SIMILARITY_MINIMUM: Final = 0.4
MERCHANT_SIMILARITY_CONFIDENT: Final = 0.7
MERCHANT_SIMILARITY_LEAD: Final = 0.15
MERCHANT_SIMILARITY_CANDIDATES: Final = 3

PRODUCTION_CALENDAR_MAX_PAYLOAD_BYTES: Final = 1 << 20
PRODUCTION_CALENDAR_DNS_WORKERS: Final = 2
WEEKEND_DAYS: Final[frozenset[int]] = frozenset({5, 6})
PRODUCTION_CALENDAR_ROLL_SEARCH_MARGIN_DAYS: Final = 10
PRODUCTION_CALENDAR_PREPARATION_ATTEMPTS: Final = 2
RECURRING_CALENDAR_EXTRA_YEAR_LIMIT: Final = 10

PAYMENT_CALENDAR_CREDIT_CARD: Final = 'credit_card'
PAYMENT_CALENDAR_LOAN: Final = 'loan'
PAYMENT_CALENDAR_RECURRING: Final = 'recurring'

UPCOMING_PAYMENTS_HORIZON_DAYS: Final = 14
UPCOMING_PAYMENTS_LIMIT: Final = 5
UPCOMING_PAYMENTS_URGENT_DAYS: Final = 3

RECURRING_HORIZON_MONTHS: Final = 6
RECURRING_UPCOMING_DAYS: Final = 30
RECURRING_PREVIEW_DATES_LIMIT: Final = 5
RECURRING_INTERVAL_MIN: Final = 1
RECURRING_WEEK_DAYS: Final = 7
RECURRING_CATEGORY_EXPENSE_FIELD: Final = 'expense_category'
RECURRING_CATEGORY_INCOME_FIELD: Final = 'income_category'
RECURRING_ARCHIVED_ACCOUNT_MESSAGE: Final = _(
    'Счёт в архиве — выберите другой счёт',
)
RECURRING_PAUSE_NOT_ACTIVE_MESSAGE: Final = _(
    'Поставить на паузу можно только активную регулярную операцию.',
)
RECURRING_RESUME_NOT_PAUSED_MESSAGE: Final = _(
    'Возобновить можно только регулярную операцию на паузе.',
)
RECURRING_RESUME_AFTER_STOP_DATE_MESSAGE: Final = _(
    'Дата следующего исполнения позже даты остановки расписания.',
)
RECURRING_RESUME_EXHAUSTED_MESSAGE: Final = _(
    'Все повторения этой регулярной операции уже запланированы.',
)
RECURRING_COMPLETE_ALREADY_MESSAGE: Final = _(
    'Эта регулярная операция уже завершена.',
)
RECURRING_EDIT_COMPLETED_MESSAGE: Final = _(
    'Завершённую регулярную операцию нельзя изменить.',
)
RECURRING_SCHEDULE_CHANGED_MESSAGE: Final = _(
    'Расписание изменилось во время операции. Повторите попытку.',
)
SUCCESS_MESSAGE_RECURRING_UPDATED: Final = _(
    'Регулярная операция изменена.',
)
SUCCESS_MESSAGE_RECURRING_PAUSED: Final = _(
    'Регулярная операция поставлена на паузу.',
)
SUCCESS_MESSAGE_RECURRING_RESUMED: Final = _(
    'Регулярная операция возобновлена.',
)
SUCCESS_MESSAGE_RECURRING_COMPLETED: Final = _(
    'Регулярная операция завершена.',
)
RECURRING_LINK_CANDIDATE_LIMIT: Final = 20
RECURRING_LINK_MAX_PAGE: Final = 10_000

RECURRING_MATCH_WINDOW_DAYS: Final = 7
RECURRING_MATCH_AMOUNT_TOLERANCE: Final = Decimal('0.20')
RECURRING_MATCH_SUGGESTION_LIMIT: Final = 10

RECURRING_MATCH_PRIORITY_EXACT: Final = 1
RECURRING_MATCH_PRIORITY_APPROXIMATE: Final = 2
RECURRING_MATCH_PRIORITY_UNKNOWN_AMOUNT: Final = 3
SUCCESS_MESSAGE_RECURRING_MATCH_LINKED: Final = _(
    'Операция добавлена и связана с плановой операцией.',
)
RECURRING_MATCH_DISMISSED_MESSAGE: Final = _(
    'Предложение скрыто: эта операция не относится к плановой.',
)
DEPOSIT_PRINCIPAL_REVERSAL_TRANSFER_NOTE: Final = _(
    'Аннулирование события тела вклада.',
)

NOTIFICATION_EVALUATION_TASK_NAME: Final = (
    'notifications.evaluate_obligation_rules'
)
NOTIFICATION_RULE_EVALUATION_TASK_NAME: Final = (
    'notifications.evaluate_rule_for_user'
)
NOTIFICATION_DISPATCH_TASK_NAME: Final = (
    'notifications.dispatch_pending_notifications'
)
NOTIFICATION_NEW_LOGIN_TELEGRAM_TASK_NAME: Final = (
    'notifications.send_new_login_telegram_alert'
)
NOTIFICATION_DISPATCH_INTERVAL_MINUTES: Final = 15
NOTIFICATION_EVALUATION_BATCH_SIZE: Final = 200
NOTIFICATION_DISPATCH_BATCH_SIZE: Final = 200
NOTIFICATION_WEEKLY_SUMMARY_DAYS: Final = 7
NOTIFICATION_DELIVERY_ERROR_MAX_LENGTH: Final = 1000
NOTIFICATION_DELIVERY_PENDING_LEASE_MINUTES: Final = 15
NOTIFICATION_STALE_PENDING_ERROR: Final = 'stale_pending_ambiguous'

TELEGRAM_LINK_TOKEN_BYTES: Final = 24
TELEGRAM_LINK_TOKEN_TTL_MINUTES: Final = 10
TELEGRAM_MAX_MESSAGE_LENGTH: Final = 4096
TELEGRAM_CALLBACK_PREFIX_READ: Final = 'notif:read:'
TELEGRAM_CALLBACK_PREFIX_SNOOZE: Final = 'notif:snooze1d:'
TELEGRAM_CALLBACK_PREFIX_SCOPE: Final = 'cmd:scope:'
TELEGRAM_CALLBACK_PREFIX_SESSION_REVOKE: Final = 'session_revoke:'
TELEGRAM_CALLBACK_DATA_MAX_BYTES: Final[int] = 64
TELEGRAM_CALLBACK_PREFIX_TX: Final = 'tx:'
TELEGRAM_CALLBACK_PREFIX_TX_CAT: Final = 'tx:cat:'
TELEGRAM_CALLBACK_PREFIX_TX_SETCAT: Final = 'tx:setcat:'
TELEGRAM_CALLBACK_PREFIX_TX_ACC: Final = 'tx:acc:'
TELEGRAM_CALLBACK_PREFIX_TX_SETACC: Final = 'tx:setacc:'
TELEGRAM_CALLBACK_PREFIX_TX_DEL: Final = 'tx:del:'
TELEGRAM_CALLBACK_PREFIX_TX_BACK: Final = 'tx:back:'
TELEGRAM_CALLBACK_PREFIX_TX_DCAT: Final = 'tx:dcat:'
TELEGRAM_CALLBACK_PREFIX_TX_DCANCEL: Final = 'tx:dcancel:'
TELEGRAM_TX_EDIT_TTL_HOURS: Final = 24
TELEGRAM_DRAFT_TTL_SECONDS: Final = 600
TELEGRAM_DRAFT_CACHE_PREFIX: Final = 'tg_tx_draft:'
TELEGRAM_DRAFT_TOP_CATEGORIES: Final = 5
TELEGRAM_EDIT_CATEGORY_LIMIT: Final = 8
TELEGRAM_CATEGORY_SIMILARITY_CONFIDENT: Final = 0.6
TELEGRAM_CATEGORY_SIMILARITY_LEAD: Final = 0.1
TELEGRAM_ACCOUNT_MATCH_MIN_LENGTH: Final = 3
TELEGRAM_MIN_TRANSACTION_AMOUNT: Final = Decimal('0.01')
TELEGRAM_MAX_TRANSACTION_AMOUNT: Final[Decimal] = Decimal(
    '999999999999999999.99',
)
TELEGRAM_DESCRIPTION_MAX_LENGTH: Final = 250
TELEGRAM_UPCOMING_HORIZON_DAYS: Final = 14
TELEGRAM_SUPPORTED_SCOPES: Final[tuple[str, ...]] = ('my', 'family')
TELEGRAM_SCOPE_COMMANDS: Final[tuple[str, ...]] = (
    'balance',
    'upcoming',
    'budget',
    'month',
)
TELEGRAM_READONLY_COMMANDS: Final[tuple[str, ...]] = tuple(
    f'/{cmd}' for cmd in (*TELEGRAM_SCOPE_COMMANDS, 'help')
)
TELEGRAM_ADD_COMMAND: Final = '/add'
TELEGRAM_BOT_COMMANDS: Final[tuple[dict[str, str], ...]] = (
    {'command': 'balance', 'description': 'Балансы счетов и итоги по валютам'},
    {'command': 'upcoming', 'description': 'Платежи на ближайшие 14 дней'},
    {'command': 'budget', 'description': 'Лимиты бюджета за текущий месяц'},
    {'command': 'month', 'description': 'Итоги текущего месяца'},
    {'command': 'add', 'description': 'Быстро добавить расход или доход'},
    {'command': 'help', 'description': 'Справка по командам бота'},
)
TELEGRAM_WEBHOOK_AUTH_HEADER: Final = 'X-Telegram-Bot-Api-Secret-Token'
TELEGRAM_USERNAME_MAX_LENGTH: Final = 64

MAX_RECEIPT_IMAGE_SIZE_MB: Final = 10
MAX_RECEIPT_IMAGE_SIZE: Final = (
    MAX_RECEIPT_IMAGE_SIZE_MB * KB_IN_MB * BYTES_IN_KB
)
TELEGRAM_RECEIPT_DOWNLOAD_TIMEOUT_SECONDS: Final = 30.0
TELEGRAM_PROXY_ALLOWED_SCHEMES: Final[frozenset[str]] = frozenset(
    {'http', 'https', 'socks5', 'socks5h'},
)
TELEGRAM_RECEIPT_DOWNLOAD_CHUNK_SIZE: Final = 64 * 1024
TELEGRAM_RECEIPT_ALLOWED_FORMATS: Final[frozenset[str]] = frozenset(
    {'JPEG', 'PNG', 'WEBP'},
)
TELEGRAM_RECEIPT_IMAGE_EXTENSIONS: Final[dict[str, str]] = {
    'JPEG': '.jpg',
    'PNG': '.png',
    'WEBP': '.webp',
}
TELEGRAM_CALLBACK_PREFIX_RECEIPT: Final = 'receipt:'
TELEGRAM_CALLBACK_PREFIX_RECEIPT_ACC: Final = 'receipt:acc:'
TELEGRAM_CALLBACK_PREFIX_RECEIPT_SETACC: Final = 'receipt:setacc:'
TELEGRAM_CALLBACK_PREFIX_RECEIPT_BACK: Final = 'receipt:back:'
TELEGRAM_PROCESS_RECEIPT_PHOTO_TASK_NAME: Final = (
    'notifications.process_telegram_receipt_photo'
)
TELEGRAM_NOTIFY_RECEIPT_RESULT_TASK_NAME: Final = (
    'notifications.notify_telegram_receipt_result'
)

TELEGRAM_FAMILY_CHAT_TYPES: Final[frozenset[str]] = frozenset(
    {'group', 'supergroup'},
)
TELEGRAM_FAMILY_CHAT_TITLE_MAX_LENGTH: Final = 255
TELEGRAM_FAMILY_LINK_TOKEN_TTL_MINUTES: Final = 10
TELEGRAM_CONNECT_FAMILY_COMMAND: Final = '/connect_family'
TELEGRAM_DISCONNECT_FAMILY_COMMAND: Final = '/disconnect_family'
TELEGRAM_FAMILY_ALERT_KINDS: Final[frozenset[str]] = frozenset(
    {'budget_limit', 'cashflow_gap'},
)

BUDGET_API_MAX_MONTH_RANGE: Final = 120
BUDGET_AUTOFILL_SOURCE_PREVIOUS_MONTH: Final = 'previous_month'
BUDGET_AUTOFILL_SOURCE_AVG_3M: Final = 'avg_3m'
BUDGET_AUTOFILL_SOURCES: Final = (
    BUDGET_AUTOFILL_SOURCE_PREVIOUS_MONTH,
    BUDGET_AUTOFILL_SOURCE_AVG_3M,
)
BUDGET_AUTOFILL_MODE_EMPTY_ONLY: Final = 'empty_only'
BUDGET_AUTOFILL_MODE_REPLACE_ALL: Final = 'replace_all'
BUDGET_AUTOFILL_MODES: Final = (
    BUDGET_AUTOFILL_MODE_EMPTY_ONLY,
    BUDGET_AUTOFILL_MODE_REPLACE_ALL,
)
BUDGET_AUTOFILL_ROUND_STEP: Final = Decimal(100)
BUDGET_AUTOFILL_MIN_MONTH_PREVIOUS: Final = date(1, 2, 1)
BUDGET_AUTOFILL_MIN_MONTH_AVG_3M: Final = date(1, 4, 1)
BUDGET_MAX_AMOUNT: Final = Decimal('9999999999.99')
BUDGET_BURN_RATE_START_DAY: Final = 5
BUDGET_BURN_RATE_MIN_USED_PERCENT: Final = 50
BUDGET_BURN_RATE_LEAD_PERCENT: Final = 25
BUDGET_EMPTY_CATEGORY_COLLAPSE_MIN: Final = 6
EXPENSE_ANOMALY_THRESHOLD_PERCENT: Final = 40
EXPENSE_ANOMALY_MIN_HISTORY_MONTHS: Final = 2
EXPENSE_ANOMALY_HISTORY_MONTHS: Final = 3
EXPENSE_ANOMALY_MIN_EXCESS: Final = Decimal('1000.00')
EXPENSE_ANOMALY_DIRECT_DAY: Final = 10
STATEMENT_EXPIRY_WARNING_DAYS: Final = 3
STATEMENT_REPAYMENT_OVERDUE_DAYS: Final = 2
RECEIPT_ERROR_WINDOW_DAYS: Final = 7
CREDIT_CARD_GRACE_CRITICAL_REMIND_DAYS: Final = 2
CREDIT_CARD_GRACE_REMIND_DAYS: Final = 7
DEPOSIT_MATURITY_CRITICAL_REMIND_DAYS: Final = 1
RECURRING_OVERDUE_DANGER_DAYS: Final = 3

USER_SESSION_LAST_SEEN_THROTTLE_SECONDS: Final = 300
USER_SESSION_RETENTION_DAYS: Final = 30
USER_SESSION_CLEANUP_TASK_NAME: Final = 'users.cleanup_expired_user_sessions'
USER_SESSION_IPV4_SUBNET_PREFIX: Final = 24
USER_SESSION_IPV6_SUBNET_PREFIX: Final = 48
USER_SESSION_MAX_UA_LENGTH: Final = 512

JWT_SID_CLAIM: Final = 'sid'
