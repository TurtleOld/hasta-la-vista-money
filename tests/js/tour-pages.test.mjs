import assert from 'node:assert/strict';
import test from 'node:test';

import {
  VALID_PAGES,
  currentTourPage,
  isValidPage,
} from '../../static/js/tour-pages.mjs';

test('only the receipt list opens the receipts tour', () => {
  assert.equal(currentTourPage('/receipts/'), 'receipts');
  assert.equal(currentTourPage('/receipts'), 'receipts');
  assert.equal(currentTourPage('/receipts/?group_id=my'), 'receipts');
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

test('account forms and markup do not open the account list tour', () => {
  assert.equal(currentTourPage('/finance_account/'), 'finance_account');
  assert.equal(currentTourPage('/finance_account'), 'finance_account');
  for (const pathname of [
    '/finance_account/create/',
    '/finance_account/change/7/',
    '/finance_account/transfer-money/',
    '/finance_account/bank-statement-upload/',
    '/finance_account/bank-statement-upload/3/markup/',
  ]) {
    assert.equal(
      currentTourPage(pathname),
      'unknown',
      `${pathname} started the account list tour`,
    );
  }
});

test('operations list has its own tour instead of the removed expense/income pages', () => {
  assert.equal(currentTourPage('/finance/'), 'finances');
  assert.equal(currentTourPage('/finance'), 'finances');
  for (const pathname of ['/finance/create/', '/finance/categories']) {
    assert.equal(
      currentTourPage(pathname),
      'unknown',
      `${pathname} started the operations tour`,
    );
  }
  assert.equal(currentTourPage('/expense/'), 'unknown');
  assert.equal(currentTourPage('/income/'), 'unknown');
});

test('budget and loan tours are bound to their own screens', () => {
  assert.equal(currentTourPage('/budget/'), 'budget');
  assert.equal(currentTourPage('/budget/?tab=matrix'), 'budget');
  assert.equal(currentTourPage('/budget/?tab=trends'), 'budget');
  assert.equal(currentTourPage('/loan/'), 'loan');
  for (const pathname of [
    '/budget/expenses/',
    '/budget/incomes/',
    '/budget/generate-date/',
    '/budget/change-planning/',
    '/loan/create/',
    '/loan/payment/create/',
  ]) {
    assert.equal(
      currentTourPage(pathname),
      'unknown',
      `${pathname} started a list tour`,
    );
  }
});

test('profile tour covers both profile routes only', () => {
  assert.equal(currentTourPage('/users/profile/12/'), 'profile');
  assert.equal(currentTourPage('/users/profile/12'), 'profile');
  assert.equal(currentTourPage('/users/list/users/'), 'profile');
  for (const pathname of [
    '/users/profile/password/',
    '/users/profile/',
    '/users/statistics/',
    '/users/dashboard/',
  ]) {
    assert.equal(
      currentTourPage(pathname),
      'unknown',
      `${pathname} started the profile tour`,
    );
  }
});

test('the removed reports route no longer starts a tour', () => {
  assert.equal(currentTourPage('/reports/'), 'unknown');
});

test('every returned page name is whitelisted', () => {
  const paths = [
    '/receipts/',
    '/receipts/create/',
    '/receipts/analytics/',
    '/budget/',
    '/budget/expenses/',
    '/budget/incomes/',
    '/finance/',
    '/expense/',
    '/income/',
    '/loan/',
    '/reports/',
    '/finance_account/',
    '/users/profile/12/',
    '/users/list/users/',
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
  assert.ok(VALID_PAGES.has('finances'));
  assert.ok(!VALID_PAGES.has('expense'));
  assert.ok(!VALID_PAGES.has('income'));
  assert.ok(!VALID_PAGES.has('budget_expense'));
  assert.ok(!VALID_PAGES.has('budget_income'));
  assert.ok(!VALID_PAGES.has('reports'));
});
