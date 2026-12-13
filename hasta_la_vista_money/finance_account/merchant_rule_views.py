"""Managing the merchant rules of a user from the category settings page."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views import View

from hasta_la_vista_money.core.ids import positive_int
from hasta_la_vista_money.users.models import (
    BankStatementRow,
    MerchantCategory,
    User,
)
from hasta_la_vista_money.users.protocols.services import (
    MerchantCategorizationServiceProtocol,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.core.types import RequestWithContainer

RULES_TEMPLATE = 'finance_account/partials/_merchant_rules.html'


@dataclass(frozen=True)
class MerchantRuleRow:
    """One rule of the user and the categories its type allows."""

    rule: MerchantCategory
    categories: tuple[tuple[int, str], ...]


def merchant_rules_service(
    request: HttpRequest,
) -> MerchantCategorizationServiceProtocol:
    """Resolve merchant rules through the request container."""
    request_with_container = cast('RequestWithContainer', request)
    return cast(
        'MerchantCategorizationServiceProtocol',
        request_with_container.container.users.merchant_categorization_service(),
    )


def merchant_rules_context(request: HttpRequest) -> dict[str, Any]:
    """Build the context of the merchant rules section."""
    user = cast('User', request.user)
    transaction_type = _transaction_type_filter(request)
    query = request.GET.get('q', '').strip()
    service = merchant_rules_service(request)
    options = service.category_options(
        user_id=user.pk,
        transaction_types=BankStatementRow.TransactionType.values,
    )
    return {
        'merchant_rules': [
            MerchantRuleRow(
                rule=rule,
                categories=tuple(
                    options.get(rule.transaction_type, ()),
                ),
            )
            for rule in service.list_rules(
                user_id=user.pk,
                search=query,
                transaction_type=transaction_type,
            )
        ],
        'merchant_rules_query': query,
        'merchant_rules_type': transaction_type,
        'merchant_rules_types': BankStatementRow.TransactionType.choices,
    }


def _transaction_type_filter(request: HttpRequest) -> str:
    value = request.GET.get('type', '')
    return value if value in BankStatementRow.TransactionType.values else ''


def _rules_response(
    request: HttpRequest,
    error: ValidationError | None = None,
) -> HttpResponse:
    context = merchant_rules_context(request)
    if error is not None:
        context['merchant_rules_error'] = ' '.join(error.messages)
    return render(request, RULES_TEMPLATE, context)


def _is_htmx(request: HttpRequest) -> bool:
    return request.headers.get('HX-Request') == 'true'


def _rule_id(pk: int) -> int:
    rule_id = positive_int(str(pk))
    if rule_id is None:
        raise Http404
    return rule_id


class MerchantRulesView(LoginRequiredMixin, View):
    """Render the merchant rules of the user, filtered by key and type."""

    def get(
        self,
        request: HttpRequest,
        *args: Any,
        **kwargs: Any,
    ) -> HttpResponse:
        return _rules_response(request)


class MerchantRuleUpdateView(LoginRequiredMixin, View):
    """Change the category or the mode of one rule of the user."""

    def post(
        self,
        request: HttpRequest,
        pk: int,
        *args: Any,
        **kwargs: Any,
    ) -> HttpResponse:
        rule_id = _rule_id(pk)
        user = cast('User', request.user)
        mode = request.POST.get('mode') or MerchantCategory.Mode.REMEMBER
        if mode not in MerchantCategory.Mode.values:
            raise Http404
        try:
            merchant_rules_service(request).update_rule(
                user_id=user.pk,
                rule_id=rule_id,
                category_id=positive_int(request.POST.get('category', '')),
                mode=mode,
            )
        except MerchantCategory.DoesNotExist:
            raise Http404 from None
        except ValidationError as error:
            return _rules_response(request, error)
        if not _is_htmx(request):
            return redirect('finances_categories')
        return _rules_response(request)


class MerchantRuleDeleteView(LoginRequiredMixin, View):
    """Delete one rule of the user."""

    def post(
        self,
        request: HttpRequest,
        pk: int,
        *args: Any,
        **kwargs: Any,
    ) -> HttpResponse:
        user = cast('User', request.user)
        try:
            merchant_rules_service(request).delete_rule(
                user_id=user.pk,
                rule_id=_rule_id(pk),
            )
        except MerchantCategory.DoesNotExist:
            raise Http404 from None
        if not _is_htmx(request):
            return redirect('finances_categories')
        return _rules_response(request)
