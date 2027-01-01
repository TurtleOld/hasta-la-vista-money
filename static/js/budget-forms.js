(function () {
    const budgetFormSelector = '.budget-plan-form, .budget-limit-form';

    function findBudgetForm(target) {
        if (!target || typeof target.closest !== 'function') return null;
        return target.closest(budgetFormSelector);
    }

    function isProtectedOobTarget(target) {
        if (!target || typeof target.matches !== 'function') return false;
        if (target.matches('form')) {
            return Boolean(findBudgetForm(target));
        }
        return target.matches('.budget-category-row');
    }

    function fieldInput(form, field) {
        if (!form.elements || typeof form.elements.namedItem !== 'function') {
            return null;
        }
        return form.elements.namedItem(field);
    }

    function errorSlot(form) {
        if (typeof form.querySelector !== 'function') return null;
        return form.querySelector('[data-budget-amount-error]');
    }

    function formOf(element) {
        if (!element) return null;
        if (typeof element.matches === 'function' && element.matches('form')) {
            return element;
        }
        if (typeof element.querySelector === 'function') {
            return element.querySelector('form');
        }
        return null;
    }

    function hasDirtyInput(target) {
        if (!target || typeof target.querySelector !== 'function') {
            return false;
        }
        return target.querySelector('input[data-budget-dirty="1"]') !== null;
    }

    function formInputs(form) {
        if (!form || typeof form.querySelectorAll !== 'function') {
            return [];
        }
        return form.querySelectorAll('input');
    }

    function requestForm(event) {
        const detail = event.detail;
        const elt = (detail && detail.elt) || event.target;
        return findBudgetForm(elt);
    }

    function snapshotSubmittedRevisions(form) {
        for (const input of formInputs(form)) {
            if (input.dataset) {
                input.dataset.budgetSubmittedRev =
                    input.dataset.budgetEditRev || '';
            }
        }
    }

    function hasPendingEdit(input) {
        if (!input || !input.dataset) return false;
        if (input.dataset.budgetDirty !== '1') return false;
        return (
            (input.dataset.budgetEditRev || '') !==
            (input.dataset.budgetSubmittedRev || '')
        );
    }

    function clearInputDirtyIfSubmitted(input) {
        if (!input || !input.dataset) return;
        const currentRev = input.dataset.budgetEditRev || '';
        const submittedRev = input.dataset.budgetSubmittedRev || '';
        if (currentRev === submittedRev) {
            delete input.dataset.budgetDirty;
        }
    }

    function clearFormDirty(form) {
        for (const input of formInputs(form)) {
            clearInputDirtyIfSubmitted(input);
            const id = focusedElementId(input);
            if (id && typeof document.getElementById === 'function') {
                const current = document.getElementById(id);
                if (current && current !== input) {
                    clearInputDirtyIfSubmitted(current);
                }
            }
        }
    }

    function formId(form) {
        if (!form || typeof form.getAttribute !== 'function') return null;
        return form.getAttribute('id');
    }

    function syncFormConfirm(targetForm, incomingForm) {
        if (!targetForm || typeof targetForm.setAttribute !== 'function') {
            return;
        }
        const confirm =
            incomingForm && typeof incomingForm.getAttribute === 'function'
                ? incomingForm.getAttribute('hx-confirm')
                : null;
        if (confirm === null || confirm === undefined) {
            if (typeof targetForm.removeAttribute === 'function') {
                targetForm.removeAttribute('hx-confirm');
            }
            return;
        }
        targetForm.setAttribute('hx-confirm', confirm);
    }

    function targetFormsById(target) {
        const forms = new Map();
        if (!target || typeof target.querySelectorAll !== 'function') {
            return forms;
        }
        for (const form of target.querySelectorAll('form[id]')) {
            const id = formId(form);
            if (id && !forms.has(id)) forms.set(id, form);
        }
        return forms;
    }

    function syncHxConfirm(target, incoming) {
        if (!target || !incoming) return;
        if (typeof target.matches === 'function' && target.matches('form')) {
            syncFormConfirm(target, formOf(incoming));
            return;
        }
        if (typeof incoming.querySelectorAll !== 'function') return;
        const targets = targetFormsById(target);
        for (const incomingForm of incoming.querySelectorAll('form[id]')) {
            const id = formId(incomingForm);
            const targetForm = id ? targets.get(id) : null;
            if (targetForm) syncFormConfirm(targetForm, incomingForm);
        }
    }

    document.addEventListener('budget:amount-error', (event) => {
        const form = findBudgetForm(event.target);
        if (!form) return;

        const { field, message } = event.detail || {};
        fieldInput(form, field)?.setAttribute('aria-invalid', 'true');
        const slot = errorSlot(form);
        if (slot) slot.textContent = message || '';
    });

    document.addEventListener('input', (event) => {
        const form = findBudgetForm(event.target);
        if (!form) return;

        if (event.target.dataset) {
            const editRev =
                (Number(event.target.dataset.budgetEditRev) || 0) + 1;
            event.target.dataset.budgetEditRev = String(editRev);
            event.target.dataset.budgetDirty = '1';
        }
        if (typeof event.target.removeAttribute === 'function') {
            event.target.removeAttribute('aria-invalid');
        }
        const slot = errorSlot(form);
        if (slot) slot.textContent = '';
    });

    document.addEventListener('change', (event) => {
        const target = event.target;
        if (!target || !findBudgetForm(target)) return;
        if (target.dataset) {
            target.dataset.budgetPendingChange = '1';
        }
    });

    document.addEventListener('focusout', (event) => {
        const input = event.target;
        if (!input || !findBudgetForm(input)) return;
        if (!input.dataset) return;
        if (input.dataset.budgetDirty !== '1') return;
        if (input.dataset.budgetPendingChange === '1') return;
        if (
            (input.dataset.budgetEditRev || '') ===
            (input.dataset.budgetSubmittedRev || '')
        ) {
            return;
        }
        input.dataset.budgetPendingChange = '1';
        if (typeof input.dispatchEvent === 'function') {
            input.dispatchEvent(new Event('change', { bubbles: true }));
        }
    });

    document.addEventListener('keydown', (event) => {
        if (event.key !== 'Enter') return;
        const form = findBudgetForm(event.target);
        if (!form) return;

        event.preventDefault();
        if (typeof event.target.dispatchEvent === 'function') {
            event.target.dispatchEvent(new Event('change', { bubbles: true }));
        }
    });

    const inFlightFieldIds = new Set();

    function markFieldsInFlight(form) {
        for (const input of formInputs(form)) {
            const id = focusedElementId(input);
            if (id) inFlightFieldIds.add(id);
        }
    }

    function clearFieldsInFlight(form) {
        for (const input of formInputs(form)) {
            const id = focusedElementId(input);
            if (id) inFlightFieldIds.delete(id);
        }
    }

    document.addEventListener('htmx:beforeRequest', (event) => {
        const form = requestForm(event);
        snapshotSubmittedRevisions(form);
        markFieldsInFlight(form);
        for (const input of formInputs(form)) {
            if (input.dataset) delete input.dataset.budgetPendingChange;
        }
    });

    document.addEventListener('htmx:afterRequest', (event) => {
        const detail = event.detail;
        if (!detail) return;
        const form = requestForm(event);
        clearFieldsInFlight(form);
        if (detail.successful !== true) return;
        clearFormDirty(form);
    });

    function copyDirtyFieldState(source, destination) {
        if (!source || !destination) return;
        destination.value = source.value;
        destination.dataset.budgetDirty = source.dataset.budgetDirty;
        destination.dataset.budgetEditRev = source.dataset.budgetEditRev;
        destination.dataset.budgetSubmittedRev =
            source.dataset.budgetSubmittedRev;
    }

    function incomingField(fragment, input) {
        if (!fragment || typeof fragment.querySelector !== 'function') {
            return null;
        }
        const fieldId = input.getAttribute('id');
        if (fieldId) {
            const byId = fragment.querySelector(`#${fieldId}`);
            if (byId) return byId;
        }
        const form = findBudgetForm(input);
        const parentFormId = formId(form);
        const fieldName = input.getAttribute('name');
        if (!parentFormId || !fieldName) return null;
        const incomingForm = fragment.querySelector(`#${parentFormId}`);
        if (!incomingForm || typeof incomingForm.querySelector !== 'function') {
            return null;
        }
        return incomingForm.querySelector(`input[name="${fieldName}"]`);
    }

    function isDebtInputId(id) {
        return (
            typeof id === 'string' &&
            id.startsWith('budget-debt-input-')
        );
    }

    function carryDirtyFieldState(target, fragment) {
        if (!target || typeof target.querySelectorAll !== 'function') {
            return true;
        }
        let canSwap = true;
        for (const input of target.querySelectorAll(
            'input[data-budget-dirty="1"]',
        )) {
            const id = focusedElementId(input);
            const pending = hasPendingEdit(input);
            const inFlightDebt = Boolean(
                id &&
                    isDebtInputId(id) &&
                    inFlightFieldIds.has(id),
            );
            if (!pending && !inFlightDebt) continue;
            const destination = incomingField(fragment, input);
            if (!destination) {
                if (pending) canSwap = false;
                continue;
            }
            copyDirtyFieldState(input, destination);
            if (
                input.dataset.budgetPendingChange === '1' ||
                inFlightDebt
            ) {
                destination.dataset.budgetResend = '1';
            }
        }
        return canSwap;
    }

    let pendingWorkspaceDrafts = null;

    function isWorkspaceTarget(element) {
        if (!element) return false;
        if (element.id === 'budget-month-workspace') return true;
        return Boolean(
            typeof element.getAttribute === 'function' &&
                element.getAttribute('id') === 'budget-month-workspace',
        );
    }

    function isDebtRowTarget(element) {
        if (!element) return false;
        const id = focusedElementId(element);
        return typeof id === 'string' && id.startsWith('budget-debt-row-');
    }

    function snapshotWorkspaceDrafts(root, { includeInFlight = true } = {}) {
        const drafts = [];
        if (!root || typeof root.querySelectorAll !== 'function') {
            return drafts;
        }
        for (const input of root.querySelectorAll(
            'input[data-budget-dirty="1"]',
        )) {
            const id = focusedElementId(input);
            if (!id) continue;
            if (
                !hasPendingEdit(input) &&
                !(includeInFlight && inFlightFieldIds.has(id))
            ) {
                continue;
            }
            drafts.push({
                id,
                value: input.value,
                editRev: input.dataset.budgetEditRev,
                submittedRev: input.dataset.budgetSubmittedRev,
            });
        }
        return drafts;
    }

    function restoreWorkspaceDrafts() {
        if (!pendingWorkspaceDrafts) return;
        const drafts = pendingWorkspaceDrafts;
        pendingWorkspaceDrafts = null;
        if (typeof document.getElementById !== 'function') return;
        for (const draft of drafts) {
            const input = document.getElementById(draft.id);
            if (!input || !input.dataset) continue;
            input.value = draft.value;
            input.dataset.budgetDirty = '1';
            let editRev = draft.editRev;
            if (
                draft.submittedRev !== undefined &&
                (editRev || '') === (draft.submittedRev || '')
            ) {
                editRev = String((Number(editRev) || 0) + 1);
            }
            if (editRev !== undefined) {
                input.dataset.budgetEditRev = editRev;
            }
            if (draft.submittedRev !== undefined) {
                input.dataset.budgetSubmittedRev = draft.submittedRev;
            }
            if (typeof input.dispatchEvent === 'function') {
                input.dispatchEvent(new Event('change', { bubbles: true }));
            }
        }
    }

    let pendingWorkspaceFocusId = null;

    document.addEventListener('htmx:beforeSwap', (event) => {
        const detail = event.detail;
        if (!detail) return;
        if (
            !isWorkspaceTarget(detail.target) &&
            !isDebtRowTarget(detail.target)
        ) {
            return;
        }
        if (isWorkspaceTarget(detail.target)) {
            const active = document.activeElement;
            const activeId = focusedElementId(active);
            if (
                activeId &&
                activeId.startsWith('budget-mandatory-toggle-') &&
                active &&
                (detail.target === active ||
                    (typeof detail.target.contains === 'function' &&
                        detail.target.contains(active)))
            ) {
                pendingWorkspaceFocusId = activeId;
            }
        }
        if (
            isDebtRowTarget(detail.target) &&
            hasPendingEditInside(detail.target)
        ) {
            detail.swapOverride = 'none';
        }
        const drafts = snapshotWorkspaceDrafts(detail.target, {
            includeInFlight: !isDebtRowTarget(detail.target),
        });
        if (drafts.length) pendingWorkspaceDrafts = drafts;
    });

    let pendingExpenseListFocusId = null;

    function hasPendingEditInside(target) {
        if (!target || typeof target.querySelectorAll !== 'function') {
            return false;
        }
        for (const input of target.querySelectorAll(
            'input[data-budget-dirty="1"]',
        )) {
            if (hasPendingEdit(input)) return true;
        }
        return false;
    }

    function isDebtStructureTarget(element) {
        if (!element) return false;
        return (
            isDebtRowTarget(element) ||
            focusedElementId(element) === 'budget-debt-section'
        );
    }

    function focusedElementId(element) {
        if (!element) return null;
        if (typeof element.getAttribute === 'function') {
            const id = element.getAttribute('id');
            if (id) return id;
        }
        return element.id || null;
    }

    document.addEventListener('htmx:oobBeforeSwap', (event) => {
        const detail = event.detail;
        if (!detail) return;
        const target = detail.target;
        if (!target) return;
        if (isDebtStructureTarget(target)) {
            if (hasPendingEditInside(target)) {
                detail.shouldSwap = false;
            }
            return;
        }
        if (!isProtectedOobTarget(target)) {
            if (target.id === 'budget-expense-list') {
                const active = document.activeElement;
                pendingExpenseListFocusId =
                    active &&
                    typeof target.contains === 'function' &&
                    target.contains(active)
                        ? focusedElementId(active)
                        : null;
                if (!carryDirtyFieldState(target, detail.fragment)) {
                    detail.shouldSwap = false;
                    const drafts = snapshotWorkspaceDrafts(target, {
                        includeInFlight: false,
                    });
                    if (drafts.length) pendingWorkspaceDrafts = drafts;
                }
            }
            return;
        }
        const activeElement = document.activeElement;
        const containsActive = Boolean(
            activeElement &&
            (target === activeElement ||
                (typeof target.contains === 'function' &&
                    target.contains(activeElement))),
        );
        if (!containsActive && !hasDirtyInput(target)) return;
        detail.shouldSwap = false;
        syncHxConfirm(target, detail.fragment);
    });

    let expenseListSwapped = false;

    document.addEventListener('htmx:oobAfterSwap', (event) => {
        const detail = event.detail;
        if (!detail) return;
        const target = detail.target;
        if (!target || target.id !== 'budget-expense-list') return;
        expenseListSwapped = true;
    });

    function openContainingDetails(element) {
        let parent = element ? element.parentElement : null;
        while (parent) {
            if (
                (parent.tagName &&
                    String(parent.tagName).toLowerCase() === 'details') ||
                (typeof parent.matches === 'function' &&
                    parent.matches('details'))
            ) {
                parent.open = true;
            }
            parent = parent.parentElement;
        }
    }

    document.addEventListener('htmx:afterSettle', () => {
        if (
            !expenseListSwapped &&
            !pendingExpenseListFocusId &&
            !pendingWorkspaceFocusId &&
            !pendingWorkspaceDrafts
        ) {
            return;
        }
        if (expenseListSwapped) {
            expenseListSwapped = false;
            if (typeof document.getElementById === 'function') {
                const list = document.getElementById('budget-expense-list');
                if (list && typeof list.querySelectorAll === 'function') {
                    for (const input of list.querySelectorAll(
                        'input[data-budget-resend="1"]',
                    )) {
                        delete input.dataset.budgetResend;
                        if (typeof input.dispatchEvent === 'function') {
                            input.dispatchEvent(
                                new Event('change', { bubbles: true }),
                            );
                        }
                    }
                }
            }
        }
        restoreWorkspaceDrafts();
        if (pendingWorkspaceFocusId) {
            const workspaceFocusId = pendingWorkspaceFocusId;
            pendingWorkspaceFocusId = null;
            if (typeof document.getElementById === 'function') {
                const workspaceTarget =
                    document.getElementById(workspaceFocusId);
                if (
                    workspaceTarget &&
                    typeof workspaceTarget.focus === 'function'
                ) {
                    openContainingDetails(workspaceTarget);
                    workspaceTarget.focus();
                }
            }
        }
        if (!pendingExpenseListFocusId) return;
        const focusId = pendingExpenseListFocusId;
        pendingExpenseListFocusId = null;
        if (typeof document.getElementById !== 'function') return;
        const target = document.getElementById(focusId);
        if (target && typeof target.focus === 'function') {
            openContainingDetails(target);
            target.focus();
        }
    });

    document.addEventListener('submit', (event) => {
        if (
            event.target &&
            typeof event.target.matches === 'function' &&
            event.target.matches(budgetFormSelector)
        ) {
            event.preventDefault();
        }
    });
}());
