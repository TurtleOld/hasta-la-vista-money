"""System health and readiness views."""

from functools import cached_property
from pathlib import Path
from typing import Any

from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.staticfiles import finders
from django.core.cache import cache
from django.db import connection
from django.db.models import QuerySet
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.generic import TemplateView

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.system.models import AuditLog, AuditOperationKind
from hasta_la_vista_money.system.services.audit_feed import (
    get_operation_detail,
    list_operations,
    parse_account_id,
    scope_to_account,
)
from hasta_la_vista_money.system.services.pwa import get_pwa_precache_payload
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.services.groups import (
    member_groups,
    readable_users,
)


@method_decorator(never_cache, name='dispatch')
class HealthCheckView(View):
    """Liveness probe that does not touch external dependencies."""

    http_method_names = ['get', 'head', 'options']

    def get(self, request: HttpRequest) -> JsonResponse:
        del request
        return JsonResponse({'status': 'ok'})


@method_decorator(never_cache, name='dispatch')
class ReadinessCheckView(View):
    """Readiness probe with database and cache checks."""

    http_method_names = ['get', 'head', 'options']

    def get(self, request: HttpRequest) -> JsonResponse:
        del request
        checks = {
            'database': self._database_is_ready(),
            'cache': self._cache_is_ready(),
        }
        is_ready = all(checks.values())
        status_code = 200 if is_ready else 503
        return JsonResponse(
            {
                'status': 'ok' if is_ready else 'unavailable',
                'checks': checks,
            },
            status=status_code,
        )

    def _database_is_ready(self) -> bool:
        try:
            connection.ensure_connection()
        except Exception:
            return False
        return True

    def _cache_is_ready(self) -> bool:
        try:
            cache_key = 'readiness-check'
            cache.set(cache_key, 'ok', timeout=constants.THIRTY)
            return bool(cache.get(cache_key) == 'ok')
        except Exception:
            return False


@method_decorator(never_cache, name='dispatch')
class ServiceWorkerView(View):
    http_method_names = ['get', 'head', 'options']

    def get(self, request: HttpRequest) -> HttpResponse:
        del request
        sw_path = finders.find('sw.js')
        if not sw_path:
            raise Http404
        response = HttpResponse(
            Path(sw_path).read_bytes(),
            content_type='application/javascript',
        )
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        response['Service-Worker-Allowed'] = '/'
        return response


@method_decorator(never_cache, name='dispatch')
class ServiceWorkerPrecacheView(View):
    http_method_names = ['get', 'head', 'options']

    def get(self, request: HttpRequest) -> JsonResponse:
        del request
        return JsonResponse(get_pwa_precache_payload())


@method_decorator(never_cache, name='dispatch')
class OfflineView(TemplateView):
    template_name = 'system/offline.html'


AUDIT_PAGE_SIZE = 30


