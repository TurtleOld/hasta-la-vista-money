const SWAP_RESPONSE_STATUSES = new Set([422]);

document.addEventListener('htmx:beforeSwap', function (event) {
  const detail = event.detail;
  const status = detail?.xhr?.status;
  if (!SWAP_RESPONSE_STATUSES.has(status)) {
    return;
  }
  detail.shouldSwap = true;
  detail.isError = false;
});
