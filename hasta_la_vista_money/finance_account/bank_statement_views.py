from decimal import Decimal
from hashlib import sha256
from typing import TYPE_CHECKING, Any, Final, cast

import structlog
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import QuerySet
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import DetailView
from django.views.generic.edit import FormView

from hasta_la_vista_money import constants
from hasta_la_vista_money.constants import (
    PAGINATE_BY_DEFAULT,
    STATEMENT_RECONCILIATION_PAGE_SIZE,
)
from hasta_la_vista_money.finance_account.forms import (
    BankStatementUploadForm,
    RepaymentTransferLinkForm,
)
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.forms import CategoryForm
from hasta_la_vista_money.transactions.models import Category
from hasta_la_vista_money.users.models import (
    BankStatementRow,
    BankStatementUpload,
    User,
    bank_statement_expires_at,
)
from hasta_la_vista_money.users.protocols.services import (
    BankStatementImportServiceProtocol,
    BankStatementReconciliationServiceProtocol,
    StatementMarkupServiceProtocol,
    StatementRowLinkServiceProtocol,
)
from hasta_la_vista_money.users.services.bank_statement import (
    RosDorBankRowKind,
)
from hasta_la_vista_money.users.services.bank_statement_reconciliation import (
    InvalidReconciliationDecisionError,
    ReconciliationDecisionConflictError,
    ReconciliationExpiredError,
    StaleStatementCandidateError,
)
from hasta_la_vista_money.users.services.statement_markup import (
    REFUND_CATEGORY_NAME,
    StatementMarkupConflictError,
)
from hasta_la_vista_money.users.tasks import process_bank_statement_task

if TYPE_CHECKING:
    from hasta_la_vista_money.core.types import RequestWithContainer


logger = structlog.get_logger(__name__)

TRANSFER_ROW_KINDS: Final = frozenset(
    {RosDorBankRowKind.OWN_C2C, RosDorBankRowKind.UNKNOWN},
)

ROW_KIND_LABELS: Final[dict[str, Any]] = {
    RosDorBankRowKind.CARD: _('Оплата картой'),
    RosDorBankRowKind.CANCEL: _('Отмена'),
    RosDorBankRowKind.OWN_C2C: _('Перевод между своими счетами'),
    RosDorBankRowKind.C2C: _('Перевод по СБП'),
    RosDorBankRowKind.C2B: _('Оплата по СБП'),
    RosDorBankRowKind.UNKNOWN: _('Прочее'),
}


def _import_service(
    request: HttpRequest,
) -> BankStatementImportServiceProtocol:
    """Resolve statement import through the request container."""
    request_with_container = cast('RequestWithContainer', request)
    return cast(
        'BankStatementImportServiceProtocol',
        request_with_container.container.users.bank_statement_import_service(),
    )


def _reconciliation_service(
    request: HttpRequest,
) -> BankStatementReconciliationServiceProtocol:
    """Resolve statement reconciliation through the request container."""
    request_with_container = cast('RequestWithContainer', request)
    return cast(
        'BankStatementReconciliationServiceProtocol',
        request_with_container.container.users.bank_statement_reconciliation_service(),
    )


def _markup_service(request: HttpRequest) -> StatementMarkupServiceProtocol:
    """Resolve statement row markup through the request container."""
    request_with_container = cast('RequestWithContainer', request)
    return cast(
        'StatementMarkupServiceProtocol',
        request_with_container.container.users.statement_markup_service(),
    )


def _link_service(request: HttpRequest) -> StatementRowLinkServiceProtocol:
    """Resolve statement row links through the request container."""
    request_with_container = cast('RequestWithContainer', request)
    return cast(
        'StatementRowLinkServiceProtocol',
        request_with_container.container.users.statement_row_link_service(),
    )


