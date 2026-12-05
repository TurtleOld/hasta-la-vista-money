/* Tours are bound to concrete screens: their steps only exist on the view
   they were written for, so list pages and their forms/markup flows must be
   told apart by exact path instead of a substring match. */
const PAGE_PATHS = new Map([
  ['/receipts', 'receipts'],
  ['/finance_account', 'finance_account'],
  ['/finance', 'finances'],
  ['/budget', 'budget'],
  ['/budget/expenses', 'budget_expense'],
  ['/budget/incomes', 'budget_income'],
  ['/loan', 'loan'],
]);

/* The profile screen is rendered by two routes: users:profile for a concrete
   user and the users:list_users alias for the current one. */
const PROFILE_PATHS = new Set(['/users/list/users']);
const PROFILE_ID_PATTERN = /^\/users\/profile\/\d+$/;

export const VALID_PAGES = new Set([...PAGE_PATHS.values(), 'profile']);

export function currentTourPage(pathname) {
  const path = normalizePathname(pathname);
  if (PROFILE_PATHS.has(path) || PROFILE_ID_PATTERN.test(path)) {
    return 'profile';
  }
  return PAGE_PATHS.get(path) || 'unknown';
}

export function isValidPage(pageName) {
  return VALID_PAGES.has(pageName);
}

function normalizePathname(pathname) {
  if (typeof pathname !== 'string') {
    return '';
  }
  const path = pathname.split('?')[0].split('#')[0];
  return path.length > 1 && path.endsWith('/') ? path.slice(0, -1) : path;
}
