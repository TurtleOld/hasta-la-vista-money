import assert from 'node:assert/strict';
import test from 'node:test';

const BUDGET_FORM_SELECTOR = '.budget-plan-form, .budget-limit-form';
const documentHandlers = new Map();

class FakeElement {
  constructor(selectors = {}) {
    this.selectors = selectors;
    this.attributes = new Map();
    this.dataset = {};
    this.textContent = '';
    this.blurred = false;
    this.focused = false;
    this.dispatchedEvents = [];
  }

  closest(selector) {
    const match = this.selectors[selector];
    return match === true ? this : (match ?? null);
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

  focus() {
    this.focused = true;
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
  getElementById() {
    return null;
  },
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
  form.querySelector = (selector) => {
    if (selector === '[data-budget-amount-error]') return error;
    if (selector === 'input[data-budget-dirty="1"]') {
      return input.dataset.budgetDirty === '1' ? input : null;
    }
    return null;
  };
  form.querySelectorAll = (selector) => {
    if (selector === 'input') return [input];
    if (selector === 'input[data-budget-dirty="1"]') {
      return input.dataset.budgetDirty === '1' ? [input] : [];
    }
    return [];
  };
  return { form, input, error };
}

function makeForm(id, confirm = null) {
  const form = new FakeElement({ [BUDGET_FORM_SELECTOR]: true, form: true });
  form.setAttribute('id', id);
  if (confirm !== null) form.setAttribute('hx-confirm', confirm);
  return form;
}

function makeArticle(forms) {
  const article = new FakeElement({ '.budget-category-row': true });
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

test('OOB swap of expense list proceeds with focused dirty input', () => {
  const { input } = makeBudgetForm();
  const list = new FakeElement();
  list.setAttribute('id', 'budget-expense-list');
  list.contains = (node) => node === input;
  list.querySelector = (selector) =>
    selector === 'input[data-budget-dirty="1"]' ? input : null;
  globalThis.document.activeElement = input;
  emit('input', { target: input });
  const detail = { shouldSwap: true, target: list, fragment: {} };

  emit('htmx:oobBeforeSwap', { detail });

  assert.equal(detail.shouldSwap, true);
  globalThis.document.activeElement = null;
});

test('OOB swap of expense list keeps dirty input in another category', () => {
  const formA = makeBudgetForm();
  const formB = makeBudgetForm();
  formA.form.setAttribute('id', 'budget-row-form-1');
  formB.form.setAttribute('id', 'budget-row-form-2');
  formA.input.setAttribute('id', 'budget-row-input-1');
  formB.input.setAttribute('id', 'budget-row-input-2');
  formB.input.value = '500';
  formB.input.dataset.budgetSubmittedRev = '0';
  emit('input', { target: formB.input });
  assert.equal(formB.input.dataset.budgetDirty, '1');

  const list = new FakeElement();
  list.id = 'budget-expense-list';
  list.setAttribute('id', 'budget-expense-list');
  list.contains = (node) => node === formB.input;
  list.querySelectorAll = (selector) =>
    selector === 'input[data-budget-dirty="1"]' ? [formB.input] : [];
  globalThis.document.activeElement = formB.input;

  const incomingA = makeBudgetForm();
  const incomingB = makeBudgetForm();
  incomingA.input.setAttribute('id', 'budget-row-input-1');
  incomingB.input.setAttribute('id', 'budget-row-input-2');
  incomingA.input.value = '';
  incomingB.input.value = '';
  const fragment = {
    querySelector(selector) {
      if (selector === '#budget-row-input-2') return incomingB.input;
      if (selector === '#budget-row-input-1') return incomingA.input;
      return null;
    },
  };
  const detail = { shouldSwap: true, target: list, fragment };

  emit('htmx:oobBeforeSwap', { detail });

  assert.equal(detail.shouldSwap, true);
  assert.equal(incomingB.input.value, '500');
  assert.equal(incomingB.input.dataset.budgetDirty, '1');
  assert.equal(incomingB.input.dataset.budgetEditRev, '1');
  assert.equal(incomingB.input.dataset.budgetSubmittedRev, '0');
  assert.equal(incomingA.input.value, '');
  assert.equal(incomingA.input.dataset.budgetDirty, undefined);
  globalThis.document.activeElement = null;
});

test('OOB swap of expense list resends pending change for dirty input', () => {
  const formB = makeBudgetForm();
  formB.form.setAttribute('id', 'budget-row-form-2');
  formB.input.setAttribute('id', 'budget-row-input-2');
  formB.input.value = '700';
  formB.input.dataset.budgetSubmittedRev = '0';
  emit('input', { target: formB.input });
  emit('change', { target: formB.input });
  assert.equal(formB.input.dataset.budgetPendingChange, '1');

  const oldList = new FakeElement();
  oldList.id = 'budget-expense-list';
  oldList.querySelectorAll = (selector) =>
    selector === 'input[data-budget-dirty="1"]' ? [formB.input] : [];
  globalThis.document.activeElement = new FakeElement();

  const incomingB = makeBudgetForm();
  incomingB.input.setAttribute('id', 'budget-row-input-2');
  const fragment = {
    querySelector: (selector) =>
      selector === '#budget-row-input-2' ? incomingB.input : null,
  };
  emit('htmx:oobBeforeSwap', {
    detail: { shouldSwap: true, target: oldList, fragment },
  });
  assert.equal(incomingB.input.dataset.budgetResend, '1');

  const newList = new FakeElement();
  newList.id = 'budget-expense-list';
  newList.querySelectorAll = (selector) =>
    selector === 'input[data-budget-resend="1"]' ? [incomingB.input] : [];
  globalThis.document.getElementById = (id) =>
    id === 'budget-expense-list' ? newList : null;

  emit('htmx:oobAfterSwap', {
    detail: { shouldSwap: true, target: oldList, fragment: {} },
  });
  assert.equal(incomingB.input.dispatchedEvents.length, 0);
  assert.equal(incomingB.input.dataset.budgetResend, '1');

  emit('htmx:afterSettle', { detail: { target: oldList } });

  assert.equal(incomingB.input.dataset.budgetResend, undefined);
  assert.equal(incomingB.input.dispatchedEvents.length, 1);
  assert.equal(incomingB.input.dispatchedEvents[0].type, 'change');
  assert.equal(incomingB.input.dispatchedEvents[0].bubbles, true);
  globalThis.document.getElementById = () => null;
});

test('OOB swap of expense list restores focus to moved row input', () => {
  const form = makeBudgetForm();
  form.input.setAttribute('id', 'budget-row-input-1');
  const oldList = new FakeElement();
  oldList.id = 'budget-expense-list';
  oldList.setAttribute('id', 'budget-expense-list');
  oldList.contains = (node) => node === form.input;
  globalThis.document.activeElement = form.input;

  emit('htmx:oobBeforeSwap', {
    detail: { shouldSwap: true, target: oldList, fragment: {} },
  });

  const movedInput = new FakeElement();
  movedInput.setAttribute('id', 'budget-row-input-1');
  const newList = new FakeElement();
  newList.id = 'budget-expense-list';
  newList.setAttribute('id', 'budget-expense-list');
  newList.querySelectorAll = () => [];
  const originalGetElementById = globalThis.document.getElementById;
  globalThis.document.getElementById = (id) => {
    if (id === 'budget-expense-list') return newList;
    if (id === 'budget-row-input-1') return movedInput;
    return null;
  };

  emit('htmx:oobAfterSwap', {
    detail: { shouldSwap: true, target: oldList, fragment: {} },
  });
  emit('htmx:afterSettle', { detail: { target: oldList } });

  assert.equal(movedInput.focused, true);
  globalThis.document.getElementById = originalGetElementById;
  globalThis.document.activeElement = null;
});

test('OOB swap of expense list opens collapsed details before focus', () => {
  const form = makeBudgetForm();
  form.input.setAttribute('id', 'budget-row-input-3');
  const oldList = new FakeElement();
  oldList.id = 'budget-expense-list';
  oldList.setAttribute('id', 'budget-expense-list');
  oldList.contains = (node) => node === form.input;
  globalThis.document.activeElement = form.input;

  emit('htmx:oobBeforeSwap', {
    detail: { shouldSwap: true, target: oldList, fragment: {} },
  });

  const details = new FakeElement();
  details.tagName = 'DETAILS';
  details.setAttribute('class', 'budget-empty-categories');
  details.open = false;
  const movedInput = new FakeElement();
  movedInput.parentElement = details;
  movedInput.setAttribute('id', 'budget-row-input-3');
  const newList = new FakeElement();
  newList.id = 'budget-expense-list';
  newList.setAttribute('id', 'budget-expense-list');
  newList.querySelectorAll = () => [];
  const originalGetElementById = globalThis.document.getElementById;
  globalThis.document.getElementById = (id) => {
    if (id === 'budget-expense-list') return newList;
    if (id === 'budget-row-input-3') return movedInput;
    return null;
  };

  emit('htmx:oobAfterSwap', {
    detail: { shouldSwap: true, target: oldList, fragment: {} },
  });
  emit('htmx:afterSettle', { detail: { target: oldList } });

  assert.equal(details.open, true);
  assert.equal(movedInput.focused, true);
  globalThis.document.getElementById = originalGetElementById;
  globalThis.document.activeElement = null;
});

test('OOB swap of expense list opens nested collapsed details', () => {
  const form = makeBudgetForm();
  form.input.setAttribute('id', 'budget-row-input-4');
  const oldList = new FakeElement();
  oldList.id = 'budget-expense-list';
  oldList.setAttribute('id', 'budget-expense-list');
  oldList.contains = (node) => node === form.input;
  globalThis.document.activeElement = form.input;

  emit('htmx:oobBeforeSwap', {
    detail: { shouldSwap: true, target: oldList, fragment: {} },
  });

  const outerDetails = new FakeElement();
  outerDetails.tagName = 'DETAILS';
  outerDetails.open = false;
  const innerDetails = new FakeElement();
  innerDetails.tagName = 'DETAILS';
  innerDetails.open = false;
  innerDetails.parentElement = outerDetails;
  const movedInput = new FakeElement();
  movedInput.parentElement = innerDetails;
  movedInput.setAttribute('id', 'budget-row-input-4');
  const newList = new FakeElement();
  newList.id = 'budget-expense-list';
  newList.setAttribute('id', 'budget-expense-list');
  newList.querySelectorAll = () => [];
  const originalGetElementById = globalThis.document.getElementById;
  globalThis.document.getElementById = (id) => {
    if (id === 'budget-expense-list') return newList;
    if (id === 'budget-row-input-4') return movedInput;
    return null;
  };

  emit('htmx:oobAfterSwap', {
    detail: { shouldSwap: true, target: oldList, fragment: {} },
  });
  emit('htmx:afterSettle', { detail: { target: oldList } });

  assert.equal(outerDetails.open, true);
  assert.equal(innerDetails.open, true);
  assert.equal(movedInput.focused, true);
  globalThis.document.getElementById = originalGetElementById;
  globalThis.document.activeElement = null;
});

test('focusout on carried dirty field dispatches change once', () => {
  const form = makeBudgetForm();
  form.input.setAttribute('id', 'budget-row-input-2');
  form.input.value = '500';
  form.input.dataset.budgetDirty = '1';
  form.input.dataset.budgetEditRev = '1';

  emit('focusout', { target: form.input });

  assert.equal(form.input.dispatchedEvents.length, 1);
  assert.equal(form.input.dispatchedEvents[0].type, 'change');
  assert.equal(form.input.dispatchedEvents[0].bubbles, true);
  assert.equal(form.input.dataset.budgetPendingChange, '1');

  emit('focusout', { target: form.input });
  assert.equal(form.input.dispatchedEvents.length, 1);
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

test('dirty sibling input keeps value and syncs hx-confirm when focus moved', () => {
  const formA = makeBudgetForm();
  const formB = makeBudgetForm();
  formB.form.setAttribute('id', 'budget-row-form-2');
  formB.input.value = '500';
  globalThis.document.activeElement = new FakeElement();

  emit('input', { target: formA.input });
  emit('htmx:beforeRequest', {
    detail: { elt: formA.form },
    target: formA.form,
  });
  emit('input', { target: formB.input });
  emit('htmx:beforeRequest', {
    detail: { elt: formB.form },
    target: formB.form,
  });
  assert.equal(formB.input.dataset.budgetDirty, '1');

  emit('htmx:afterRequest', {
    detail: { successful: true, elt: formA.form },
    target: formA.form,
  });
  assert.equal(formA.input.dataset.budgetDirty, undefined);
  assert.equal(formB.input.dataset.budgetDirty, '1');

  const incomingB = makeForm(
    'budget-row-form-2',
    'Обнулить общий план родительской категории?',
  );
  const detail = {
    shouldSwap: true,
    target: formB.form,
    fragment: {
      querySelector: (selector) => (selector === 'form' ? incomingB : null),
    },
  };

  emit('htmx:oobBeforeSwap', { detail });

  assert.equal(detail.shouldSwap, false);
  assert.equal(formB.input.value, '500');
  assert.equal(
    formB.form.attributes.get('hx-confirm'),
    'Обнулить общий план родительской категории?',
  );

  emit('htmx:afterRequest', {
    detail: { successful: true, elt: formB.form },
    target: formB.form,
  });
  assert.equal(formB.input.dataset.budgetDirty, undefined);

  const nextDetail = {
    shouldSwap: true,
    target: formB.form,
    fragment: { querySelector: () => new FakeElement() },
  };
  emit('htmx:oobBeforeSwap', { detail: nextDetail });

  assert.equal(nextDetail.shouldSwap, true);
  globalThis.document.activeElement = null;
});

test('unsuccessful request keeps dirty input', () => {
  const { form, input } = makeBudgetForm();

  emit('input', { target: input });
  emit('htmx:beforeRequest', { detail: { elt: form }, target: form });
  emit('htmx:afterRequest', {
    detail: { successful: false, elt: form },
    target: form,
  });

  assert.equal(input.dataset.budgetDirty, '1');
});

test('input during in-flight request keeps dirty after success', () => {
  const { form, input } = makeBudgetForm();

  emit('input', { target: input });
  assert.equal(input.dataset.budgetEditRev, '1');
  emit('htmx:beforeRequest', { detail: { elt: form }, target: form });
  assert.equal(input.dataset.budgetSubmittedRev, '1');
  emit('input', { target: input });
  assert.equal(input.dataset.budgetEditRev, '2');
  emit('htmx:afterRequest', {
    detail: { successful: true, elt: form },
    target: form,
  });
  assert.equal(input.dataset.budgetDirty, '1');

  emit('htmx:beforeRequest', { detail: { elt: form }, target: form });
  assert.equal(input.dataset.budgetSubmittedRev, '2');
  emit('htmx:afterRequest', {
    detail: { successful: true, elt: form },
    target: form,
  });
  assert.equal(input.dataset.budgetDirty, undefined);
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

test('mandatory toggle keeps pending limit edit in refreshed workspace', () => {
  const row = makeBudgetForm();
  row.form.setAttribute('id', 'budget-row-form-7');
  row.input.setAttribute('id', 'budget-row-input-7');
  row.input.value = '1 500';
  emit('input', { target: row.input });
  assert.equal(row.input.dataset.budgetDirty, '1');

  const workspace = new FakeElement();
  workspace.setAttribute('id', 'budget-month-workspace');
  workspace.querySelectorAll = (selector) =>
    selector === 'input[data-budget-dirty="1"]' ? [row.input] : [];
  emit('htmx:beforeSwap', {
    detail: { target: workspace, shouldSwap: true },
  });

  const moved = new FakeElement();
  moved.setAttribute('id', 'budget-row-input-7');
  const originalGetElementById = globalThis.document.getElementById;
  globalThis.document.getElementById = (id) =>
    id === 'budget-row-input-7' ? moved : null;

  emit('htmx:afterSettle', { detail: { target: workspace } });

  assert.equal(moved.value, '1 500');
  assert.equal(moved.dataset.budgetDirty, '1');
  assert.equal(moved.dataset.budgetEditRev, '1');
  assert.equal(moved.dispatchedEvents.length, 1);
  assert.equal(moved.dispatchedEvents[0].type, 'change');
  globalThis.document.getElementById = originalGetElementById;
});

test('second sequential save does not recarry stale value into zeroed field', () => {
  const row = makeBudgetForm();
  row.form.setAttribute('id', 'budget-row-form-2');
  row.input.setAttribute('id', 'budget-row-input-2');
  row.input.value = '1000';
  emit('input', { target: row.input });
  emit('change', { target: row.input });
  emit('htmx:beforeRequest', {
    detail: { elt: row.form },
    target: row.form,
  });
  assert.equal(row.input.dataset.budgetSubmittedRev, '1');

  emit('input', { target: row.input });
  assert.equal(row.input.dataset.budgetEditRev, '2');

  const oldList = new FakeElement();
  oldList.id = 'budget-expense-list';
  oldList.setAttribute('id', 'budget-expense-list');
  oldList.querySelectorAll = (selector) =>
    selector === 'input[data-budget-dirty="1"]' ? [row.input] : [];
  globalThis.document.activeElement = new FakeElement();

  const firstIncoming = makeBudgetForm();
  firstIncoming.input.setAttribute('id', 'budget-row-input-2');
  firstIncoming.input.value = '';
  emit('htmx:oobBeforeSwap', {
    detail: {
      shouldSwap: true,
      target: oldList,
      fragment: {
        querySelector: (selector) =>
          selector === '#budget-row-input-2' ? firstIncoming.input : null,
      },
    },
  });
  assert.equal(firstIncoming.input.value, '1000');
  assert.equal(firstIncoming.input.dataset.budgetDirty, '1');
  assert.equal(firstIncoming.input.dataset.budgetEditRev, '2');
  assert.equal(firstIncoming.input.dataset.budgetSubmittedRev, '1');

  const saveForm = new FakeElement({
    [BUDGET_FORM_SELECTOR]: true,
    form: true,
  });
  saveForm.querySelectorAll = (selector) =>
    selector === 'input' ? [firstIncoming.input] : [];
  emit('htmx:beforeRequest', {
    detail: { elt: saveForm },
    target: saveForm,
  });
  assert.equal(firstIncoming.input.dataset.budgetSubmittedRev, '2');

  const staleList = new FakeElement();
  staleList.id = 'budget-expense-list';
  staleList.setAttribute('id', 'budget-expense-list');
  staleList.querySelectorAll = (selector) =>
    selector === 'input[data-budget-dirty="1"]' ? [firstIncoming.input] : [];

  const secondIncoming = makeBudgetForm();
  secondIncoming.input.setAttribute('id', 'budget-row-input-2');
  secondIncoming.input.value = '';
  emit('htmx:oobBeforeSwap', {
    detail: {
      shouldSwap: true,
      target: staleList,
      fragment: {
        querySelector: (selector) =>
          selector === '#budget-row-input-2' ? secondIncoming.input : null,
      },
    },
  });

  assert.equal(secondIncoming.input.value, '');
  assert.equal(secondIncoming.input.dataset.budgetDirty, undefined);
  globalThis.document.activeElement = null;
});

test('workspace swap keeps in-flight limit value and resends it after settle', () => {
  const row = makeBudgetForm();
  row.form.setAttribute('id', 'budget-row-form-9');
  row.input.setAttribute('id', 'budget-row-input-9');
  row.input.value = '1000';
  emit('input', { target: row.input });
  emit('change', { target: row.input });
  emit('htmx:beforeRequest', {
    detail: { elt: row.form },
    target: row.form,
  });
  assert.equal(row.input.dataset.budgetEditRev, '1');
  assert.equal(row.input.dataset.budgetSubmittedRev, '1');

  const workspace = new FakeElement();
  workspace.setAttribute('id', 'budget-month-workspace');
  workspace.querySelectorAll = (selector) =>
    selector === 'input[data-budget-dirty="1"]' ? [row.input] : [];
  emit('htmx:beforeSwap', {
    detail: { target: workspace, shouldSwap: true },
  });

  const moved = new FakeElement();
  moved.setAttribute('id', 'budget-row-input-9');
  const originalGetElementById = globalThis.document.getElementById;
  globalThis.document.getElementById = (id) =>
    id === 'budget-row-input-9' ? moved : null;

  emit('htmx:afterSettle', { detail: { target: workspace } });
  emit('htmx:afterRequest', {
    detail: { successful: true, elt: row.form },
    target: row.form,
  });

  assert.equal(moved.value, '1000');
  assert.equal(moved.dataset.budgetDirty, '1');
  assert.equal(moved.dataset.budgetEditRev, '2');
  assert.equal(moved.dataset.budgetSubmittedRev, '1');
  assert.equal(moved.dispatchedEvents.length, 1);
  assert.equal(moved.dispatchedEvents[0].type, 'change');

  const nextWorkspace = new FakeElement();
  nextWorkspace.setAttribute('id', 'budget-month-workspace');
  nextWorkspace.querySelectorAll = (selector) =>
    selector === 'input[data-budget-dirty="1"]' ? [moved] : [];
  emit('htmx:beforeSwap', {
    detail: { target: nextWorkspace, shouldSwap: true },
  });

  const movedAgain = new FakeElement();
  movedAgain.setAttribute('id', 'budget-row-input-9');
  globalThis.document.getElementById = (id) =>
    id === 'budget-row-input-9' ? movedAgain : null;
  emit('htmx:afterSettle', { detail: { target: nextWorkspace } });

  assert.equal(movedAgain.value, '1000');
  assert.equal(movedAgain.dataset.budgetDirty, '1');
  assert.equal(movedAgain.dataset.budgetEditRev, '2');
  assert.equal(movedAgain.dataset.budgetSubmittedRev, '1');
  assert.equal(movedAgain.dispatchedEvents.length, 1);
  globalThis.document.getElementById = originalGetElementById;
});

test('debt row swap keeps fresher in-flight value after server response', () => {
  const row = makeBudgetForm();
  row.form.setAttribute('id', 'budget-debt-form-loan-1');
  row.input.setAttribute('id', 'budget-debt-input-loan-1');
  row.input.value = '1500';
  emit('input', { target: row.input });
  emit('change', { target: row.input });
  emit('htmx:beforeRequest', {
    detail: { elt: row.form },
    target: row.form,
  });
  assert.equal(row.input.dataset.budgetEditRev, '1');
  assert.equal(row.input.dataset.budgetSubmittedRev, '1');

  row.input.value = '1800';
  emit('input', { target: row.input });
  assert.equal(row.input.dataset.budgetEditRev, '2');

  const debtRow = new FakeElement();
  debtRow.setAttribute('id', 'budget-debt-row-loan-1');
  debtRow.querySelectorAll = (selector) =>
    selector === 'input[data-budget-dirty="1"]' ? [row.input] : [];
  emit('htmx:beforeSwap', {
    detail: { target: debtRow, shouldSwap: true },
  });

  const replaced = new FakeElement();
  replaced.setAttribute('id', 'budget-debt-input-loan-1');
  replaced.value = '1500';
  const originalGetElementById = globalThis.document.getElementById;
  globalThis.document.getElementById = (id) =>
    id === 'budget-debt-input-loan-1' ? replaced : null;

  emit('htmx:afterSettle', { detail: { target: debtRow } });
  emit('htmx:afterRequest', {
    detail: { successful: true, elt: row.form },
    target: row.form,
  });

  assert.equal(replaced.value, '1800');
  assert.equal(replaced.dataset.budgetDirty, '1');
  assert.equal(replaced.dataset.budgetEditRev, '2');
  assert.equal(replaced.dataset.budgetSubmittedRev, '1');
  assert.equal(replaced.dispatchedEvents.length, 1);
  assert.equal(replaced.dispatchedEvents[0].type, 'change');
  globalThis.document.getElementById = originalGetElementById;
});

test('debt row swap without fresher edit does not resend change', () => {
  const row = makeBudgetForm();
  row.form.setAttribute('id', 'budget-debt-form-loan-2');
  row.input.setAttribute('id', 'budget-debt-input-loan-2');
  row.input.value = '1500';
  emit('input', { target: row.input });
  emit('change', { target: row.input });
  emit('htmx:beforeRequest', {
    detail: { elt: row.form },
    target: row.form,
  });
  assert.equal(row.input.dataset.budgetEditRev, '1');
  assert.equal(row.input.dataset.budgetSubmittedRev, '1');

  const debtRow = new FakeElement();
  debtRow.setAttribute('id', 'budget-debt-row-loan-2');
  debtRow.querySelectorAll = (selector) =>
    selector === 'input[data-budget-dirty="1"]' ? [row.input] : [];
  emit('htmx:beforeSwap', {
    detail: { target: debtRow, shouldSwap: true },
  });

  const replaced = new FakeElement();
  replaced.setAttribute('id', 'budget-debt-input-loan-2');
  replaced.value = '1500';
  const originalGetElementById = globalThis.document.getElementById;
  globalThis.document.getElementById = (id) =>
    id === 'budget-debt-input-loan-2' ? replaced : null;

  emit('htmx:afterSettle', { detail: { target: debtRow } });
  emit('htmx:afterRequest', {
    detail: { successful: true, elt: row.form },
    target: row.form,
  });

  assert.equal(replaced.value, '1500');
  assert.equal(replaced.dataset.budgetDirty, undefined);
  assert.equal(replaced.dispatchedEvents.length, 0);
  globalThis.document.getElementById = originalGetElementById;
});

test('OOB swap of expense list keeps in-flight debt input value', () => {
  const row = makeBudgetForm();
  row.form.setAttribute('id', 'budget-debt-form-credit_card-1');
  row.input.setAttribute('id', 'budget-debt-input-credit_card-1');
  row.input.value = '1500';
  emit('input', { target: row.input });
  emit('change', { target: row.input });
  emit('htmx:beforeRequest', {
    detail: { elt: row.form },
    target: row.form,
  });
  assert.equal(row.input.dataset.budgetEditRev, '1');
  assert.equal(row.input.dataset.budgetSubmittedRev, '1');

  const oldList = new FakeElement();
  oldList.id = 'budget-expense-list';
  oldList.setAttribute('id', 'budget-expense-list');
  oldList.querySelectorAll = (selector) =>
    selector === 'input[data-budget-dirty="1"]' ? [row.input] : [];
  globalThis.document.activeElement = new FakeElement();

  const incomingDebt = new FakeElement();
  incomingDebt.setAttribute('id', 'budget-debt-input-credit_card-1');
  incomingDebt.value = '1000';
  const fragment = {
    querySelector: (selector) =>
      selector === '#budget-debt-input-credit_card-1'
        ? incomingDebt
        : null,
  };
  emit('htmx:oobBeforeSwap', {
    detail: { shouldSwap: true, target: oldList, fragment },
  });

  assert.equal(incomingDebt.value, '1500');
  assert.equal(incomingDebt.dataset.budgetDirty, '1');
  assert.equal(incomingDebt.dataset.budgetEditRev, '1');
  assert.equal(incomingDebt.dataset.budgetSubmittedRev, '1');
  assert.equal(incomingDebt.dataset.budgetResend, '1');

  const newList = new FakeElement();
  newList.id = 'budget-expense-list';
  newList.setAttribute('id', 'budget-expense-list');
  newList.querySelectorAll = (selector) =>
    selector === 'input[data-budget-resend="1"]' ? [incomingDebt] : [];
  const originalGetElementById = globalThis.document.getElementById;
  globalThis.document.getElementById = (id) => {
    if (id === 'budget-expense-list') return newList;
    if (id === 'budget-debt-input-credit_card-1') return incomingDebt;
    return null;
  };

  emit('htmx:oobAfterSwap', {
    detail: { shouldSwap: true, target: oldList, fragment: {} },
  });
  emit('htmx:afterSettle', { detail: { target: oldList } });
  assert.equal(incomingDebt.dataset.budgetResend, undefined);
  assert.equal(incomingDebt.dispatchedEvents.length, 1);
  assert.equal(incomingDebt.dispatchedEvents[0].type, 'change');

  emit('htmx:afterRequest', {
    detail: { successful: true, elt: row.form },
    target: row.form,
  });
  assert.equal(incomingDebt.dataset.budgetDirty, undefined);
  globalThis.document.getElementById = originalGetElementById;
  globalThis.document.activeElement = null;
});

test('debt row delete OOB is cancelled while a newer debt draft exists', () => {
  const row = makeBudgetForm();
  row.form.setAttribute('id', 'budget-debt-form-credit_card-7');
  row.input.setAttribute('id', 'budget-debt-input-credit_card-7');
  row.input.value = '';
  emit('input', { target: row.input });
  emit('change', { target: row.input });
  emit('htmx:beforeRequest', {
    detail: { elt: row.form },
    target: row.form,
  });
  assert.equal(row.input.dataset.budgetSubmittedRev, '1');

  row.input.value = '500';
  emit('input', { target: row.input });
  assert.equal(row.input.dataset.budgetEditRev, '2');

  const oldRow = new FakeElement();
  oldRow.setAttribute('id', 'budget-debt-row-credit_card-7');
  oldRow.removed = false;
  oldRow.querySelectorAll = (selector) =>
    selector === 'input[data-budget-dirty="1"]' ? [row.input] : [];
  const mainDetail = {
    target: oldRow,
    shouldSwap: true,
    swapOverride: 'outerHTML',
  };
  emit('htmx:beforeSwap', { detail: mainDetail });
  assert.equal(mainDetail.swapOverride, 'none');
  if (
    mainDetail.shouldSwap &&
    mainDetail.swapOverride !== 'none'
  ) {
    oldRow.removed = true;
  }
  assert.equal(oldRow.removed, false);

  const rowDetail = { shouldSwap: true, target: oldRow, fragment: {} };
  emit('htmx:oobBeforeSwap', { detail: rowDetail });
  assert.equal(rowDetail.shouldSwap, false);

  const section = new FakeElement();
  section.setAttribute('id', 'budget-debt-section');
  section.querySelectorAll = (selector) =>
    selector === 'input[data-budget-dirty="1"]' ? [row.input] : [];
  const sectionDetail = { shouldSwap: true, target: section, fragment: {} };
  emit('htmx:oobBeforeSwap', { detail: sectionDetail });
  assert.equal(sectionDetail.shouldSwap, false);

  const originalGetElementById = globalThis.document.getElementById;
  globalThis.document.getElementById = (id) =>
    id === 'budget-debt-input-credit_card-7' ? row.input : null;

  emit('htmx:afterSettle', { detail: { target: oldRow } });
  assert.equal(oldRow.removed, false);
  assert.equal(row.input.value, '500');
  assert.equal(row.input.dataset.budgetDirty, '1');
  assert.equal(row.input.dataset.budgetEditRev, '2');
  assert.equal(row.input.dataset.budgetSubmittedRev, '1');
  assert.equal(row.input.dispatchedEvents.length, 1);
  assert.equal(row.input.dispatchedEvents[0].type, 'change');

  emit('htmx:afterRequest', {
    detail: { successful: true, elt: row.form },
    target: row.form,
  });
  assert.equal(row.input.dataset.budgetDirty, '1');
  globalThis.document.getElementById = originalGetElementById;
  globalThis.document.activeElement = null;
});

test('debt row delete OOB proceeds without a newer edit', () => {
  const row = makeBudgetForm();
  row.form.setAttribute('id', 'budget-debt-form-credit_card-8');
  row.input.setAttribute('id', 'budget-debt-input-credit_card-8');
  row.input.value = '';
  emit('input', { target: row.input });
  emit('change', { target: row.input });
  emit('htmx:beforeRequest', {
    detail: { elt: row.form },
    target: row.form,
  });

  const oldRow = new FakeElement();
  oldRow.setAttribute('id', 'budget-debt-row-credit_card-8');
  oldRow.querySelectorAll = (selector) =>
    selector === 'input[data-budget-dirty="1"]' ? [row.input] : [];
  const rowDetail = { shouldSwap: true, target: oldRow, fragment: {} };
  emit('htmx:oobBeforeSwap', { detail: rowDetail });

  assert.equal(rowDetail.shouldSwap, true);
});

test('workspace swap restores focus and opens mandatory toggle details', () => {
  const workspace = new FakeElement();
  workspace.setAttribute('id', 'budget-month-workspace');
  workspace.querySelectorAll = () => [];
  const toggle = new FakeElement();
  toggle.setAttribute('id', 'budget-mandatory-toggle-5');
  workspace.contains = (node) => node === toggle;
  globalThis.document.activeElement = toggle;

  emit('htmx:beforeSwap', {
    detail: { target: workspace, shouldSwap: true },
  });

  const details = new FakeElement();
  details.tagName = 'DETAILS';
  details.open = false;
  const outerDetails = new FakeElement();
  outerDetails.tagName = 'DETAILS';
  outerDetails.open = false;
  details.parentElement = outerDetails;
  const movedToggle = new FakeElement();
  movedToggle.setAttribute('id', 'budget-mandatory-toggle-5');
  movedToggle.parentElement = details;
  const originalGetElementById = globalThis.document.getElementById;
  globalThis.document.getElementById = (id) =>
    id === 'budget-mandatory-toggle-5' ? movedToggle : null;

  emit('htmx:afterSettle', { detail: { target: workspace } });

  assert.equal(details.open, true);
  assert.equal(outerDetails.open, true);
  assert.equal(movedToggle.focused, true);
  globalThis.document.getElementById = originalGetElementById;
  globalThis.document.activeElement = null;
});

test('OOB expense list swap waits when a dirty debt row disappears', () => {
  const row = makeBudgetForm();
  row.form.setAttribute('id', 'budget-debt-form-credit_card-9');
  row.input.setAttribute('id', 'budget-debt-input-credit_card-9');
  row.input.value = '';
  emit('input', { target: row.input });
  emit('change', { target: row.input });
  emit('htmx:beforeRequest', {
    detail: { elt: row.form },
    target: row.form,
  });
  assert.equal(row.input.dataset.budgetSubmittedRev, '1');

  row.input.value = '500';
  emit('input', { target: row.input });
  assert.equal(row.input.dataset.budgetEditRev, '2');

  const oldList = new FakeElement();
  oldList.id = 'budget-expense-list';
  oldList.setAttribute('id', 'budget-expense-list');
  oldList.querySelectorAll = (selector) =>
    selector === 'input[data-budget-dirty="1"]' ? [row.input] : [];
  globalThis.document.activeElement = new FakeElement();

  const detail = {
    shouldSwap: true,
    target: oldList,
    fragment: { querySelector: () => null },
  };
  emit('htmx:oobBeforeSwap', { detail });
  assert.equal(detail.shouldSwap, false);

  const originalGetElementById = globalThis.document.getElementById;
  globalThis.document.getElementById = (id) =>
    id === 'budget-debt-input-credit_card-9' ? row.input : null;

  emit('htmx:afterSettle', { detail: { target: oldList } });

  assert.equal(row.input.value, '500');
  assert.equal(row.input.dataset.budgetDirty, '1');
  assert.equal(row.input.dataset.budgetEditRev, '2');
  assert.equal(row.input.dataset.budgetSubmittedRev, '1');
  assert.equal(row.input.dispatchedEvents.length, 1);
  assert.equal(row.input.dispatchedEvents[0].type, 'change');
  globalThis.document.getElementById = originalGetElementById;
  globalThis.document.activeElement = null;
});
