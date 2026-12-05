export function resolveTourElement(
  element,
  querySelector = (selector) => document.querySelector(selector),
) {
  return typeof element === 'function' ? element() : querySelector(element);
}

/* `<details>` keeps its content in the DOM while closed, so a node's own
   layout is not enough to tell whether the user can actually see it. The
   closed element itself and its <summary> are still on-screen targets - only
   the rest of its content is hidden. */
export function isElementVisible(node) {
  if (!node) {
    return false;
  }
  if (typeof node.closest === 'function') {
    const closedDetails = node.closest('details:not([open])');
    if (closedDetails && closedDetails !== node) {
      const opensDetails =
        node.tagName === 'SUMMARY' && node.parentElement === closedDetails;
      if (!opensDetails) {
        return false;
      }
    }
  }
  if (typeof node.checkVisibility === 'function') {
    return node.checkVisibility({ visibilityProperty: true });
  }
  return node.offsetParent !== null;
}

export function firstVisible(selector, root = document) {
  return (
    Array.from(root.querySelectorAll(selector)).find(isElementVisible) || null
  );
}