class BankStatementUploadView(
    LoginRequiredMixin,
    FormView[BankStatementUploadForm],
):
    """View for uploading bank statements in PDF format."""

    template_name = 'finance_account/bank_statement_upload.html'
    form_class = BankStatementUploadForm

    def get_form_kwargs(self) -> dict[str, Any]:
        """Add user to form kwargs."""
        kwargs = super().get_form_kwargs()
        kwargs['user'] = cast('User', self.request.user)
        return kwargs

    def form_valid(self, form: BankStatementUploadForm) -> HttpResponse:
        """Process uploaded PDF file asynchronously."""
        user = cast('User', self.request.user)
        pdf_file = form.cleaned_data['pdf_file']
        account = form.cleaned_data['account']
        digest = sha256()
        for chunk in pdf_file.chunks():
            digest.update(chunk)
        pdf_file.seek(0)
        file_hash = digest.hexdigest()

        try:
            logger.info(
                'bank_statement_upload_creating',
                user_id=user.pk,
                account_id=account.pk,
            )

            # Create upload record
            upload, created = BankStatementUpload.objects.get_or_create(
                user=user,
                account=account,
                file_hash=file_hash,
                defaults={
                    'pdf_file': pdf_file,
                    'status': BankStatementUpload.Status.PENDING,
                    'expires_at': bank_statement_expires_at(
                        days=user.statement_retention_days,
                    ),
                },
            )

            logger.info(
                'bank_statement_upload_created',
                upload_id=upload.pk,
                user_id=user.pk,
            )

            should_start = created
            replay_started = False
            if not created:
                replay_started = _import_service(
                    self.request,
                ).prepare_known_replay(upload, pdf_file)
                should_start = replay_started

            if should_start:
                run_id = (
                    upload.celery_task_id
                    if replay_started
                    else _import_service(self.request).start_run(upload)
                )
                task_runner = cast(
                    'Any',
                    process_bank_statement_task,
                )
                try:
                    task = task_runner.delay(upload.pk, run_id)
                except Exception:
                    BankStatementUpload.objects.filter(
                        pk=upload.pk,
                        celery_task_id=run_id,
                    ).update(
                        status=BankStatementUpload.Status.FAILED,
                        celery_task_id='',
                        error_message=str(
                            _('Не удалось поставить задачу обработки выписки.'),
                        ),
                    )
                    raise
                logger.info(
                    'bank_statement_task_enqueued',
                    upload_id=upload.pk,
                    task_id=task.id,
                    run_id=run_id,
                )
            else:
                messages.warning(
                    self.request,
                    _('Эта выписка уже обрабатывается.'),
                )
            if replay_started:
                messages.warning(
                    self.request,
                    _(
                        'Этот файл уже известен. Запущена сверка без '
                        'автоматического проведения операций.',
                    ),
                )

            # Store upload ID in session for progress tracking
            self.request.session['last_upload_id'] = upload.pk

        except Exception as e:
            logger.exception(
                'bank_statement_upload_failed',
                user_id=user.pk,
            )
            messages.error(
                self.request,
                _('Произошла ошибка при загрузке файла: %(error)s')
                % {'error': e},
            )
            return self.form_invalid(form)

        return super().form_valid(form)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """Add extra context data."""
        context = super().get_context_data(**kwargs)
        user = cast('User', self.request.user)
        context['upload_history'] = Paginator(
            _reconciliation_service(self.request).upload_history(user.pk),
            PAGINATE_BY_DEFAULT,
        ).get_page(self.request.GET.get('page'))
        # Open progress only for the upload just submitted.
        last_upload_id = self.request.session.pop('last_upload_id', None)
        if last_upload_id:
            upload = BankStatementUpload.objects.filter(
                pk=last_upload_id,
                user=user,
            ).first()
            if upload and upload.status in {
                BankStatementUpload.Status.PENDING,
                BankStatementUpload.Status.PROCESSING,
                BankStatementUpload.Status.AWAITING_CONFIRMATION,
                BankStatementUpload.Status.FAILED,
            }:
                context['show_progress'] = True
                context['upload_id'] = upload.pk
        return context

    def get_success_url(self) -> str:
        """Return URL to redirect after successful upload."""
        # Redirect back to the same page to show progress
        return str(reverse_lazy('finance_account:bank_statement_upload'))


