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
  // shortcut: typed grouping is kept as-is, upgrade to live re-grouping if
  // hand-typed spaces must never reach the server.
  const text = String(value ?? '')
    .replace(AMOUNT_JUNK, '')
    .replace(WHITESPACE, ' ')
    .trim();
  const separatorAt = text.search(SEPARATOR);
  if (separatorAt === -1) return text;
  return (
    text.slice(0, separatorAt + 1) +
    text.slice(separatorAt + 1).replace(SEPARATORS, '')
  );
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
