import assert from 'node:assert/strict';
import test from 'node:test';

const DRILLDOWN_ID = 'receipt-analytics-drilldown';

const container = {
  id: DRILLDOWN_ID,
  cleared: 0,
  replaceChildren() {
    this.cleared += 1;
  },
};

const opener = {
  focused: 0,
  focus() {
    this.focused += 1;
  },
};

const bodyHandlers = new Map();
const triggers = [];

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
  getElementById: (id) => (id === DRILLDOWN_ID ? container : null),
  querySelector: (selector) => (selector.includes('is-active') ? opener : null),
  querySelectorAll: () => [],
};

globalThis.htmx = {
  trigger(element, name) {
    triggers.push({ element, name });
  },
};

await import('../../static/js/pages/receipts-analytics.js');

function dispatchClose() {
  const handlers = bodyHandlers.get('click') || [];
  assert.equal(handlers.length, 1, 'close handler was not registered');
  const target = {
    closest: (selector) => (selector === '[data-drilldown-close]' ? {} : null),
  };
  handlers[0]({ target });
}

test('closing aborts the pending request on the panel container', () => {
  triggers.length = 0;
  container.cleared = 0;
  opener.focused = 0;

  dispatchClose();

  const aborted = triggers
    .filter((call) => call.name === 'htmx:abort')
    .map((call) => call.element);
  assert.ok(
    aborted.includes(container),
    'a late response could reopen a closed panel: the container was not aborted',
  );
  assert.ok(aborted.includes(opener), 'the opener row was not aborted');
  assert.equal(container.cleared, 1, 'the panel was not emptied');
  assert.equal(opener.focused, 1, 'focus was not returned to the opener');
});
