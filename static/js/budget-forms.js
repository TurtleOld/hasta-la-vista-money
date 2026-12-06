(function () {
    const budgetFormSelector = '.budget-plan-form, .budget-limit-form';

    document.addEventListener('budget:amount-error', (event) => {
        const form = event.target.closest(budgetFormSelector);
        if (!form) return;

        const { field, message } = event.detail;
        form.elements.namedItem(field)?.setAttribute('aria-invalid', 'true');
        form.querySelector('[data-budget-amount-error]').textContent = message;
    });

    document.addEventListener('submit', (event) => {
        if (event.target.matches(budgetFormSelector)) {
            event.preventDefault();
        }
    });
}());
