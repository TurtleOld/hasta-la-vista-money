import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';

import {
  firstVisible,
  isElementVisible,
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

test('isElementVisible rejects missing nodes', () => {
  assert.equal(isElementVisible(null), false);
  assert.equal(isElementVisible(undefined), false);
});

test('isElementVisible rejects nodes with a closed details ancestor', () => {
  const closedDetails = { open: false };
  const node = {
    offsetParent: {},
    closest: (selector) =>
      selector === 'details:not([open])' ? closedDetails : null,
  };

  assert.equal(isElementVisible(node), false);
});

test('isElementVisible keeps a closed details element as its own target', () => {
  const node = {
    offsetParent: {},
    closest: () => node,
  };

  assert.equal(isElementVisible(node), true);
});

test('isElementVisible keeps the summary that opens a closed details', () => {
  const closedDetails = { tagName: 'DETAILS', open: false };
  const summary = {
    tagName: 'SUMMARY',
    parentElement: closedDetails,
    offsetParent: {},
    closest: (selector) =>
      selector === 'details:not([open])' ? closedDetails : null,
  };

  assert.equal(isElementVisible(summary), true);
});

test('isElementVisible hides the rest of a closed details content', () => {
  const closedDetails = { tagName: 'DETAILS', open: false };
  const menuLink = {
    tagName: 'A',
    parentElement: { tagName: 'DIV' },
    offsetParent: {},
    closest: (selector) =>
      selector === 'details:not([open])' ? closedDetails : null,
  };

  assert.equal(isElementVisible(menuLink), false);
});

test('isElementVisible keeps nodes inside an open details', () => {
  const node = {
    offsetParent: {},
    closest: () => null,
  };

  assert.equal(isElementVisible(node), true);
});

test('isElementVisible follows checkVisibility when it exists', () => {
  assert.equal(isElementVisible({ checkVisibility: () => false }), false);
  assert.equal(isElementVisible({ checkVisibility: () => true }), true);
});

test('isElementVisible falls back to offsetParent', () => {
  assert.equal(isElementVisible({ offsetParent: null }), false);
  assert.equal(isElementVisible({ offsetParent: {} }), true);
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

test('driver options use the names the bundled driver reads', async () => {
  const source = await readFile(
    new URL('../../static/js/site-tour.js', import.meta.url),
    'utf8',
  );

  assert.match(source, /overlayOpacity:/);
  assert.match(source, /stagePadding:/);
  assert.doesNotMatch(source, /\n\s+opacity:/);
  assert.doesNotMatch(source, /\n\s+padding:/);
});

test('starting a tour goes through restartTour', async () => {
  const source = await readFile(
    new URL('../../static/js/site-tour.js', import.meta.url),
    'utf8',
  );

  assert.match(source, /restartTour\(driver, visibleSteps\)/);
  assert.doesNotMatch(source, /driver\.setSteps\(/);
});
