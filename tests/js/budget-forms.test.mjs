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
    this.dispatchedEvents = [];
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

  getAttribute(name) {
    return this.attributes.get(name) ?? null;
  }

  blur() {
    this.blurred = true;
  }

  dispatchEvent(event) {
    this.dispatchedEvents.push(event);
    return true;
  }

  contains() {
    return false;
  }
}

globalThis.Element = FakeElement;
globalThis.document = {
  activeElement: null,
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
  const form = new FakeElement({ [BUDGET_FORM_SELECTOR]: true, form: true });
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

function makeForm(id, confirm = null) {
  const form = new FakeElement({ [BUDGET_FORM_SELECTOR]: true, form: true });
  form.setAttribute('id', id);
  if (confirm !== null) form.setAttribute('hx-confirm', confirm);
  return form;
}

function makeArticle(forms) {
  const article = new FakeElement();
  article.querySelector = (selector) =>
    selector === 'form' ? (forms[0] ?? null) : null;
  article.querySelectorAll = (selector) =>
    selector === 'form[id]'
      ? forms.filter((form) => form.getAttribute('id'))
      : [];
  return article;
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

test('Enter prevents native submit and dispatches change without blur', () => {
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
  assert.equal(input.blurred, false);
  assert.equal(input.dispatchedEvents.length, 1);
  assert.equal(input.dispatchedEvents[0].type, 'change');
  assert.equal(input.dispatchedEvents[0].bubbles, true);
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

test('OOB swap is cancelled when active input is inside target', () => {
  const { form, input } = makeBudgetForm();
  form.contains = (node) => node === input;
  globalThis.document.activeElement = input;
  const detail = { shouldSwap: true, target: form, fragment: {} };

  emit('htmx:oobBeforeSwap', { detail });

  assert.equal(detail.shouldSwap, false);
  globalThis.document.activeElement = null;
});

test('OOB swap proceeds when active element is outside target', () => {
  const { form } = makeBudgetForm();
  globalThis.document.activeElement = new FakeElement();
  const detail = { shouldSwap: true, target: form, fragment: {} };

  emit('htmx:oobBeforeSwap', { detail });

  assert.equal(detail.shouldSwap, true);
  globalThis.document.activeElement = null;
});

test('cancelled OOB swap syncs hx-confirm on nested form inside article', () => {
  const form = makeForm('budget-row-form-1');
  const input = new FakeElement();
  const article = makeArticle([form]);
  article.contains = (node) => node === input;
  globalThis.document.activeElement = input;
  const incomingArticle = makeArticle([
    makeForm('budget-row-form-1', 'Обнулить подкатегории?'),
  ]);
  const detail = {
    shouldSwap: true,
    target: article,
    fragment: incomingArticle,
  };

  emit('htmx:oobBeforeSwap', { detail });

  assert.equal(detail.shouldSwap, false);
  assert.equal(form.attributes.get('hx-confirm'), 'Обнулить подкатегории?');
  assert.equal(article.attributes.has('hx-confirm'), false);

  const plainArticle = makeArticle([makeForm('budget-row-form-1')]);
  const nextDetail = {
    shouldSwap: true,
    target: article,
    fragment: plainArticle,
  };

  emit('htmx:oobBeforeSwap', { detail: nextDetail });

  assert.equal(nextDetail.shouldSwap, false);
  assert.equal(form.attributes.has('hx-confirm'), false);
  assert.equal(article.attributes.has('hx-confirm'), false);
  globalThis.document.activeElement = null;
});

test('cancelled OOB swap syncs hx-confirm for every nested form in article', () => {
  const parentForm = makeForm('budget-row-form-1');
  const childForm = makeForm('budget-row-form-2', 'Старое подтверждение');
  const input = new FakeElement();
  const article = makeArticle([parentForm, childForm]);
  article.contains = (node) => node === input;
  globalThis.document.activeElement = input;
  const incomingArticle = makeArticle([
    makeForm('budget-row-form-2'),
    makeForm('budget-row-form-1', 'Обнулить подкатегории?'),
  ]);
  const detail = {
    shouldSwap: true,
    target: article,
    fragment: incomingArticle,
  };

  emit('htmx:oobBeforeSwap', { detail });

  assert.equal(detail.shouldSwap, false);
  assert.equal(
    parentForm.attributes.get('hx-confirm'),
    'Обнулить подкатегории?',
  );
  assert.equal(childForm.attributes.has('hx-confirm'), false);
  assert.equal(article.attributes.has('hx-confirm'), false);
  globalThis.document.activeElement = null;
});

test('cancelled OOB swap syncs hx-confirm and keeps active input', () => {
  const { form, input } = makeBudgetForm();
  input.value = '1 234,56';
  form.contains = (node) => node === input;
  globalThis.document.activeElement = input;
  const incoming = new FakeElement();
  incoming.setAttribute('hx-confirm', 'Обнулить подкатегории?');
  const detail = {
    shouldSwap: true,
    target: form,
    fragment: {
      querySelector: (selector) => (selector === 'form' ? incoming : null),
    },
  };

  emit('htmx:oobBeforeSwap', { detail });

  assert.equal(detail.shouldSwap, false);
  assert.equal(form.attributes.get('hx-confirm'), 'Обнулить подкатегории?');
  assert.equal(input.value, '1 234,56');
  assert.equal(input.blurred, false);
  assert.equal(globalThis.document.activeElement, input);

  const nextDetail = {
    shouldSwap: true,
    target: form,
    fragment: { querySelector: () => new FakeElement() },
  };

  emit('htmx:oobBeforeSwap', { detail: nextDetail });

  assert.equal(nextDetail.shouldSwap, false);
  assert.equal(form.attributes.has('hx-confirm'), false);
  assert.equal(input.value, '1 234,56');
  assert.equal(globalThis.document.activeElement, input);
  globalThis.document.activeElement = null;
});
