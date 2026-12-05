import assert from 'node:assert/strict';
import test from 'node:test';

const CONTENT_ID = 'receipt-analytics-content';
const DISCLOSURE_CLASS = 'receipts-analytics-disclosure';

const bodyHandlers = new Map();
const disclosure = {
  open: false,
  classList: { contains: (name) => name === DISCLOSURE_CLASS },
};
const rangeRadio = { checked: false };
const storage = {
  values: new Map([['receipt-analytics-filters-open', '1']]),
  getItem(key) {
    return this.values.get(key) ?? null;
  },
  setItem(key, value) {
    this.values.set(key, value);
  },
};
globalThis.sessionStorage = storage;
const filtersForm = {
  submits: 0,
  querySelector: (selector) =>
    selector.includes('[value="range"]') ? rangeRadio : null,
  requestSubmit() {
    this.submits += 1;
  },
};

globalThis.document = {
  readyState: 'complete',
  documentElement: {
    classList: { contains: () => false },
    getAttribute: () => null,
  },
  body: {
    addEventListener(name, handler) {
      const handlers = bodyHandlers.get(name) || [];
      handlers.push(handler);
      bodyHandlers.set(name, handlers);
    },
  },
  getElementById: () => null,
  querySelector: (selector) =>
    selector === '.' + DISCLOSURE_CLASS ? disclosure : null,
  querySelectorAll: () => [],
};

await import('../../static/js/pages/receipts-analytics.js');

function bodyHandler(name) {
  const handlers = bodyHandlers.get(name) || [];
  assert.equal(handlers.length, 1, `${name} handler was not registered`);
  return handlers[0];
}

function expand(value) {
  disclosure.open = value;
  bodyHandler('toggle')({ target: disclosure });
}

function swapContent() {
  bodyHandler('htmx:afterSwap')({ detail: { target: { id: CONTENT_ID } } });
}

test('a normal visit starts collapsed even after an open panel', () => {
  assert.equal(disclosure.open, false);
});

test('a swap keeps the filters panel open while the user filters', () => {
  expand(true);

  disclosure.open = false;
  swapContent();

  assert.equal(
    disclosure.open,
    true,
    'a filter change collapsed the panel the user was working in',
  );
});

test('a swap keeps a panel the user closed collapsed', () => {
  expand(false);

  disclosure.open = true;
  swapContent();

  assert.equal(disclosure.open, false);
});

function changeControl(id, value) {
  bodyHandler('change')({
    target: {
      id,
      value,
      closest: (selector) =>
        selector === '#receipt-analytics-filters' ? filtersForm : null,
    },
  });
}

test('picking a date switches the period to the custom range', () => {
  rangeRadio.checked = false;
  filtersForm.submits = 0;

  changeControl('id_date_from', '2026-01-01');

  assert.equal(
    rangeRadio.checked,
    true,
    'the date would be dropped while a preset period stays selected',
  );
  assert.equal(filtersForm.submits, 1);
});

test('an empty date submits without switching the period', () => {
  rangeRadio.checked = false;
  filtersForm.submits = 0;

  changeControl('id_date_to', '');

  assert.equal(rangeRadio.checked, false);
  assert.equal(filtersForm.submits, 1);
});

test('other filters leave the period chip alone', () => {
  rangeRadio.checked = false;
  filtersForm.submits = 0;

  changeControl('receipt-analytics-account', '7');

  assert.equal(rangeRadio.checked, false);
  assert.equal(filtersForm.submits, 1);
});

test('opening and closing the panel stores the flag', () => {
  expand(true);
  assert.equal(storage.getItem('receipt-analytics-filters-open'), '1');

  expand(false);
  assert.equal(storage.getItem('receipt-analytics-filters-open'), '0');
});
