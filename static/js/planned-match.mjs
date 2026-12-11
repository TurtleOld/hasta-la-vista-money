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

/* Answers may arrive out of order, so an older one must never replace the
   list a newer one produced. */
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
