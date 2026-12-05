import assert from 'node:assert/strict';
import test from 'node:test';

const CATEGORY_DRILLDOWN_ID = 'receipt-analytics-drilldown';
const PRODUCT_DRILLDOWN_ID = 'receipt-analytics-product-drilldown';

const containers = new Map();
const openers = new Map();
const bodyHandlers = new Map();
const triggers = [];

function makeContainer(id) {
  const container = {
    id,
    cleared: 0,
    replaceChildren() {
      this.cleared += 1;
    },
  };
  containers.set(id, container);
  return container;
}

function makeOpener(id) {
  const opener = {
    focused: 0,
    focus() {
      this.focused += 1;
    },
  };
  openers.set(id, opener);
  return opener;
}

makeContainer(CATEGORY_DRILLDOWN_ID);
makeContainer(PRODUCT_DRILLDOWN_ID);
makeOpener(CATEGORY_DRILLDOWN_ID);
makeOpener(PRODUCT_DRILLDOWN_ID);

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
  getElementById: (id) => containers.get(id) || null,
  querySelector: (selector) => {
    for (const [id, opener] of openers) {
      if (selector.includes('data-drilldown-target="' + id + '"')) {
        return opener;
      }
    }
    return null;
  },
  querySelectorAll: () => [],
};

globalThis.htmx = {
  trigger(element, name) {
    triggers.push({ element, name });
  },
};

await import('../../static/js/pages/receipts-analytics.js');

function dispatchClose(container) {
  const handlers = bodyHandlers.get('click') || [];
  assert.equal(handlers.length, 1, 'close handler was not registered');
  const closeButton = {
    closest: (selector) =>
      selector === '[data-drilldown-container]' ? container : null,
  };
  const target = { closest: () => closeButton };
  handlers[0]({ target });
}

function aborted() {
  return triggers
    .filter((call) => call.name === 'htmx:abort')
    .map((call) => call.element);
}

for (const id of [CATEGORY_DRILLDOWN_ID, PRODUCT_DRILLDOWN_ID]) {
  test(`closing the ${id} panel aborts its pending request`, () => {
    const container = containers.get(id);
    const opener = openers.get(id);
    const other = containers.get(
      id === CATEGORY_DRILLDOWN_ID
        ? PRODUCT_DRILLDOWN_ID
        : CATEGORY_DRILLDOWN_ID,
    );
    triggers.length = 0;
    container.cleared = 0;
    opener.focused = 0;
    other.cleared = 0;

    dispatchClose(container);

    assert.deepEqual(
      aborted(),
      [container],
      'a late response could reopen a closed panel: only the container is aborted',
    );
    assert.equal(container.cleared, 1, 'the panel was not emptied');
    assert.equal(opener.focused, 1, 'focus was not returned to the opener');
    assert.equal(other.cleared, 0, 'an unrelated panel was emptied');
  });
}
