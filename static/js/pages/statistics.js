const MULTISELECT_SELECTOR = '[data-multiselect]';
const INPUT_SELECTOR = '[data-multiselect-input]';
const OPTION_SELECTOR = '[data-multiselect-option]';

function getInputs(root) {
  return Array.from(root.querySelectorAll(INPUT_SELECTOR));
}

function createChip(root, input) {
  const chip = document.createElement('span');
  chip.className = 'statistics-chip';
  chip.dataset.multiselectChip = '';
  chip.dataset.value = input.value;

  const label = document.createElement('span');
  label.textContent = input.dataset.multiselectLabel || input.value;

  const remove = document.createElement('button');
  remove.type = 'button';
  remove.className = 'statistics-chip-remove';
  remove.dataset.multiselectChipRemove = '';
  remove.dataset.value = input.value;
  remove.setAttribute('aria-label', root.dataset.multiselectRemoveLabel || '');
  remove.textContent = '\u00d7';

  chip.append(label, remove);
  return chip;
}

function syncMultiselect(root) {
  const checked = getInputs(root).filter((input) => input.checked);

  const chips = root.querySelector('[data-multiselect-chips]');
  if (chips) {
    chips.replaceChildren(...checked.map((input) => createChip(root, input)));
  }

  const count = root.querySelector('[data-multiselect-count]');
  if (count) {
    count.textContent = String(checked.length);
  }

  const empty = root.querySelector('[data-multiselect-empty]');
  if (empty) {
    empty.hidden = checked.length > 0;
  }

  const clear = root.querySelector('[data-multiselect-clear]');
  if (clear) {
    clear.disabled = checked.length === 0;
  }
}

function filterOptions(root) {
  const search = root.querySelector('[data-multiselect-search]');
  const query = search ? search.value.trim().toLowerCase() : '';
  const inputs = getInputs(root);
  let visibleCount = 0;

  inputs.forEach((input) => {
    const option = input.closest(OPTION_SELECTOR);
    const label = (input.dataset.multiselectLabel || input.value).toLowerCase();
    const matches = query === '' || label.includes(query);
    if (option) {
      option.hidden = !matches;
    }
    if (matches) {
      visibleCount += 1;
    }
  });

  const noResults = root.querySelector('[data-multiselect-no-results]');
  if (noResults) {
    noResults.hidden = inputs.length === 0 || visibleCount > 0;
  }
}

function rootFrom(eventTarget, selector) {
  if (!(eventTarget instanceof Element)) {
    return null;
  }
  const element = eventTarget.closest(selector);
  if (!element) {
    return null;
  }
  return element.closest(MULTISELECT_SELECTOR);
}

document.addEventListener('change', (event) => {
  const root = rootFrom(event.target, INPUT_SELECTOR);
  if (root) {
    syncMultiselect(root);
  }
});

document.addEventListener('input', (event) => {
  const root = rootFrom(event.target, '[data-multiselect-search]');
  if (root) {
    filterOptions(root);
  }
});

document.addEventListener('keydown', (event) => {
  if (event.key !== 'Enter') {
    return;
  }
  const root = rootFrom(event.target, '[data-multiselect-search]');
  if (!root) {
    return;
  }
  event.preventDefault();
});

document.addEventListener('click', (event) => {
  const root = rootFrom(event.target, '[data-multiselect-chip-remove]');
  if (!root) {
    return;
  }
  event.preventDefault();
  const value = event.target.closest('[data-multiselect-chip-remove]').dataset
    .value;
  const input = getInputs(root).find((candidate) => candidate.value === value);
  if (input) {
    input.checked = false;
  }
  syncMultiselect(root);
});

document.addEventListener('click', (event) => {
  const root = rootFrom(event.target, '[data-multiselect-clear]');
  if (!root) {
    return;
  }
  event.preventDefault();
  getInputs(root).forEach((input) => {
    input.checked = false;
  });
  syncMultiselect(root);
});
