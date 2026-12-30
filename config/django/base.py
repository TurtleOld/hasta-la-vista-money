import json
import mimetypes
import os
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

import dj_database_url
import django_stubs_ext
import structlog
from csp.constants import NONCE, SELF
from decouple import config
from django.core.exceptions import ImproperlyConfigured

from config.django.sessions import *  # noqa: F403
from config.django.validator_env import EnvironmentValidator
from config.settings.debug_toolbar.setup import DebugToolbarSetup

django_stubs_ext.monkeypatch()
mimetypes.add_type('application/manifest+json', '.webmanifest')
mimetypes.add_type('application/wasm', '.wasm')


def _is_testing() -> bool:
    return bool(os.environ.get('PYTEST_CURRENT_TEST')) or any(
        arg == 'test' for arg in sys.argv
    )


IS_TESTING = _is_testing()


def split_env_list(value: str) -> list[str]:
    return [item.strip() for item in value.split(',') if item.strip()]


# Security settings
if (
    'collectstatic' not in sys.argv
    and 'migrate' not in sys.argv
    and not IS_TESTING
    and not EnvironmentValidator().validate()
):
    env_error = 'Environment variables are not valid'
    raise ValueError(env_error)
SECRET_KEY = config('SECRET_KEY')
DEBUG = config('DEBUG', default=False, cast=bool)
BASE_URL = config('BASE_URL', default='http://127.0.0.1:8000/')
EMAIL_HOST = config('EMAIL_HOST', default='')
EMAIL_PORT = config('EMAIL_PORT', default=587, cast=int)
EMAIL_HOST_USER = config('EMAIL_HOST_USER', default='')
EMAIL_HOST_PASSWORD = config('EMAIL_HOST_PASSWORD', default='')
EMAIL_USE_TLS = config('EMAIL_USE_TLS', default=True, cast=bool)
EMAIL_USE_SSL = config('EMAIL_USE_SSL', default=False, cast=bool)
EMAIL_TIMEOUT = config('EMAIL_TIMEOUT', default=10, cast=int)
DEFAULT_FROM_EMAIL = (
    config('DEFAULT_FROM_EMAIL', default='') or 'noreply@localhost'
)
TELEGRAM_BOT_TOKEN = config('TELEGRAM_BOT_TOKEN', default='')
TELEGRAM_BOT_USERNAME = config('TELEGRAM_BOT_USERNAME', default='')
TELEGRAM_WEBHOOK_SECRET = config('TELEGRAM_WEBHOOK_SECRET', default='')
TELEGRAM_API_BASE_URL = config(
    'TELEGRAM_API_BASE_URL',
    default='https://api.telegram.org',
)
TELEGRAM_TIMEOUT_SECONDS = config(
    'TELEGRAM_TIMEOUT_SECONDS',
    default=10.0,
    cast=float,
)
TELEGRAM_PROXY_URL = config('TELEGRAM_PROXY_URL', default='').strip()
TELEGRAM_WEBHOOK_URL = config('TELEGRAM_WEBHOOK_URL', default='').strip()
BASE_DIR = Path(__file__).resolve().parent.parent.parent

allowed_hosts = str(config('ALLOWED_HOSTS', default=''))
ALLOWED_HOSTS = split_env_list(allowed_hosts)
csrf_trusted_origins = str(config('CSRF_TRUSTED_ORIGINS', default=''))
CSRF_TRUSTED_ORIGINS = split_env_list(csrf_trusted_origins)
INTERNAL_IPS = [config('LOCAL_IPS', default='127.0.0.1')]

# Application definition
LOCAL_APPS = [
    'hasta_la_vista_money',
    'hasta_la_vista_money.api',
    'hasta_la_vista_money.authentication',
    'hasta_la_vista_money.core',
    'hasta_la_vista_money.deposits',
    'hasta_la_vista_money.finance_account',
    'hasta_la_vista_money.budget',
    'hasta_la_vista_money.loan',
    'hasta_la_vista_money.notifications',
    'hasta_la_vista_money.receipts',
    'hasta_la_vista_money.recurring',
    'hasta_la_vista_money.reports',
    'hasta_la_vista_money.system',
    'hasta_la_vista_money.transactions',
    'hasta_la_vista_money.users',
    'hasta_la_vista_money.templatetags.thousand_comma',
    'hasta_la_vista_money.templatetags.generate_hash',
]

