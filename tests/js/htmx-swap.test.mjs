import assert from 'node:assert/strict';
import test from 'node:test';

const documentHandlers = new Map();

globalThis.document = {
  addEventListener(name, handler) {
    const handlers = documentHandlers.get(name) || [];
    handlers.push(handler);
    documentHandlers.set(name, handlers);
  },
};

await import('../../static/js/htmx-swap.mjs');

function emitBeforeSwap(status) {
  const detail = {
    xhr: { status },
    shouldSwap: status < 300,
    isError: status >= 400,
  };
  for (const handler of documentHandlers.get('htmx:beforeSwap') || []) {
    handler({ detail });
  }
  return detail;
}

test('422 validation response is swapped into the target', () => {
  const detail = emitBeforeSwap(422);
  assert.equal(detail.shouldSwap, true);
  assert.equal(detail.isError, false);
});

test('other client errors are not forced to swap', () => {
  const detail = emitBeforeSwap(400);
  assert.equal(detail.shouldSwap, false);
  assert.equal(detail.isError, true);
});

test('successful responses are untouched', () => {
  const detail = emitBeforeSwap(200);
  assert.equal(detail.shouldSwap, true);
  assert.equal(detail.isError, false);
});
