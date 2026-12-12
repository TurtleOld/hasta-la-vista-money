import assert from 'node:assert/strict';
import test from 'node:test';

import {
  addQuickAmount,
  composerAmountMethods,
  sanitizeAmountInput,
} from '../../static/js/composer-amount.mjs';
import { formatMoneyValue } from '../../static/js/thousands-input.mjs';

function fakeComponent(amount = '') {
  const focusCalls = [];
  return {
    focusCalls,
    component: {
      amount,
      $refs: { amountInput: { focus: () => focusCalls.push('amountInput') } },
      ...composerAmountMethods,
    },
  };
}

test('adds a quick amount to an empty amount', () => {
  assert.equal(addQuickAmount('', '1000'), '1 000');
  assert.equal(addQuickAmount('', '10000'), '10 000');
});

test('adds quick amounts instead of replacing the current amount', () => {
  assert.equal(addQuickAmount('10 000', '1000'), '11 000');
  assert.equal(addQuickAmount('10000', '1000'), '11 000');
  assert.equal(addQuickAmount('11 000', '5000'), '16 000');
  assert.equal(addQuickAmount('1 000 000', '1000'), '1 001 000');
  assert.equal(addQuickAmount('999', '1000'), '1 999');
});

test('keeps the fractional part and its separator', () => {
  assert.equal(addQuickAmount('250,50', '1000'), '1 250,50');
  assert.equal(addQuickAmount('250.50', '1000'), '1 250.50');
  assert.equal(addQuickAmount('0,5', '1000'), '1 000,5');
  assert.equal(addQuickAmount('999,99', '1000'), '1 999,99');
});

test('adds without floating point precision loss', () => {
  assert.equal(addQuickAmount('0,10', '1000'), '1 000,10');
  assert.equal(
    addQuickAmount('9007199254740993', '1'),
    '9 007 199 254 740 994',
  );
});

test('sanitizes typed input without dropping thousands separators', () => {
  assert.equal(sanitizeAmountInput('11 000'), '11 000');
  assert.equal(sanitizeAmountInput('1\u00a0234\u202f567'), '1 234 567');
  assert.equal(sanitizeAmountInput('1 234,5'), '1 234,5');
  assert.equal(sanitizeAmountInput('1 234.5'), '1 234.5');
  assert.equal(sanitizeAmountInput('12a3'), '123');
  assert.equal(sanitizeAmountInput('1.2.3'), '1.23');
  assert.equal(sanitizeAmountInput('  1  000 '), '1 000');
  assert.equal(sanitizeAmountInput('115000'), '115 000');
});

test('quick amounts are already in the format the input formatter keeps', () => {
  for (const [current, expected] of [
    ['', '1 000'],
    ['10 000', '11 000'],
    ['250,50', '1 250,50'],
    ['250.50', '1 250.50'],
  ]) {
    const added = addQuickAmount(current, '1000');
    assert.equal(formatMoneyValue(added), expected, current);
    assert.equal(
      formatMoneyValue(sanitizeAmountInput(added)),
      expected,
      current,
    );
  }
});

test('sanitizing keeps the amount produced by the quick chips', () => {
  assert.equal(sanitizeAmountInput(addQuickAmount('10 000', '1000')), '11 000');
});

test('component methods add, sanitize and reset the amount', () => {
  const { component, focusCalls } = fakeComponent('10 000');
  component.addAmount('1000');
  assert.equal(component.amount, '11 000');

  component.amount = '2 50a0';
  component.sanitizeAmount();
  assert.equal(component.amount, '2 500');

  component.clearAmount();
  assert.equal(component.amount, '');
  assert.deepEqual(focusCalls, ['amountInput']);
});

test('resetting an already empty amount still returns focus to the input', () => {
  const { component, focusCalls } = fakeComponent();
  component.clearAmount();
  assert.equal(component.amount, '');
  assert.deepEqual(focusCalls, ['amountInput']);
});
