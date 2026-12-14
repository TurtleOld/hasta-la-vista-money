export function transferSideAllows({
  otherAccountId = null,
  otherCurrency = '',
  candidateId = null,
  candidateCurrency = '',
} = {}) {
  if (candidateId === null || candidateId === undefined || candidateId === '') {
    return false;
  }
  if (
    otherAccountId !== null &&
    otherAccountId !== undefined &&
    otherAccountId !== '' &&
    String(otherAccountId) === String(candidateId)
  ) {
    return false;
  }
  if (
    otherCurrency &&
    candidateCurrency &&
    otherCurrency !== candidateCurrency
  ) {
    return false;
  }
  return true;
}

export function transferReady({
  amount,
  fromAccountId,
  toAccountId,
  fromCurrency,
  toCurrency,
  hasDate,
}) {
  return Boolean(
    amount > 0 &&
    fromAccountId &&
    toAccountId &&
    fromCurrency &&
    toCurrency &&
    fromCurrency === toCurrency &&
    String(fromAccountId) !== String(toAccountId) &&
    hasDate,
  );
}
