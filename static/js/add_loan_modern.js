import { calculateLoanPreview } from './loan-preview.mjs';

document.addEventListener('DOMContentLoaded', function() {
    const modals = document.querySelectorAll('.loan-modal-backdrop');

    function closeModals() {
        modals.forEach(modal => {
            modal.classList.add('hidden');
            modal.classList.remove('flex');
        });
        document.body.style.overflow = '';
    }

    document.querySelectorAll('.modal-open').forEach(button => {
        button.addEventListener('click', event => {
            event.preventDefault();
            const modal = document.getElementById(button.dataset.modal);
            if (!modal?.matches('.loan-modal-backdrop')) return;

            closeModals();
            modal.classList.remove('hidden');
            modal.classList.add('flex');
            document.body.style.overflow = 'hidden';
        });
    });

    modals.forEach(modal => {
        modal.querySelectorAll('.modal-close').forEach(button => {
            button.addEventListener('click', closeModals);
        });
        modal.addEventListener('click', event => {
            if (event.target === modal) closeModals();
        });
    });

    document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && document.querySelector('.loan-modal-backdrop.flex')) {
            closeModals();
        }
    });

    const form = document.querySelector('.needs-validation');
    if (form) {
        form.addEventListener('submit', function(event) {
            if (!form.checkValidity()) {
                event.preventDefault();
                event.stopPropagation();
            }
            form.classList.add('was-validated');
        });
    }

    const preview = document.getElementById('calculation-preview');
    if (!preview) return;

    const loanAmount = document.getElementById(preview.dataset.amountId);
    const interestRate = document.getElementById(preview.dataset.rateId);
    const period = document.getElementById(preview.dataset.periodId);
    const typeLoan = document.getElementById(preview.dataset.typeId);
    if (!loanAmount || !interestRate || !period || !typeLoan) return;

    const monthlyValue = preview.querySelector('[data-monthly-payment]');
    const interestValue = preview.querySelector('[data-total-interest]');
    const totalValue = preview.querySelector('[data-total-payment]');

    function updatePreview() {
        const result = calculateLoanPreview({
            amount: loanAmount,
            rate: interestRate,
            period,
            type: typeLoan,
        });
        preview.classList.toggle('hidden', !result);
        if (!result) return;

        monthlyValue.textContent = Math.round(result.monthly);
        interestValue.textContent = Math.round(result.interest);
        totalValue.textContent = Math.round(result.total);
    }

    [loanAmount, interestRate, period, typeLoan].forEach(field => {
        field.addEventListener('input', updatePreview);
        field.addEventListener('change', updatePreview);
    });
    updatePreview();
});
