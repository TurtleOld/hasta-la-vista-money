/**
 * Deposit money forms — scenario switch, destination visibility,
 * forecast autofill, and the net-amount preview.
 *
 * Two mutually exclusive scenarios share the same set of fields: "confirm
 * an expected forecast payout" (shows `forecast`, hides `reason`) and
 * "record an unscheduled payout" (shows `reason`, hides `forecast`). This
 * is purely a display convenience — the server-side clean() in
 * CapitalizeInterestForm remains the only source of truth for which
 * fields are actually required, so hiding a field here never disables it.
 *
 * Selecting a forecast only prefills `gross` and the operation dates from
 * the option's data attributes; the user may overwrite them. The net
 * amount preview is display-only: the server always computes
 * `net = gross - withholding` itself.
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

  function parseAmount(input) {
    if (!input) return NaN;
    return parseFloat(input.value.replace(',', '.'));
  }

  function initNetPreview(form) {
    var grossInput = form.querySelector('[name="gross"]');
    var withholdingInput = form.querySelector('[name="withholding"]');
    var preview = form.querySelector('[data-net-preview]');
    var previewValue = form.querySelector('[data-net-preview-value]');
    if (!grossInput || !preview || !previewValue) return;

    function recalculate() {
      var gross = parseAmount(grossInput);
      var withholding = parseAmount(withholdingInput);
      if (isNaN(withholding)) withholding = 0;
      if (isNaN(gross)) {
        preview.hidden = true;
        return;
      }
      var net = Math.round((gross - withholding) * 100) / 100;
      previewValue.textContent = net.toFixed(2).replace('.', ',');
      preview.hidden = net < 0;
    }

    grossInput.addEventListener('input', recalculate);
    if (withholdingInput) {
      withholdingInput.addEventListener('input', recalculate);
    }
    recalculate();
  }

  function initForecastAutofill(form) {
    var select = form.querySelector('[name="forecast"]');
    if (!select) return;
    var grossInput = form.querySelector('[name="gross"]');
    var postingInput = form.querySelector('[name="posting_on"]');
    var valueInput = form.querySelector('[name="value_on"]');

    select.addEventListener('change', function () {
      var option = select.options[select.selectedIndex];
      if (!option || !option.value) return;
      var amount = option.getAttribute('data-amount');
      var payoutOn = option.getAttribute('data-payout-on');
      if (grossInput && amount !== null) grossInput.value = amount;
      if (postingInput && payoutOn) postingInput.value = payoutOn;
      if (valueInput && payoutOn) valueInput.value = payoutOn;
      if (grossInput) {
        grossInput.dispatchEvent(new Event('input', { bubbles: true }));
      }
    });
  }

  function init() {
    initScenarioSwitch();
    document
      .querySelectorAll('[data-net-preview-form]')
      .forEach(initNetPreview);
    document
      .querySelectorAll('[data-forecast-autofill]')
      .forEach(initForecastAutofill);
  }

  document.addEventListener('DOMContentLoaded', init);
})();
