import { decimalLimits, parseDecimalInput } from './decimal-input.js';

export function calculateLoanPreview({ amount, rate, period, type }) {
  if (type.value !== 'Annuity') return null;

  const amountValue = parseDecimalInput(
    amount.value,
    decimalLimits(amount.dataset),
  );
  const rateValue = parseDecimalInput(rate.value, decimalLimits(rate.dataset));
  const months = Number(period.value);
  if (!(amountValue > 0) || !(rateValue > 0)) return null;
  if (!Number.isInteger(months) || months < 1) return null;

  const monthlyRate = rateValue / 100 / 12;
  const monthly =
    (amountValue * monthlyRate) / (1 - (1 + monthlyRate) ** -months);
  const total = monthly * months;
  if (!Number.isFinite(total)) return null;

  return { monthly, interest: total - amountValue, total };
}
