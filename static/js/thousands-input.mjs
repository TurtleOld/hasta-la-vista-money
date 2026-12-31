const GROUPING_SPACE = ' ';
const GROUPING_SPACES = /[ \u00a0\u202f]/g;
const MONEY_PATTERN = /^([+-]?)(\d*)(?:([.,])(\d*))?$/;
const INPUT_SELECTOR = 'input[inputmode="decimal"]';
const MOUNTED_DOCUMENTS = new WeakSet();

function stripSpaces(text) {
  return text.replace(GROUPING_SPACES, '');
}

function groupDigits(digits) {
  return digits.replace(/\B(?=(\d{3})+$)/g, GROUPING_SPACE);
}

export function formatMoneyValue(raw) {
  const match = MONEY_PATTERN.exec(stripSpaces(raw));
  if (!match) return null;
  const [, sign, integer, separator = '', fraction = ''] = match;
  if (integer === '' && separator === '') return null;
  const digits = integer.replace(/^0+(?=\d)/, '');
  const decimals = separator === '' ? '' : `${separator}${fraction}`;
  return `${sign}${groupDigits(digits)}${decimals}`;
}

export function formatMoneyInput(value, caret) {
  const formatted = formatMoneyValue(value);
  if (formatted === null) return null;

  let remaining = stripSpaces(value.slice(0, caret)).length;
  let index = 0;
  while (index < formatted.length && remaining > 0) {
    if (formatted[index] !== GROUPING_SPACE) remaining -= 1;
    index += 1;
  }
  return { value: formatted, caret: index };
}

export function formatInputValue(input) {
  const caret = input.selectionStart;
  if (typeof caret !== 'number') return;
  const result = formatMoneyInput(input.value, caret);
  if (result === null || result.value === input.value) return;
  input.value = result.value;
  input.setSelectionRange(result.caret, result.caret);
}

export function initThousandsInputs(root) {
  root.querySelectorAll(INPUT_SELECTOR).forEach((input) => {
    const formatted = formatMoneyValue(input.value);
    if (formatted === null || formatted === input.value) return;
    input.value = formatted;
    input.defaultValue = formatted;
  });
}

export function mountThousandsInputs(doc = document) {
  if (MOUNTED_DOCUMENTS.has(doc)) return;
  MOUNTED_DOCUMENTS.add(doc);
  const refresh = () => initThousandsInputs(doc);

  doc.addEventListener('input', (event) => {
    const target = event.target;
    if (target?.matches?.(INPUT_SELECTOR)) formatInputValue(target);
  });
  doc.addEventListener('htmx:afterSwap', refresh);
  if (doc.readyState === 'loading') {
    doc.addEventListener('DOMContentLoaded', refresh);
  } else {
    refresh();
  }
}
