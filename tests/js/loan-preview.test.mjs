import assert from 'node:assert/strict';
import test from 'node:test';

import { calculateLoanPreview } from '../../static/js/loan-preview.mjs';

const AMOUNT_LIMITS = { maxDigits: '20', decimalPlaces: '2' };
const RATE_LIMITS = {
  maxDigits: '6',
  decimalPlaces: '2',
  min: '0.01',
  max: '999.99',
};

function loanFields({
  amount = '100000',
  rate = '12',
  period = '12',
  type = 'Annuity',
} = {}) {
  return {
    amount: { value: amount, dataset: AMOUNT_LIMITS },
    rate: { value: rate, dataset: RATE_LIMITS },
    period: { value: period },
    type: { value: type },
  };
}

test('annuity preview divides the loan into equal payments', () => {
  const result = calculateLoanPreview(loanFields());

  assert.ok(result !== null);
  assert.ok(Math.abs(result.monthly - 8884.88) < 0.01);
  assert.ok(Math.abs(result.total - 106618.55) < 0.01);
  assert.ok(Math.abs(result.interest - 6618.55) < 0.01);
});

test('preview accepts grouped amounts with either separator', () => {
  for (const amount of ['100 000,00', '100 000.00']) {
    const result = calculateLoanPreview(loanFields({ amount }));
    assert.ok(result !== null, amount);
  }
});

test('preview ignores amounts the form would reject', () => {
  for (const amount of ['1,234', '0', '-5000', '1_000', 'ninety']) {
    assert.equal(calculateLoanPreview(loanFields({ amount })), null, amount);
  }
});

test('preview ignores rates outside the loan model limits', () => {
  for (const rate of ['1000', '0', '-1', '12,345']) {
    assert.equal(calculateLoanPreview(loanFields({ rate })), null, rate);
  }
  assert.ok(calculateLoanPreview(loanFields({ rate: '999,99' })) !== null);
  assert.ok(calculateLoanPreview(loanFields({ rate: '0,01' })) !== null);
});

test('preview requires a positive whole number of months', () => {
  for (const period of ['0', '-12', '12,5', '12.5', '', 'months']) {
    assert.equal(calculateLoanPreview(loanFields({ period })), null, period);
  }
});

test('preview is limited to annuity loans', () => {
  assert.equal(
    calculateLoanPreview(loanFields({ type: 'Differentiated' })),
    null,
  );
});
