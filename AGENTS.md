# AGENTS.md - Руководство для AI-агентов

Этот документ содержит важную информацию для AI-агентов, работающих с проектом **Hasta La Vista, Money!** — системой управления личными финансами на Django.

---

## Agent skills

### Issue tracker

Issues и спеки живут в **GitHub Issues** (`TurtleOld/hasta-la-vista-money`, через `gh` CLI). См. `docs/agents/issue-tracker.md`.

### Triage labels

Стандартный словарь из пяти ролей (needs-triage, needs-info, ready-for-agent, ready-for-human, wontfix). См. `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `CONTEXT.md` и `docs/adr/` в корне репозитория. См. `docs/agents/domain.md`.

### Порядок работы со скиллами

`grilling` → `tdd` → `ponytail` (режим `full`).

Ponytail применяется внутри слоёв проекта, а не против них: он не отменяет
service/repository/protocol/DI из раздела «Архитектура проекта». Режим `ultra`
не использовать.

Выполнение тикета из GitHub Issues:

1. `tdd` — сначала тест, который падает.
2. Код — минимальный, в режиме ponytail `full`.
3. `ponytail-review` — лишний код и риски под нагрузкой.
4. `code-review` — стандарты и соответствие спеке.

Баг: `diagnosing-bugs` вместо `grilling`, дальше с шага 1.

---

## 📋 О проекте

**Hasta La Vista, Money!** — это Django-приложение для управления личными финансами с открытым исходным кодом. Проект использует современные практики разработки, включая dependency injection, репозиторный паттерн, и RESTful API.

### Технологический стек

- **Backend**: Django 6.0, Python 3.12
- **API**: Django REST Framework (DRF)
- **База данных**: PostgreSQL (разработка, тесты и продакшен; см. ADR-0007)
- **Кеширование**: Redis (продакшен), LocMemCache (разработка)
- **Аутентификация**: JWT (djangorestframework-simplejwt)
- **Dependency Injection**: dependency-injector
- **Чеки**: QR-flow через интеграцию с API ФНС
- **Frontend**: Tailwind CSS v4, DaisyUI 5, HTMX, Alpine.js (CSP-сборка), Chart.js, ECharts
- **Иконки**: inline SVG через `partials/_icon.html` (Heroicons/Lucide); Bootstrap Icons не используются

Для обработки чеков через ФНС должны быть заданы:
`FNS_INN`, `FNS_PASSWORD`, `FNS_CLIENT_SECRET`.

---

## 🏗 Архитектура проекта

### Структура приложений

Проект организован в виде Django-приложений, каждое из которых отвечает за определенную функциональность:

```
hasta_la_vista_money/
├── api/                    # REST API эндпоинты
├── authentication/         # JWT аутентификация
├── budget/                 # Бюджетирование и планирование
├── expense/                # Управление расходами
├── finance_account/        # Финансовые счета
├── income/                 # Управление доходами
├── loan/                   # Кредиты и займы
├── receipts/               # Обработка чеков (QR + ФНС)
├── reports/                # Отчеты и аналитика
├── users/                  # Управление пользователями
└── core/                   # Общие компоненты
```

### Архитектурные паттерны

#### 1. Dependency Injection (DI)

Проект использует `dependency-injector` для управления зависимостями. Основной контейнер находится в `config/containers.py`:

```python
# Пример использования в view
class MyView(APIView):
    def post(self, request):
        container = request.container
        expense_service = container.expense.expense_service()
        # Использование сервиса
```

**Важно:**
- Все сервисы регистрируются в контейнерах приложений
- Репозитории создаются как Singleton
- Сервисы создаются как Factory
- Контейнер доступен через `request.container` (настроено в middleware)

#### 2. Repository Pattern

Каждое приложение имеет папку `repositories/` с классами для работы с базой данных:

```python
# Пример репозитория
class ExpenseRepository:
    def get_by_user(self, user: User) -> QuerySet[Expense]:
        return Expense.objects.filter(user=user)
```

**Правила:**
- Репозитории НЕ содержат бизнес-логику
- Только работа с ORM и базой данных
- Всегда возвращают QuerySet или объекты моделей

#### 3. Service Layer

Бизнес-логика находится в сервисах (`services/`):

```python
# Пример сервиса
class ExpenseService:
    def __init__(
        self,
        expense_repository: ExpenseRepository,
        account_service: AccountServiceProtocol,
    ):
        self.expense_repository = expense_repository
        self.account_service = account_service

    def create_expense(self, data: dict) -> Expense:
        # Бизнес-логика создания расхода
        pass
