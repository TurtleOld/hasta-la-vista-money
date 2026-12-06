import assert from 'node:assert/strict';
import test from 'node:test';

import {
  formatInputValue,
  formatMoneyInput,
  formatMoneyValue,
  initThousandsInputs,
  mountThousandsInputs,
} from '../../static/js/thousands-input.mjs';

function stubInput(value, caret = value.length) {
  return {
    value,
    defaultValue: value,
    selectionStart: caret,
    selectionEnd: caret,
    matches: () => true,
    setSelectionRange(start, end) {
      this.selectionStart = start;
      this.selectionEnd = end;
    },
  };
}

function typeInto(value, caret, text) {
  return formatMoneyInput(
    `${value.slice(0, caret)}${text}${value.slice(caret)}`,
    caret + text.length,
  );
}

function backspaceAt(value, caret) {
  const next = `${value.slice(0, caret - 1)}${value.slice(caret)}`;
  return formatMoneyInput(next, caret - 1);
}

function deleteAt(value, caret) {
  const next = `${value.slice(0, caret)}${value.slice(caret + 1)}`;
  return formatMoneyInput(next, caret);
}

test('groups the integer part with a plain space while typing', () => {
  const steps = ['1', '10', '100', '1000', '10000', '100000', '1000000'];
  const expected = [
    '1',
    '10',
    '100',
    '1 000',
    '10 000',
    '100 000',
    '1 000 000',
  ];
  steps.forEach((value, index) => {
    const result = formatMoneyInput(value, value.length);
    assert.equal(result.value, expected[index], value);
    assert.equal(result.caret, expected[index].length, value);
  });
});

test('keeps the caret right after an inserted digit', () => {
  assert.deepEqual(typeInto('10 000', 1, '5'), {
    value: '150 000',
    caret: 2,
  });
  assert.deepEqual(typeInto('80 343,58', 2, '9'), {
    value: '809 343,58',
    caret: 3,
  });
  assert.deepEqual(typeInto('1 000', 1, '2'), {
    value: '12 000',
    caret: 2,
  });
  assert.deepEqual(typeInto('80 343,5', 8, '0'), {
    value: '80 343,50',
    caret: 9,
  });
  assert.deepEqual(typeInto('10 000', 6, '1'), {
    value: '100 001',
    caret: 7,
  });
});

test('keeps the caret when a deleted grouping space comes back', () => {
  assert.deepEqual(backspaceAt('10 000', 3), {
    value: '10 000',
    caret: 2,
  });
  assert.deepEqual(deleteAt('10 000', 2), {
    value: '10 000',
    caret: 2,
  });
});

test('regroups the neighbours of a deleted digit', () => {
  assert.deepEqual(backspaceAt('10 000', 5), {
    value: '1 000',
    caret: 4,
  });
  assert.deepEqual(deleteAt('10 000', 5), {
    value: '1 000',
    caret: 5,
  });
  assert.deepEqual(backspaceAt('10 000', 0 + 1), {
    value: '0',
    caret: 0,
  });
});

test('formats a pasted number and leaves the caret after it', () => {
  assert.deepEqual(formatMoneyInput('300000', 6), {
    value: '300 000',
    caret: 7,
  });
  assert.deepEqual(formatMoneyInput('80343.58', 9), {
    value: '80 343.58',
    caret: 9,
  });
  assert.deepEqual(formatMoneyInput('80343,58', 9), {
    value: '80 343,58',
    caret: 9,
  });
  assert.deepEqual(formatMoneyInput('80\u00a0343,58', 9), {
    value: '80 343,58',
    caret: 9,
  });
});

test('keeps the sign of negative amounts', () => {
  assert.equal(formatMoneyValue('-10000'), '-10 000');
  assert.equal(formatMoneyValue('-10000.50'), '-10 000.50');
  assert.equal(formatMoneyValue('-10000,50'), '-10 000,50');
  assert.deepEqual(formatMoneyInput('-10000', 6), {
    value: '-10 000',
    caret: 7,
  });
  assert.deepEqual(formatMoneyInput('-5', 1), { value: '-5', caret: 1 });
  assert.deepEqual(formatMoneyInput('10000', 5), {
    value: '10 000',
    caret: 6,
  });
});