class AuditLogView(LoginRequiredMixin, TemplateView):
    """The audit history feed: one row per operation, not per entry.

    Grouping and pagination are delegated to
    :func:`audit_feed.list_operations`, which does both in SQL so that an
    operation is never split across a page boundary. Filters narrow which
    operations are shown, never split one: the kind filter relies on every
    entry of an operation sharing one kind (set once per
    :func:`audit_operation` block), and the account filter keeps whole
    operations via :func:`audit_feed.scope_to_account`.
    """

    template_name = 'system/auditlog.html'

    @cached_property
    def scope_users(self) -> list[User]:
        """Users of the ``group_id`` scope; ``my`` unless chosen explicitly."""
        if not isinstance(self.request.user, User):
            raise TypeError('User must be authenticated')
        users = readable_users(
            self.request.user,
            self.request.GET.get('group_id'),
        )
        if not users:
            raise Http404(_('Группа не найдена'))
        return users

    def get_queryset(self) -> QuerySet[AuditLog]:
        qs = AuditLog.objects.filter(
            user__in=self.scope_users,
        ).select_related('user')
        kind = self.request.GET.get('kind', '')
        account = self.request.GET.get('account', '')
        date_from = self.request.GET.get('date_from', '')
        date_to = self.request.GET.get('date_to', '')
        if kind:
            qs = qs.filter(kind=kind)
        if account:
            qs = scope_to_account(qs, self.scope_users, account)
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
        return qs

    def get_context_data(
        self,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Build the feed page and the filter/choice context around it."""
        ctx = super().get_context_data(**kwargs)
        try:
            page = int(self.request.GET.get('page', '1'))
        except (TypeError, ValueError):
            raise Http404(_('Страница не найдена')) from None
        if page < 1:
            raise Http404(_('Страница не найдена'))
        feed_page = list_operations(
            self.get_queryset(),
            page=page,
            page_size=AUDIT_PAGE_SIZE,
        )
        ctx['rendered_operations'] = feed_page.operations
        ctx['page_obj'] = feed_page
        ctx['paginator'] = feed_page.paginator
        ctx['is_paginated'] = feed_page.paginator.num_pages > 1
        ctx['kind_choices'] = AuditOperationKind.choices
        if not isinstance(self.request.user, User):
            raise TypeError('User must be authenticated')
        ctx['account_choices'] = list(
            Account.objects.filter(user__in=self.scope_users)
            .order_by('name_account')
            .values_list('id', 'name_account'),
        )
        group_id = self.request.GET.get('group_id', '')
        ctx['group_choices'] = member_groups(self.request.user)
        ctx['show_owner'] = group_id not in {'', 'my'}
        scope_query = self.request.GET.copy()
        scope_query.pop('group_id', None)
        scope_query.pop('page', None)
        ctx['scope_querystring'] = scope_query.urlencode()
        account_raw = self.request.GET.get('account', '')
        kind_raw = self.request.GET.get('kind', '')
        date_from = self.request.GET.get('date_from', '')
        date_to = self.request.GET.get('date_to', '')
        ctx['filter'] = {
            'group_id': group_id,
            'kind': kind_raw,
            'account': account_raw,
            'date_from': date_from,
            'date_to': date_to,
        }
        filter_account_id = parse_account_id(account_raw)
        ctx['filter_account_id'] = filter_account_id
        ctx['feed_querystring'] = self.request.GET.urlencode()
        ctx['kind_label'] = dict(AuditOperationKind.choices).get(kind_raw, '')
        ctx['account_label'] = next(
            (
                name
                for account_id, name in ctx['account_choices']
                if account_id == filter_account_id
            ),
            '',
        )
        period_active = bool(date_from or date_to)
        ctx['period_active'] = period_active
        ctx['period_label'] = (
            f'{date_from} – {date_to}' if period_active else ''
        )
        ctx['active_filter_count'] = sum(
            (
                bool(kind_raw),
                bool(account_raw),
                period_active,
            ),
        )
        return ctx


class AuditOperationView(LoginRequiredMixin, TemplateView):
    """The operation screen: one operation, opened whole.

    Reachable at its own address on any width. A feed request (``HX-
    Request``) gets the same content as a bare partial, so the wide-screen
    accordion and the standalone page share one data source; a plain
    navigation gets the full page. Anything outside the history of the
    requesting user's family is a 404, never a redirect or an empty page.
    """

    template_name = 'system/audit_operation.html'
    partial_template_name = 'system/partials/_audit_operation_detail.html'

    def get_template_names(self) -> list[str]:
        if self.request.headers.get('HX-Request') == 'true':
            return [self.partial_template_name]
        return [str(self.template_name)]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        ctx = super().get_context_data(**kwargs)
        if not isinstance(self.request.user, User):
            raise TypeError('User must be authenticated')
        operation = get_operation_detail(
            readable_users(self.request.user, 'family'),
            kwargs['operation_key'],
        )
        if operation is None:
            raise Http404(_('Операция не найдена'))
        ctx['operation'] = operation
        account_raw = self.request.GET.get('account', '')
        ctx['filter_account_id'] = parse_account_id(account_raw)
        back_query = self.request.GET.urlencode()
        ctx['back_url'] = (
            f'{reverse("system:auditlog")}?{back_query}'
            if back_query
            else reverse('system:auditlog')
        )
        return ctx