```

**Правила:**
- Сервисы содержат всю бизнес-логику
- Сервисы используют репозитории и другие сервисы
- Сервисы регистрируются в контейнерах через протоколы

#### 4. Protocol-based Design

Проект использует протоколы (Protocol) для определения интерфейсов:

```python
# Пример протокола
class ExpenseServiceProtocol(Protocol):
    def create_expense(self, data: dict) -> Expense:
        ...
```

**Правила:**
- Протоколы определяются в `protocols/`
- Сервисы реализуют протоколы
- DI контейнеры используют протоколы для типизации

---

## 📝 Правила кодирования

### Стиль кода

1. **Python стиль:**
   - PEP 8 compliance
   - Использование `ruff` для линтинга
   - Максимальная длина строки: 80 символов
   - Использование одинарных кавычек (`'`) для строк

2. **Django конвенции:**
   - Class-based views для сложной логики
   - Function-based views для простых случаев
   - Использование Django ORM вместо raw SQL
   - Следование MVT паттерну

3. **Типизация:**
   - Использование type hints везде
   - Строгий режим mypy (`strict = true`)
   - Использование `Final` для констант

### Именование

- **Классы**: PascalCase (`ExpenseService`, `ExpenseRepository`)
- **Функции/методы**: snake_case (`create_expense`, `get_by_user`)
- **Константы**: UPPER_SNAKE_CASE (`PAGINATE_BY_DEFAULT`, `SUCCESS_CODE`)
- **Переменные**: snake_case (`expense_data`, `user_account`)

### Импорты

Сортировка импортов — правило `I` в `ruff` (`ruff check --select I --fix`); отдельный `isort` не используется. Порядок:
1. Стандартная библиотека
2. Django
3. Сторонние библиотеки
4. Локальные импорты (`hasta_la_vista_money`)

### Константы

Все константы определены в `hasta_la_vista_money/constants.py`:
- Используйте константы вместо магических чисел/строк
- Добавляйте новые константы в этот файл
- Используйте `Final` для типизации
- Не добавляйте комментарии в `constants.py` — группируйте константы пустой строкой

---

## 🔧 Работа с кодом

### Создание нового сервиса

1. Создайте протокол в `app/protocols/services.py`:
```python
class MyServiceProtocol(Protocol):
    def do_something(self, data: dict) -> Result:
        ...
```

2. Создайте реализацию в `app/services/my_service.py`:
```python
class MyService:
    def __init__(self, repository: MyRepository):
        self.repository = repository

    def do_something(self, data: dict) -> Result:
        # Логика
        pass
```

3. Зарегистрируйте в контейнере `app/containers.py`:
```python
class MyContainer(containers.DeclarativeContainer):
    my_repository = providers.Singleton(MyRepository)

    my_service: providers.Factory[MyServiceProtocol] = providers.Factory(
        MyService,
        repository=my_repository,
    )
```

### Создание нового API эндпоинта

1. Используйте DRF для всех API:
```python
class MyAPIView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [UserRateThrottle]

    def get(self, request):
        container = request.container
        service = container.my_app.my_service()
        result = service.get_data()
        return Response(result)
```

2. Зарегистрируйте в `app/urls.py`:
```python
path('api/my-endpoint/', MyAPIView.as_view(), name='my_endpoint'),
```

**Важно:**
- Все API должны быть через DRF, не через function-based views
- Версионирования API нет: эндпоинты живут под `/api/...`
- Всегда добавляйте аутентификацию и throttling

### Работа с моделями

```python
class MyModel(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', 'created_at']),
        ]
```

**Правила:**
- Всегда добавляйте индексы для часто используемых полей
- Используйте `select_related` и `prefetch_related` для оптимизации запросов
- Не добавляйте бизнес-логику в модели (используйте сервисы)

### Работа с формами

```python
class MyForm(forms.ModelForm):
    class Meta:
        model = MyModel
        fields = ['field1', 'field2']
        widgets = {
            'field1': forms.TextInput(attrs={'class': 'input'}),
        }
```

