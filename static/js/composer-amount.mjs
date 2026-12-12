import { formatMoneyValue } from './thousands-input.mjs';

const AMOUNT_PARTS = /^([+-]?)(\d*)(?:([.,])(\d*))?$/;
const AMOUNT_JUNK = /[^\d.,\s]/g;
const WHITESPACE = /\s+/g;
const SEPARATOR = /[.,]/;
const SEPARATORS = /[.,]/g;

export function addQuickAmount(current, delta) {
  const parts = AMOUNT_PARTS.exec(
    String(current ?? '').replace(WHITESPACE, ''),
  );
  const sign = parts?.[1] ?? '';
  const whole = parts?.[2] || '0';
  const separator = parts?.[3] ?? '';
  const fraction = parts?.[4] ?? '';
  const total = BigInt(whole) + BigInt(delta);
  return formatMoneyValue(`${sign}${total}${separator}${fraction}`) ?? '';
}

export function sanitizeAmountInput(value) {
  const text = String(value ?? '')
    .replace(AMOUNT_JUNK, '')
    .replace(WHITESPACE, ' ')
    .trim();
  const separatorAt = text.search(SEPARATOR);
  const cleaned =
    separatorAt === -1
      ? text
      : text.slice(0, separatorAt + 1) +
        text.slice(separatorAt + 1).replace(SEPARATORS, '');
  return formatMoneyValue(cleaned) ?? cleaned;
}

export const composerAmountMethods = {
  addAmount(delta) {
    this.amount = addQuickAmount(this.amount, delta);
  },
  clearAmount() {
    this.amount = '';
    this.$refs.amountInput?.focus();
  },
  sanitizeAmount() {
    this.amount = sanitizeAmountInput(this.amount);
  },
};
