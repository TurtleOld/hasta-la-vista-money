import assert from 'node:assert/strict';
import test from 'node:test';

import { applyCandidateChoice } from '../../static/js/statement-markup-candidates.mjs';

function fakeRoot(selects) {
  return {
    getElementById(id) {
      return selects[id] || null;
    },
  };
}

function candidate(dataset) {
  return { dataset };
}

test('fills the category select of the row and posts nothing', () => {
  const select = { value: '' };
  const root = fakeRoot({ 'category-7': select });

  const applied = applyCandidateChoice(
    root,
    candidate({ categorySelect: 'category-7', categoryValue: '12' }),
  );

  assert.equal(applied, select);
  assert.equal(select.value, '12');
});

test('ignores a button that names no category', () => {
  const select = { value: '' };
  const root = fakeRoot({ 'category-7': select });

  const applied = applyCandidateChoice(
    root,
    candidate({ categorySelect: 'category-7', categoryValue: '' }),
  );

  assert.equal(applied, null);
  assert.equal(select.value, '');
});

test('ignores a button without a target select', () => {
  const root = fakeRoot({});

  assert.equal(applyCandidateChoice(root, candidate({})), null);
});

test('ignores a select the row no longer has', () => {
  const root = fakeRoot({});

  const applied = applyCandidateChoice(
    root,
    candidate({ categorySelect: 'category-9', categoryValue: '12' }),
  );

  assert.equal(applied, null);
});

test('ignores a click that is not a candidate button', () => {
  assert.equal(applyCandidateChoice(fakeRoot({}), null), null);
});
