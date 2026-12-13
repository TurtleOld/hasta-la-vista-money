export function applyCandidateChoice(root, button) {
  const dataset = button && button.dataset ? button.dataset : {};
  const target = dataset.categorySelect || '';
  const value = dataset.categoryValue || '';
  if (!target || !value) {
    return null;
  }
  const select = root.getElementById(target);
  if (!select) {
    return null;
  }
  select.value = value;
  return select;
}
