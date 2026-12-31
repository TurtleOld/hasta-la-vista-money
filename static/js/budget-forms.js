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
        if (typeof event.target.blur === 'function') {
            event.target.blur();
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
