export function parseMoneyAmount(value) {
  const cleaned = String(value ?? '')
    .replace(/[\s\u00a0]/g, '')
    .replace(',', '.');
  if (!cleaned) return 0;
  const num = Number(cleaned);
  return Number.isFinite(num) && num >= 0 ? num : 0;
}

export function parseSignedMoneyAmount(value) {
  const cleaned = String(value ?? '')
    .replace(/[\s\u00a0]/g, '')
    .replace(',', '.');
  if (!cleaned) return 0;
  const num = Number(cleaned);
  return Number.isFinite(num) ? num : 0;
}

export function formatMoneyAmount(value) {
  const rounded = Math.round(Number(value) || 0);
  return String(rounded).replace(/\B(?=(\d{3})+(?!\d))/g, ' ');
}

export function computeOptimizationState({ rows, target, currentFreeBalance }) {
  let savedTotal = 0;
  let changedCount = 0;
  for (const row of rows) {
    const current = parseMoneyAmount(row.currentPlan);
    const next = parseMoneyAmount(row.draftPlan);
    if (next !== current) {
      changedCount += 1;
      savedTotal += current - next;
    }
  }
  const safeTarget = Math.max(0, parseMoneyAmount(target));
  const remaining = Math.max(0, safeTarget - savedTotal);
  const progressPercent =
    safeTarget > 0
      ? Math.max(0, Math.min(100, Math.round((savedTotal / safeTarget) * 100)))
      : 0;
  const forecastFreeBalance = (Number(currentFreeBalance) || 0) + savedTotal;
  return {
    savedTotal,
    changedCount,
    target: safeTarget,
    remaining,
    progressPercent,
    forecastFreeBalance,
  };
}

export function mountBudgetOptimizer(root = document) {
  const dialog = root.querySelector('[data-budget-optimizer]');
  if (!dialog || dialog.dataset.optimizerBound === '1') return;
  dialog.dataset.optimizerBound = '1';

  const currency = dialog.dataset.currency || '';
  const currentFreeBalance = parseSignedMoneyAmount(dialog.dataset.freeBalance);
  const hasSpendingCap = dialog.dataset.hasSpendingCap === '1';
  const labelProgress =
    dialog.dataset.labelProgress ||
    'Высвобождено {saved} из {target} {currency} (осталось {remaining})';
  const labelFreed =
    dialog.dataset.labelFreed || 'Высвобождено: {saved} {currency}';
  const labelForecast =
    dialog.dataset.labelForecast || 'Свободный остаток: {balance} {currency}';
  const labelCapNote =
    dialog.dataset.labelCapNote ||
    'Свободный остаток не изменится, пока действует общий потолок расходов.';
  const targetInput = dialog.querySelector('[data-optimizer-target]');
  const form = dialog.querySelector('form');
  const progressText = dialog.querySelector('[data-optimizer-progress-text]');
  const forecastText = dialog.querySelector('[data-optimizer-forecast-text]');
  const progressBar = dialog.querySelector('[data-optimizer-progress-bar]');
  const progressFill = dialog.querySelector('[data-optimizer-progress-fill]');
  const applyButton = dialog.querySelector('[data-optimizer-apply]');
  const rowElements = Array.from(
    dialog.querySelectorAll('[data-optimizer-row]'),
  );

  const update = () => {
    const rows = rowElements.map((el) => {
      const input = el.querySelector('[data-optimizer-input]');
      return {
        currentPlan: el.dataset.currentPlan || '0',
        draftPlan: input ? input.value : '0',
      };
    });
    const state = computeOptimizationState({
      rows,
      target: targetInput ? targetInput.value : '0',
      currentFreeBalance,
    });
    if (progressText) {
      if (state.target > 0) {
        progressText.textContent = labelProgress
          .replace('{saved}', formatMoneyAmount(state.savedTotal))
          .replace('{target}', formatMoneyAmount(state.target))
          .replace('{currency}', currency)
          .replace('{remaining}', formatMoneyAmount(state.remaining));
      } else {
        progressText.textContent = labelFreed
          .replace('{saved}', formatMoneyAmount(state.savedTotal))
          .replace('{currency}', currency);
      }
    }
    if (forecastText) {
      forecastText.textContent = hasSpendingCap
        ? labelCapNote
        : labelForecast
            .replace('{balance}', formatMoneyAmount(state.forecastFreeBalance))
            .replace('{currency}', currency);
    }
    if (progressBar) {
      progressBar.setAttribute('aria-valuenow', String(state.progressPercent));
    }
    if (progressFill) {
      progressFill.style.width = `${state.progressPercent}%`;
    }
    if (applyButton) {
      applyButton.disabled = state.changedCount === 0;
    }
  };

  if (targetInput) {
    targetInput.addEventListener('input', update);
  }
  for (const rowEl of rowElements) {
    const input = rowEl.querySelector('[data-optimizer-input]');
    const resetBtn = rowEl.querySelector('[data-optimizer-reset]');
    const presetButtons = rowEl.querySelectorAll('[data-optimizer-preset]');
    if (input) {
      input.addEventListener('input', update);
    }
    for (const btn of presetButtons) {
      btn.addEventListener('click', () => {
        if (!input) return;
        input.value = btn.dataset.value || '';
        if (form) {
          form.addEventListener('htmx:configRequest', (event) => {
            const params = event.detail && event.detail.parameters;
            if (!params) return;
            for (const rowEl of rowElements) {
              const input = rowEl.querySelector('[data-optimizer-input]');
              if (!input || !input.name) continue;
              const current = parseMoneyAmount(
                rowEl.dataset.currentPlan || '0',
              );
              const draft = parseMoneyAmount(input.value);
              if (draft === current) {
                delete params[input.name];
              }
            }
          });
        }
        update();
      });
    }
    if (resetBtn) {
      resetBtn.addEventListener('click', () => {
        if (!input) return;
        input.value = rowEl.dataset.currentPlan || '0';
        if (form) {
          form.addEventListener('htmx:configRequest', (event) => {
            const params = event.detail && event.detail.parameters;
            if (!params) return;
            for (const rowEl of rowElements) {
              const input = rowEl.querySelector('[data-optimizer-input]');
              if (!input || !input.name) continue;
              const current = parseMoneyAmount(
                rowEl.dataset.currentPlan || '0',
              );
              const draft = parseMoneyAmount(input.value);
              if (draft === current) {
                delete params[input.name];
              }
            }
          });
        }
        update();
      });
    }
  }
  if (form) {
    form.addEventListener('htmx:configRequest', (event) => {
      const params = event.detail && event.detail.parameters;
      if (!params) return;
      for (const rowEl of rowElements) {
        const input = rowEl.querySelector('[data-optimizer-input]');
        if (!input || !input.name) continue;
        const current = parseMoneyAmount(rowEl.dataset.currentPlan || '0');
        const draft = parseMoneyAmount(input.value);
        if (draft === current) {
          delete params[input.name];
        }
      }
    });
  }
  update();
}
