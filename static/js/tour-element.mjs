export function resolveTourElement(
  element,
  querySelector = (selector) => document.querySelector(selector),
) {
  return typeof element === 'function' ? element() : querySelector(element);
}

export function firstVisible(selector, root = document) {
  return (
    Array.from(root.querySelectorAll(selector)).find(
      (node) => node.offsetParent !== null,
    ) || null
  );
}