**Правила:**
- Используйте ModelForm для форм, связанных с моделями
- Стилизуйте виджеты классами Tailwind/DaisyUI через `attrs`
- Валидация должна быть в форме, не в view

---

## 🧪 Тестирование

### Структура тестов

Тесты находятся в `app/tests/`:
- `test_models.py` - тесты моделей
- `test_views.py` - тесты views
- `test_services.py` - тесты сервисов
- `test_repositories.py` - тесты репозиториев

### Написание тестов

```python
from django.contrib.auth import get_user_model
from django.test import TestCase

User = get_user_model()

class ExpenseServiceTest(TestCase):
    def test_create_expense(self) -> None:
        user = User.objects.create_user(username='test-user')
        container = ApplicationContainer()
        service = container.expense.expense_service()
        # Тест логики
```

**Правила:**
- Используйте стандартные `django.test.TestCase` / `TransactionTestCase`
- В проекте используется только unittest, без pytest: никаких голых `assert` в тестах — только методы `self.assert*` (для сужения типов вместо `assert x is not None` используйте `if x is None: self.fail(...)`)
- Запускайте тесты через `python manage.py test`
- Не запускайте `manage.py test --parallel auto` без ограничения числа воркеров: на локальной машине это разрастается по памяти. Используйте `--parallel=4` (или `make test`)
- Покрытие тестами должно быть не менее 85%
- Используйте фикстуры для общих данных
- Тестируйте сервисы, а не только views

---

## 🔐 Безопасность

### Аутентификация

- JWT токены для API (`djangorestframework-simplejwt`)
- Session-based аутентификация для веб-интерфейса
- Всегда проверяйте `IsAuthenticated` для защищенных эндпоинтов

### Валидация данных

- Всегда валидируйте входные данные
- Используйте Django forms для валидации
- Используйте DRF serializers для API
- Никогда не доверяйте пользовательскому вводу

### Защита от атак

- CSRF защита включена по умолчанию
- CSP (Content Security Policy) настроен
- Rate limiting через `django-axes` и DRF throttling
- SQL injection защита через Django ORM

---

## 🚀 Запуск и разработка

### Установка зависимостей

```bash
# Устанавливает Python-зависимости, Node-зависимости и собирает JS
make install
```

### Запуск проекта

```bash
# Разработка
make start

# Продакшен
docker compose -f docker-compose.prod.yaml up -d
```

### Миграции

```bash
make migrate
```

### Статические файлы

```bash
make staticfiles
```

### JavaScript-сборка (esbuild)

**После любых изменений в JS-файлах необходимо выполнить сборку:**

```bash
# Однократная сборка всех бандлов
make build-js

# Режим наблюдения (пересборка при изменениях)
make watch-js
```

Esbuild (`esbuild.config.mjs`) собирает 13 entry points в `static/js/dist/`:

| Entry point | Выходной файл | Загружается на |
|---|---|---|
| `static/js/app.js` | `dist/app.js` | Все страницы |
| `static/js/pages/dashboard.js` | `dist/pages/dashboard.js` | Дашборд |
| `static/js/pages/budget.js` | `dist/pages/budget.js` | Бюджет |
| `static/js/pages/receipts.js` | `dist/pages/receipts.js` | Список чеков |
| `static/js/pages/receipt-update.js` | `dist/pages/receipt-update.js` | Редактирование чека |
| `static/js/pages/receipt-qr-scan.js` | `dist/pages/receipt-qr-scan.js` | Сканирование QR чека |
| `static/js/pages/receipt-qr-worker.js` | `dist/pages/receipt-qr-worker.js` | Worker распознавания QR |
| `static/js/pages/loan.js` | `dist/pages/loan.js` | Кредиты |
| `static/js/pages/profile.js` | `dist/pages/profile.js` | Профиль |
| `static/js/pages/finances-create.js` | `dist/pages/finances-create.js` | Создание транзакции |
| `static/js/pages/bank-statement-reconciliation.js` | `dist/pages/bank-statement-reconciliation.js` | Сверка банковской выписки |
| `static/js/pages/auditlog.js` | `dist/pages/auditlog.js` | Журнал аудита |
| `static/js/pages/bank-statement-upload.js` | `dist/pages/bank-statement-upload.js` | Загрузка банковской выписки |