class BankStatementUploadStatusView(LoginRequiredMixin, View):
    """View for checking bank statement upload progress."""

    def get(
        self,
        request: HttpRequest,
        upload_id: int,
    ) -> JsonResponse:
        """Get upload status and progress.

        Args:
            request: HTTP request.
            upload_id: ID of the upload to check.

        Returns:
            JSON response with upload status and progress.
        """
        try:
            upload = BankStatementUpload.objects.get(
                id=upload_id,
                user=cast('User', request.user),
                account__user=cast('User', request.user),
            )

            def _decimal_or_none(value: Decimal | None) -> str | None:
                return str(value) if value is not None else None

            return JsonResponse(
                {
                    'status': upload.status,
                    'status_label': str(upload.get_status_display()),
                    'progress': upload.progress,
                    'total_transactions': upload.total_transactions,
                    'processed_transactions': upload.processed_transactions,
                    'income_count': upload.income_count,
                    'expense_count': upload.expense_count,
                    'skipped_count': upload.skipped_count,
                    'needs_transfer_count': upload.needs_transfer_count,
                    'error_message': upload.error_message,
                    'statement_closing_balance': _decimal_or_none(
                        upload.statement_closing_balance,
                    ),
                    'account_balance_after': _decimal_or_none(
                        upload.account_balance_after,
                    ),
                    'balance_discrepancy': _decimal_or_none(
                        upload.balance_discrepancy,
                    ),
                    'reconciliation_url': (
                        reverse(
                            'finance_account:bank_statement_markup'
                            if _markup_service(request)
                            .pending_rows(upload)
                            .exists()
                            else (
                                'finance_account:bank_statement_reconciliation'
                            ),
                            args=[upload.pk],
                        )
                        if upload.status
                        == BankStatementUpload.Status.AWAITING_CONFIRMATION
                        and _reconciliation_service(request)
                        .available_uploads(upload.user_id)
                        .filter(pk=upload.pk)
                        .exists()
                        else None
                    ),
                    'outcomes': {
                        'imported': upload.imported_count,
                        'linked': upload.linked_count,
                        'awaiting_decision': (upload.awaiting_decision_count),
                        'needs_transfer': upload.needs_transfer_count,
                        'expired': upload.expired_count,
                        'failed': upload.failed_count,
                    },
                },
            )

        except BankStatementUpload.DoesNotExist:
            return JsonResponse(
                {'error': 'Upload not found'},
                status=404,
            )


class BankStatementReconciliationView(
    LoginRequiredMixin,
    DetailView[BankStatementUpload],
):
    template_name = 'finance_account/bank_statement_reconciliation.html'
    context_object_name = 'upload'

    def get_queryset(self) -> QuerySet[BankStatementUpload]:
        user = cast('User', self.request.user)
        return _reconciliation_service(self.request).available_uploads(user.pk)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        service = _reconciliation_service(self.request)
        outcome = service.resolve_outcome(
            self.object,
            self.request.GET.get('outcome'),
        )
        page = Paginator(
            service.reconciliation_rows(self.object, outcome),
            STATEMENT_RECONCILIATION_PAGE_SIZE,
        ).get_page(
            self.request.GET.get('page'),
        )
        rows = list(page)
        # The stored snapshot was written at import time: rebuild it here so
        # a movement recorded later is never hidden by a stale page.
        snapshot = service.refresh_candidates(rows)
        context['page_obj'] = page
        context['rows'] = [
            {
                'row': row,
                'candidates': snapshot[row.pk].candidates,
                'conflicts': snapshot[row.pk].conflicts,
            }
            for row in rows
        ]
        context['outcome'] = outcome
        context['exclusion_codes'] = BankStatementRow.ExclusionCode.choices
        context['manual_link_window_days'] = (
            constants.STATEMENT_MANUAL_LINK_WINDOW_DAYS
        )
        context['overlap_warning'] = _import_service(
            self.request,
        ).has_overlapping_period(self.object)
        markup = _markup_service(self.request)
        context['exclusions'] = markup.confirmed_exclusions(self.object)
        context['legacy_skips'] = markup.legacy_skipped_rows(self.object)
        return context


