const INCOME_COLOR = 'rgb(34, 197, 94)';
const EXPENSE_COLOR = 'rgb(239, 68, 68)';

function formatPercent(value) {
  if (value === null || value === undefined) return '—';
  return (
    Number(value).toLocaleString('ru-RU', { maximumFractionDigits: 1 }) + '%'
  );
}

export function buildTrendChartConfig(
  data,
  { dark = false, incomeLabel = '', expenseLabel = '' } = {},
) {
  const textColor = dark ? 'rgb(243, 244, 246)' : 'rgb(17, 24, 39)';
  const gridColor = dark
    ? 'rgba(148, 163, 184, 0.16)'
    : 'rgba(100, 116, 139, 0.16)';

  return {
    type: 'line',
    data: {
      labels: Array.isArray(data.labels) ? data.labels : [],
      datasets: [
        {
          label: incomeLabel,
          data: Array.isArray(data.income) ? data.income : [],
          borderColor: INCOME_COLOR,
          backgroundColor: INCOME_COLOR,
          spanGaps: false,
          tension: 0.25,
          pointRadius: 3,
          pointHoverRadius: 5,
          borderWidth: 2,
        },
        {
          label: expenseLabel,
          data: Array.isArray(data.expense) ? data.expense : [],
          borderColor: EXPENSE_COLOR,
          backgroundColor: EXPENSE_COLOR,
          spanGaps: false,
          tension: 0.25,
          pointRadius: 3,
          pointHoverRadius: 5,
          borderWidth: 2,
        },
      ],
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
              formatPercent(context.parsed ? context.parsed.y : null),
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
            callback: (value) => `${value}%`,
          },
        },
      },
    },
  };
}
