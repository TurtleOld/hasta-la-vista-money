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

    function incomingConfirm(fragment) {
        if (!fragment) return null;
        if (typeof fragment.querySelector === 'function') {
            const form = fragment.querySelector('form');
            if (form && typeof form.getAttribute === 'function') {
                return form.getAttribute('hx-confirm');
            }
        }
        if (typeof fragment.getAttribute === 'function') {
            return fragment.getAttribute('hx-confirm');
        }
        return null;
    }

    function syncHxConfirm(target, fragment) {
        if (typeof target.setAttribute !== 'function') return;
        const confirm = incomingConfirm(fragment);
        if (confirm === null || confirm === undefined) {
            if (typeof target.removeAttribute === 'function') {
                target.removeAttribute('hx-confirm');
            }
            return;
        }
        target.setAttribute('hx-confirm', confirm);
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