THIRD_PARTY_APPS = [
    'axes',
    'corsheaders',
    'csp',
    'django_filters',
    'widget_tweaks',
    'locale',
    'rest_framework',
    'rest_framework.authtoken',
    'rest_framework_simplejwt.token_blacklist',
    'drf_spectacular',
    'rosetta',
    'django_structlog',
    'tailwind',
    'theme',
    'django_celery_beat',
]


if not DEBUG:
    THIRD_PARTY_APPS.append('django_redis')

if DEBUG:
    THIRD_PARTY_APPS.append('django_extensions')
    THIRD_PARTY_APPS.append('django_browser_reload')

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.humanize',
    'django.contrib.messages',
    'django.contrib.sessions',
    'django.contrib.staticfiles',
    'django.contrib.postgres',
    *LOCAL_APPS,
    *THIRD_PARTY_APPS,
]

MIDDLEWARE = [
    'config.middleware.CoreMiddleware',
    'hasta_la_vista_money.system.middleware.AuditOperationMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.middleware.locale.LocaleMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'csp.middleware.CSPMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'hasta_la_vista_money.users.middleware.ActiveSessionMiddleware',
    'hasta_la_vista_money.users.middleware.UserTimezoneMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'hasta_la_vista_money.users.middleware.CheckAdminMiddleware',
    'hasta_la_vista_money.compressor_middleware.CompressorNonceMiddleware',
    'django_structlog.middlewares.RequestMiddleware',
]

if not DEBUG:
    MIDDLEWARE.insert(4, 'whitenoise.middleware.WhiteNoiseMiddleware')


if not IS_TESTING:
    MIDDLEWARE.append('axes.middleware.AxesMiddleware')
else:
    MIDDLEWARE = [
        mw
        for mw in MIDDLEWARE
        if mw != 'hasta_la_vista_money.users.middleware.CheckAdminMiddleware'
    ]

if DEBUG:
    MIDDLEWARE += [
        'django_browser_reload.middleware.BrowserReloadMiddleware',
    ]

ROOT_URLCONF = 'config.urls'
WSGI_APPLICATION = 'config.wsgi.application'
ASGI_APPLICATION = 'config.asgi.application'

# Templates
TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'hasta_la_vista_money' / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                (
                    'hasta_la_vista_money.notifications.context_processors.'
                    'unread_notifications'
                ),
            ],
            'libraries': {
                'comma': 'hasta_la_vista_money.templatetags.thousand_comma',
                'word_hash': 'hasta_la_vista_money.templatetags.generate_hash',
                'dict_get': 'hasta_la_vista_money.templatetags.dict_get',
                'index': 'hasta_la_vista_money.templatetags.index',
                'issue_tracker': (
                    'hasta_la_vista_money.templatetags.issue_tracker'
                ),
            },
        },
    },
]

CONN_MAX_AGE = config('CONN_MAX_AGE', default=60, cast=int)

# Cache configuration
_LOCMEM_CACHES: dict[str, dict[str, Any]] = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'unique-snowflake',
        'TIMEOUT': 300,
        'OPTIONS': {
            'MAX_ENTRIES': 1000,
        },
    },
}

if DEBUG or IS_TESTING:
    CACHES = _LOCMEM_CACHES
else:
    redis_location = config('REDIS_LOCATION', cast=str, default='')
    allowed_hosts_str = str(config('ALLOWED_HOSTS', default=''))
    allowed_hosts_list = split_env_list(allowed_hosts_str)
    normalized_hosts = [
        host.lower().split(':', 1)[0] for host in allowed_hosts_list
    ]
    is_local_dev = any(
        host in {'localhost', '127.0.0.1'} for host in normalized_hosts
    )

    if redis_location:
        CACHES = {
            'default': {
                'BACKEND': 'django_redis.cache.RedisCache',
                'LOCATION': redis_location,
                'OPTIONS': {
                    'CLIENT_CLASS': 'django_redis.client.DefaultClient',
                    'CONNECTION_POOL_KWARGS': {'max_connections': 50},
                    'SOCKET_CONNECT_TIMEOUT': 5,
                    'SOCKET_TIMEOUT': 5,
                },
                'KEY_PREFIX': 'hlvm',
                'TIMEOUT': 300,
            },
        }
    elif is_local_dev:
        CACHES = _LOCMEM_CACHES
    else:
        raise ImproperlyConfigured(
            'REDIS_LOCATION is required when DEBUG=False',
        )

