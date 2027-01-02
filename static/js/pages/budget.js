import '../budget-forms.js';
import { mountThousandsInputs } from '../thousands-input.mjs';
import { buildTrendChartConfig } from '../budget-trends.mjs';
import { mountBudgetOptimizer } from '../budget-optimizer.mjs';

const TRENDS_CANVAS_ID = 'budgetTrendsChart';
const TRENDS_DATA_ID = 'budget-trends-data';

mountThousandsInputs();

function isDarkTheme() {
  return (
    document.documentElement.classList.contains('dark') ||
    document.documentElement.getAttribute('data-bs-theme') === 'dark' ||
    document.documentElement.getAttribute('data-theme') === 'dark'
  );
}

function readTrendData() {
  const source = document.getElementById(TRENDS_DATA_ID);
  if (!source || !source.textContent) return null;
  try {
    return JSON.parse(source.textContent);
  } catch (_error) {
    return null;
  }
}

function destroyChart(canvas) {
  if (typeof Chart !== 'undefined' && Chart.getChart) {
    const existing = Chart.getChart(canvas);
    if (existing) existing.destroy();
  }
}

export function renderTrendChart() {
  const canvas = document.getElementById(TRENDS_CANVAS_ID);
  if (!canvas || typeof Chart === 'undefined') return;
  destroyChart(canvas);
  const data = readTrendData();
  if (!data || !Array.isArray(data.labels) || data.labels.length === 0) {
    return;
  }
  new Chart(
    canvas,
    buildTrendChartConfig(data, {
      dark: isDarkTheme(),
      incomeLabel: canvas.dataset.incomeLabel || '',
      expenseLabel: canvas.dataset.expenseLabel || '',
    }),
  );
}

function initBudgetPage() {
  renderTrendChart();
  mountBudgetOptimizer();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initBudgetPage);
} else {
  initBudgetPage();
}

if (document.body) {
  document.body.addEventListener('htmx:afterSwap', () => {
    renderTrendChart();
    mountBudgetOptimizer();
  });
}
