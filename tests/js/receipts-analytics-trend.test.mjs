import assert from 'node:assert/strict';
import test from 'node:test';

const TREND_CANVAS_ID = 'receiptAnalyticsTrendChart';
const TREND_DATA_ID = 'receipt-analytics-trend-data';
const DRILLDOWN_TREND_DATA_ID = 'receipt-analytics-drilldown-trend-data';
const DRILLDOWN_ID = 'receipt-analytics-drilldown';
const CONTENT_ID = 'receipt-analytics-content';

const trendCanvas = { id: TREND_CANVAS_ID, dataset: { currency: 'RUB' } };
const jsonScripts = new Map();
const bodyHandlers = new Map();
const constructed = [];
const destroyed = [];
const triggers = [];
let darkTheme = false;

const container = {
  id: DRILLDOWN_ID,
  replaceChildren() {
    jsonScripts.delete(DRILLDOWN_TREND_DATA_ID);
  },
};

class FakeChart {
  constructor(canvas, config) {
    constructed.push(config);
  }

  destroy() {
    destroyed.push(TREND_CANVAS_ID);
  }

  static getChart(canvas) {
    return canvas === trendCanvas
      ? { destroy: () => destroyed.push(TREND_CANVAS_ID) }
      : null;
  }
}

globalThis.Chart = FakeChart;
globalThis.htmx = {
  trigger(element, name) {
    triggers.push({ element, name });
  },
};
globalThis.MutationObserver = class {
  constructor(callback) {
    globalThis.themeObserver = { callback };
  }

  observe() {}
};
globalThis.document = {
  readyState: 'complete',
  documentElement: {
    classList: { contains: (name) => darkTheme && name === 'dark' },
    getAttribute: (name) =>
      darkTheme && name === 'data-theme' ? 'dark' : null,
  },
  body: {
    addEventListener(name, handler) {
      const handlers = bodyHandlers.get(name) || [];
      handlers.push(handler);
      bodyHandlers.set(name, handlers);
    },
  },
  getElementById: (id) => {
    if (id === TREND_CANVAS_ID) {
      return trendCanvas;
    }
    if (id === DRILLDOWN_ID) {
      return container;
    }
    const data = jsonScripts.get(id);
    return data === undefined ? null : { textContent: JSON.stringify(data) };
  },
  querySelector: () => null,
  querySelectorAll: () => [],
};

await import('../../static/js/pages/receipts-analytics.js');

function dispatch(name, detail) {
  const handlers = bodyHandlers.get(name) || [];
  assert.equal(handlers.length, 1, `${name} handler was not registered`);
  handlers[0]({ detail });
}

const overviewTrend = {
  labels: ['ноя. 2026', 'дек. 2026'],
  series: [{ label: 'Продукты', values: [100, 200], aggregate: false }],
};

const drilldownTrend = {
  labels: ['ноя. 2026', 'дек. 2026'],
  series: [{ label: 'Техника', values: [0, 900], aggregate: false }],
};

function openDrilldown() {
  jsonScripts.set(DRILLDOWN_TREND_DATA_ID, drilldownTrend);
  constructed.length = 0;
  dispatch('htmx:afterSwap', { target: { id: DRILLDOWN_ID } });
  return constructed[0];
}

test('the swapped-out trend chart is destroyed before the swap', () => {
  constructed.length = 0;
  destroyed.length = 0;

  dispatch('htmx:beforeCleanupElement', {
    elt: {
      id: CONTENT_ID,
      querySelector: (selector) =>
        selector === '#' + TREND_CANVAS_ID ? trendCanvas : null,
    },
  });

  assert.deepEqual(
    destroyed,
    [TREND_CANVAS_ID],
    'a chart kept after its canvas is removed leaks a resize loop',
  );
});

test('a category drill-down retargets the trend to that category', () => {
  const chart = openDrilldown();

  assert.deepEqual(
    chart.data.datasets.map((dataset) => dataset.label),
    ['Техника'],
  );
  assert.deepEqual(chart.data.datasets[0].data, [0, 900]);
});

test('closing the drill-down shows the trend of the whole screen again', () => {
  jsonScripts.set(TREND_DATA_ID, overviewTrend);
  openDrilldown();
  constructed.length = 0;

  const handlers = bodyHandlers.get('click') || [];
  assert.equal(handlers.length, 1, 'close handler was not registered');
  handlers[0]({
    target: {
      closest: (selector) =>
        selector === '[data-drilldown-close]'
          ? {
              closest: (inner) =>
                inner === '[data-drilldown-container]' ? container : null,
            }
          : null,
    },
  });

  assert.equal(constructed.length, 1, 'the trend chart was not redrawn');
  assert.deepEqual(
    constructed[0].data.datasets.map((dataset) => dataset.label),
    ['Продукты'],
  );
});

test('a theme switch repaints the chart that is already open', () => {
  jsonScripts.set(TREND_DATA_ID, overviewTrend);
  jsonScripts.delete(DRILLDOWN_TREND_DATA_ID);
  dispatch('htmx:afterSwap', { target: { id: CONTENT_ID } });
  const lightTicks = constructed.at(-1).options.scales.y.ticks.color;
  constructed.length = 0;

  darkTheme = true;
  globalThis.themeObserver.callback();

  assert.equal(constructed.length, 1, 'the chart kept the light palette');
  assert.equal(
    constructed[0].options.scales.y.ticks.color,
    'rgb(243, 244, 246)',
  );
  assert.notEqual(
    constructed[0].options.scales.y.ticks.color,
    lightTicks,
    'the axis ticks stayed at the light theme colour',
  );
});