class BankStatementMarkupView(
    LoginRequiredMixin,
    DetailView[BankStatementUpload],
):
    """Rows of an upload awaiting the user's markup."""

    template_name = 'finance_account/bank_statement_markup.html'
    context_object_name = 'upload'

    def get_queryset(self) -> QuerySet[BankStatementUpload]:
        user = cast('User', self.request.user)
        return _reconciliation_service(self.request).available_uploads(user.pk)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        user = cast('User', self.request.user)
        service = _markup_service(self.request)
        categories = {
            transaction_type: service.categories(user, transaction_type)
            for transaction_type in BankStatementRow.TransactionType.values
        }
        accounts = list(
            Account.objects.filter(
                user=user,
                archived_at__isnull=True,
            )
            .exclude(
                pk=self.object.account_id,
            )
            .exclude(type_account=constants.ACCOUNT_TYPE_DEPOSIT)
            .order_by('name_account'),
        )
        by_number = {a.account_number: a for a in accounts if a.account_number}
        remembered = service.remembered_categories(self.object)
        duplicates = service.probable_duplicates(self.object)
        duplicate_labels = {
            row_id: found.label for row_id, found in duplicates.items()
        }
        page = Paginator(
            service.pending_rows(self.object),
            STATEMENT_RECONCILIATION_PAGE_SIZE,
        ).get_page(self.request.GET.get('page'))
        context['page_obj'] = page
        context['accounts'] = accounts
        context['bulk_categories'] = [
            {'label': label, 'categories': categories[value]}
            for value, label in BankStatementRow.TransactionType.choices
        ]

        context['remembered_count'] = len(remembered)
        context['duplicate_count'] = len(duplicates)
        context['exclusions'] = service.confirmed_exclusions(self.object)
        context['legacy_skips'] = service.legacy_skipped_rows(self.object)
        context['exclusion_codes'] = BankStatementRow.ExclusionCode.choices
        context['rows'] = [
            {
                'row': row,
                'can_transfer': row.kind in TRANSFER_ROW_KINDS,
                'transfer_account': (
                    by_number.get(row.counterparty_account)
                    if row.kind == RosDorBankRowKind.OWN_C2C
                    else None
                ),
                'categories': categories.get(row.transaction_type or '', []),
                'remembered_id': remembered.get(row.pk),
                'duplicate': duplicate_labels.get(row.pk),
                'kind_label': ROW_KIND_LABELS.get(row.kind, ''),
                'refund_default': row.kind == RosDorBankRowKind.CANCEL
                and not any(
                    c.name == REFUND_CATEGORY_NAME
                    for c in categories.get(row.transaction_type or '', [])
                ),
            }
            for row in page
        ]
        return context


def _markup_message(reason: str) -> str:
    if reason == 'selection':
        return str(
            _('Выберите строки одного направления, кроме своих переводов.'),
        )
    if reason == 'category':
        return str(_('Выберите категорию подходящего типа.'))
    if reason == 'account':
        return str(_('Выберите свой счёт для перевода.'))
    if reason == 'account_number':
        return str(_('Номер счёта выбранного счёта не подходит.'))
    return str(_('Строка уже размечена или срок разметки истёк.'))


def _deferred_rows(request: HttpRequest) -> set[int]:
    """Return rows ticked «Отложить»; they stay unresolved."""
    return {
        int(value)
        for value in request.POST.getlist('row')
        if value.isdigit() and request.POST.get(f'defer-{value}')
    }


def _markup_decisions(
    request: HttpRequest,
) -> dict[int, tuple[str, int | str | None]]:
    """Read the per-row decisions of the markup page.

    «Отложить» wins over the other marks: the page ticks «Уже учтена» by
    itself for a found duplicate, so an explicit defer keeps the row
    unresolved instead of closing it.
    """
    decisions: dict[int, tuple[str, int | str | None]] = {}
    for value in request.POST.getlist('row'):
        if not value.isdigit():
            continue
        if request.POST.get(f'defer-{value}'):
            continue
        exclusion = request.POST.get(f'exclude-{value}', '')
        if exclusion:
            decisions[int(value)] = ('skip', exclusion)
            continue
        already = request.POST.get(f'already-{value}')
        if already:
            decisions[int(value)] = ('linked', already)
            continue
        account = request.POST.get(f'account-{value}', '')
        category = request.POST.get(f'category-{value}', '')
        if account.isdigit():
            decisions[int(value)] = ('transfer', int(account))
        elif category == 'refund':
            decisions[int(value)] = ('post', None)
        elif category.isdigit():
            decisions[int(value)] = ('post', int(category))
    return decisions


