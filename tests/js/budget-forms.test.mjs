import assert from 'node:assert/strict';
import test from 'node:test';

const BUDGET_FORM_SELECTOR = '.budget-plan-form, .budget-limit-form';
const documentHandlers = new Map();

class FakeElement {
  constructor(selectors = {}) {
    this.selectors = selectors;
    this.attributes = new Map();
    this.textContent = '';
    this.blurred = false;
  }

  closest(selector) {
    return this.selectors[selector] ?? null;
  }

  matches(selector) {
    return Boolean(this.selectors[selector]);
  }

  setAttribute(name, value) {
    this.attributes.set(name, value);
  }

  removeAttribute(name) {
    this.attributes.delete(name);
  }

  blur() {
    this.blurred = true;
  }
}

globalThis.Element = FakeElement;
globalThis.document = {
  addEventListener(name, handler) {
    const handlers = documentHandlers.get(name) || [];
    handlers.push(handler);
    documentHandlers.set(name, handlers);
  },
};

await import('../../static/js/budget-forms.js');

function emit(name, event) {
  for (const handler of documentHandlers.get(name) || []) {
    handler(event);
  }
}

function makeBudgetForm() {
  const form = new FakeElement({ [BUDGET_FORM_SELECTOR]: true });
  const input = new FakeElement();
  const error = new FakeElement();
  input.selectors = { [BUDGET_FORM_SELECTOR]: form };
  form.elements = {
    namedItem(name) {
      return name === 'amount_limit' ? input : null;
    },
  };
  form.querySelector = (selector) =>
    selector === '[data-budget-amount-error]' ? error : null;
  return { form, input, error };
}

test('amount error event shows message and marks field invalid', () => {
  const { form, input, error } = makeBudgetForm();

  emit('budget:amount-error', {
    target: input,
    detail: { field: 'amount_limit', message: 'Введите число.' },
  });

  assert.equal(input.attributes.get('aria-invalid'), 'true');
  assert.equal(error.textContent, 'Введите число.');
  assert.ok(form);
});

test('typing clears the previous amount error', () => {
  const { input, error } = makeBudgetForm();
  error.textContent = 'Ошибка';
  input.attributes.set('aria-invalid', 'true');

  emit('input', { target: input });

  assert.equal(error.textContent, '');
  assert.equal(input.attributes.has('aria-invalid'), false);
});

test('Enter prevents native submit and blurs input to trigger change', () => {
  const { input } = makeBudgetForm();
  let prevented = false;

  emit('keydown', {
    key: 'Enter',
    target: input,
    preventDefault() {
      prevented = true;
    },
  });

  assert.equal(prevented, true);
  assert.equal(input.blurred, true);
});

test('other keys are left to the input', () => {
  const { input } = makeBudgetForm();
  let prevented = false;

  emit('keydown', {
    key: 'a',
    target: input,
    preventDefault() {
      prevented = true;
    },
  });

  assert.equal(prevented, false);
  assert.equal(input.blurred, false);
});

test('submit on a budget form is prevented', () => {
  const { form } = makeBudgetForm();
  let prevented = false;

  emit('submit', {
    target: form,
    preventDefault() {
      prevented = true;
    },
  });

  assert.equal(prevented, true);
});
