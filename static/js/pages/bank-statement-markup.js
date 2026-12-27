import { applyCandidateChoice } from '../statement-markup-candidates.mjs';

function syncSelectAll() {
  const selectAll = document.getElementById('select-all-rows');
  if (!selectAll) {
    return;
  }
  const boxes = Array.from(document.querySelectorAll('.bulk-row'));
  if (boxes.length === 0) {
    selectAll.checked = false;
    selectAll.indeterminate = false;
    return;
  }
  const checkedCount = boxes.filter(function (box) {
    return box.checked;
  }).length;
  selectAll.checked = checkedCount === boxes.length;
  selectAll.indeterminate = checkedCount > 0 && checkedCount < boxes.length;
}

function onSelectAll(event) {
  const checked = event.target.checked;
  document.querySelectorAll('.bulk-row').forEach(function (box) {
    box.checked = checked;
  });
  event.target.indeterminate = false;
}

/* «Отложить», «Уже учтена» and a reason of exclusion are three answers to
   one row, so the last one the owner gives clears the other two. */
function onRowMarkChange(event) {
  const control = event.target;
  if (control.classList && control.classList.contains('bulk-row')) {
    syncSelectAll();
    return;
  }
  const match = /^(already|defer|exclude)-(\d+)$/.exec(control.name || '');
  if (!match) {
    return;
  }
  const form = control.form;
  if (!form) {
    return;
  }
  const suffix = '-' + match[2];
  const already = form.querySelector('[name="already' + suffix + '"]');
  const deferred = form.querySelector('[name="defer' + suffix + '"]');
  const reason = form.querySelector('[name="exclude' + suffix + '"]');
  if (!already || !deferred || !reason) {
    return;
  }
  if (match[1] === 'defer') {
    if (!control.checked) {
      return;
    }
    already.checked = false;
    reason.value = '';
    return;
  }
  if (match[1] === 'already' ? !control.checked : control.value === '') {
    return;
  }
  deferred.checked = false;
  if (match[1] === 'already') {
    reason.value = '';
    return;
  }
  already.checked = false;
}

function onCandidateClick(event) {
  const button = event.target.closest('[data-category-select]');
  if (!button) {
    return;
  }
  applyCandidateChoice(document, button);
}

const selectAll = document.getElementById('select-all-rows');
if (selectAll) {
  selectAll.addEventListener('change', onSelectAll);
  syncSelectAll();
}

const markupForm = document.getElementById('markup-form');
if (markupForm) {
  markupForm.addEventListener('change', onRowMarkChange);
}

document.addEventListener('click', onCandidateClick);
