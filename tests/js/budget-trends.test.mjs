import assert from 'node:assert/strict';
import test from 'node:test';

import { buildTrendChartConfig } from '../../static/js/budget-trends.mjs';

test('trend chart keeps zero-plan months as null gaps', () => {
  const config = buildTrendChartConfig(
    {
      labels: ['Jan 2026', 'Feb 2026'],
      income: [null, 100],
      expense: [50, null],
    },
    {
      dark: true,
      incomeLabel: 'Доходы',
      expenseLabel: 'Расходы',
    },
  );

  assert.deepEqual(config.data.labels, ['Jan 2026', 'Feb 2026']);
  assert.equal(config.data.datasets[0].label, 'Доходы');
  assert.equal(config.data.datasets[1].label, 'Расходы');
  assert.deepEqual(config.data.datasets[0].data, [null, 100]);
  assert.deepEqual(config.data.datasets[1].data, [50, null]);
  assert.equal(config.data.datasets[0].spanGaps, false);
  assert.equal(config.data.datasets[1].spanGaps, false);
  assert.equal(config.options.scales.y.beginAtZero, true);
  assert.equal(config.options.scales.y.ticks.callback(42), '42%');
});

test('trend tooltip renders a dash for a missing percentage', () => {
  const config = buildTrendChartConfig({
    labels: ['Jan 2026'],
    income: [null],
    expense: [50],
  });
  const tooltipLabel = config.options.plugins.tooltip.callbacks.label;

  assert.equal(
    tooltipLabel({
      dataset: { label: 'Доходы' },
      parsed: { y: null },
    }),
    'Доходы: —',
  );
  assert.equal(
    tooltipLabel({
      dataset: { label: 'Расходы' },
      parsed: { y: 50 },
    }),
    'Расходы: 50%',
  );
});
