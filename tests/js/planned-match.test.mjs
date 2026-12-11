import assert from 'node:assert/strict';
import test from 'node:test';

import {
  buildMatchQuery,
  formatMatch,
  PlannedMatchRequests,
} from '../../static/js/planned-match.mjs';

test('asks nothing until the type and the account are known', () => {
  assert.equal(buildMatchQuery({ type: 'expense', accountId: null }), null);
  assert.equal(buildMatchQuery({ type: '', accountId: 3 }), null);
});

test('sends only the filled-in fields', () => {
  const query = buildMatchQuery({
    type: 'expense',
    accountId: 3,
    dateIso: '',
    amount: Number.NaN,
    categoryId: null,
  });
  assert.equal(query, 'type=expense&account=3');
});

test('sends the day, the amount and the category when they are known', () => {
  const query = buildMatchQuery({
    type: 'income',
    accountId: 7,
    dateIso: '2026-04-09',
    amount: 1200.5,
    categoryId: 11,
  });
  assert.equal(
    query,
    'type=income&account=7&date=2026-04-09&amount=1200.50&category=11',
  );
});

test('drops a zero amount instead of narrowing with it', () => {
  const query = buildMatchQuery({
    type: 'expense',
    accountId: 3,
    dateIso: '2026-04-09',
    amount: 0,
  });
  assert.equal(query, 'type=expense&account=3&date=2026-04-09');
});

test('formats a proposed planned date for the picker', () => {
  const formatted = formatMatch({
    id: 5,
    name: 'Интернет',
    due_date: '09.04.2026',
    amount: 1200.5,
    currency: 'RUB',
    account_name: 'Основной',
    category_name: 'Связь',
  });
  assert.deepEqual(
    { ...formatted, amountLabel: formatted.amountLabel.replace(/\s/g, ' ') },
    {
      id: 5,
      name: 'Интернет',
      meta: '09.04.2026 · Связь · Основной',
      amountLabel: '1 200,50 RUB',
    },
  );
});

function deferredFetcher() {
  const pending = [];
  return {
    pending,
    fetchMatches: (query) =>
      new Promise((resolve) => {
        pending.push({ query, resolve });
      }),
    answer(index, matches) {
      pending[index].resolve(matches);
    },
  };
}

test('a slow earlier answer never overwrites a newer one', async () => {
  const fetcher = deferredFetcher();
  const requests = new PlannedMatchRequests(fetcher.fetchMatches);

  const first = requests.load('query=old');
  const second = requests.load('query=new');
  fetcher.answer(1, ['new-match']);
  fetcher.answer(0, ['old-match']);

  assert.deepEqual(await second, { stale: false, matches: ['new-match'] });
  assert.deepEqual(await first, { stale: true, matches: ['old-match'] });
});

test('a request dropped for incomplete criteria never lands', async () => {
  const fetcher = deferredFetcher();
  const requests = new PlannedMatchRequests(fetcher.fetchMatches);

  const pending = requests.load('query=old');
  const dropped = await requests.load(null);
  fetcher.answer(0, ['old-match']);

  assert.deepEqual(dropped, { stale: false, matches: [] });
  assert.deepEqual(await pending, { stale: true, matches: ['old-match'] });
});

test('an answer asked for a previous criteria is dropped', async () => {
  const fetcher = deferredFetcher();
  const requests = new PlannedMatchRequests(fetcher.fetchMatches);

  const pending = requests.load('account=1');
  requests.invalidate();
  fetcher.answer(0, ['match-of-account-1']);

  assert.deepEqual(await pending, {
    stale: true,
    matches: ['match-of-account-1'],
  });
});

test('the last answer of an otherwise valid request is kept', async () => {
  const fetcher = deferredFetcher();
  const requests = new PlannedMatchRequests(fetcher.fetchMatches);

  const pending = requests.load('query=only');
  fetcher.answer(0, ['only-match']);

  assert.deepEqual(await pending, {
    stale: false,
    matches: ['only-match'],
  });
});
