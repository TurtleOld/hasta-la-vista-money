export const RECEIPTS_LIST_PATHS = new Set(['/receipts', '/receipts/']);

export const VALID_PAGES = new Set([
  'receipts',
  'budget_expense',
  'budget_income',
  'budget',
  'expense',
  'income',
  'loan',
  'reports',
  'finance_account',
  'profile',
]);

/* Only the receipt list carries these controls; its subpages are other
   screens and must not open the list tour. */
export function currentTourPage(pathname) {
  if (RECEIPTS_LIST_PATHS.has(pathname)) {
    return 'receipts';
  }
  if (pathname.includes('/expense') && pathname.includes('/budget')) {
    return 'budget_expense';
  }
  if (pathname.includes('/income') && pathname.includes('/budget')) {
    return 'budget_income';
  }
  if (pathname.includes('/budget')) {
    return 'budget';
  }
  if (pathname.includes('/expense')) {
    return 'expense';
  }
  if (pathname.includes('/income')) {
    return 'income';
  }
  if (pathname.includes('/loan')) {
    return 'loan';
  }
  if (pathname.includes('/reports')) {
    return 'reports';
  }
  if (pathname.includes('/finance_account')) {
    return 'finance_account';
  }
  if (pathname.includes('/users/profile/')) {
    return 'profile';
  }
  return 'unknown';
}

export function isValidPage(pageName) {
  return VALID_PAGES.has(pageName);
}