**Важно:**
- `static/js/dist/` указан в `.gitignore` и `.dockerignore` — собранные файлы не хранятся в репозитории
- В production Docker-образе JS собирается автоматически в `node-builder` stage
- В локальной разработке Django-сервер читает уже собранные файлы — после изменений нужно вручную запустить `make build-js` (или держать открытым `make watch-js`)
- Исходники для page-specific бандлов — в `static/js/pages/`, они импортируют файлы из `static/js/`

---

## 📚 Важные файлы и директории

### Конфигурация

- `config/django/base.py` - основные настройки Django
- `config/django/prod.py` - настройки для продакшена
- `config/containers.py` - главный DI контейнер
- `config/urls.py` - главный URL конфиг

### Общие компоненты

- `hasta_la_vista_money/constants.py` - все константы проекта
- `core/` - общие компоненты (views, mixins, types)
- `core/protocols/` - общие протоколы

### Middleware

- `hasta_la_vista_money/compressor_middleware.py` - сжатие ответов
- `config/middleware.py` - настройка DI контейнера для request

---

## 🎯 Специфичные правила проекта

### 1. Использование констант

**Всегда** используйте константы из `constants.py`:
```python
# ❌ Плохо
paginate_by = 10

# ✅ Хорошо
from hasta_la_vista_money.constants import PAGINATE_BY_DEFAULT
paginate_by = PAGINATE_BY_DEFAULT
```

### 2. Работа с DI контейнером

**Всегда** получайте сервисы через контейнер:
```python
# ❌ Плохо
service = ExpenseService(repository)

# ✅ Хорошо
container = request.container
service = container.expense.expense_service()
```

### 3. Локализация

Все пользовательские сообщения должны быть локализованы:
```python
from django.utils.translation import gettext_lazy as _

message = _('Операция успешно создана!')
```

При добавлении или изменении пользовательских строк обновляйте `locale/en/LC_MESSAGES/django.po` и пересобирайте `locale/en/LC_MESSAGES/django.mo` (`makemessages --locale=en`, `compilemessages --locale=en`). В `django.po` не должно оставаться `fuzzy` и пустых `msgstr` (проверяйте через `msgfmt --check --statistics --output-file=/dev/null locale/en/LC_MESSAGES/django.po`).

### 4. Обработка ошибок

Используйте try-except для обработки ошибок:
```python
try:
    result = service.create_expense(data)
except ValidationError as e:
    return Response({'error': str(e)}, status=400)
```

### 5. Кеширование

Используйте Django cache framework:
```python
from django.core.cache import cache

cache_key = f'user_{user.id}_expenses'
cached_data = cache.get(cache_key)
if not cached_data:
    cached_data = expensive_operation()
    cache.set(cache_key, cached_data, timeout=300)
```

### 6. Комментарии

- Не пишите комментарии, которые пересказывают очевидный код, и не пишите «исторические» комментарии в стиле «раньше было X, теперь Y».
- Если комментарий действительно нужен (неочевидный инвариант, обход ограничения библиотеки/браузера), он должен объяснять **что происходит сейчас и почему**.
- В шаблонах Django запрещены шаблонные комментарии `{# ... #}` и `{% comment %}` (проверяется тестом `core.tests.test_template_comments`).

### 7. Фронтенд, деньги и HTMX

- Подключайте CSS и JS в шаблонах с `?v={% word_hash %}` (cache-busting).
- Форматируйте денежные суммы в шаблонах через `{% load comma %}` (`{{ amount|comma }}`), чтобы тысячные разделялись пробелом.
- Для ввода денежных сумм используйте `core.decimal_fields.DecimalField` (`type="text"`, `inputmode="decimal"`). Если поле привязано к Alpine `x-model`, форматируйте значение через `formatMoneyValue` прямо в обработчике ввода, иначе `x-model` затирает пробелы из `thousands-input.mjs`.
- Не размещайте поле живого HTMX-поиска (`input[type="search"]`) внутри контейнера, который сам заменяется через `hx-swap="outerHTML"` — выносите панель фильтров наружу, чтобы при вводе не терялся фокус.
- Для совместимости со строгим CSP указывайте `hx-history="false"` и не используйте inline-скрипты или выражения в `hx-trigger`.

### 8. Валидация ID и блокировки БД

