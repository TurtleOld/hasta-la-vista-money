/**
 * Deposit money forms — scenario switch, destination visibility,
 * forecast autofill, and the net-amount preview.
 *
 * Two mutually exclusive scenarios share the same set of fields: "confirm
 * an expected forecast payout" (shows `forecast`, hides `reason`) and
 * "record an unscheduled payout" (shows `reason`, hides `forecast`). This
 * is purely a display convenience — the server-side clean() in
 * CapitalizeInterestForm remains the only source of truth for which
 * fields are required. Hidden fields are also disabled so a preselected
 * forecast or a stale date is never submitted, and disabling them here
 * can never make an invalid payload valid.
 *
 * Selecting a forecast only prefills `gross` and the operation date from
 * the option's data attributes; the user may overwrite them. The value
 * date is deliberately left empty so the server falls back to the
 * operation date. The net amount preview is display-only: the server
 * always computes `net = gross - withholding` itself.
 */
(function () {
  var INTERNAL_ACCOUNT_DESTINATION = 'internal_account';

  function initScenarioSwitch() {
    var form = document.querySelector('[data-cif-form]');
    if (!form) return;

    var forecastInput = form.querySelector('[name="forecast"]');
    var reasonInput = form.querySelector('[name="reason"]');
    var destinationSelect = form.querySelector('[name="destination"]');
    var destinationAccountInput = form.querySelector(
      '[name="destination_account"]',
    );
    var scenarioRadios = form.querySelectorAll('[data-cif-scenario-radio]');

    function section(input) {
      return input ? input.closest('.accounts-cmp-section') : null;
    }

    var forecastSection = section(forecastInput);
    var reasonSection = section(reasonInput);
    var destinationAccountSection = section(destinationAccountInput);

    function applyScenario(scenario) {
      if (forecastSection) {
        forecastSection.classList.toggle(
          'is-hidden-icon',
          scenario !== 'forecast',
        );
      }
      if (reasonSection) {
        reasonSection.classList.toggle('is-hidden-icon', scenario !== 'reason');
      }
      if (forecastInput) forecastInput.disabled = scenario !== 'forecast';
      if (reasonInput) reasonInput.disabled = scenario !== 'reason';
    }

    function applyDestinationVisibility() {
      if (!destinationSelect || !destinationAccountSection) return;
      destinationAccountSection.classList.toggle(
        'is-hidden-icon',
        destinationSelect.value !== INTERNAL_ACCOUNT_DESTINATION,
      );
    }

    applyScenario(form.getAttribute('data-cif-initial-scenario'));
    applyDestinationVisibility();

    scenarioRadios.forEach(function (radio) {
      radio.addEventListener('change', function () {
        if (radio.checked) applyScenario(radio.value);
      });
    });
    if (destinationSelect) {
      destinationSelect.addEventListener('change', applyDestinationVisibility);
    }
  }

  // Classic script: js/decimal-input.js is an ES module, so the shared rule is
  // mirrored here with the same separators and a two-decimal limit.
  var GROUPED_DECIMAL_PATTERN =
    /^[+-]?[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3})+(?:[.,][0-9]{0,2})?$/;
  var DECIMAL_INPUT_PATTERN =
    /^[+-]?(?:[0-9]+(?:[.,][0-9]{0,2})?|[.,][0-9]+)$/;

  function parseKopecks(input, emptyAsZero) {
    if (!input) return null;
    var raw = input.value.trim();
    if (raw === '') {
      var badInput = input.validity && input.validity.badInput;
      return emptyAsZero && !badInput ? 0n : null;
    }
    if (GROUPED_DECIMAL_PATTERN.test(raw)) {
      raw = raw.replace(/[ \u00a0\u202f]/g, '');
    }
    if (!DECIMAL_INPUT_PATTERN.test(raw)) return null;
    var parts = raw.replace(',', '.').split('.');
    var whole = parts[0] || '0';
    var frac = (parts[1] || '').padEnd(2, '0');
    return BigInt(whole) * 100n + BigInt(frac);
  }

  function formatKopecks(kopecks) {
    var negative = kopecks < 0n;
    var absolute = negative ? -kopecks : kopecks;
    var whole = absolute / 100n;
    var fraction = String(absolute % 100n).padStart(2, '0');
    return (negative ? '-' : '') + whole + ',' + fraction;
  }

  function initNetPreview(form) {
    var grossInput = form.querySelector('[name="gross"]');
    var withholdingInput = form.querySelector('[name="withholding"]');
    var preview = form.querySelector('[data-net-preview]');
    var previewValue = form.querySelector('[data-net-preview-value]');
    if (!grossInput || !preview || !previewValue) return;

    function recalculate() {
      var gross = parseKopecks(grossInput);
      var withholding = 0n;
      if (withholdingInput) {
        var parsedWithholding = parseKopecks(withholdingInput, true);
        if (parsedWithholding === null) {
          preview.hidden = true;
          return;
        }
        withholding = parsedWithholding;
      }
      if (gross === null) {
        preview.hidden = true;
        return;
      }
      var net = gross - withholding;
      if (net < 0n) {
        preview.hidden = true;
        return;
      }
      previewValue.textContent = formatKopecks(net);
      preview.hidden = false;
    }

    grossInput.addEventListener('input', recalculate);
    if (withholdingInput) {
      withholdingInput.addEventListener('input', recalculate);
    }
    recalculate();
  }

  function setDateValue(input, value) {
    if (!input || !value) return;
    if (input._flatpickr) {
      input._flatpickr.setDate(value, true);
      return;
    }
    input.value = value;
  }

  function initForecastAutofill(form) {
    var select = form.querySelector('[name="forecast"]');
    if (!select) return;
    var grossInput = form.querySelector('[name="gross"]');
    var postingInput = form.querySelector('[name="posting_on"]');

    select.addEventListener('change', function () {
      var option = select.options[select.selectedIndex];
      if (!option || !option.value) return;
      var amount = option.getAttribute('data-amount');
      var payoutOn = option.getAttribute('data-payout-on');
      if (grossInput && amount !== null) grossInput.value = amount;
      setDateValue(postingInput, payoutOn);
      if (grossInput) {
        grossInput.dispatchEvent(new Event('input', { bubbles: true }));
      }
    });
  }

  function initForecastQuickConfirm() {
    var form = document.querySelector('[data-cif-form]');
    if (!form) return;
    var select = form.querySelector('[name="forecast"]');
    if (!select) return;
    var grossInput = form.querySelector('[name="gross"]');
    var scenarioRadios = form.querySelectorAll('[data-cif-scenario-radio]');

    function activateForecastScenario() {
      scenarioRadios.forEach(function (radio) {
        if (radio.value !== 'forecast' || radio.checked) return;
        radio.checked = true;
        radio.dispatchEvent(new Event('change', { bubbles: true }));
      });
    }

    function openParentDetails(element) {
      var parentDetails = element.closest('details');
      while (parentDetails) {
        parentDetails.open = true;
        var parent = parentDetails.parentElement;
        parentDetails = parent ? parent.closest('details') : null;
      }
    }

    function applyForecast(forecastId) {
      if (!forecastId) return false;
      for (var i = 0; i < select.options.length; i += 1) {
        if (select.options[i].value !== String(forecastId)) continue;
        activateForecastScenario();
        openParentDetails(form);
        select.value = String(forecastId);
        select.dispatchEvent(new Event('change', { bubbles: true }));
        form.scrollIntoView({ behavior: 'smooth', block: 'start' });
        if (grossInput) grossInput.focus({ preventScroll: true });
        return true;
      }
      return false;
    }

    document
      .querySelectorAll('[data-forecast-confirm]')
      .forEach(function (button) {
        button.addEventListener('click', function (event) {
          var forecastId = button.getAttribute('data-forecast-id');
          if (applyForecast(forecastId)) event.preventDefault();
        });
      });

    if (form.getAttribute('data-cif-prefilled') === 'true') {
      applyForecast(select.value);
    }
  }

  function init() {
    initScenarioSwitch();
    document
      .querySelectorAll('[data-net-preview-form]')
      .forEach(initNetPreview);
    document
      .querySelectorAll('[data-forecast-autofill]')
      .forEach(initForecastAutofill);
    initForecastQuickConfirm();
  }

  document.addEventListener('DOMContentLoaded', init);
})();
