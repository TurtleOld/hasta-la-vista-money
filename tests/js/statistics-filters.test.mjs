import assert from 'node:assert/strict';
import test, { beforeEach } from 'node:test';

class FakeElement {
  constructor(selectors = {}) {
    this.selectors = selectors;
  }

  closest(selector) {
    return this.selectors[selector] ?? null;
  }
}

const documentHandlers = new Map();
globalThis.Element = FakeElement;
globalThis.document = {
  addEventListener(name, handler) {
    const handlers = documentHandlers.get(name) || [];
    handlers.push(handler);
    documentHandlers.set(name, handlers);
  },
};

await import('../../static/js/pages/statistics.js');

const root = new FakeElement();
const search = new FakeElement();
search.selectors = {
  '[data-multiselect-search]': search,
  '[data-multiselect]': root,
};
search.value = 'нал';
const details = { open: true };
let activeElement = search;

beforeEach(() => {
  details.open = true;
  search.value = 'нал';
  activeElement = search;
});

function pressKey(target, key) {
  let prevented = false;
  const event = {
    key,
    target,
    preventDefault() {
      prevented = true;
    },
  };
  for (const handler of documentHandlers.get('keydown') || []) {
    handler(event);
  }
  if (!prevented && key === 'Enter') {
    details.open = false;
    search.value = '';
    activeElement = null;
  }
  return prevented;
}

test('Enter in the filter search keeps the panel open with its query', () => {
  const prevented = pressKey(search, 'Enter');

  assert.equal(prevented, true);
  assert.equal(details.open, true);
  assert.equal(search.value, 'нал');
  assert.equal(activeElement, search);
});

test('other keys in the filter search are left to the input', () => {
  assert.equal(pressKey(search, 'а'), false);
  assert.equal(details.open, true);
});

test('Enter outside a multiselect search is not intercepted', () => {
  const dateInput = new FakeElement();

  assert.equal(pressKey(dateInput, 'Enter'), false);
});