def _resolved_rows(request: HttpRequest, upload_id: int) -> set[int]:
    """Close the «Уже учтена» and excluded rows of the page.

    Every page action submits these marks, so they never reach the
    posting actions of the page.
    """
    decisions = {
        row_id: decision
        for row_id, decision in _markup_decisions(request).items()
        if decision[0] in {'skip', 'linked'}
    }
    if decisions:
        _markup_service(request).decide_many(
            upload_id,
            cast('User', request.user).pk,
            decisions,
        )
    return set(decisions)


class BankStatementMarkupDecisionView(LoginRequiredMixin, View):
    """Apply the decisions chosen for every row of the markup page."""

    def post(self, request: HttpRequest, upload_id: int) -> HttpResponse:
        user = cast('User', request.user)
        get_object_or_404(
            BankStatementUpload,
            pk=upload_id,
            user=user,
            account__user=user,
        )
        decisions = _markup_decisions(request)
        deferred = _deferred_rows(request)
        if not decisions and not deferred:
            messages.error(
                request,
                _('Выберите категорию хотя бы для одной строки.'),
            )
        elif decisions:
            decided, failed = _markup_service(request).decide_many(
                upload_id,
                user.pk,
                decisions,
            )
            if decided:
                messages.success(
                    request,
                    _('Размечено строк: %(count)s') % {'count': decided},
                )
            if failed:
                messages.error(
                    request,
                    _('Не удалось разметить строк: %(count)s')
                    % {'count': failed},
                )
        return redirect(
            reverse('finance_account:bank_statement_markup', args=[upload_id]),
        )


class BankStatementMarkupBulkView(LoginRequiredMixin, View):
    """Post the selected rows of one direction with one category."""

    def post(self, request: HttpRequest, upload_id: int) -> HttpResponse:
        user = cast('User', request.user)
        get_object_or_404(
            BankStatementUpload,
            pk=upload_id,
            user=user,
            account__user=user,
        )
        handled = _resolved_rows(request, upload_id) | _deferred_rows(request)
        row_ids = [
            int(value)
            for value in request.POST.getlist('rows')
            if value.isdigit() and int(value) not in handled
        ]
        if handled and not row_ids:
            return redirect(
                reverse(
                    'finance_account:bank_statement_markup',
                    args=[upload_id],
                ),
            )
        category = request.POST.get('category', '')
        try:
            _markup_service(request).post_many(
                list(
                    BankStatementRow.objects.filter(
                        pk__in=row_ids,
                        upload_id=upload_id,
                    ).values_list('pk', flat=True),
                ),
                user.pk,
                int(category) if category.isdigit() else None,
            )
        except StatementMarkupConflictError as error:
            messages.error(
                request,
                _markup_message(str(error)),
            )
        except ValidationError:
            messages.error(request, _('Не удалось провести строки.'))
        return redirect(
            reverse('finance_account:bank_statement_markup', args=[upload_id]),
        )


class BankStatementMarkupRememberedView(LoginRequiredMixin, View):
    """Post every row of the upload with a remembered category."""

    def post(self, request: HttpRequest, upload_id: int) -> HttpResponse:
        user = cast('User', request.user)
        get_object_or_404(
            BankStatementUpload,
            pk=upload_id,
            user=user,
            account__user=user,
        )
        _resolved_rows(request, upload_id)
        posted, skipped = _markup_service(request).post_remembered(
            upload_id,
            user.pk,
            _deferred_rows(request),
        )
        messages.success(
            request,
            _('Проведено строк: %(count)s') % {'count': posted},
        )
        if skipped:
            messages.error(
                request,
                _('Не удалось провести строк: %(count)s') % {'count': skipped},
            )
        return redirect(
            reverse('finance_account:bank_statement_markup', args=[upload_id]),
        )


