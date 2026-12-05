import {
  firstVisible,
  isElementVisible,
  resolveTourElement,
} from './tour-element.mjs';
import { pickResumeStep, restartTour } from './tour-driver.mjs';
import { currentTourPage, isValidPage } from './tour-pages.mjs';

// Site Tour using driver.js
(function () {
  'use strict';

  window.SiteTour = window.SiteTour || {};

  // Check if user is authenticated (driver.js should only be available for
  // authenticated users)
  if (typeof window.userIsAuthenticated === 'undefined') {
    // User is not authenticated, don't load tour
    return;
  }

  const TEXTS_ELEMENT_ID = 'site-tour-texts';
  const CHECKBOX_ELEMENT_ID = 'siteTourDontShowCheckbox';
  const DISABLED_STORAGE_KEY = 'siteTourGloballyDisabled';
  const TOUR_START_DELAY_MS = 2500;
  // driver.js replaces the highlighted element's own ARIA wiring with its
  // dialog attributes, so the originals are kept to be put back.
  const ARIA_ATTRIBUTES = ['aria-haspopup', 'aria-expanded', 'aria-controls'];

  let texts = new Map();
  let driver = null;
  let tourSteps = [];
  let filterWasExpanded = false;
  let helpWasOpen = false;
  let lastShownIndex = 0;
  let skipHandle = null;
  const savedAria = new Map();

  // Wait for driver.js to be available (it should be loaded via CDN or bundler)
  function initTourWhenReady(retryCount = 0) {
    const driverConstructor = window.driver && window.driver.js;

    if (!driverConstructor) {
      if (retryCount < 50) {
        // Max 50 retries = 5 seconds
        setTimeout(() => initTourWhenReady(retryCount + 1), 100);
      }
      return;
    }

    // The tour copy is translated in the template; without it the popovers
    // would show keys instead of sentences.
    if (!loadTexts()) {
      console.warn('[SiteTour] Tour texts are missing, skipping the tour');
      return;
    }

    // The IIFE returns an object with a 'driver' property containing the
    // actual constructor
    const actualConstructor = driverConstructor.driver || driverConstructor;

    // Initialize driver instance
    try {
      driver = new actualConstructor({
        allowClose: true,
        nextBtnText: text('button-next'),
        prevBtnText: text('button-previous'),
        doneBtnText: text('button-done'),
        progressText: text('progress'),
        showProgress: true,
        overlayOpacity: 0.75,
        stagePadding: 10,
        onPopoverRender: renderPopover,
        onDestroyed: restoreAllAria,
      });
    } catch (error) {
      console.error('[SiteTour] Error creating driver instance:', error);
      return;
    }

    const pageTours = buildPageTours();

    // Get current page
    const currentPage = currentTourPage(window.location.pathname);

    // Validate page name to prevent generic object injection attacks
    // Use only if it's in our whitelist (VALID_PAGES)
    const validatedPage = isValidPage(currentPage) ? currentPage : 'unknown';

    // Get tour steps for current page (safely access with validated key)
    tourSteps =
      validatedPage !== 'unknown' && pageTours[validatedPage]
        ? pageTours[validatedPage]
        : [];

    // Start the tour
    function startTour() {
      try {
        if (isTourGloballyDisabled() || tourSteps.length === 0) {
          return false;
        }

        // A step whose target is hidden on this screen (a desktop menu on a
        // phone, an empty table, a closed section) has nothing to point at.
        const visibleSteps = tourSteps.filter((step) =>
          isElementVisible(resolveTourElement(step.element)),
        );

        if (visibleSteps.length === 0) {
          return false;
        }

        restartTour(driver, visibleSteps);
        return true;
      } catch (error) {
        console.error('[SiteTour] Error starting tour:', error);
        return false;
      }
    }

    // Initialize tour - show on every page load (unless globally disabled)
    function initTour() {
      if (isTourGloballyDisabled()) {
        return;
      }

      // Show tour after content is loaded
      setTimeout(() => {
        startTour();
      }, TOUR_START_DELAY_MS);
    }

    // Export functions for manual triggering
    window.SiteTour = {
      start: startTour,
      restart: () => startTour(),
      enableTour: () => {
        enableTourGlobally();
        return startTour();
      },
      disableTour: disableTourGlobally,
      restartAll: () => {
        enableTourGlobally();
        return startTour();
      },
      driver,
      currentPage: validatedPage,
    };

    // Initialize on page load
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', initTour);
    } else {
      // DOM is already loaded
      initTour();
    }
  }

  // ── Tour copy ──────────────────────────────────────────────────────────
  function loadTexts() {
    const source = document.getElementById(TEXTS_ELEMENT_ID);
    texts = new Map();
    if (!source) {
      return false;
    }
    source.querySelectorAll('[data-tour]').forEach((node) => {
      texts.set(node.dataset.tour, node.innerHTML.trim());
    });
    return texts.size > 0;
  }

  function text(key) {
    return texts.get(key) || '';
  }

  // Build a step whose copy comes from the translated texts. Every step also
  // remembers the ARIA wiring driver.js is about to overwrite and re-checks
  // that its target is still on screen, because a media query change or an
  // HTMX swap can move it away between steps.
  function tourStep({ element, title, description, side, align, hooks = {} }) {
    const { onHighlightStarted, ...rest } = hooks;
    return {
      element,
      popover: {
        title: text(title),
        description: text(description),
        side: side || 'bottom',
        align: align || 'start',
      },
      ...rest,
      onHighlightStarted: (highlighted, step, options) => {
        rememberAria(highlighted);
        const index = driver.getActiveIndex();
        if (!highlighted || !isElementVisible(highlighted)) {
          skipUnavailableStep(index, index < lastShownIndex ? -1 : 1);
          return;
        }
        lastShownIndex = index;
        if (onHighlightStarted) {
          onHighlightStarted(highlighted, step, options);
        }
      },
    };
  }

  function isStepAvailable(step) {
    return isElementVisible(resolveTourElement(step.element));
  }

  // driver.js is still finishing the transition that reached the unavailable
  // step, so the tour is rebuilt once that transition is over.
  function skipUnavailableStep(index, direction) {
    if (skipHandle !== null) {
      return;
    }
    skipHandle = window.setTimeout(() => {
      skipHandle = null;
      if (!driver || !driver.isActive()) {
        return;
      }
      const resume = pickResumeStep(
        driver.getConfig().steps || [],
        index,
        direction,
        isStepAvailable,
      );
      if (!resume) {
        driver.destroy();
        return;
      }
      restartTour(driver, resume.steps, resume.index);
    }, 0);
  }

  function buildPageTours() {
    return {
      finance_account: [
        ...navbarSteps(),
        tourStep({
          element: '.accounts-hero',
          title: 'balance-title',
          description: 'balance-description',
        }),
        tourStep({
          element: '#detailed-statistics',
          title: 'statistics-link-title',
          description: 'statistics-link-description',
        }),
        tourStep({
          element: '#finance-account-create',
          title: 'account-create-title',
          description: 'account-create-description',
        }),
        tourStep({
          element: '#transfer-money-between-accounts',
          title: 'transfer-title',
          description: 'transfer-description',
        }),
        tourStep({
          element: '#group-accounts',
          title: 'groups-title',
          description: 'groups-description',
        }),
        tourStep({
          element: '#balance-trend-widget',
          title: 'trend-title',
          description: 'trend-description',
        }),
      ],

      finances: [
        tourStep({
          element: '.finances-summary',
          title: 'operations-summary-title',
          description: 'operations-summary-description',
        }),
        tourStep({
          element: '.finances-segment',
          title: 'operations-types-title',
          description: 'operations-types-description',
        }),
        tourStep({
          element: '#finances-search',
          title: 'operations-search-title',
          description: 'operations-search-description',
        }),
        tourStep({
          element: '.finances-toolbar-filters',
          title: 'operations-filters-title',
          description: 'operations-filters-description',
        }),
        tourStep({
          element: '#finances-create',
          title: 'operations-create-title',
          description: 'operations-create-description',
        }),
      ],

      receipts: [
        tourStep({
          element: '#filterToggle',
          title: 'receipts-filter-title',
          description: 'receipts-filter-description',
          hooks: {
            onHighlightStarted: openReceiptFilter,
            onDeselected: restoreReceiptFilter,
          },
        }),
        tourStep({
          element: () =>
            firstVisible('.receipts-actions a[href*="/receipts/analytics/"]'),
          title: 'receipts-analytics-title',
          description: 'receipts-analytics-description',
        }),
        /* The mobile header keeps analytics and the seller link behind its
           own "more" menu, so a phone gets that entry point instead. */
        tourStep({
          element: () => firstVisible('.receipts-menu summary'),
          title: 'receipts-more-title',
          description: 'receipts-more-description',
          align: 'end',
        }),
        tourStep({
          element: () => firstVisible('a[href*="/receipts/create_seller/"]'),
          title: 'receipts-seller-title',
          description: 'receipts-seller-description',
        }),
        tourStep({
          element: () => firstVisible('a[href*="/receipts/create/"]'),
          title: 'receipts-create-title',
          description: 'receipts-create-description',
        }),
        tourStep({
          element: () =>
            firstVisible(
              'a[href*="/receipts/upload/"]:not([href*="mode=scan"])',
            ),
          title: 'receipts-image-title',
          description: 'receipts-image-description',
        }),
        tourStep({
          element: () => firstVisible('.receipts-scan-action'),
          title: 'receipts-scan-title',
          description: 'receipts-scan-description',
        }),
        tourStep({
          element: '.receipts-group-chips',
          title: 'receipts-groups-title',
          description: 'receipts-groups-description',
        }),
      ],

      budget: [
        tourStep({
          element: '.budget-scope',
          title: 'budget-scope-title',
          description: 'budget-scope-description',
        }),
        tourStep({
          element: '#budget-expense-table-btn',
          title: 'budget-expense-table-title',
          description: 'budget-expense-table-description',
        }),
        tourStep({
          element: '#budget-income-table-btn',
          title: 'budget-income-table-title',
          description: 'budget-income-table-description',
        }),
        tourStep({
          element: '#budget-reports-btn',
          title: 'budget-statistics-title',
          description: 'budget-statistics-description',
        }),
        tourStep({
          element: '#budget-add-months-btn',
          title: 'budget-months-title',
          description: 'budget-months-description',
        }),
      ],

      /* The matrices live on their own pages, so each one gets a tour of its
         own instead of an unreachable step inside the overview. */
      budget_expense: [
        tourStep({
          element: '#expense-budget-table',
          title: 'budget-matrix-expense-title',
          description: 'budget-matrix-expense-description',
          side: 'top',
        }),
      ],

      budget_income: [
        tourStep({
          element: '#income-budget-table',
          title: 'budget-matrix-income-title',
          description: 'budget-matrix-income-description',
          side: 'top',
        }),
      ],

      loan: [
        tourStep({
          element: () => firstVisible('a[href*="/loan/create"]'),
          title: 'loan-create-title',
          description: 'loan-create-description',
        }),
        tourStep({
          element: () => firstVisible('details.group'),
          title: 'loan-help-title',
          description: 'loan-help-description',
          hooks: {
            onHighlightStarted: openLoanHelp,
            onDeselected: restoreLoanHelp,
          },
        }),
        tourStep({
          element: () => firstVisible('#loan-results .loan-grid'),
          title: 'loan-list-title',
          description: 'loan-list-description',
          side: 'top',
        }),
      ],

      profile: [
        tourStep({
          element: '.profile-hero-card',
          title: 'profile-hero-title',
          description: 'profile-hero-description',
        }),
        tourStep({
          element: '#personal-tab',
          title: 'profile-personal-title',
          description: 'profile-personal-description',
        }),
        tourStep({
          element: '#settings-tab',
          title: 'profile-settings-title',
          description: 'profile-settings-description',
          align: 'end',
        }),
      ],
    };
  }

  // Common navbar steps. The desktop menu is hidden behind `hidden lg:flex`
  // and the menu toggle is hidden on large screens, so one list serves both
  // and the visibility filter keeps the steps each screen can point at.
  function navbarSteps() {
    return [
      tourStep({
        element: '#navbar',
        title: 'nav-title',
        description: 'nav-description',
      }),
      tourStep({
        element: '#mobileMenuToggle',
        title: 'nav-menu-title',
        description: 'nav-menu-description',
      }),
      tourStep({
        element: '#account-list',
        title: 'logo-title',
        description: 'logo-description',
      }),
      tourStep({
        element: '#receipts',
        title: 'nav-receipts-title',
        description: 'nav-receipts-description',
      }),
      tourStep({
        element: '#finances',
        title: 'nav-finances-title',
        description: 'nav-finances-description',
      }),
      tourStep({
        element: '#budget',
        title: 'nav-budget-title',
        description: 'nav-budget-description',
      }),
      tourStep({
        element: '#loans',
        title: 'nav-loans-title',
        description: 'nav-loans-description',
      }),
      tourStep({
        element: '#statistics',
        title: 'nav-statistics-title',
        description: 'nav-statistics-description',
      }),
      tourStep({
        element: '#user-menu',
        title: 'nav-user-menu-title',
        description: 'nav-user-menu-description',
      }),
    ];
  }

  // ── Popover content ────────────────────────────────────────────────────
  function renderPopover(popover, { config, state }) {
    // driver.js strips the previous target's ARIA wiring right after this
    // render, so this is the point where it can be put back.
    restoreAria(state.previousElement);

    const steps = config.steps || [];
    if (state.activeIndex !== steps.length - 1) {
      return;
    }

    // The popover is rebuilt for every step, but a manual restart renders the
    // last step again: never mount a second checkbox.
    if (popover.description.querySelector(`#${CHECKBOX_ELEMENT_ID}`)) {
      return;
    }

    popover.description.append(createDontShowCheckbox());
  }

  function createDontShowCheckbox() {
    const wrapper = document.createElement('div');
    wrapper.className = 'site-tour-dont-show';

    const label = document.createElement('label');
    label.className = 'site-tour-dont-show-label';

    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.id = CHECKBOX_ELEMENT_ID;
    checkbox.className = 'site-tour-dont-show-input';
    checkbox.addEventListener('change', () => {
      if (checkbox.checked) {
        disableTourGlobally();
      } else {
        enableTourGlobally();
      }
    });

    const caption = document.createElement('span');
    caption.textContent = text('dont-show');

    label.append(checkbox, caption);
    wrapper.append(label);
    return wrapper;
  }

  // ── Saved ARIA wiring ──────────────────────────────────────────────────
  function rememberAria(element) {
    if (!element || typeof element.getAttribute !== 'function') {
      return;
    }
    if (savedAria.has(element)) {
      return;
    }
    const saved = {};
    ARIA_ATTRIBUTES.forEach((name) => {
      saved[name] = element.getAttribute(name);
    });
    savedAria.set(element, saved);
  }

  function restoreAria(element) {
    const saved = element ? savedAria.get(element) : undefined;
    if (!saved) {
      return;
    }
    ARIA_ATTRIBUTES.forEach((name) => {
      if (saved[name] === null) {
        element.removeAttribute(name);
      } else {
        element.setAttribute(name, saved[name]);
      }
    });
  }

  function restoreAllAria() {
    Array.from(savedAria.keys()).forEach(restoreAria);
    savedAria.clear();
  }

  // ── Elements the tour opens ────────────────────────────────────────────
  function openReceiptFilter() {
    const collapse = document.getElementById('filterCollapse');
    const toggle = document.getElementById('filterToggle');
    if (!collapse || !toggle) {
      return;
    }
    filterWasExpanded = toggle.getAttribute('aria-expanded') === 'true';
    collapse.classList.remove('hidden');
    toggle.setAttribute('aria-expanded', 'true');
  }

  function restoreReceiptFilter() {
    const collapse = document.getElementById('filterCollapse');
    const toggle = document.getElementById('filterToggle');
    if (!collapse || !toggle) {
      return;
    }
    // The filter is collapsed by default; leave it that way unless the
    // visitor had opened it before the tour reached this step.
    collapse.classList.toggle('hidden', !filterWasExpanded);
    toggle.setAttribute('aria-expanded', filterWasExpanded ? 'true' : 'false');
  }

  function openLoanHelp() {
    const help = document.querySelector('details.group');
    if (!help) {
      return;
    }
    helpWasOpen = help.open;
    help.open = true;
  }

  function restoreLoanHelp() {
    const help = document.querySelector('details.group');
    if (!help) {
      return;
    }
    help.open = helpWasOpen;
  }

  // ── Global switch ──────────────────────────────────────────────────────
  function isTourGloballyDisabled() {
    try {
      return !!localStorage.getItem(DISABLED_STORAGE_KEY);
    } catch (error) {
      console.warn('[SiteTour] localStorage not available:', error);
      return false;
    }
  }

  function disableTourGlobally() {
    try {
      localStorage.setItem(DISABLED_STORAGE_KEY, 'true');
    } catch (error) {
      console.warn('[SiteTour] Could not save to localStorage:', error);
    }
  }

  function enableTourGlobally() {
    try {
      localStorage.removeItem(DISABLED_STORAGE_KEY);
    } catch (error) {
      console.warn('[SiteTour] Could not access localStorage:', error);
    }
  }

  // Start initialization when DOM is ready
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => initTourWhenReady(0));
  } else {
    initTourWhenReady(0);
  }
})();
