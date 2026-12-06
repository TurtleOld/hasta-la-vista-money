const GROUPED_DECIMAL_PATTERN =
    /^[+-]?\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d*)?$/;
const PLAIN_DECIMAL_PATTERN = /^[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)$/;
const SPACE_GROUPING_PATTERN = /[ \u00a0\u202f]/g;
const DECIMAL_LIMIT_KEYS = ['maxDigits', 'decimalPlaces', 'min', 'max'];

export function decimalLimits(dataset) {
    const limits = {};
    for (const key of DECIMAL_LIMIT_KEYS) {
        const raw = dataset?.[key];
        if (raw !== undefined && raw !== '') limits[key] = Number(raw);
    }
    return limits;
}

export function parseDecimalInput(value, limits = {}) {
    const trimmed = value.trim();
    const normalized = GROUPED_DECIMAL_PATTERN.test(trimmed)
        ? trimmed.replace(SPACE_GROUPING_PATTERN, '')
        : trimmed;
    if (!PLAIN_DECIMAL_PATTERN.test(normalized)) return NaN;

    const unsigned = normalized.replace(/^[+-]/, '');
    const [whole, fraction = ''] = unsigned.split(/[.,]/);
    if (
        limits.decimalPlaces !== undefined &&
        fraction.length > limits.decimalPlaces
    ) {
        return NaN;
    }
    const significantWhole = whole.replace(/^0+/, '');
    const totalDigits = Math.max(significantWhole.length + fraction.length, 1);
    if (limits.maxDigits !== undefined && totalDigits > limits.maxDigits) {
        return NaN;
    }

    const amount = Number(normalized.replace(',', '.'));
    if (!Number.isFinite(amount)) return NaN;
    if (limits.min !== undefined && amount < limits.min) return NaN;
    if (limits.max !== undefined && amount > limits.max) return NaN;
    return amount;
}