# Session backend configuration
if not DEBUG:
    SESSION_ENGINE = 'django.contrib.sessions.backends.cache'
    SESSION_CACHE_ALIAS = 'default'

# Database
database_url = config('DATABASE_URL', default='')

if database_url:
    DATABASES: dict[str, Any] = {
        'default': dict(
            dj_database_url.parse(
                str(database_url),
                conn_max_age=CONN_MAX_AGE,
            ),
        ),
    }
elif config('POSTGRES_PASSWORD', default='') or config(
    'POSTGRES_USER',
    default='',
):
    DATABASES: dict[str, Any] = {  # type: ignore[no-redef]
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': config('POSTGRES_DB', default='hlvm'),
            'USER': config('POSTGRES_USER', default='postgres'),
            'PASSWORD': config('POSTGRES_PASSWORD', default='postgres'),
            'HOST': config('POSTGRES_HOST', default='localhost'),
            'PORT': config('POSTGRES_PORT', default='5432'),
            'CONN_MAX_AGE': CONN_MAX_AGE,
        },
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        },
    }

if IS_TESTING and (
    DATABASES['default']['ENGINE'] != 'django.db.backends.postgresql'
):
    raise ImproperlyConfigured(
        'PostgreSQL configuration is required to run tests.',
    )

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': (
            'django.contrib.auth.password_validation.'
            'UserAttributeSimilarityValidator'
        ),
    },
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {
        'NAME': (
            'django.contrib.auth.password_validation.NumericPasswordValidator'
        ),
    },
]

AUTHENTICATION_BACKENDS = (
    'axes.backends.AxesStandaloneBackend',
    'django.contrib.auth.backends.ModelBackend',
)

# Axes settings for performance optimization
AXES_ENABLED = True
AXES_FAILURE_LIMIT = 5
AXES_COOLOFF_TIME = 1
AXES_LOCKOUT_TEMPLATE = None
AXES_VERBOSE = False
AXES_ENABLE_ADMIN = False
AXES_LOCKOUT_PARAMETERS = [['username', 'ip_address']]

# Number of reverse proxies in front of Django (0 when exposed directly).
TRUSTED_PROXY_COUNT = config(
    'TRUSTED_PROXY_COUNT',
    default=0 if DEBUG else 1,
    cast=int,
)
AXES_CLIENT_IP_CALLABLE = 'hasta_la_vista_money.core.client_ip.get_client_ip'
if IS_TESTING:
    AXES_ENABLED = False
if not DEBUG:
    AXES_CACHE = 'default'

# Internationalization
LANGUAGE_CODE = config('LANGUAGE_CODE', default='ru-RU')
TIME_ZONE = config('TIME_ZONE', default='Europe/Moscow')
USE_I18N = True
USE_TZ = True
LANGUAGES = (
    ('en', 'English'),
    ('ru-RU', 'Russian'),
)
LOCALE_PATHS = (BASE_DIR / 'locale',)

APPEND_SLASH = True

# Media files (user uploads)
MEDIA_ROOT = BASE_DIR / 'media'
MEDIA_URL = '/media/'

# Static files
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATIC_URL = '/static/'
STATICFILES_DIRS = (BASE_DIR / 'static',)

# WhiteNoise configuration for static files
# Hashed names let nginx serve /static/ as immutable; tests and DEBUG run
# without collectstatic, so they keep the plain storage.
STORAGES = {
    'default': {
        'BACKEND': 'django.core.files.storage.FileSystemStorage',
    },
    'staticfiles': {
        'BACKEND': (
            'django.contrib.staticfiles.storage.StaticFilesStorage'
            if DEBUG or IS_TESTING
            else 'whitenoise.storage.CompressedManifestStaticFilesStorage'
        ),
    },
}

