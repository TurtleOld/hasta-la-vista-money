const CHART_DATA_ID = 'receipt-analytics-chart-data';
const CHART_CANVAS_ID = 'receiptAnalyticsChart';
const CONTENT_ID = 'receipt-analytics-content';
const FILTERS_FORM_ID = 'receipt-analytics-filters';
const SELLER_SEARCH_ID = 'receipt-analytics-seller-search';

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

function readChartData() {
  const source = document.getElementById(CHART_DATA_ID);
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

function destroyDonutChart(canvas) {
  if (!canvas || typeof Chart === 'undefined') {
    return;
  }
  const existing = Chart.getChart(canvas);
  if (existing) {
    existing.destroy();
  }
}

function renderDonut() {
  const canvas = document.getElementById(CHART_CANVAS_ID);
  if (!canvas || typeof Chart === 'undefined') {
    return;
  }
  destroyDonutChart(canvas);
  const data = readChartData();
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
      plugins: {
        legend: {
          position: 'right',
          labels: {
            color: textColor,
            usePointStyle: true,
            padding: 12,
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

function initAnalytics() {
  renderDonut();
  initSellerSearch();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initAnalytics);
} else {
  initAnalytics();
}

/* The filters panel and the results are swapped together, so the canvas is
   removed from the DOM. Drop its instance first: otherwise Chart.js keeps
   resizing a detached canvas after every filter change. */
document.body.addEventListener('htmx:beforeCleanupElement', (event) => {
  const element = event.detail && event.detail.elt;
  if (!element || typeof Chart === 'undefined' || !element.querySelector) {
    return;
  }
  destroyDonutChart(
    element.matches('#' + CHART_CANVAS_ID)
      ? element
      : element.querySelector('#' + CHART_CANVAS_ID),
  );
});

document.body.addEventListener('htmx:afterSwap', (event) => {
  const target = event.detail && event.detail.target;
  if (!target || target.id !== CONTENT_ID) {
    return;
  }
  initAnalytics();
});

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
  form.requestSubmit();
});
