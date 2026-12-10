import flatpickr from 'flatpickr';
import 'flatpickr/dist/flatpickr.min.css';
import { Russian } from 'flatpickr/dist/l10n/ru.js';

const FLATPICKR_SELECTOR = '[data-flatpickr]';

/* flatpickr defaults to English, so only a Russian page passes a locale.
   The key is left out entirely elsewhere: handing flatpickr an explicit
   `locale: undefined` makes it warn about an invalid locale on every
   non-Russian page. */
function localeOptions() {
  return (document.documentElement.lang || '').toLowerCase().startsWith('ru')
    ? { locale: Russian }
    : {};
}

function flatpickrInputs(root) {
  const inputs = Array.from(root.querySelectorAll(FLATPICKR_SELECTOR));
  if (root.matches?.(FLATPICKR_SELECTOR)) {
    inputs.push(root);
  }
  return inputs;
}

/* A modal dialog renders in the browser top layer, above anything the
   document itself draws, so a calendar appended to the body would sit
   underneath it and never receive a click. Appending it to the dialog
   instead does not help either: flatpickr then measures against the
   document and adds the page scroll, while the dialog is fixed, so on a
   scrolled page the calendar lands far below the field. Its own static mode
   is the one that fits: the field is wrapped in a relatively positioned
   wrapper inside the dialog, and the calendar opens right under it. */
function flatpickrStatic(element) {
  return element.closest('dialog') !== null;
}

function buildFlatpickrOptions(element) {
  const mode = element.dataset.flatpickrMode ?? 'date';
  const dialogStatic = flatpickrStatic(element);

  if (mode === 'datetime') {
    const now = new Date();
    return {
      ...localeOptions(),
      static: dialogStatic,
      enableTime: true,
      time_24hr: true,
      dateFormat: 'Y-m-d\\TH:i',
      altInput: true,
      altFormat: 'd.m.Y H:i',
      defaultHour: now.getHours(),
      defaultMinute: now.getMinutes(),
    };
  }

  if (mode === 'range') {
    const fromId = element.dataset.flatpickrFrom;
    const toId = element.dataset.flatpickrTo;
    const formEl = element.closest('form');

    const fromInput = fromId ? document.getElementById(fromId) : null;
    const toInput = toId ? document.getElementById(toId) : null;

    const fmt = (d) =>
      `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;

    const bothSet = fromInput?.value && toInput?.value;

    return {
      ...localeOptions(),
      static: dialogStatic,
      mode: 'range',
      dateFormat: 'Y-m-d',
      altInput: true,
      altFormat: 'd.m.Y',
      defaultDate: bothSet ? [fromInput.value, toInput.value] : undefined,
      onChange(selectedDates) {
        if (selectedDates.length === 2) {
          if (fromInput) fromInput.value = fmt(selectedDates[0]);
          if (toInput) toInput.value = fmt(selectedDates[1]);
          formEl?.submit();
        }
      },
      onClose(selectedDates) {
        if (selectedDates.length === 0) {
          if (fromInput) fromInput.value = '';
          if (toInput) toInput.value = '';
        }
      },
    };
  }

  return {
    ...localeOptions(),
    static: dialogStatic,
    dateFormat: 'Y-m-d',
    altInput: true,
    altFormat: 'd.m.Y',
    disableMobile: element.hasAttribute('data-flatpickr-disable-mobile'),
  };
}

function enableHourAutoAdvance(instance) {
  const hour = instance.hourElement;
  const minute = instance.minuteElement;
  if (!hour || !minute) return;

  hour.addEventListener('input', () => {
    const digits = hour.value.replace(/\D/g, '');
    // Первая цифра больше 2 (в 24-часовом формате) или 1 (в 12-часовом)
    // не может начинать двузначный час — переходить можно сразу.
    const maxFirstDigit = instance.config.time_24hr ? 2 : 1;
    if (
      digits.length >= 2 ||
      (digits.length === 1 && Number(digits) > maxFirstDigit)
    ) {
      minute.focus();
    }
  });
}

export function initializeFlatpickr(rootElement = document) {
  const root =
    rootElement instanceof Element || rootElement instanceof Document
      ? rootElement
      : document;

  root.querySelectorAll(FLATPICKR_SELECTOR).forEach((element) => {
    if (!(element instanceof HTMLInputElement)) {
      return;
    }

    if (element._flatpickr) {
      return;
    }

    try {
      const label = element.labels?.[0];
      const instance = flatpickr(element, buildFlatpickrOptions(element));
      if (
        label &&
        instance.altInput &&
        element.hasAttribute('data-flatpickr-disable-mobile')
      ) {
        instance.altInput.id = `${element.id}-display`;
        label.htmlFor = instance.altInput.id;
      }
      enableHourAutoAdvance(instance);
    } catch (error) {
      console.error('flatpickr-init: failed to initialize', element, error);
    }
  });
}

function initializeAutosubmit(rootElement = document) {
  const root =
    rootElement instanceof Element || rootElement instanceof Document
      ? rootElement
      : document;

  root.querySelectorAll('select[data-autosubmit]').forEach((select) => {
    if (select._autosubmit) return;
    select._autosubmit = true;
    select.addEventListener('change', () => select.closest('form')?.submit());
  });
}

document.addEventListener('DOMContentLoaded', () => {
  initializeFlatpickr();
  initializeAutosubmit();
});

const bodyElement = document.body;
if (bodyElement) {
  bodyElement.addEventListener('htmx:afterSwap', (event) => {
    const { target } = event;
    if (target instanceof Element) {
      initializeFlatpickr(target);
    }
  });

  /* A swapped-out input keeps its calendar and its document listeners alive,
     so drop the instance before htmx removes the node. */
  bodyElement.addEventListener('htmx:beforeCleanupElement', (event) => {
    const { elt } = event.detail ?? {};
    if (!(elt instanceof Element)) {
      return;
    }
    flatpickrInputs(elt).forEach((input) => input._flatpickr?.destroy());
  });

  /* A history restore swaps a cached page back in without this bundle
     running again, so the date inputs have to be re-initialised by hand. */
  bodyElement.addEventListener('htmx:historyRestore', () => {
    initializeFlatpickr();
  });
}