test('keeps whichever decimal separator was typed', () => {
  assert.equal(formatMoneyValue('1000.5'), '1 000.5');
  assert.equal(formatMoneyValue('1000,5'), '1 000,5');
  assert.equal(formatMoneyValue('.5'), '.5');
  assert.equal(formatMoneyValue(',5'), ',5');
  assert.equal(formatMoneyValue('1000.'), '1 000.');
  assert.deepEqual(formatMoneyInput('1000.', 5), {
    value: '1 000.',
    caret: 6,
  });
});

test('leaves unparseable input alone', () => {
  for (const value of [
    '',
    '   ',
    '-',
    'abc',
    '1,234.56',
    '1_000',
    '1.2.3',
    '12abc',
    '1e5',
    '--5',
    'Infinity',
  ]) {
    assert.equal(formatMoneyValue(value), null, value);
    assert.equal(formatMoneyInput(value, value.length), null, value);
  }
});

test('drops leading zeros without losing the value', () => {
  assert.equal(formatMoneyValue('007'), '7');
  assert.equal(formatMoneyValue('0000'), '0');
  assert.equal(formatMoneyValue('00,5'), '0,5');
  assert.equal(formatMoneyValue('0,50'), '0,50');
  assert.deepEqual(formatMoneyInput('0000', 4), { value: '0', caret: 1 });
});

test('is idempotent for already formatted values', () => {
  for (const value of [
    '0,5',
    '1 000',
    '1 000 000',
    '-10 000.50',
    '80 343,58',
    '1 000.',
  ]) {
    assert.equal(formatMoneyValue(value), value, value);
    assert.deepEqual(
      formatMoneyInput(value, value.length),
      { value, caret: value.length },
      value,
    );
  }
});

test('formats prefilled values on init and keeps reset values grouped', () => {
  const prefilled = stubInput('80343.58');
  const grouped = stubInput('1 000');
  const invalid = stubInput('n/a');
  initThousandsInputs({
    querySelectorAll: () => [prefilled, grouped, invalid],
  });

  assert.equal(prefilled.value, '80 343.58');
  assert.equal(prefilled.defaultValue, '80 343.58');
  assert.equal(grouped.defaultValue, '1 000');
  assert.equal(invalid.value, 'n/a');
});

test('restores the caret after an input event', () => {
  const input = stubInput('10000', 5);
  formatInputValue(input);

  assert.equal(input.value, '10 000');
  assert.equal(input.selectionStart, 6);
  assert.equal(input.selectionEnd, 6);
});

test('leaves an unparseable value and its caret untouched', () => {
  const input = stubInput('12abc', 3);
  formatInputValue(input);

  assert.equal(input.value, '12abc');
  assert.equal(input.selectionStart, 3);
  assert.equal(input.selectionEnd, 3);
});

test('mounts on the document and formats swapped-in fragments', () => {
  const inputs = [];
  const listeners = new Map();
  const doc = {
    readyState: 'loading',
    querySelectorAll: () => inputs,
    addEventListener(type, handler) {
      listeners.set(type, [...(listeners.get(type) ?? []), handler]);
    },
  };
  const emit = (type, event) => {
    (listeners.get(type) ?? []).forEach((handler) => handler(event));
  };

  mountThousandsInputs(doc);
  const prefilled = stubInput('80343.58');
  inputs.push(prefilled);
  assert.equal(prefilled.value, '80343.58', 'waits for DOMContentLoaded');

  emit('DOMContentLoaded');
  assert.equal(prefilled.value, '80 343.58');

  const swapped = stubInput('10000');
  inputs.push(swapped);
  emit('htmx:afterSwap', { detail: { target: swapped } });
  assert.equal(swapped.value, '10 000');

  const typed = stubInput('10000', 5);
  emit('input', { target: typed });
  assert.equal(typed.value, '10 000');
  assert.equal(typed.selectionStart, 6);
});
