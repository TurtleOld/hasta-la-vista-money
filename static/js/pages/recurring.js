// The recurring screen opens its action dialogs over the list.
//
// htmx swaps the fetched modal into #planned-modal; this module turns that
// markup into a real modal dialog: Escape closes it (native behaviour of a
// dialog opened with showModal), and focus goes back to the button that
// opened it. Nothing here runs inline, so the strict CSP stays as it is.

const MODAL_CONTAINER = '#planned-modal';
let opener = null;

function restoreFocus() {
  if (opener && document.contains(opener)) {
    opener.focus();
  }
  opener = null;
}

function mountDialog(dialog) {
  if (dialog.dataset.recurringDialogMounted === 'true') {
    return;
  }
  dialog.dataset.recurringDialogMounted = 'true';
  dialog.addEventListener('close', () => {
    dialog.remove();
    restoreFocus();
  });
  if (!dialog.open) {
    dialog.showModal();
  }
  const firstField = dialog.querySelector('input, select, textarea');
  if (firstField) {
    firstField.focus();
  }
}

function mountFetchedDialog() {
  document
    .querySelectorAll(`${MODAL_CONTAINER} dialog[data-recurring-dialog]`)
    .forEach(mountDialog);
}

document.addEventListener('click', (event) => {
  const trigger = event.target.closest('[data-recurring-dialog-open]');
  if (trigger) {
    opener = trigger;
    return;
  }
  const closer = event.target.closest('[data-recurring-dialog-close]');
  if (closer) {
    const dialog = closer.closest('dialog');
    if (dialog) {
      dialog.close();
    }
  }
});

document.body.addEventListener('htmx:afterSwap', mountFetchedDialog);
document.addEventListener('DOMContentLoaded', mountFetchedDialog);
