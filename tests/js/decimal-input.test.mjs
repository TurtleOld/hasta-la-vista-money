import assert from 'node:assert/strict';
import test from 'node:test';

import {
  decimalLimits,
  parseDecimalInput,
} from '../../static/js/decimal-input.js';

const LOAN_AMOUNT = { maxDigits: 20, decimalPlaces: 2 };
const LOAN_RATE = { maxDigits: 6, decimalPlaces: 2, min: 0.01, max: 999.99 };

test('parses decimal amounts with either separator and grouped digits', () => {
  for (const value of [
    '80343.58',
    '80343,58',
    '80 343,58',
    '80\u00a0343,58',
    '80\u202f343.58',
  ]) {
    assert.equal(parseDecimalInput(value), 80343.58, value);
  }
});

test('rejects invalid and non-finite amounts', () => {
  for (const value of [
    '0x100',
    'Infinity',
    'NaN',
    '1,234.56',
    '80 34,58',
    '1__2',
    '1_000,25',
    '١٢',
    '',
    '9'.repeat(400),
  ]) {
    assert.ok(Number.isNaN(parseDecimalInput(value)), value);
  }
});

test('applies decimal place and digit limits', () => {
  assert.ok(Number.isNaN(parseDecimalInput('1,234', LOAN_AMOUNT)), '1,234');
  assert.equal(parseDecimalInput('1 234,5', LOAN_AMOUNT), 1234.5);
  assert.equal(parseDecimalInput('1234,50', LOAN_AMOUNT), 1234.5);
  assert.ok(
    Number.isNaN(parseDecimalInput('123456789012345678901', LOAN_AMOUNT)),
    'too many digits',
  );
});

test('applies value bounds', () => {
  assert.ok(Number.isNaN(parseDecimalInput('1000', LOAN_RATE)), '1000');
  assert.ok(Number.isNaN(parseDecimalInput('0', LOAN_RATE)), '0');
  assert.equal(parseDecimalInput('999,99', LOAN_RATE), 999.99);
  assert.equal(parseDecimalInput('0,01', LOAN_RATE), 0.01);
});

test('reads limits from data attributes', () => {
  assert.deepEqual(decimalLimits({ maxDigits: '20', decimalPlaces: '2' }), {
    maxDigits: 20,
    decimalPlaces: 2,
  });
  assert.deepEqual(decimalLimits({ min: '' }), {});
  assert.deepEqual(decimalLimits(undefined), {});
});
