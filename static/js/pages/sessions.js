// Opens and closes native confirmation <dialog> elements on the active
// sessions page without inline handlers, preserving strict CSP.

document.addEventListener('click', (event) => {
  const openButton = event.target.closest('[data-session-dialog-open]');
  if (openButton) {
    const dialogId = openButton.getAttribute('data-session-dialog-open');
    const dialog = dialogId ? document.getElementById(dialogId) : null;
    if (dialog && typeof dialog.showModal === 'function') {
      dialog.showModal();
    }
    return;
  }

  const closeButton = event.target.closest('[data-session-dialog-close]');
  if (closeButton) {
    const dialog = closeButton.closest('dialog');
    if (dialog && typeof dialog.close === 'function') {
      dialog.close();
    }
  }
});
