import assert from 'node:assert/strict';
import test from 'node:test';

import {
  RECEIPTS_LIST_PATHS,
  VALID_PAGES,
  currentTourPage,
  isValidPage,
} from '../../static/js/tour-pages.mjs';

test('only the receipt list opens the receipts tour', () => {
  assert.equal(currentTourPage('/receipts/'), 'receipts');
  assert.equal(currentTourPage('/receipts'), 'receipts');
  assert.ok(RECEIPTS_LIST_PATHS.has('/receipts/'));
});

test('receipt subpages never open the receipts tour', () => {
  for (const pathname of [
    '/receipts/analytics/',
    '/receipts/analytics',
    '/receipts/analytics?period=6',
    '/receipts/create/',
    '/receipts/upload/',
    '/receipts/create_seller/',
    '/receipts/42/',
    '/receipts/42/update/',
  ]) {
    assert.equal(
      currentTourPage(pathname),
      'unknown',
      `${pathname} started the receipts tour`,
    );
  }
});

test('other pages keep their own tours', () => {
  assert.equal(currentTourPage('/budget/'), 'budget');
  assert.equal(currentTourPage('/budget/expense/'), 'budget_expense');
  assert.equal(currentTourPage('/budget/income/'), 'budget_income');
  assert.equal(currentTourPage('/loan/'), 'loan');
  assert.equal(currentTourPage('/users/profile/'), 'profile');
  assert.equal(currentTourPage('/'), 'unknown');
});

test('every returned page name is whitelisted', () => {
  const paths = [
    '/receipts/',
    '/receipts/create/',
    '/receipts/analytics/',
    '/budget/',
    '/expense/',
    '/income/',
    '/loan/',
    '/reports/',
    '/finance_account/',
    '/users/profile/',
    '/',
  ];
  for (const pathname of paths) {
    const page = currentTourPage(pathname);
    assert.ok(
      page === 'unknown' || isValidPage(page),
      `${pathname} resolved to an unknown tour key: ${page}`,
    );
  }
  assert.ok(VALID_PAGES.has('receipts'));
});