class BankStatementMarkupCloseDuplicatesView(LoginRequiredMixin, View):
    """Close every found already-recorded row without creating money."""

    def post(self, request: HttpRequest, upload_id: int) -> HttpResponse:
        user = cast('User', request.user)
        get_object_or_404(
            BankStatementUpload,
            pk=upload_id,
            user=user,
            account__user=user,
        )
        closed = _markup_service(request).close_duplicates(
            upload_id,
            user.pk,
            _deferred_rows(request),
        )
        messages.success(
            request,
            _('Отмечено уже учтённых строк: %(count)s') % {'count': closed},
        )
        return redirect(
            reverse('finance_account:bank_statement_markup', args=[upload_id]),
        )


class BankStatementMarkupUndoExclusionView(LoginRequiredMixin, View):
    """Return an excluded row to processing without creating money."""

    def post(
        self,
        request: HttpRequest,
        upload_id: int,
        row_id: int,
    ) -> HttpResponse:
        user = cast('User', request.user)
        get_object_or_404(
            BankStatementUpload,
            pk=upload_id,
            user=user,
            account__user=user,
        )
        try:
            row = _markup_service(request).undo_exclusion(
                row_id,
                user.pk,
                upload_id,
            )
        except (
            BankStatementRow.DoesNotExist,
            BankStatementUpload.DoesNotExist,
        ) as error:
            raise Http404 from error
        except StatementMarkupConflictError:
            messages.error(
                request,
                _('Строка уже вернулась в обработку или срок истёк.'),
            )
            return redirect(
                reverse(
                    'finance_account:bank_statement_markup',
                    args=[upload_id],
                ),
            )
        destination = (
            'finance_account:bank_statement_markup'
            if row.decision == BankStatementRow.Decision.AWAITING_MARKUP
            else 'finance_account:bank_statement_reconciliation'
        )
        return redirect(reverse(destination, args=[upload_id]))


class BankStatementMarkupCategoryView(LoginRequiredMixin, View):
    """HTMX modal creating a category of the row type."""

    modal_template = 'finance_account/partials/statement_category_modal.html'
    created_template = (
        'finance_account/partials/statement_category_created.html'
    )

    def get(
        self,
        request: HttpRequest,
        upload_id: int,
        row_id: int,
    ) -> HttpResponse:
        row = self._row(request, upload_id, row_id)
        if 'close' in request.GET:
            return HttpResponse()
        return self._modal(
            request,
            row,
            CategoryForm(
                **self._form_kwargs(cast('User', request.user), row),
            ),
        )

    def post(
        self,
        request: HttpRequest,
        upload_id: int,
        row_id: int,
    ) -> HttpResponse:
        row = self._row(request, upload_id, row_id)
        user = cast('User', request.user)
        data = request.POST.copy()
        data['type'] = row.transaction_type or ''
        form = CategoryForm(data, **self._form_kwargs(user, row))
        if not form.is_valid():
            return self._modal(request, row, form)
        request_with_container = cast('RequestWithContainer', request)
        category_service = (
            request_with_container.container.transactions.category_service()
        )
        try:
            with transaction.atomic():
                category = category_service.create_category(user, form)
        except IntegrityError:
            form.add_error('name', _('Такая категория уже существует.'))
            return self._modal(request, row, form)
        return render(
            request,
            self.created_template,
            {'category': category, 'row': row},
        )

    @staticmethod
    def _row(
        request: HttpRequest,
        upload_id: int,
        row_id: int,
    ) -> BankStatementRow:
        user = cast('User', request.user)
        row = get_object_or_404(
            BankStatementRow,
            pk=row_id,
            upload_id=upload_id,
            upload__user=user,
            upload__account__user=user,
        )
        if row.transaction_type not in BankStatementRow.TransactionType.values:
            raise Http404
        return row

    @staticmethod
    def _form_kwargs(user: User, row: BankStatementRow) -> dict[str, Any]:
        return {
            'initial': {'type': row.transaction_type},
            'category_queryset': Category.objects.filter(
                user=user,
                type=row.transaction_type,
                system_kind='',
            ),
        }

    def _modal(
        self,
        request: HttpRequest,
        row: BankStatementRow,
        form: CategoryForm,
    ) -> HttpResponse:
        return render(request, self.modal_template, {'form': form, 'row': row})


