import assert from 'node:assert/strict';
import test from 'node:test';

import {
  FILTERS_PANEL_KEY,
  filtersPanelWasOpen,
  isHistoryReturn,
  rememberFiltersPanel,
} from '../../static/js/filters-panel-state.mjs';

function makeStorage(initial = null) {
  const values = new Map(
    initial === null ? [] : [[FILTERS_PANEL_KEY, initial]],
  );
  return {
    values,
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
  };
}

const BACK_FORWARD = [{ type: 'back_forward' }];
/* htmx reloads the page on a history cache miss, so Back arrives as reload. */
const RELOAD = [{ type: 'reload' }];
const NAVIGATE = [{ type: 'navigate' }];

test('the navigation type of a history return is recognised', () => {
  assert.equal(isHistoryReturn(BACK_FORWARD), true);
  assert.equal(isHistoryReturn(RELOAD), true);
  assert.equal(isHistoryReturn(NAVIGATE), false);
  assert.equal(isHistoryReturn([]), false);
  assert.equal(isHistoryReturn(undefined), false);
});

test('a history return restores an open panel', () => {
  assert.equal(filtersPanelWasOpen(makeStorage('1'), BACK_FORWARD), true);
  assert.equal(filtersPanelWasOpen(makeStorage('0'), BACK_FORWARD), false);
  assert.equal(filtersPanelWasOpen(makeStorage(), BACK_FORWARD), false);
});

test('a page reload restores an open panel', () => {
  assert.equal(filtersPanelWasOpen(makeStorage('1'), RELOAD), true);
  assert.equal(filtersPanelWasOpen(makeStorage('0'), RELOAD), false);
});

test('a normal visit starts collapsed whatever was stored', () => {
  assert.equal(filtersPanelWasOpen(makeStorage('1'), NAVIGATE), false);
  assert.equal(filtersPanelWasOpen(makeStorage('1'), []), false);
});

test('the panel state is stored as a single flag', () => {
  const storage = makeStorage();

  rememberFiltersPanel(storage, true);
  assert.equal(storage.getItem(FILTERS_PANEL_KEY), '1');

  rememberFiltersPanel(storage, false);
  assert.equal(storage.getItem(FILTERS_PANEL_KEY), '0');
});

test('blocked storage never breaks the screen', () => {
  const throwing = {
    getItem() {
      throw new Error('denied');
    },
    setItem() {
      throw new Error('denied');
    },
  };

  assert.equal(filtersPanelWasOpen(throwing, BACK_FORWARD), false);
  assert.doesNotThrow(() => rememberFiltersPanel(throwing, true));
  assert.equal(filtersPanelWasOpen(null, BACK_FORWARD), false);
  assert.doesNotThrow(() => rememberFiltersPanel(null, true));
});