# WhiteNoise settings
WHITENOISE_USE_FINDERS = True
WHITENOISE_AUTOREFRESH = DEBUG
WHITENOISE_MAX_AGE = 31536000  # 1 year
WHITENOISE_INDEX_FILE = True
WHITENOISE_ROOT = BASE_DIR / 'staticfiles'
WHITENOISE_BROTLI = True
WHITENOISE_MIMETYPES = {
    '.webmanifest': 'application/manifest+json',
    '.wasm': 'application/wasm',
}

# Default primary key field type
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Content Security Policy (CSP)
CSP_CDN_URLS = [
    'https://cdn.jsdelivr.net',
    'https://unpkg.com',
    'https://htmx.org',
    'https://cdn.datatables.net',
    'https://cdnjs.cloudflare.com',
]
CSP_STYLE_URLS = [
    'https://fonts.googleapis.com',
]
CSP_FONT_URLS = [
    'https://fonts.gstatic.com',
]
additional_script_src = list(
    filter(None, str(config('URL_CSP_SCRIPT_SRC', default='')).split(',')),
)
default_src = [
    SELF,
    NONCE,
    BASE_URL,
    *CSP_CDN_URLS,
    *additional_script_src,
]
script_src = [
    SELF,
    NONCE,
    "'wasm-unsafe-eval'",
    BASE_URL,
    *CSP_CDN_URLS,
    *additional_script_src,
]
img_src = [
    SELF,
    NONCE,
    'data:',
    BASE_URL,
    *CSP_CDN_URLS,
]
style_src = [
    SELF,
    NONCE,
    BASE_URL,
    *CSP_CDN_URLS,
    *CSP_STYLE_URLS,
    *additional_script_src,
]
font_src = [
    SELF,
    NONCE,
    BASE_URL,
    *CSP_CDN_URLS,
    *CSP_FONT_URLS,
    *additional_script_src,
]
frame_ancestors = [
    SELF,
    *CSP_CDN_URLS,
    *additional_script_src,
]
style_src_attr = [
    "'unsafe-inline'",
]

# django-csp (v4+) settings
CONTENT_SECURITY_POLICY = {
    'EXCLUDE_URL_PREFIXES': ['/admin'],
    'DIRECTIVES': {
        'default-src': default_src,
        'script-src': script_src,
        'worker-src': [SELF],
        'img-src': img_src,
        'style-src': style_src,
        'style-src-elem': style_src,
        'style-src-attr': style_src_attr,
        'font-src': font_src,
        'frame-ancestors': frame_ancestors,
    },
}


# Authentication and user settings
AUTH_USER_MODEL = 'users.User'
LOGIN_REDIRECT_URL = '/'
LOGIN_URL = '/login/'
LOGOUT_REDIRECT_URL = '/login'

# CORS settings for mobile app
CORS_ALLOW_CREDENTIALS = True
_DEV_CORS_ALLOWED_ORIGINS = [
    'http://localhost:3000',
    'http://127.0.0.1:3000',
    'http://localhost:8080',
    'http://127.0.0.1:8080',
    'http://localhost:8000',
    'http://127.0.0.1:8000',
]
CORS_ALLOWED_ORIGINS = [
    origin.strip()
    for origin in str(config('CORS_ALLOWED_ORIGINS', default='')).split(',')
    if origin.strip()
] or (_DEV_CORS_ALLOWED_ORIGINS if DEBUG else [])

# REST Framework
REST_FRAMEWORK = {
    'DEFAULT_FILTER_BACKENDS': (
        'django_filters.rest_framework.DjangoFilterBackend',
    ),
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'hasta_la_vista_money.authentication.authentication.CookieJWTAuthentication',
        'hasta_la_vista_money.authentication.authentication.SessionCheckedJWTAuthentication',
        'rest_framework.authentication.SessionAuthentication',
    ),
    'DEFAULT_THROTTLE_CLASSES': [
        'rest_framework.throttling.AnonRateThrottle',
        'rest_framework.throttling.UserRateThrottle',
    ],
    'DEFAULT_THROTTLE_RATES': {
        'anon': '100/hour',
        'user': '1000/hour',
        'login': '5/min',
    },
    'NUM_PROXIES': TRUSTED_PROXY_COUNT,
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
}

