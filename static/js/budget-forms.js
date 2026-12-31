(function () {
    const budgetFormSelector = '.budget-plan-form, .budget-limit-form';

    function findBudgetForm(target) {
        if (!target || typeof target.closest !== 'function') return null;
        return target.closest(budgetFormSelector);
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

        if (typeof event.target.removeAttribute === 'function') {
            event.target.removeAttribute('aria-invalid');
        }
        const slot = errorSlot(form);
        if (slot) slot.textContent = '';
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

    document.addEventListener('htmx:oobBeforeSwap', (event) => {
        const detail = event.detail;
        if (!detail) return;
        const target = detail.target;
        const activeElement = document.activeElement;
        if (!target || !activeElement) return;
        const containsActive = target === activeElement ||
            (typeof target.contains === 'function' &&
                target.contains(activeElement));
        if (containsActive) {
            detail.shouldSwap = false;
            syncHxConfirm(target, detail.fragment);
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
