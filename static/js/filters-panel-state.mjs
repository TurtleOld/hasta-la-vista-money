/* The filters panel remembers one boolean and nothing else: financial data
   never reaches web storage, and only a return to this screen restores the
   panel the user left open. */
export const FILTERS_PANEL_KEY = 'receipt-analytics-filters-open';

const RETURN_TYPES = new Set(['back_forward', 'reload']);

/* htmx reloads the page when its history entry is not cached, so Back to this
   screen arrives as `reload` rather than `back_forward`. */
export function isHistoryReturn(entries) {
  return RETURN_TYPES.has(entries?.[0]?.type);
}

export function filtersPanelWasOpen(storage, navigationEntries) {
  if (!storage || !isHistoryReturn(navigationEntries)) {
    return false;
  }
  try {
    return storage.getItem(FILTERS_PANEL_KEY) === '1';
  } catch (_error) {
    return false;
  }
}

export function rememberFiltersPanel(storage, open) {
  if (!storage) {
    return;
  }
  try {
    storage.setItem(FILTERS_PANEL_KEY, open ? '1' : '0');
  } catch (_error) {
    // Blocked storage only costs the restore, never the screen.
  }
}