# Rosetta
ROSETTA_ENABLE_TRANSLATION_SUGGESTIONS = True
ROSETTA_MESSAGES_SOURCE_LANGUAGE_CODE = 'ru'
ROSETTA_MESSAGES_SOURCE_LANGUAGE_NAME = 'Russian'
ROSETTA_LANGUAGE_GROUPS = True
ROSETTA_STORAGE_CLASS = 'rosetta.storage.CacheRosettaStorage'
ROSETTA_WSGI_AUTO_RELOAD = True
ROSETTA_UWSGI_AUTO_RELOAD = True

# drf-spectacular settings
SPECTACULAR_SETTINGS = {
    'TITLE': 'Hasta La Vista, Money! API',
    'DESCRIPTION': 'API для системы домашнего учета финансов',
    'VERSION': '1.8.0',
    'SERVE_INCLUDE_SCHEMA': False,
    'SERVE_PERMISSIONS': ['rest_framework.permissions.IsAuthenticated'],
    'COMPONENT_SPLIT_REQUEST': True,
    'AUTHENTICATION_WHITELIST': [
        'hasta_la_vista_money.authentication.authentication.CookieJWTAuthentication',
        'hasta_la_vista_money.authentication.authentication.SessionCheckedJWTAuthentication',
    ],
    'TAGS': [
        {
            'name': 'authentication',
            'description': 'Аутентификация и авторизация',
        },
        {
            'name': 'finance_account',
            'description': 'Управление финансовыми счетами',
        },
        {'name': 'receipts', 'description': 'Управление чеками'},
        {'name': 'budget', 'description': 'Управление бюджетом'},
    ],
    'APPEND_COMPONENTS': {
        'securitySchemes': {
            'CookieJWTAuth': {
                'type': 'apiKey',
                'in': 'cookie',
                'name': 'access_token',
                'description': 'JWT токен в HttpOnly cookie для аутентификации',
            },
        },
    },
    'SWAGGER_UI_SETTINGS': {
        'persistAuthorization': True,
    },
}

# Debug Toolbar
INSTALLED_APPS, MIDDLEWARE = DebugToolbarSetup.do_settings(
    INSTALLED_APPS,
    MIDDLEWARE,
)

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(
        minutes=config('ACCESS_TOKEN_LIFETIME', default=60, cast=int),
    ),
    'REFRESH_TOKEN_LIFETIME': timedelta(
        days=config('REFRESH_TOKEN_LIFETIME', default=7, cast=int),
    ),
    'AUTH_COOKIE': 'access_token',
    'AUTH_COOKIE_REFRESH': 'refresh_token',
    'AUTH_COOKIE_DOMAIN': None,
    'AUTH_COOKIE_SECURE': config(
        'SESSION_COOKIE_SECURE',
        default=False,
        cast=bool,
    ),
    'AUTH_COOKIE_HTTP_ONLY': True,
    'AUTH_COOKIE_PATH': '/',
    'AUTH_COOKIE_SAMESITE': 'Lax',
    'AUTH_COOKIE_MAX_AGE': (
        config('ACCESS_TOKEN_LIFETIME', default=60, cast=int) * 60
    ),
    'AUTH_COOKIE_REFRESH_MAX_AGE': (
        config('REFRESH_TOKEN_LIFETIME', default=7, cast=int) * 24 * 60 * 60
    ),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
}

# Pending receipt expiry in hours (configurable via env)
PENDING_RECEIPT_EXPIRY_HOURS: int = config(
    'PENDING_RECEIPT_EXPIRY_HOURS',
    default=24,
    cast=int,
)

# FNS mobile API integration for official receipt data by QR code.
FNS_BASE_URL: str = config(
    'FNS_BASE_URL',
    default='https://irkkt-mobile.nalog.ru:8888/v2',
)
FNS_CLIENT_SECRET: str = config('FNS_CLIENT_SECRET', default='')
FNS_INN: str = config('FNS_INN', default='')

