import {
  filtersPanelWasOpen,
  rememberFiltersPanel,
} from '../filters-panel-state.mjs';

const CHART_DATA_ID = 'receipt-analytics-chart-data';
const CHART_CANVAS_ID = 'receiptAnalyticsChart';
const TREND_DATA_ID = 'receipt-analytics-trend-data';
const DRILLDOWN_TREND_DATA_ID = 'receipt-analytics-drilldown-trend-data';
const TREND_CANVAS_ID = 'receiptAnalyticsTrendChart';
const CHART_CANVAS_IDS = [CHART_CANVAS_ID, TREND_CANVAS_ID];
const CONTENT_ID = 'receipt-analytics-content';
const DRILLDOWN_ID = 'receipt-analytics-drilldown';
const PRODUCT_DRILLDOWN_ID = 'receipt-analytics-product-drilldown';
const FILTERS_FORM_ID = 'receipt-analytics-filters';
const SELLER_SEARCH_ID = 'receipt-analytics-seller-search';
const FILTERS_DISCLOSURE_CLASS = 'receipts-analytics-disclosure';
const DATE_FIELD_IDS = new Set(['id_date_from', 'id_date_to']);

const DONUT_COLORS = [
  'rgb(14, 165, 233)',
  'rgb(34, 197, 94)',
  'rgb(234, 179, 8)',
  'rgb(239, 68, 68)',
  'rgb(168, 85, 247)',
  'rgb(20, 184, 166)',
  'rgb(249, 115, 22)',
  'rgb(99, 102, 241)',
  'rgb(236, 72, 153)',
  'rgb(132, 204, 22)',
];

function isDarkTheme() {
  return (
    document.documentElement.classList.contains('dark') ||
    document.documentElement.getAttribute('data-bs-theme') === 'dark' ||
    document.documentElement.getAttribute('data-theme') === 'dark'
  );
}

function readChartData(id) {
  const source = document.getElementById(id);
  if (!source || !source.textContent) {
    return null;
  }
  try {
    return JSON.parse(source.textContent);
  } catch (_error) {
    return null;
  }
}

function formatMoney(value, currency) {
  return (
    Number(value).toLocaleString('ru-RU', {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }) +
    ' ' +
    currency
  );
}

function formatAxisValue(value) {
  return Number(value).toLocaleString('ru-RU', { maximumFractionDigits: 0 });
}

function withAlpha(color, alpha) {
  return color.replace('rgb(', 'rgba(').replace(')', ', ' + alpha + ')');
}

function categoryKey(data, index) {
  const keys = (data && data.keys) || [];
  return keys[index] || '';
}

function drilldownRowButton(target, key) {
  const row = Array.from(
    document.querySelectorAll('[data-drilldown-row]'),
  ).find(
    (candidate) =>
      candidate.dataset.drilldownTarget === target &&
      candidate.dataset.drilldownRow === key,
  );
  return row ? row.querySelector('.receipts-analytics-row-button') : null;
}

/* A chart segment cannot carry hx-get, so its click activates the row button:
   one request path also keeps a single hx-sync source. */
function openDrilldown(target, key) {
  const button = drilldownRowButton(target, key);
  if (button) {
    button.click();
  }
}

function markActiveDrilldownRows() {
  Array.from(document.querySelectorAll('[data-drilldown-row]')).forEach(
    (row) => {
      const container = document.getElementById(row.dataset.drilldownTarget);
      const panel = container ? container.firstElementChild : null;
      const active =
        panel !== null &&
        panel.dataset.drilldownKey === row.dataset.drilldownRow;
      row.classList.toggle('is-active', active);
      const button = row.querySelector('.receipts-analytics-row-button');
      if (button) {
        button.setAttribute('aria-expanded', active ? 'true' : 'false');
      }
    },
  );
}

