// Planned dates the operation being typed may close.
//
// The composer asks the server which of the user's waiting planned dates
// fit what is already filled in, and offers them as an optional choice.
// Nothing is linked here: the chosen id travels with the form, and the
// server links it under a lock in the same transaction as the movement.

const MATCH_DATE_LENGTH = 10;

export function buildMatchQuery({
  type,
  accountId,
  dateIso,
  amount,
  categoryId,
}) {
  if (!type || !accountId) {
    return null;
  }
  const params = new URLSearchParams({
    type,
    account: String(accountId),
  });
  if (dateIso && dateIso.length === MATCH_DATE_LENGTH) {
    params.set('date', dateIso);
  }
  if (Number.isFinite(amount) && amount > 0) {
    params.set('amount', amount.toFixed(2));
  }
  if (categoryId) {
    params.set('category', String(categoryId));
  }
  return params.toString();
}

// A proposal list may be asked for repeatedly while the user types, and
// the answers need not arrive in order. Every request gets a sequence
// number, and an answer whose number is no longer the last one is dropped:
// a slow earlier answer can never overwrite the list a newer one produced.
export class PlannedMatchRequests {
  constructor(fetchMatches) {
    this.fetchMatches = fetchMatches;
    this.sequence = 0;
  }

  invalidate() {
    this.sequence += 1;
  }

  async load(query) {
    if (!query) {
      this.invalidate();
      return { stale: false, matches: [] };
    }
    const sequence = ++this.sequence;
    const matches = await this.fetchMatches(query);
    return { stale: sequence !== this.sequence, matches };
  }
}

function formatMoney(value) {
  return new Intl.NumberFormat('ru-RU', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(value);
}

export function formatMatch(match) {
  const parts = [match.due_date];
  if (match.category_name) {
    parts.push(match.category_name);
  }
  if (match.account_name) {
    parts.push(match.account_name);
  }
  return {
    id: match.id,
    name: match.name,
    meta: parts.join(' · '),
    amountLabel: `${formatMoney(match.amount)} ${match.currency}`,
  };
}
