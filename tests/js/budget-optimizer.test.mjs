import test from 'node:test';
import assert from 'node:assert/strict';

import {
  computeOptimizationState,
  formatMoneyAmount,
  parseMoneyAmount,
  parseSignedMoneyAmount,
} from '../../static/js/budget-optimizer.mjs';

test('parseMoneyAmount strips spaces and handles comma decimals', () => {
  assert.equal(parseMoneyAmount('12 500,50'), 12500.5);
  assert.equal(parseMoneyAmount('10\u00a0000'), 10000);
  assert.equal(parseMoneyAmount('-50'), 0);
  assert.equal(parseMoneyAmount(''), 0);
  assert.equal(parseMoneyAmount('abc'), 0);
});

test('parseSignedMoneyAmount preserves negative free balance', () => {
  assert.equal(parseSignedMoneyAmount('-5 000'), -5000);
  assert.equal(parseSignedMoneyAmount('2 500,50'), 2500.5);
  assert.equal(parseSignedMoneyAmount(''), 0);
});

test('formatMoneyAmount groups thousands with spaces', () => {
  assert.equal(formatMoneyAmount(12500), '12 500');
  assert.equal(formatMoneyAmount(0), '0');
  assert.equal(formatMoneyAmount(-3000), '-3 000');
});

test('computeOptimizationState tracks saved total, progress, and forecast', () => {
  const result = computeOptimizationState({
    rows: [
      { currentPlan: '10000', draftPlan: '8000' },
      { currentPlan: '5000', draftPlan: '5000' },
      { currentPlan: '4000', draftPlan: '3500' },
    ],
    target: '5000',
    currentFreeBalance: -5000,
  });

  assert.equal(result.savedTotal, 2500);
  assert.equal(result.changedCount, 2);
  assert.equal(result.target, 5000);
  assert.equal(result.remaining, 2500);
  assert.equal(result.progressPercent, 50);
  assert.equal(result.forecastFreeBalance, -2500);
});

test('computeOptimizationState caps progress at 100 percent', () => {
  const result = computeOptimizationState({
    rows: [{ currentPlan: '10000', draftPlan: '4000' }],
    target: '3000',
    currentFreeBalance: -3000,
  });

  assert.equal(result.savedTotal, 6000);
  assert.equal(result.remaining, 0);
  assert.equal(result.progressPercent, 100);
  assert.equal(result.forecastFreeBalance, 3000);
});