class BankStatementReconciliationDecisionView(LoginRequiredMixin, View):
    def post(
        self,
        request: HttpRequest,
        upload_id: int,
        row_id: int,
    ) -> HttpResponse:
        row = get_object_or_404(
            BankStatementRow,
            pk=row_id,
            upload_id=upload_id,
            upload__user=request.user,
            upload__account__user=request.user,
        )
        try:
            _reconciliation_service(request).decide(
                row.pk,
                request.POST.get('decision', ''),
                cast('User', request.user).pk,
                self._candidate_id(request),
                request.POST.get('exclusion', ''),
            )
        except InvalidReconciliationDecisionError as error:
            if str(error) != 'candidate':
                return HttpResponse(status=400)
            messages.error(
                request,
                _('Выберите учтённую операцию перед подтверждением.'),
            )
            return redirect(
                reverse(
                    'finance_account:bank_statement_reconciliation',
                    args=[upload_id],
                ),
            )
        except ReconciliationDecisionConflictError:
            return HttpResponse(status=409)
        except ReconciliationExpiredError:
            return HttpResponse(status=410)
        except StaleStatementCandidateError:
            return self._stale_response(request, row)
        return redirect(
            reverse(
                'finance_account:bank_statement_reconciliation',
                args=[upload_id],
            ),
        )

    def _candidate_id(self, request: HttpRequest) -> int | None:
        value = request.POST.get('candidate')
        return int(value) if value and value.isdigit() else None

    def _stale_response(
        self,
        request: HttpRequest,
        row: BankStatementRow,
    ) -> JsonResponse:
        candidates = _reconciliation_service(request).current_candidates(row)
        return JsonResponse(
            {'candidates': list(candidates.values_list('pk', flat=True))},
            status=409,
        )


class BankStatementReconciliationManualLinkView(LoginRequiredMixin, View):
    """Link a statement row to a movement the owner picks by hand."""

    modal_template = 'finance_account/partials/statement_manual_link_modal.html'

    def get(
        self,
        request: HttpRequest,
        upload_id: int,
        row_id: int,
    ) -> HttpResponse:
        row = self._row(request, upload_id, row_id)
        if 'close' in request.GET:
            return HttpResponse()
        return render(request, self.modal_template, self._context(request, row))

    def post(
        self,
        request: HttpRequest,
        upload_id: int,
        row_id: int,
    ) -> HttpResponse:
        row = self._row(request, upload_id, row_id)
        value = request.POST.get('transaction', '')
        if not value.isdigit():
            return HttpResponse(status=400)
        user = cast('User', request.user)
        try:
            _reconciliation_service(request).link_recorded_movement(
                row.pk,
                int(value),
                user.pk,
            )
        except ReconciliationExpiredError:
            messages.error(request, _('Срок сверки выписки истёк.'))
        except (
            ReconciliationDecisionConflictError,
            StaleStatementCandidateError,
        ):
            messages.error(request, _('Выбранная операция больше не подходит.'))
        else:
            messages.success(
                request,
                _('Строка выписки связана с выбранной операцией.'),
            )
        return redirect(
            reverse(
                'finance_account:bank_statement_reconciliation',
                args=[upload_id],
            ),
        )

    @staticmethod
    def _row(
        request: HttpRequest,
        upload_id: int,
        row_id: int,
    ) -> BankStatementRow:
        return get_object_or_404(
            BankStatementRow,
            pk=row_id,
            upload_id=upload_id,
            upload__user=request.user,
            upload__account__user=request.user,
        )

    def _context(
        self,
        request: HttpRequest,
        row: BankStatementRow,
    ) -> dict[str, Any]:
        return {
            'row': row,
            'movements': _reconciliation_service(
                request,
            ).manual_link_movements(row),
            'window_days': constants.STATEMENT_MANUAL_LINK_WINDOW_DAYS,
        }


