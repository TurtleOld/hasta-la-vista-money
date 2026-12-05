import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';

import {
  firstVisible,
  resolveTourElement,
} from '../../static/js/tour-element.mjs';

test('resolveTourElement calls a functional step element', () => {
  const node = { id: 'analytics' };
  const selectors = [];

  const resolved = resolveTourElement(
    () => node,
    (selector) => {
      selectors.push(selector);
      return null;
    },
  );

  assert.equal(resolved, node);
  assert.deepEqual(selectors, []);
});

test('resolveTourElement selects a string step element', () => {
  const node = { id: 'analytics' };
  const selectors = [];

  const resolved = resolveTourElement('#analytics', (selector) => {
    selectors.push(selector);
    return node;
  });

  assert.equal(resolved, node);
  assert.deepEqual(selectors, ['#analytics']);
});

test('resolveTourElement keeps a missing element falsy', () => {
  assert.equal(
    resolveTourElement('.absent', () => null),
    null,
  );
});

test('firstVisible skips hidden nodes', () => {
  const hidden = { offsetParent: null };
  const visible = { offsetParent: {} };
  const root = { querySelectorAll: () => [hidden, visible] };

  assert.equal(firstVisible('.receipts a', root), visible);
});

test('firstVisible returns null when every node is hidden', () => {
  const root = { querySelectorAll: () => [{ offsetParent: null }] };

  assert.equal(firstVisible('.receipts a', root), null);
});

test('startTour never passes a functional element to querySelector', async () => {
  const source = await readFile(
    new URL('../../static/js/site-tour.js', import.meta.url),
    'utf8',
  );

  assert.match(source, /resolveTourElement\(step\.element\)/);
  assert.doesNotMatch(source, /document\.querySelector\(step\.element\)/);
});
