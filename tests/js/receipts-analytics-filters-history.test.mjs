import assert from 'node:assert/strict';
import test from 'node:test';

const CONTENT_ID = 'receipt-analytics-content';
const DISCLOSURE_CLASS = 'receipts-analytics-disclosure';
const PANEL_KEY = 'receipt-analytics-filters-open';

const bodyHandlers = new Map();
const disclosure = {
  open: false,
  classList: { contains: (name) => name === DISCLOSURE_CLASS },
};

globalThis.performance = {
  getEntriesByType: () => [{ type: 'back_forward' }],
};
globalThis.sessionStorage = {
  getItem: (key) => (key === PANEL_KEY ? '1' : null),
  setItem: () => {},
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

test('a history return opens the panel the user left open', () => {
  assert.equal(
    disclosure.open,
    true,
    'Back collapsed the panel the user had open',
  );
});

test('a swap after a history return keeps the panel open', () => {
  disclosure.open = false;

  bodyHandler('htmx:afterSwap')({ detail: { target: { id: CONTENT_ID } } });

  assert.equal(disclosure.open, true);
});
