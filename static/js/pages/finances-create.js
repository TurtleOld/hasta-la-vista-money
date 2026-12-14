import { composerAmountMethods } from '../composer-amount.mjs';
import { parseDecimalInput } from '../decimal-input.js';
import {
  buildMatchQuery,
  formatMatch,
  PlannedMatchRequests,
} from '../planned-match.mjs';
import { transferReady, transferSideAllows } from '../transfer-accounts.mjs';

document.addEventListener('alpine:init', () => {
  function toIsoDateString(date) {
    const y = date.getFullYear();
    const m = String(date.getMonth() + 1).padStart(2, '0');
    const d = String(date.getDate()).padStart(2, '0');
    return `${y}-${m}-${d}`;
  }

  function toIsoDatetimeLocalString(date) {
    const isoDate = toIsoDateString(date);
    const h = String(date.getHours()).padStart(2, '0');
    const i = String(date.getMinutes()).padStart(2, '0');
    return `${isoDate}T${h}:${i}`;
  }

  function parseIsoDateString(value) {
    if (!value) return null;
    const match = value.match(/^(\d{4})-(\d{2})-(\d{2})$/);
    if (!match) return null;
    return {
      year: Number(match[1]),
      month: Number(match[2]),
      day: Number(match[3]),
    };
  }

  function getServerTodayIso() {
    const parsed = parseIsoDateString(window.SERVER_TODAY_ISO || '');
    if (parsed) {
      return window.SERVER_TODAY_ISO;
    }
    return toIsoDateString(new Date());
  }

  function toDateFromIso(isoValue) {
    const parsed = parseIsoDateString(isoValue);
    if (!parsed) return new Date();
    return new Date(parsed.year, parsed.month - 1, parsed.day);
  }

  function toDisplayDateString(date) {
    const d = String(date.getDate()).padStart(2, '0');
    const m = String(date.getMonth() + 1).padStart(2, '0');
    const y = date.getFullYear();
    return `${d}/${m}/${y}`;
  }

  function splitDatetimeLocal(value) {
    if (!value) return null;
    const match = value.match(
      /^(\d{4})-(\d{2})-(\d{2})T([01]\d|2[0-3]):([0-5]\d)$/,
    );
    if (!match) return null;
    return {
      year: Number(match[1]),
      month: Number(match[2]),
      day: Number(match[3]),
      hours: Number(match[4]),
      minutes: Number(match[5]),
      dateIso: `${match[1]}-${match[2]}-${match[3]}`,
      time: `${match[4]}:${match[5]}`,
    };
  }

  function parseDateParam(value) {
    if (!value) return null;
    const isoMatch = value.match(/^(\d{4})-(\d{2})-(\d{2})$/);
    if (isoMatch) return value;
    const slashMatch = value.match(/^(\d{2})\/(\d{2})\/(\d{4})$/);
    if (slashMatch) {
      return `${slashMatch[3]}-${slashMatch[2]}-${slashMatch[1]}`;
    }
    const dotMatch = value.match(/^(\d{2})\.(\d{2})\.(\d{4})$/);
    if (dotMatch) {
      return `${dotMatch[3]}-${dotMatch[2]}-${dotMatch[1]}`;
    }
    return null;
  }

  function parseTimeParam(value) {
    if (!value) return null;
    const match = value.match(/^([01]\d|2[0-3]):([0-5]\d)$/);
    return match ? `${match[1]}:${match[2]}` : null;
  }

  function formatDatetimeForDisplay(value) {
    const parsed = splitDatetimeLocal(value);
    if (!parsed) return '';
    return `${toDisplayDateString(new Date(parsed.year, parsed.month - 1, parsed.day))} · ${parsed.time}`;
  }

  Alpine.data('composerPage', () => ({
    type: 'expense',
    amount: '',
    categoryId: null,
    accountId: null,
    fromAccountId: null,
    toAccountId: null,
    selectedCategoryName: '',
    selectedAccountName: '',
    selectedAccountCurrency: '',
    selectedFromAccountName: '',
    fromAccountCurrency: '',
    selectedToAccountName: '',
    toAccountCurrency: '',
    accountOptions: [],
    transferLabel: '',
    categoryQuery: '',
    expenseCategoryOptions: [],
    incomeCategoryOptions: [],
    serverTodayIso: getServerTodayIso(),
    datetimeLocal: '',
    note: '',
    saveHintVisible: false,
    plannedMatches: [],
    plannedId: null,
    plannedUrl: '',
    plannedMatchRequests: null,

    ...composerAmountMethods,

    get isExpense() {
      return this.type === 'expense' ? true : null;
    },
    get isIncome() {
      return this.type === 'income' ? true : null;
    },
    get isTransfer() {
      return this.type === 'transfer' ? true : null;
    },
    get typeLabel() {
      if (this.type === 'transfer') return this.transferLabel;
      return this.type === 'income'
        ? window.LABEL_INCOME
        : window.LABEL_EXPENSE;
    },
    get amountSign() {
      if (this.type === 'transfer') return '';
      return this.type === 'income' ? '+' : '−';
    },
    get accountSectionLabel() {
      return this.type === 'income' ? window.LABEL_TO : window.LABEL_FROM;
    },
    get categoryIconPath() {
      if (this.type === 'transfer') return 'M4 8h14l-3-3M20 16H6l3 3';
      return this.type === 'income' ? 'M12 5v14M5 12h14' : 'M5 12h14';
    },

    get typeClass() {
      if (this.type === 'transfer') return 'cmp-type-c-transfer';
      return this.type === 'income'
        ? 'cmp-type-c-income'
        : 'cmp-type-c-expense';
    },
    get previewClass() {
      if (this.type === 'transfer') return 'cmp-prev-c-transfer';
      return this.type === 'income'
        ? 'cmp-prev-c-income'
        : 'cmp-prev-c-expense';
    },

    get selectedCategoryLabel() {
      return this.selectedCategoryName ? '· ' + this.selectedCategoryName : '';
    },

    get activeCategoryOptions() {
      return this.type === 'income'
        ? this.incomeCategoryOptions
        : this.expenseCategoryOptions;
    },
    get showCategorySearch() {
      return this.activeCategoryOptions.length > 8;
    },
    get normalizedCategoryQuery() {
      return this.categoryQuery.trim().toLowerCase();
    },
    get categoryFilterActive() {
      return this.normalizedCategoryQuery.length >= 3;
    },
    get categoryQueryTooShort() {
      const len = this.normalizedCategoryQuery.length;
      return len > 0 && len < 3;
    },
    get hasCategoryMatches() {
      return this.activeCategoryOptions.some((option) =>
        this.categoryMatches(option.name),
      );
    },
    categoryMatches(name) {
      if (!this.categoryFilterActive) return true;
      return (name || '').toLowerCase().includes(this.normalizedCategoryQuery);
    },
    clearCategoryQuery() {
      this.categoryQuery = '';
    },
    selectFirstCategoryMatch() {
      if (!this.categoryFilterActive) return;
      const match = this.activeCategoryOptions.find((option) =>
        this.categoryMatches(option.name),
      );
      if (match) {
        this.selectCategory(match.id, match.name);
      }
    },

    get dateIso() {
      const parsed = splitDatetimeLocal(this.datetimeLocal);
      return parsed ? parsed.dateIso : '';
    },
    get formattedDatetime() {
      const parsed = splitDatetimeLocal(this.datetimeLocal);
      if (!parsed) return '';
      try {
        return new Date(this.datetimeLocal).toLocaleString('ru-RU', {
          weekday: 'short',
          day: 'numeric',
          month: 'short',
          hour: '2-digit',
          minute: '2-digit',
        });
      } catch (_e) {
        return '';
      }
    },
    get isToday() {
      return this.dateIso === this.serverTodayIso ? true : null;
    },
    get isYesterday() {
      const y = toDateFromIso(this.serverTodayIso);
      y.setDate(y.getDate() - 1);
      return this.dateIso === toIsoDateString(y) ? true : null;
    },
    get isDayBeforeYesterday() {
      const dby = toDateFromIso(this.serverTodayIso);
      dby.setDate(dby.getDate() - 2);
      return this.dateIso === toIsoDateString(dby) ? true : null;
    },

    get previewReady() {
      if (this.type === 'transfer') {
        return !!(this.amount && this.fromAccountId && this.toAccountId);
      }
      return !!(this.amount && this.categoryId && this.accountId);
    },
    get previewCurrency() {
      return this.type === 'transfer'
        ? this.fromAccountCurrency
        : this.selectedAccountCurrency;
    },
    get previewTitle() {
      return this.type === 'transfer'
        ? this.transferLabel
        : this.selectedCategoryName;
    },
    get previewAccountLabel() {
      if (this.type === 'transfer') {
        return [this.selectedFromAccountName, this.selectedToAccountName]
          .filter(Boolean)
          .join(' → ');
      }
      return this.selectedAccountName;
    },
    get previewAmount() {
      const sign =
        this.type === 'transfer' ? '' : this.type === 'income' ? '+' : '−';
      return (
        sign +
        new Intl.NumberFormat('ru-RU', {
          minimumFractionDigits: 2,
          maximumFractionDigits: 2,
        }).format(parseDecimalInput(this.amount) || 0)
      );
    },
    get previewDate() {
      return formatDatetimeForDisplay(this.datetimeLocal);
    },
    get noteOrDash() {
      return this.note || '—';
    },

    get isValid() {
      const amount = parseDecimalInput(this.amount);
      const hasDate = !!splitDatetimeLocal(this.datetimeLocal);
      if (this.type === 'transfer') {
        return transferReady({
          amount,
          fromAccountId: this.fromAccountId,
          toAccountId: this.toAccountId,
          fromCurrency: this.fromAccountCurrency,
          toCurrency: this.toAccountCurrency,
          hasDate,
        });
      }
      return !!(amount > 0 && this.categoryId && this.accountId && hasDate);
    },

    get hasPlannedMatches() {
      return this.type === 'transfer' ? false : this.plannedMatches.length > 0;
    },
    get plannedValue() {
      return this.plannedId ? String(this.plannedId) : '';
    },

    setType(t) {
      this.type = t;
      this.categoryId = null;
      this.selectedCategoryName = '';
      this.categoryQuery = '';
      if (t === 'transfer') {
        this.plannedId = null;
        this.plannedMatches = [];
      }
    },
    selectCategory(id, name) {
      this.categoryId = id;
      this.selectedCategoryName = name;
      this.categoryQuery = '';
    },
    selectAccount(id) {
      const option = this.findAccountOption(id);
      this.accountId = id;
      this.selectedAccountName = option ? option.name : '';
      this.selectedAccountCurrency = option ? option.currency : '';
    },
    canBeTransferTarget(id, currency) {
      return transferSideAllows({
        otherAccountId: this.fromAccountId,
        otherCurrency: this.fromAccountCurrency,
        candidateId: id,
        candidateCurrency: currency,
      });
    },
    selectFromAccount(id) {
      const option = this.findAccountOption(id);
      this.fromAccountId = id;
      this.selectedFromAccountName = option ? option.name : '';
      this.fromAccountCurrency = option ? option.currency : '';
      if (
        this.toAccountId &&
        !this.canBeTransferTarget(this.toAccountId, this.toAccountCurrency)
      ) {
        this.clearToAccount();
      }
    },
    selectToAccount(id) {
      const option = this.findAccountOption(id);
      this.toAccountId = id;
      this.selectedToAccountName = option ? option.name : '';
      this.toAccountCurrency = option ? option.currency : '';
    },
    clearToAccount() {
      this.toAccountId = null;
      this.selectedToAccountName = '';
      this.toAccountCurrency = '';
    },
    togglePlanned(id) {
      this.plannedId = this.plannedId === id ? null : id;
    },

    plannedMatchQuery() {
      if (this.type === 'transfer') return null;
      return buildMatchQuery({
        type: this.type,
        accountId: this.accountId,
        dateIso: this.dateIso,
        amount: parseDecimalInput(this.amount),
        categoryId: this.categoryId,
      });
    },
    forgetPlannedChoice() {
      // Clear selection and invalidate in-flight requests before debounce to avoid stale matches.
      this.plannedId = null;
      this.plannedMatches = [];
      if (this.plannedMatchRequests) {
        this.plannedMatchRequests.invalidate();
      }
      this.schedulePlannedRefresh();
    },
    schedulePlannedRefresh() {
      clearTimeout(this._plannedRefreshTimer);
      this._plannedRefreshTimer = setTimeout(() => {
        this.refreshPlannedMatches();
      }, 400);
    },
    async refreshPlannedMatches() {
      const query = this.plannedMatchQuery();
      if (!query || !this.plannedMatchRequests) {
        this.plannedMatches = [];
        return;
      }
      const answer = await this.plannedMatchRequests.load(query);
      if (answer.stale) {
        return;
      }
      this.plannedMatches = answer.matches;
      if (
        this.plannedId &&
        !this.plannedMatches.some((match) => match.id === this.plannedId)
      ) {
        this.plannedId = null;
      }
    },
    async fetchPlannedMatches(query) {
      if (!this.plannedUrl) {
        return [];
      }
      try {
        const response = await fetch(`${this.plannedUrl}?${query}`, {
          headers: { Accept: 'application/json' },
        });
        if (!response.ok) {
          return [];
        }
        const data = await response.json();
        return (data && data.matches ? data.matches : []).map(formatMatch);
      } catch (_error) {
        return [];
      }
    },
    watchPlannedMatches() {
      this.$watch(
        () =>
          [
            this.type,
            this.accountId,
            this.dateIso,
            this.amount,
            this.categoryId,
          ].join('|'),
        () => this.forgetPlannedChoice(),
      );
    },
    setDateOffset(days) {
      const baseDate = toDateFromIso(this.serverTodayIso);
      const parsed = splitDatetimeLocal(this.datetimeLocal);
      const hours = parsed ? parsed.hours : new Date().getHours();
      const minutes = parsed ? parsed.minutes : new Date().getMinutes();
      baseDate.setDate(baseDate.getDate() + days);
      baseDate.setHours(hours, minutes, 0, 0);
      this.datetimeLocal = toIsoDatetimeLocalString(baseDate);
      this.syncFlatpickr();
    },
    submitForm(action) {
      if (!this.isValid) {
        this.flashSaveHint();
        return;
      }
      if (this.$refs.actionField) {
        this.$refs.actionField.value =
          action === 'save_and_add' ? 'save_and_add' : 'save';
      }
      this.$refs.composerForm.submit();
    },

    flashSaveHint() {
      this.saveHintVisible = true;
      clearTimeout(this._saveHintTimeout);
      this._saveHintTimeout = setTimeout(() => {
        this.saveHintVisible = false;
      }, 2400);
    },

    prefillFromQuery() {
      const params = new URLSearchParams(window.location.search);
      const type = params.get('type');
      if (type === 'income' || type === 'expense' || type === 'transfer') {
        this.type = type;
      }
      const amount = params.get('amount');
      if (amount && /^\d+(?:\.\d{1,2})?$/.test(amount)) {
        this.amount = amount;
      }
      const categoryId = params.get('category');
      if (categoryId) {
        const btn = document.querySelector(
          `.cat-chip[data-category-id="${categoryId}"][data-category-type="${this.type}"]`,
        );
        if (btn) {
          this.selectCategory(
            parseInt(categoryId, 10),
            btn.dataset.categoryName || '',
          );
        }
      }
      const accountId = params.get('account');
      if (accountId) {
        const account = this.findAccountOption(accountId);
        if (account) {
          this.selectAccount(account.id);
        }
      }
      const fromAccountId = params.get('from_account');
      if (fromAccountId) {
        const account = this.findAccountOption(fromAccountId);
        if (account) {
          this.selectFromAccount(account.id);
        }
      }
      const toAccountId = params.get('to_account');
      if (toAccountId) {
        const account = this.findAccountOption(toAccountId);
        if (account) {
          this.selectToAccount(account.id);
        }
      }
      const date = params.get('date');
      const time = params.get('time');
      if (date || time) {
        const parsedDate = parseDateParam(date);
        const parsedTime = parseTimeParam(time);
        if (parsedDate) {
          this.datetimeLocal = `${parsedDate}T${parsedTime || '00:00'}`;
        }
      }
      const datetime = params.get('datetime');
      if (datetime && splitDatetimeLocal(datetime)) {
        this.datetimeLocal = datetime;
      }
    },

    syncFlatpickr() {
      const input = this.$refs.datetimeInput;
      const parsed = splitDatetimeLocal(this.datetimeLocal);
      if (!input || !parsed || !input._flatpickr) {
        return;
      }
      input._flatpickr.setDate(this.datetimeLocal, false, 'Y-m-d\\TH:i');
    },

    collectCategoryOptions(type) {
      return Array.from(
        document.querySelectorAll(`.cat-chip[data-category-type="${type}"]`),
      ).map((btn) => ({
        id: parseInt(btn.dataset.categoryId, 10),
        name: btn.dataset.categoryName || '',
      }));
    },

    collectAccountOptions() {
      const seen = new Map();
      document.querySelectorAll('[data-account-id]').forEach((btn) => {
        const id = parseInt(btn.dataset.accountId, 10);
        if (Number.isNaN(id) || seen.has(id)) return;
        seen.set(id, {
          id,
          name: btn.dataset.accountName || '',
          currency: btn.dataset.accountCurrency || '',
        });
      });
      return Array.from(seen.values());
    },

    findAccountOption(value) {
      return this.accountOptions.find(
        (option) => String(option.id) === String(value),
      );
    },

    init() {
      const holder = document.querySelector('[data-recurring-matches-url]');
      this.plannedUrl = holder ? holder.dataset.recurringMatchesUrl || '' : '';
      const labelHolder = document.querySelector('[data-label-transfer]');
      this.transferLabel = labelHolder
        ? labelHolder.dataset.labelTransfer || ''
        : '';
      this.plannedMatchRequests = new PlannedMatchRequests((query) =>
        this.fetchPlannedMatches(query),
      );
      this.expenseCategoryOptions = this.collectCategoryOptions('expense');
      this.incomeCategoryOptions = this.collectCategoryOptions('income');
      this.accountOptions = this.collectAccountOptions();
      if (!this.datetimeLocal) {
        const now = new Date();
        const baseDate = toDateFromIso(this.serverTodayIso);
        baseDate.setHours(now.getHours(), now.getMinutes(), 0, 0);
        this.datetimeLocal = toIsoDatetimeLocalString(baseDate);
      }
      this.prefillFromQuery();
      this.watchPlannedMatches();
      this.$nextTick(() => {
        this.syncFlatpickr();
        this.refreshPlannedMatches();
      });
      window.addEventListener('keydown', (e) => {
        if ((e.metaKey || e.ctrlKey) && e.code === 'KeyS') {
          e.preventDefault();
          this.submitForm('save');
        }
        if (e.code === 'Escape') {
          window.location.href = window.FINANCES_URL;
        }
      });
    },
  }));
});