class BankStatementReconciliationBulkView(LoginRequiredMixin, View):
    """Apply one reconciliation decision to selected rows independently."""

    def post(
        self,
        request: HttpRequest,
        upload_id: int,
    ) -> JsonResponse:
        """Return a separate outcome for every selected statement row."""
        upload = get_object_or_404(
            BankStatementUpload,
            pk=upload_id,
            user=request.user,
            account__user=request.user,
        )
        decision = request.POST.get('decision', '')
        if (
            decision == BankStatementRow.Decision.NEW
            and request.POST.get('confirm_risk') != 'true'
        ):
            return JsonResponse(
                {'error': 'confirmation_required'},
                status=400,
            )
        row_ids = [
            int(value)
            for value in request.POST.getlist('rows')
            if value.isdigit()
        ]
        results = _reconciliation_service(request).bulk_decide(
            row_ids,
            decision,
            cast('User', request.user).pk,
            upload_id,
        )
        upload.refresh_from_db(
            fields=[
                'imported_count',
                'linked_count',
                'awaiting_decision_count',
                'needs_transfer_count',
                'expired_count',
                'failed_count',
            ],
        )
        return JsonResponse(
            {
                'results': [result.as_dict() for result in results],
                'outcomes': {
                    'imported': upload.imported_count,
                    'linked': upload.linked_count,
                    'awaiting_decision': upload.awaiting_decision_count,
                    'needs_transfer': upload.needs_transfer_count,
                    'expired': upload.expired_count,
                    'failed': upload.failed_count,
                },
            },
        )


class BankStatementReconciliationRevisionView(LoginRequiredMixin, View):
    """Revise a linked statement row to a newly imported transaction."""

    def post(
        self,
        request: HttpRequest,
        upload_id: int,
        row_id: int,
    ) -> HttpResponse:
        """Apply an owner-authorized linked-to-new revision."""
        get_object_or_404(
            BankStatementRow,
            pk=row_id,
            upload_id=upload_id,
            upload__user=request.user,
            upload__account__user=request.user,
        )
        try:
            _reconciliation_service(request).revise_linked_to_new(
                row_id,
                cast('User', request.user).pk,
            )
        except ReconciliationExpiredError:
            return HttpResponse(status=410)
        except ReconciliationDecisionConflictError:
            return HttpResponse(status=409)
        return redirect(
            reverse(
                'finance_account:bank_statement_reconciliation',
                args=[upload_id],
            ),
        )


class BankStatementPendingTransferDismissView(LoginRequiredMixin, View):
    """Close an unperformed repayment row without creating a movement."""

    def post(
        self,
        request: HttpRequest,
        upload_id: int,
        row_id: int,
    ) -> HttpResponse:
        """Mark a pending repayment as not a repayment."""
        get_object_or_404(
            BankStatementRow,
            pk=row_id,
            upload_id=upload_id,
            upload__user=request.user,
            upload__account__user=request.user,
        )
        try:
            _reconciliation_service(request).mark_not_payment(
                row_id,
                cast('User', request.user).pk,
            )
        except ReconciliationExpiredError:
            return HttpResponse(status=410)
        except ReconciliationDecisionConflictError:
            return HttpResponse(status=409)
        return redirect('finance_account:list')


class BankStatementPendingTransferLinkView(LoginRequiredMixin, View):
    """Close an unperformed repayment row by a recorded transfer."""

    def post(
        self,
        request: HttpRequest,
        upload_id: int,
        row_id: int,
    ) -> HttpResponse:
        """Link the pending repayment to the transfer the owner picked."""
        get_object_or_404(
            BankStatementRow,
            pk=row_id,
            upload_id=upload_id,
            upload__user=request.user,
            upload__account__user=request.user,
        )
        form = RepaymentTransferLinkForm(request.POST)
        if not form.is_valid():
            return self._reject(request)
        try:
            _link_service(request).link_repayment(
                row_id,
                form.cleaned_data['transfer'],
                cast('User', request.user).pk,
            )
        except BankStatementRow.DoesNotExist as error:
            raise Http404 from error
        except ReconciliationExpiredError:
            return HttpResponse(status=410)
        except ReconciliationDecisionConflictError:
            return HttpResponse(status=409)
        except StaleStatementCandidateError:
            return self._reject(request)
        messages.success(request, _('Погашение связано с переводом.'))
        return redirect('finance_account:list')

    @staticmethod
    def _reject(request: HttpRequest) -> HttpResponse:
        messages.error(
            request,
            _('Перевод не подходит для этой строки выписки.'),
        )
        return redirect('finance_account:list')