function revealDrilldown(container) {
  const panel = container.firstElementChild;
  if (!panel || !panel.getBoundingClientRect) {
    return;
  }
  const box = panel.getBoundingClientRect();
  if (box.top > window.innerHeight - 72) {
    panel.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
}

function destroyChart(canvas) {
  if (!canvas || typeof Chart === 'undefined') {
    return;
  }
  const existing = Chart.getChart(canvas);
  if (existing) {
    existing.destroy();
  }
}

function destroyCharts(root) {
  CHART_CANVAS_IDS.forEach((id) => {
    const canvas = root.id === id ? root : root.querySelector('#' + id);
    if (canvas) {
      destroyChart(canvas);
    }
  });
}

function renderDonut() {
  const canvas = document.getElementById(CHART_CANVAS_ID);
  if (!canvas || typeof Chart === 'undefined') {
    return;
  }
  destroyChart(canvas);
  const data = readChartData(CHART_DATA_ID);
  if (!data || !Array.isArray(data.labels) || data.labels.length === 0) {
    return;
  }
  const dark = isDarkTheme();
  const textColor = dark ? 'rgb(243, 244, 246)' : 'rgb(17, 24, 39)';
  const currency = canvas.dataset.currency || '';
  const colors = data.labels.map(
    (_label, index) => DONUT_COLORS[index % DONUT_COLORS.length],
  );

  new Chart(canvas, {
    type: 'doughnut',
    data: {
      labels: data.labels,
      datasets: [
        {
          data: data.values || [],
          backgroundColor: colors,
          borderColor: dark ? 'rgb(31, 41, 55)' : 'rgb(255, 255, 255)',
          borderWidth: 1,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      onClick: (_event, elements) => {
        if (!elements || elements.length === 0) {
          return;
        }
        openDrilldown(DRILLDOWN_ID, categoryKey(data, elements[0].index));
      },
      plugins: {
        legend: {
          position: 'right',
          labels: {
            color: textColor,
            usePointStyle: true,
            padding: 12,
            font: { size: 11 },
          },
        },
        tooltip: {
          backgroundColor: dark
            ? 'rgba(31, 41, 55, 0.95)'
            : 'rgba(255, 255, 255, 0.95)',
          titleColor: textColor,
          bodyColor: textColor,
          borderColor: dark ? 'rgb(55, 65, 81)' : 'rgb(229, 231, 235)',
          borderWidth: 1,
          callbacks: {
            label: (context) =>
              context.label + ': ' + formatMoney(context.parsed, currency),
          },
        },
      },
    },
  });
}

function trendData() {
  return readChartData(DRILLDOWN_TREND_DATA_ID) || readChartData(TREND_DATA_ID);
}

function renderTrend() {
  const canvas = document.getElementById(TREND_CANVAS_ID);
  if (!canvas || typeof Chart === 'undefined') {
    return;
  }
  destroyChart(canvas);
  const data = trendData();
  if (!data || !Array.isArray(data.series) || data.series.length === 0) {
    return;
  }
  const dark = isDarkTheme();
  const textColor = dark ? 'rgb(243, 244, 246)' : 'rgb(17, 24, 39)';
  const gridColor = dark
    ? 'rgba(148, 163, 184, 0.16)'
    : 'rgba(100, 116, 139, 0.16)';
  const mutedLine = dark ? 'rgb(148, 163, 184)' : 'rgb(100, 116, 139)';
  const currency = canvas.dataset.currency || '';

  new Chart(canvas, {
    type: 'line',
    data: {
      labels: data.labels || [],
      datasets: data.series.map((series, index) => {
        const color = DONUT_COLORS[index % DONUT_COLORS.length];
        const line = series.aggregate ? mutedLine : color;
        const fill = !series.aggregate && data.series.length === 1;
        return {
          label: series.label,
          data: series.values || [],
          borderColor: line,
          backgroundColor: fill ? withAlpha(color, 0.14) : line,
          pointBackgroundColor: line,
          borderDash: series.aggregate ? [5, 4] : [],
          pointRadius: fill ? 3 : 2,
          pointHoverRadius: 4,
          borderWidth: 2,
          fill,
        };
      }),
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: {
          position: 'bottom',
          labels: {
            color: textColor,
            usePointStyle: true,
            padding: 14,
            boxWidth: 8,
          },
        },
        tooltip: {
          backgroundColor: dark
            ? 'rgba(31, 41, 55, 0.95)'
            : 'rgba(255, 255, 255, 0.95)',
          titleColor: textColor,
          bodyColor: textColor,
          borderColor: dark ? 'rgb(55, 65, 81)' : 'rgb(229, 231, 235)',
          borderWidth: 1,
          callbacks: {
            label: (context) =>
              context.dataset.label +
              ': ' +
              formatMoney(context.parsed.y, currency),
          },
        },
      },
      scales: {
        x: {
          grid: { color: gridColor, drawTicks: false },
          border: { color: gridColor },
          ticks: { color: textColor, maxRotation: 0, autoSkipPadding: 12 },
        },
        y: {
          beginAtZero: true,
          grid: { color: gridColor, drawTicks: false },
          border: { display: false },
          ticks: {
            color: textColor,
            maxTicksLimit: 5,
            callback: (value) => formatAxisValue(value),
          },
        },
      },
    },
  });
}

function initSellerSearch() {
  const input = document.querySelector('[data-seller-search]');
  const select = document.getElementById('receipt-analytics-seller');
  if (!input || !select || input.dataset.bound === 'true') {
    return;
  }
  input.dataset.bound = 'true';
  input.addEventListener('input', () => {
    const term = input.value.trim().toLowerCase();
    Array.from(select.options).forEach((option) => {
      if (option.value === '') {
        return;
      }
      option.hidden =
        term !== '' && !option.textContent.toLowerCase().includes(term);
    });
  });
}

/* The panel is swapped on every filter change and a Back reload starts the
   page again, so its one open flag is kept in sessionStorage. */
function openStorage() {
  try {
    return globalThis.sessionStorage ?? null;
  } catch (_error) {
    return null;
  }
}

function navigationEntries() {
  if (typeof performance === 'undefined') {
    return [];
  }
  return performance.getEntriesByType?.('navigation') ?? [];
}

const filtersStorage = openStorage();
let filtersExpanded = filtersPanelWasOpen(filtersStorage, navigationEntries());

function syncFiltersDisclosure() {
  const disclosure = document.querySelector('.' + FILTERS_DISCLOSURE_CLASS);
  if (disclosure) {
    disclosure.open = filtersExpanded;
  }
}

/* A date only reaches the server through the range period, so picking one
   switches the period chip instead of leaving it on the previous preset. */
function selectRangePeriod(form) {
  const range = form.querySelector('input[name="period"][value="range"]');
  if (range && !range.checked) {
    range.checked = true;
  }
}

function initAnalytics() {
  syncFiltersDisclosure();
  renderDonut();
  renderTrend();
  initSellerSearch();
  markActiveDrilldownRows();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initAnalytics);
} else {
  initAnalytics();
}

/* Chart.js paints its own axes and legend, so a theme switch has to redraw the
   open charts instead of waiting for the next swap to apply the palette. */
let darkTheme = isDarkTheme();

function watchTheme() {
  if (typeof MutationObserver === 'undefined' || !document.documentElement) {
    return;
  }
  new MutationObserver(() => {
    const dark = isDarkTheme();
    if (dark === darkTheme) {
      return;
    }
    darkTheme = dark;
    renderDonut();
    renderTrend();
  }).observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['class', 'data-theme', 'data-bs-theme'],
  });
}

