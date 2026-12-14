import assert from 'node:assert/strict';
import test from 'node:test';

import {
  transferReady,
  transferSideAllows,
} from '../../static/js/transfer-accounts.mjs';

test('allows any account while the other side is not selected', () => {
  assert.equal(
    transferSideAllows({ candidateId: 3, candidateCurrency: 'USD' }),
    true,
  );
});

test('rejects the same account on the other side', () => {
  assert.equal(
    transferSideAllows({
      otherAccountId: 4,
      otherCurrency: 'RUB',
      candidateId: 4,
      candidateCurrency: 'RUB',
    }),
    false,
  );
  assert.equal(
    transferSideAllows({
      otherAccountId: 4,
      otherCurrency: 'RUB',
      candidateId: '4',
      candidateCurrency: 'RUB',
    }),
    false,
  );
});

test('rejects a candidate in another currency', () => {
  assert.equal(
    transferSideAllows({
      otherAccountId: 4,
      otherCurrency: 'RUB',
      candidateId: 5,
      candidateCurrency: 'USD',
    }),
    false,
  );
});

test('allows a different account in the same currency', () => {
  assert.equal(
    transferSideAllows({
      otherAccountId: 4,
      otherCurrency: 'RUB',
      candidateId: 5,
      candidateCurrency: 'RUB',
    }),
    true,
  );
});

test('switching the source to another currency resets the target', () => {
  const nextSource = { id: 6, currency: 'USD' };
  assert.equal(
    transferSideAllows({
      candidateId: nextSource.id,
      candidateCurrency: nextSource.currency,
    }),
    true,
  );
  assert.equal(
    transferSideAllows({
      otherAccountId: nextSource.id,
      otherCurrency: nextSource.currency,
      candidateId: 2,
      candidateCurrency: 'RUB',
    }),
    false,
  );
  assert.equal(
    transferSideAllows({
      otherAccountId: nextSource.id,
      otherCurrency: nextSource.currency,
      candidateId: 7,
      candidateCurrency: 'USD',
    }),
    true,
  );
});

test('transfer is ready only with amount, same-currency accounts and date', () => {
  const base = {
    amount: 100,
    fromAccountId: 1,
    toAccountId: 2,
    fromCurrency: 'RUB',
    toCurrency: 'RUB',
    hasDate: true,
  };
  assert.equal(transferReady(base), true);
  assert.equal(transferReady({ ...base, amount: 0 }), false);
  assert.equal(transferReady({ ...base, toAccountId: 1 }), false);
  assert.equal(transferReady({ ...base, toCurrency: 'USD' }), false);
  assert.equal(transferReady({ ...base, fromCurrency: '' }), false);
  assert.equal(transferReady({ ...base, toAccountId: null }), false);
  assert.equal(transferReady({ ...base, hasDate: false }), false);
});