- Разбирайте положительные целочисленные ID из параметров запроса и форм через `hasta_la_vista_money.core.ids.positive_int` (а не `.isdigit()`, которое пропускает не-ASCII символы вроде `²` и падает с `ValueError` в `int()`), и ограничивайте максимальный номер страницы/`OFFSET`.
- Не выполняйте сетевые запросы внутри `transaction.atomic()` — подготавливайте внешние данные до входа в транзакцию.
- При использовании `select_for_update()` вместе с `select_related()` указывайте `of=('self',)` и детерминированный `order_by('pk')`, чтобы не блокировать смежные таблицы и не ловить дедлоки.
- Перед удалением изменяемых строк (например, ожидаемых плановых операций) блокируйте их через `select_for_update(of=('self',))` и перепроверяйте статус под блокировкой, а не вызывайте `.delete()` по предварительно прочитанному queryset.

---

## 🔍 Поиск и навигация по коду

### Где искать код

- **Модели**: `app/models.py`
- **Views**: `app/views.py` (HTML), `app/apis.py` (API)
- **Сервисы**: `app/services/`
- **Репозитории**: `app/repositories/`
- **Протоколы**: `app/protocols/`
- **Контейнеры DI**: `app/containers.py`
- **URLs**: `app/urls.py`
- **Шаблоны**: `app/templates/app/`
- **Статика**: `static/`

### Типичные задачи

1. **Добавить новую функциональность:**
   - Создать модель → миграцию → репозиторий → сервис → view → URL → шаблон

2. **Исправить баг:**
   - Найти соответствующий сервис/view → понять логику → исправить → добавить тест

3. **Оптимизировать запрос:**
   - Проверить использование `select_related`/`prefetch_related` → добавить индексы → использовать кеш

---

## ⚠️ Частые ошибки и как их избежать

1. **Дублирование кода:**
   - Используйте базовые классы и миксины
   - Выносите общую логику в сервисы

2. **N+1 запросы:**
   - Всегда используйте `select_related` для ForeignKey
   - Используйте `prefetch_related` для ManyToMany и reverse ForeignKey

3. **Отсутствие валидации:**
   - Всегда валидируйте данные в формах/serializers
   - Используйте Django validators

4. **Хардкод значений:**
   - Используйте константы из `constants.py`
   - Используйте настройки Django для конфигурации

5. **Игнорирование типизации:**
   - Всегда добавляйте type hints
   - Используйте протоколы для интерфейсов

---

## 🌿 Правила именования веток

AI-агенты должны создавать ветки только по предсказуемому формату,
совместимому с Conventional Commits и Release Please:

```
<type>/<scope>-<short-description>
```

**Правила:**
- `type` должен быть одним из типов Conventional Commits: `feat`, `fix`, `chore`, `docs`, `test`, `refactor`, `perf`, `ci`
- `scope` должен отражать приложение или область изменений: `finance_account`, `receipts`, `expense`, `income`, `loan`, `budget`, `api`, `auth`, `commands`, `ci`, `release`
- `short-description` пишется на английском, в lowercase kebab-case
- В названии ветки запрещены пробелы, заглавные буквы, подчёркивания, кириллица и произвольные разделители
- Название ветки должно отражать суть задачи, а не быть произвольным заголовком или дословной фразой пользователя

**Примеры:**
```bash
# ✅ Правильно
fix/transactions-static-mobile-layout
refactor/commands-service-protocols
feat/receipts-qr-validation
ci/release-please-title-check

# ❌ Неправильно
Refactor/service protocols commands
fix transactions layout
some-random-branch
правка-чеков
```

При создании веток через Agent Manager или другие инструменты агент обязан
использовать этот же формат в `branchName`.

---

## 📝 Правила коммитов (Conventional Commits)