watchTheme();

/* The filters panel and the results are swapped together, so the canvases are
   removed from the DOM. Drop their instances first: otherwise Chart.js keeps
   resizing a detached canvas after every filter change. */
document.body.addEventListener('htmx:beforeCleanupElement', (event) => {
  const element = event.detail && event.detail.elt;
  if (!element || typeof Chart === 'undefined' || !element.querySelector) {
    return;
  }
  destroyCharts(element);
});

document.body.addEventListener('htmx:afterSwap', (event) => {
  const target = event.detail && event.detail.target;
  if (!target) {
    return;
  }
  if (target.id === CONTENT_ID) {
    initAnalytics();
    return;
  }
  if (target.id === DRILLDOWN_ID) {
    markActiveDrilldownRows();
    renderTrend();
    revealDrilldown(target);
    return;
  }
  if (target.id === PRODUCT_DRILLDOWN_ID) {
    markActiveDrilldownRows();
    revealDrilldown(target);
  }
});

/* The close button lives inside the swapped fragment, so the handler is
   delegated rather than bound per swap. */
document.body.addEventListener('click', (event) => {
  const target = event.target;
  if (!target || !target.closest || !target.closest('[data-drilldown-close]')) {
    return;
  }
  const closeButton = target.closest('[data-drilldown-close]');
  const container = closeButton.closest('[data-drilldown-container]');
  const opener = container
    ? document.querySelector(
        '[data-drilldown-target="' +
          container.id +
          '"].is-active .receipts-analytics-row-button',
      )
    : null;
  /* hx-sync parks the pending drill-down on the panel container, so the abort
     has to reach that element: aborting only the row that started the request
     left a late response free to reopen a panel the user had closed. */
  if (typeof htmx !== 'undefined' && container) {
    htmx.trigger(container, 'htmx:abort');
  }
  if (opener) {
    opener.focus();
  }
  if (container) {
    container.replaceChildren();
  }
  markActiveDrilldownRows();
  if (container && container.id === DRILLDOWN_ID) {
    renderTrend();
  }
});

/* A history restore swaps a server-rendered page back in without running this
   bundle again, so the chart and the panel state are rebuilt here. */
document.body.addEventListener('htmx:historyRestore', initAnalytics);

/* `toggle` does not bubble, so the state snapshot needs the capture phase. */
document.body.addEventListener(
  'toggle',
  (event) => {
    const target = event.target;
    if (
      target &&
      target.classList &&
      target.classList.contains(FILTERS_DISCLOSURE_CLASS)
    ) {
      filtersExpanded = target.open;
      rememberFiltersPanel(filtersStorage, filtersExpanded);
    }
  },
  true,
);

/* Auto-apply every filter control except the seller search box.

   htmx event filters would need new Function(), which the project CSP
   forbids, so the trigger stays plain `submit` and the decision lives here.
   Delegation keeps it working after every panel swap. */
document.body.addEventListener('change', (event) => {
  const target = event.target;
  if (!target || !target.closest || target.id === SELLER_SEARCH_ID) {
    return;
  }
  const form = target.closest('#' + FILTERS_FORM_ID);
  if (!form || typeof form.requestSubmit !== 'function') {
    return;
  }
  if (DATE_FIELD_IDS.has(target.id) && target.value !== '') {
    selectRangePeriod(form);
  }
  form.requestSubmit();
});