RECEIPT_CATEGORY_MODEL_BASE_URL: str = config(
    'RECEIPT_CATEGORY_MODEL_BASE_URL',
    default='',
)
RECEIPT_CATEGORY_MODEL_API_KEY: str = config(
    'RECEIPT_CATEGORY_MODEL_API_KEY',
    default='',
)
RECEIPT_CATEGORY_MODEL_NAME: str = config(
    'RECEIPT_CATEGORY_MODEL_NAME',
    default='',
)
RECEIPT_CATEGORY_MODEL_JSON_SCHEMA: bool = config(
    'RECEIPT_CATEGORY_MODEL_JSON_SCHEMA',
    default=True,
    cast=bool,
)
RECEIPT_CATEGORY_MODEL_REASONING_EFFORT: str = config(
    'RECEIPT_CATEGORY_MODEL_REASONING_EFFORT',
    default='',
)
RECEIPT_CATEGORY_WRITING_SIMILARITY_THRESHOLD: float = config(
    'RECEIPT_CATEGORY_WRITING_SIMILARITY_THRESHOLD',
    default=0.4,
    cast=float,
)
RECEIPT_CATEGORY_EMBEDDING_BASE_URL: str = config(
    'RECEIPT_CATEGORY_EMBEDDING_BASE_URL',
    default='',
)
RECEIPT_CATEGORY_EMBEDDING_API_KEY: str = config(
    'RECEIPT_CATEGORY_EMBEDDING_API_KEY',
    default='',
)
RECEIPT_CATEGORY_EMBEDDING_MODEL: str = config(
    'RECEIPT_CATEGORY_EMBEDDING_MODEL',
    default='',
)
RECEIPT_CATEGORY_SEMANTIC_SIMILARITY_THRESHOLD: float = config(
    'RECEIPT_CATEGORY_SEMANTIC_SIMILARITY_THRESHOLD',
    default=0.85,
    cast=float,
)
RECEIPT_CATEGORY_NEW_CATEGORY_SIMILARITY_THRESHOLD: float = config(
    'RECEIPT_CATEGORY_NEW_CATEGORY_SIMILARITY_THRESHOLD',
    default=0.7,
    cast=float,
)
STATEMENT_FINGERPRINT_KEYS: dict[str, str] = {}
_statement_fingerprint_keys = config(
    'STATEMENT_FINGERPRINT_KEYS',
    default='',
)
if _statement_fingerprint_keys:
    try:
        _parsed_keys = json.loads(_statement_fingerprint_keys)
    except ValueError:
        _parsed_keys = {}
    if isinstance(_parsed_keys, dict):
        STATEMENT_FINGERPRINT_KEYS = {
            str(key): str(secret)
            for key, secret in _parsed_keys.items()
            if str(key) and str(secret)
        }
STATEMENT_FINGERPRINT_ACTIVE_KEY: str = config(
    'STATEMENT_FINGERPRINT_ACTIVE_KEY',
    default='',
)
STATEMENT_FINGERPRINT_FORMAT_VERSION: int = config(
    'STATEMENT_FINGERPRINT_FORMAT_VERSION',
    default=1,
    cast=int,
)
if IS_TESTING and not STATEMENT_FINGERPRINT_KEYS:
    # A test-only keyring keeps existing behaviour testable. Production
    # configuration stays empty: without real keys, statement fingerprints
    # are unavailable and imports must ask for manual resolution.
    STATEMENT_FINGERPRINT_KEYS = {
        'test': 'test-only-statement-fingerprint-key',
    }
    STATEMENT_FINGERPRINT_ACTIVE_KEY = 'test'
PRODUCTION_CALENDAR_BASE_URL: str = config(
    'PRODUCTION_CALENDAR_BASE_URL',
    default='https://calendar.kuzyak.in',
)
if IS_TESTING:
    PRODUCTION_CALENDAR_BASE_URL = ''
PRODUCTION_CALENDAR_TIMEOUT_SECONDS: float = config(
    'PRODUCTION_CALENDAR_TIMEOUT_SECONDS',
    default=5.0,
    cast=float,
)
PRODUCTION_CALENDAR_NETWORK_BUDGET_SECONDS: float = config(
    'PRODUCTION_CALENDAR_NETWORK_BUDGET_SECONDS',
    default=5.0,
    cast=float,
)
FNS_PASSWORD: str = config('FNS_PASSWORD', default='')
FNS_TIMEOUT_SECONDS: float = config(
    'FNS_TIMEOUT_SECONDS',
    default=10.0,
    cast=float,
)
FNS_POLL_ATTEMPTS: int = config(
    'FNS_POLL_ATTEMPTS',
    default=5,
    cast=int,
)
FNS_POLL_INTERVAL_SECONDS: float = config(
    'FNS_POLL_INTERVAL_SECONDS',
    default=1.0,
    cast=float,
)
FNS_SESSION_CACHE_TTL_SECONDS: int = config(
    'FNS_SESSION_CACHE_TTL_SECONDS',
    default=3600,
    cast=int,
)

