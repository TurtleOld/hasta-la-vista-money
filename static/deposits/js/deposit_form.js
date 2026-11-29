/**
 * Deposit creation form — inline "add personal bank" control and the
 * account-tracking switch.
 *
 * Lets the user create a personal bank without leaving the page, so the
 * contract terms already typed into the rest of the form are preserved.
 * The tracking switch only shows the account or the tracking date that
 * belongs to the selected way of recording the deposit; the server keeps
 * the final say about which field is required.
 */
(function () {
  function initOpeningMethod(root) {
    var radios = root.querySelectorAll('[name="opening_method"]');
    var groups = root.querySelectorAll('[data-deposit-opening-group]');
    if (!radios.length || !groups.length) return;

    function selectedValue() {
      for (var i = 0; i < radios.length; i += 1) {
        if (radios[i].checked) return radios[i].value;
      }
      return '';
    }

    function apply() {
      var value = selectedValue();
      groups.forEach(function (group) {
        var visible = group.getAttribute('data-deposit-opening-group') === value;
        group.classList.toggle('is-hidden-icon', !visible);
        group
          .querySelectorAll('input, select, textarea')
          .forEach(function (input) {
            input.disabled = !visible;
          });
      });
    }

    radios.forEach(function (radio) {
      radio.addEventListener('change', apply);
    });
    apply();
  }

  function init() {
    var depositForm = document.querySelector('[data-deposit-form]');
    if (depositForm) initOpeningMethod(depositForm);

    var root = document.querySelector('[data-qb-root]');
    if (!root) return;

    var csrfInput = depositForm
      ? depositForm.querySelector('input[name="csrfmiddlewaretoken"]')
      : null;
    var config = {
      quickBankUrl: depositForm
        ? depositForm.getAttribute('data-quick-bank-url') || ''
        : '',
      csrfToken: csrfInput ? csrfInput.value : '',
    };
    var section = root.closest('section');
    var select = section ? section.querySelector('select') : null;
    var toggleBtn = root.querySelector('[data-qb-toggle]');
    var form = root.querySelector('[data-qb-form]');
    var input = root.querySelector('[data-qb-name]');
    var saveBtn = root.querySelector('[data-qb-save]');
    var cancelBtn = root.querySelector('[data-qb-cancel]');
    var errorEl = root.querySelector('[data-qb-error]');
    var creating = false;

    if (!select || !form || !input || !saveBtn || !cancelBtn) return;

    function showError(message) {
      if (!errorEl) return;
      errorEl.textContent = message || '';
      errorEl.classList.toggle('is-hidden-icon', !message);
    }

    function showForm() {
      form.classList.remove('is-hidden-icon');
      input.value = '';
      showError('');
      input.focus();
    }

    function hideForm() {
      form.classList.add('is-hidden-icon');
      showError('');
    }

    function setBusy(busy) {
      creating = busy;
      saveBtn.disabled = busy;
    }

    async function save() {
      if (creating) return;
      var name = (input.value || '').trim();
      if (!name) {
        input.focus();
        return;
      }
      setBusy(true);
      showError('');

      var formData = new FormData();
      formData.append('name', name);

      try {
        var response = await fetch(config.quickBankUrl, {
          method: 'POST',
          headers: {
            'X-CSRFToken': config.csrfToken,
            'X-Requested-With': 'XMLHttpRequest',
          },
          body: formData,
          credentials: 'same-origin',
        });
        var data = await response.json();
        if (!response.ok || !data.ok) {
          showError(data.error || '');
          setBusy(false);
          return;
        }
        var exists = false;
        for (var i = 0; i < select.options.length; i += 1) {
          if (String(select.options[i].value) === String(data.id)) {
            exists = true;
            break;
          }
        }
        if (!exists) {
          var option = document.createElement('option');
          option.value = String(data.id);
          option.textContent = data.name;
          select.appendChild(option);
        }
        select.value = String(data.id);
        setBusy(false);
        hideForm();
      } catch (_err) {
        showError('');
        setBusy(false);
      }
    }

    toggleBtn.addEventListener('click', showForm);
    cancelBtn.addEventListener('click', hideForm);
    saveBtn.addEventListener('click', save);
    input.addEventListener('keydown', function (event) {
      if (event.key === 'Enter') {
        event.preventDefault();
        save();
      }
    });
  }

  document.addEventListener('DOMContentLoaded', init);
})();