Проект использует [Conventional Commits](https://www.conventionalcommits.org/) для автоматического управления версиями через **Release Please**.

### Формат коммита

```
<type>(<scope>): <description>
```

**Важно:** тип и описание — строчными буквами, двоеточие обязательно. Release Please **игнорирует** коммиты без этого формата.

### Типы коммитов

| Тип | Описание | Влияние на версию |
|---|---|---|
| `feat` | Новая функциональность | MINOR (2.1.0 → 2.2.0) |
| `fix` | Исправление бага | PATCH (2.1.0 → 2.1.1) |
| `chore` | Обслуживание, зависимости | нет |
| `docs` | Документация | нет |
| `test` | Тесты | нет |
| `refactor` | Рефакторинг без новой функциональности | нет |
| `perf` | Оптимизация производительности | нет |
| `ci` | Изменения CI/CD | нет |

Для **BREAKING CHANGE** (MAJOR) добавляйте `!` после типа: `feat!: ...` или указывайте `BREAKING CHANGE:` в теле коммита.

### Примеры

```bash
# ✅ Правильно
git commit -m "fix(sberbank): correct grace period debt calculation"
git commit -m "feat(receipts): add QR code validation"
git commit -m "fix: prevent negative balance on account withdrawal"

# ❌ Неправильно — Release Please проигнорирует
git commit -m "Fix Sberbank grace period debt calculation"
git commit -m "Fixed bug in receipts"
git commit -m "FEAT: add new feature"
```

### Scope (необязательный, но рекомендуемый)

Используйте название Django-приложения: `finance_account`, `receipts`, `expense`, `income`, `loan`, `budget`, `api`, `auth`.

### Если коммит не попал в Release Please PR

Если коммит был смерджен без правильного формата и не появился в Release Please PR — добавьте пустой коммит с корректным сообщением:

```bash
git commit --allow-empty -m "fix(sberbank): correct grace period debt calculation"
git push
```

Release Please подхватит его при следующем запуске и обновит PR с changelog.

### Правила заголовков PR

Заголовок PR **обязан** следовать тому же формату Conventional Commits, что и коммиты:

```
<type>(<scope>): <description>
```

**Важно:**
- Заголовок PR проверяется CI-воркфлоу `.github/workflows/semantic-pull-request.yml` (`amannn/action-semantic-pull-request`): допустимые типы — `feat`, `fix`, `chore`, `docs`, `test`, `refactor`, `perf`, `ci`, а описание (`subject`) обязано соответствовать `^[a-z].+$` (начинаться со строчной латинской буквы).
- Заголовок PR пишется **на английском языке**. Release Please формирует changelog из заголовков PR, и английский заголовок гарантирует читаемый changelog.
- Тип и описание — строчными буквами.
- Scope соответствует Django-приложению: `finance_account`, `receipts`, `expense`, `income`, `loan`, `budget`, `api`, `auth`.

**Примеры:**
```bash
# ✅ Правильно
feat(finance_account): capitalize actual interest payments
fix(receipts): prevent delete errors on missing receipt
refactor(loan): extract amortization schedule calculator

# ❌ Неправильно
feat(finance_account): капитализировать фактические проценты
Fix receipt delete errors
FEAT: add new feature
```

---

## 📖 Дополнительные ресурсы

- [Документация проекта](https://hasta-la-vista-money.readthedocs.io/)
- [Django документация](https://docs.djangoproject.com/)
- [DRF документация](https://www.django-rest-framework.org/)
- [Dependency Injector документация](https://python-dependency-injector.ets-labs.org/)

---

## 🎓 Примеры кода

### Полный пример создания нового функционала

```python
# 1. Протокол (app/protocols/services.py)
class MyFeatureServiceProtocol(Protocol):
    def process(self, data: dict) -> Result:
        ...

# 2. Модель (app/models.py)
class MyFeature(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    data = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

# 3. Репозиторий (app/repositories/my_feature_repository.py)
class MyFeatureRepository:
    def get_by_user(self, user: User) -> QuerySet[MyFeature]:
        return MyFeature.objects.filter(user=user)

# 4. Сервис (app/services/my_feature_service.py)
class MyFeatureService:
    def __init__(
        self,
        repository: MyFeatureRepository,
    ):
        self.repository = repository

    def process(self, data: dict) -> Result:
        # Бизнес-логика
        return result

# 5. Контейнер (app/containers.py)
class MyAppContainer(containers.DeclarativeContainer):
    my_feature_repository = providers.Singleton(MyFeatureRepository)

    my_feature_service: providers.Factory[MyFeatureServiceProtocol] = (
        providers.Factory(
            MyFeatureService,
            repository=my_feature_repository,
        )
    )

# 6. API View (app/apis.py)
class MyFeatureAPIView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [UserRateThrottle]

    def post(self, request):
        container = request.container
        service = container.my_app.my_feature_service()
        result = service.process(request.data)
        return Response(result, status=201)

# 7. URL (app/urls.py)
path('api/my-feature/', MyFeatureAPIView.as_view(), name='my_feature'),
```

---