logs_dir = BASE_DIR / 'logs'
if not logs_dir.exists():
    logs_dir.mkdir()

LOG_LEVEL: str = config('LOG_LEVEL', default='INFO').upper()

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'console': {
            '()': structlog.stdlib.ProcessorFormatter,
            'processor': structlog.dev.ConsoleRenderer(),
        },
        'key_value': {
            '()': structlog.stdlib.ProcessorFormatter,
            'processor': structlog.processors.KeyValueRenderer(
                key_order=['timestamp', 'level', 'event', 'logger'],
            ),
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'console',
        },
        'flat_line_file': {
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': BASE_DIR / 'logs' / 'hlvm.log',
            'formatter': 'key_value',
        },
    },
    'loggers': {
        'django_structlog': {
            'handlers': ['console', 'flat_line_file'],
            'level': 'WARNING',
        },
        'hasta_la_vista_money': {
            'handlers': ['console', 'flat_line_file'],
            'level': LOG_LEVEL,
            'propagate': False,
        },
        'httpx': {
            'handlers': ['console', 'flat_line_file'],
            'level': 'WARNING',
            'propagate': False,
        },
        'httpcore': {
            'handlers': ['console', 'flat_line_file'],
            'level': 'WARNING',
            'propagate': False,
        },
    },
}

structlog.configure(
    processors=[
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.filter_by_level,
        structlog.processors.TimeStamper(fmt='iso'),
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.dev.set_exc_info,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.UnicodeDecoder(),
        structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
    ],
    logger_factory=structlog.stdlib.LoggerFactory(),
    cache_logger_on_first_use=True,
)


# Compressor settings
COMPRESS_ENABLED = config('COMPRESS_ENABLED', default=False, cast=bool)
INSTALLED_APPS.append('compressor')
COMPRESS_ROOT = BASE_DIR / 'staticfiles'
COMPRESS_URL = '/static/'
COMPRESS_STORAGE = 'compressor.storage.GzipCompressorFileStorage'
COMPRESS_STORAGE_ALIAS = 'compressor'
COMPRESS_OFFLINE = False
COMPRESS_BROTLI = True
COMPRESS_CSS_FILTERS = [
    'compressor.filters.cssmin.CSSMinFilter',
]
COMPRESS_JS_FILTERS = [
    'compressor.filters.jsmin.JSMinFilter',
]

COMPRESS_CSS_HASHING_METHOD = 'mtime'
COMPRESS_JS_HASHING_METHOD = 'mtime'
COMPRESS_OUTPUT_DIR = 'styles'
COMPRESS_OFFLINE_CONTEXT = {
    'STATIC_URL': STATIC_URL,
}
STATICFILES_FINDERS = [
    'compressor.finders.CompressorFinder',
    'django.contrib.staticfiles.finders.FileSystemFinder',
    'django.contrib.staticfiles.finders.AppDirectoriesFinder',
]

# Tailwind settings
TAILWIND_APP_NAME = 'theme'
NPM_BIN_PATH = config('NPM_BIN_PATH', default='npm')
TAILWIND_CSS_PATH = 'css/styles.min.css'

# Celery settings
CELERY_BROKER_URL = config('REDIS_LOCATION', default='redis://localhost:6379')
CELERY_RESULT_BACKEND = config(
    'REDIS_LOCATION',
    default='redis://localhost:6379',
)
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = 'UTC'
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 30 * 60
CELERY_TASK_DEFAULT_QUEUE = 'hlvm_tasks'
CELERY_TASK_DEFAULT_EXCHANGE = 'hlvm_tasks'
CELERY_TASK_DEFAULT_ROUTING_KEY = 'hlvm_tasks'
