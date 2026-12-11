/* IBKR Options Analyzer dashboard — Top-Right Settings Gearbox drawer, accessibility & live preference sync. */

import {
  DEFAULT_PANEL_VISIBILITY,
  DEFAULT_WORKSPACE_MODE,
  STRATEGY_AUTO_POPULATE_KEY,
  bootstrap,
  cloneDefaultPanelVisibility,
  dom,
  state,
} from "./state.js";
import {
  DEFAULT_LIVE_INTERVAL_SEC,
  LEGACY_PREF_KEYS,
  UI_SETTINGS_KEY,
  defaultUiSettings,
  loadUiSettings,
  normalizeLiveStreamInterval,
  removePref,
  saveUiSettings,
  updateUiSettings,
} from "./settings_store.js";
import {
  currentTheme,
  showBanner,
  syncPullScopeSummary,
  syncStrategyAutoPopulateUI,
  themeVars,
  updateThemeToggleLabel,
  writePref,
  writeTickerPullPrefs,
} from "./helpers.js";
import {
  applyPanelVisibility,
  applyWorkspaceMode,
  isPanelVisible,
  renderAllCharts,
  syncWorkspaceTabsUI,
} from "./panels.js";
import { renderWallsChart, restoreWallsPreferences } from "./charts.js";
import { resetAllGridLayouts } from "./grid_layout.js";
import {
  clearLedgerSplitPref,
  loadLedger,
  renderLedgerChart,
  saveLedgerPreferences,
  syncLedgerControlStates,
} from "./ledger.js";
import { clearBacktestSplitPref } from "./backtest_tables.js";
import {
  applyBacktestDefaultsFromSettings,
  rerenderBacktestChartOnTheme,
} from "./backtest.js";
import { loadChain } from "./network.js";

var lastFocusedBeforeOpen = null;

function byId(id) {
  return typeof document !== "undefined" ? document.getElementById(id) : null;
}

function getFocusableInDrawer(drawer) {
  if (!drawer || !drawer.querySelectorAll) return [];
  var nodes = drawer.querySelectorAll(
    'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'
  );
  var visible = [];
  for (var i = 0; i < nodes.length; i++) {
    var el = nodes[i];
    if (!el.hidden) visible.push(el);
  }
  return visible;
}

export function setSettingsDrawerOpen(open) {
  var drawer = dom.settingsDrawer || byId("settings-drawer");
  var backdrop = dom.settingsBackdrop || byId("settings-backdrop");
  var gearBtn = dom.settingsGearBtn || byId("settings-gear-btn");
  if (!drawer) return;

  var show = Boolean(open);
  drawer.hidden = !show;
  drawer.inert = !show;
  if (backdrop) backdrop.hidden = !show;
  if (gearBtn) gearBtn.setAttribute("aria-expanded", show ? "true" : "false");

  if (show) {
    lastFocusedBeforeOpen =
      typeof document !== "undefined" ? document.activeElement : null;
    syncSettingsDrawerFromState();
    var closeBtn = dom.settingsCloseBtn || byId("settings-close-btn");
    if (closeBtn && typeof closeBtn.focus === "function") {
      closeBtn.focus();
    }
  } else if (
    lastFocusedBeforeOpen &&
    typeof lastFocusedBeforeOpen.focus === "function"
  ) {
    lastFocusedBeforeOpen.focus();
    lastFocusedBeforeOpen = null;
  } else if (gearBtn && typeof gearBtn.focus === "function") {
    gearBtn.focus();
  }
}

export function applyThemeChoice(nextTheme) {
  var theme = nextTheme === "terminal" ? "terminal" : "print";
  if (typeof document !== "undefined" && document.documentElement) {
    document.documentElement.setAttribute("data-theme", theme);
  }
  writePref("ibkr_options_theme", theme);
  updateUiSettings({ theme: theme });
  if (typeof document !== "undefined" && typeof CustomEvent === "function") {
    document.dispatchEvent(new CustomEvent("ibkr:theme-changed", { detail: { theme: theme } }));
  }
  updateThemeToggleLabel();
  syncAppearanceButtons(theme);
  if (state.chainData) {
    renderAllCharts(state.chainData);
  }
  if (state.ledgerData && state.ledgerData.report && isPanelVisible("trade_ledger")) {
    renderLedgerChart(state.ledgerData.report, themeVars());
  }
  rerenderBacktestChartOnTheme();
}

function syncAppearanceButtons(themeOverride) {
  var activeTheme = themeOverride || currentTheme();
  var btns = document.querySelectorAll("[data-setting-theme]");
  for (var i = 0; i < btns.length; i++) {
    var btn = btns[i];
    var match = btn.getAttribute("data-setting-theme") === activeTheme;
    btn.classList.toggle("is-active", match);
    btn.setAttribute("aria-pressed", match ? "true" : "false");
  }
}

function syncSettingsDrawerFromState() {
  var prefs = loadUiSettings();

  var kpiCb = byId("setting-show-kpi-strip");
  if (kpiCb) kpiCb.checked = Boolean(state.showKpiStrip);

  var allTabCb = byId("setting-show-all-tab");
  if (allTabCb) allTabCb.checked = Boolean(state.showAllTab);

  var panelChecks = document.querySelectorAll("[data-setting-panel]");
  for (var i = 0; i < panelChecks.length; i++) {
    var cb = panelChecks[i];
    var pid = cb.getAttribute("data-setting-panel");
    if (!pid) continue;
    cb.checked = Boolean(state.panelVisibility && state.panelVisibility[pid]);
  }

  syncAppearanceButtons();

  var rangeEl = byId("setting-range-pct");
  if (rangeEl && dom.rangeSelect) rangeEl.value = dom.rangeSelect.value;

  var stepEl = byId("setting-strike-step");
  if (stepEl && dom.stepSelect) stepEl.value = dom.stepSelect.value;

  var dteEl = byId("setting-default-dte");
  if (dteEl && dom.dteMaxSelect) dteEl.value = dom.dteMaxSelect.value;

  var shortDteEl = byId("setting-include-short-dte");
  if (shortDteEl && dom.includeShortDteToggle) {
    shortDteEl.checked = Boolean(dom.includeShortDteToggle.checked);
  }

  var stratAutoEl = byId("setting-strategy-auto-populate");
  if (stratAutoEl) {
    stratAutoEl.checked = dom.strategyAutoPopulate
      ? Boolean(dom.strategyAutoPopulate.checked)
      : Boolean(prefs.strategyAutoPopulate);
  }

  var corAutoEl = byId("setting-corridor-auto-reprice");
  if (corAutoEl) {
    corAutoEl.checked = dom.corridorAutoReprice
      ? Boolean(dom.corridorAutoReprice.checked)
      : Boolean(prefs.corridorAutoReprice);
  }

  var corWinEl = byId("setting-corridor-window");
  if (corWinEl && dom.corridorWindowSelect) {
    corWinEl.value = dom.corridorWindowSelect.value;
  }

  var wallsViewEl = byId("setting-walls-view");
  if (wallsViewEl && dom.wallsViewSelect) {
    wallsViewEl.value = dom.wallsViewSelect.value;
  }

  var wallsAnomEl = byId("setting-walls-show-anomalies");
  if (wallsAnomEl && dom.wallsShowAnomalies) {
    wallsAnomEl.checked = Boolean(dom.wallsShowAnomalies.checked);
  }

  var ledgerSyncEl = byId("setting-ledger-sync-mode");
  if (ledgerSyncEl) {
    ledgerSyncEl.value = state.ledgerSyncMode || "auto";
  }

  var ledgerGainEl = byId("setting-ledger-stock-gain");
  if (ledgerGainEl) {
    ledgerGainEl.checked = Boolean(state.ledgerIncludeStockGain);
  }

  var btDefs = prefs.backtestDefaults || {};
  var btCapEl = byId("setting-bt-capital");
  if (btCapEl && btDefs.initialCapital !== undefined) {
    btCapEl.value = String(btDefs.initialCapital);
  }
  var btCommEl = byId("setting-bt-commission");
  if (btCommEl && btDefs.commission !== undefined) {
    btCommEl.value = String(btDefs.commission);
  }
  var btBasisEl = byId("setting-bt-price-basis");
  if (btBasisEl && btDefs.priceBasis) {
    btBasisEl.value = btDefs.priceBasis;
  }
  var btCloseEl = byId("setting-bt-close-mode");
  if (btCloseEl && btDefs.closeMode) {
    btCloseEl.value = btDefs.closeMode;
  }

  var aiLangEl = byId("setting-ai-prompt-lang");
  if (aiLangEl) {
    aiLangEl.value = String(state.aiPromptLanguage || "en") === "pl" ? "pl" : "en";
  }

  var liveIntEl = byId("setting-live-interval");
  if (liveIntEl) {
    liveIntEl.value = String(normalizeLiveStreamInterval(state.liveStreamIntervalSec));
  }
}

function resetAllUiPreferences() {
  removePref(UI_SETTINGS_KEY);
  for (var i = 0; i < LEGACY_PREF_KEYS.length; i++) {
    removePref(LEGACY_PREF_KEYS[i]);
  }
  var defs = defaultUiSettings();
  saveUiSettings(defs);

  state.showKpiStrip = false;
  state.showAllTab = false;
  state.aiPromptLanguage = "en";
  state.liveStreamIntervalSec = DEFAULT_LIVE_INTERVAL_SEC;
  state.ledgerSyncMode = "auto";
  state.ledgerIncludeStockGain = false;

  if (dom.rangeSelect && bootstrap.defaultRangePct !== undefined) {
    dom.rangeSelect.value = String(bootstrap.defaultRangePct);
  }
  if (dom.stepSelect) {
    dom.stepSelect.value =
      bootstrap.defaultStrikeStep === null || bootstrap.defaultStrikeStep === undefined
        ? "auto"
        : String(bootstrap.defaultStrikeStep);
  }
  if (dom.dteMaxSelect) dom.dteMaxSelect.value = "120";
  if (dom.includeShortDteToggle) {
    dom.includeShortDteToggle.checked = bootstrap.includeShortDteForBacktest !== false;
  }
  syncPullScopeSummary();

  if (dom.strategyAutoPopulate) dom.strategyAutoPopulate.checked = true;
  syncStrategyAutoPopulateUI();
  if (dom.corridorAutoReprice) dom.corridorAutoReprice.checked = false;
  if (dom.corridorWindowSelect) {
    dom.corridorWindowSelect.value = "10";
    dom.corridorWindowSelect.dispatchEvent(new Event("change"));
  }
  if (dom.wallsViewSelect) dom.wallsViewSelect.value = "ladder";
  if (dom.wallsShowAnomalies) dom.wallsShowAnomalies.checked = true;
  restoreWallsPreferences();

  resetAllGridLayouts();
  clearLedgerSplitPref();
  clearBacktestSplitPref();
  applyBacktestDefaultsFromSettings(defs.backtestDefaults);
  syncLedgerControlStates(state.ledgerData ? state.ledgerData.report : null);

  applyThemeChoice(bootstrap.defaultTheme || "print");
  applyPanelVisibility(cloneDefaultPanelVisibility(), {
    clearOverrides: true,
    skipRender: true,
  });
  applyWorkspaceMode(DEFAULT_WORKSPACE_MODE, { persist: true });
  syncSettingsDrawerFromState();
  if (typeof document !== "undefined" && typeof document.dispatchEvent === "function") {
    document.dispatchEvent(
      new CustomEvent("ibkr:live-interval-changed", {
        detail: { intervalSec: state.liveStreamIntervalSec },
      })
    );
  }
  if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
    window.dispatchEvent(new CustomEvent("ibkr:ai-lang-changed"));
  }
  showBanner("info", "Dashboard settings and panel layouts restored to defaults.");
}

function bindPullSettingControl(settingId, targetEl, options) {
  var settingEl = byId(settingId);
  if (!settingEl || !targetEl) return;
  var opts = options || {};
  var isCheckbox = settingEl.type === "checkbox";
  settingEl.addEventListener("change", function () {
    if (isCheckbox) {
      targetEl.checked = Boolean(settingEl.checked);
    } else {
      targetEl.value = settingEl.value;
    }
    targetEl.dispatchEvent(new Event("change"));
    if (opts.onSync) opts.onSync();
  });
  targetEl.addEventListener("change", function () {
    if (isCheckbox) {
      settingEl.checked = Boolean(targetEl.checked);
    } else {
      settingEl.value = targetEl.value;
    }
  });
}

export function initSettingsDrawer() {
  var gearBtn = dom.settingsGearBtn || byId("settings-gear-btn");
  var drawer = dom.settingsDrawer || byId("settings-drawer");
  var backdrop = dom.settingsBackdrop || byId("settings-backdrop");
  var closeBtn = dom.settingsCloseBtn || byId("settings-close-btn");
  if (!drawer) return;

  if (gearBtn) {
    gearBtn.addEventListener("click", function () {
      setSettingsDrawerOpen(Boolean(drawer.hidden));
    });
  }
  if (closeBtn) {
    closeBtn.addEventListener("click", function () {
      setSettingsDrawerOpen(false);
    });
  }
  if (backdrop) {
    backdrop.addEventListener("click", function () {
      setSettingsDrawerOpen(false);
    });
  }

  document.addEventListener("keydown", function (ev) {
    if (drawer.hidden) return;
    if (ev.key === "Escape") {
      ev.preventDefault();
      setSettingsDrawerOpen(false);
      return;
    }
    if (ev.key === "Tab") {
      var focusables = getFocusableInDrawer(drawer);
      if (!focusables.length) return;
      var first = focusables[0];
      var last = focusables[focusables.length - 1];
      if (ev.shiftKey && document.activeElement === first) {
        ev.preventDefault();
        last.focus();
      } else if (!ev.shiftKey && document.activeElement === last) {
        ev.preventDefault();
        first.focus();
      }
    }
  });

  // Group 1: Visibility & Layout
  var kpiCb = byId("setting-show-kpi-strip");
  if (kpiCb) {
    kpiCb.addEventListener("change", function () {
      state.showKpiStrip = Boolean(kpiCb.checked);
      updateUiSettings({ showKpiStrip: state.showKpiStrip });
      syncWorkspaceTabsUI();
    });
  }

  var allTabCb = byId("setting-show-all-tab");
  if (allTabCb) {
    allTabCb.addEventListener("change", function () {
      state.showAllTab = Boolean(allTabCb.checked);
      updateUiSettings({ showAllTab: state.showAllTab });
      if (!state.showAllTab && state.workspaceMode === "all") {
        applyWorkspaceMode(DEFAULT_WORKSPACE_MODE, { persist: true });
      } else {
        syncWorkspaceTabsUI();
      }
    });
  }

  drawer.addEventListener("change", function (ev) {
    var target = ev.target;
    if (!target || !target.getAttribute) return;
    var panelId = target.getAttribute("data-setting-panel");
    if (!panelId || !Object.prototype.hasOwnProperty.call(DEFAULT_PANEL_VISIBILITY, panelId)) {
      return;
    }
    var nextVis = Object.assign({}, state.panelVisibility);
    nextVis[panelId] = Boolean(target.checked);
    applyPanelVisibility(nextVis, { persist: true });
  });

  var resetLayoutBtn = byId("setting-reset-layout");
  if (resetLayoutBtn) {
    resetLayoutBtn.addEventListener("click", function () {
      resetAllGridLayouts();
      clearLedgerSplitPref();
      clearBacktestSplitPref();
      showBanner("info", "Panel grid sizes and splitters reset to defaults.");
    });
  }

  var resetAllBtn = byId("setting-reset-all");
  if (resetAllBtn) {
    resetAllBtn.addEventListener("click", resetAllUiPreferences);
  }

  // Group 2: Appearance
  var themeBtns = drawer.querySelectorAll("[data-setting-theme]");
  for (var i = 0; i < themeBtns.length; i++) {
    themeBtns[i].addEventListener("click", function (ev) {
      var next = ev.currentTarget.getAttribute("data-setting-theme");
      if (next) applyThemeChoice(next);
    });
  }
  document.addEventListener("ibkr:theme-changed", function (ev) {
    var next = ev && ev.detail && ev.detail.theme ? ev.detail.theme : currentTheme();
    syncAppearanceButtons(next);
  });

  // Group 3: IBKR Pull & View Defaults
  bindPullSettingControl("setting-range-pct", dom.rangeSelect, {
    onSync: function () {
      writeTickerPullPrefs(state.ticker);
      syncPullScopeSummary();
    },
  });
  bindPullSettingControl("setting-strike-step", dom.stepSelect, {
    onSync: function () {
      writeTickerPullPrefs(state.ticker);
      syncPullScopeSummary();
    },
  });
  bindPullSettingControl("setting-include-short-dte", dom.includeShortDteToggle, {
    onSync: function () {
      writeTickerPullPrefs(state.ticker);
      syncPullScopeSummary();
    },
  });
  var dteSetting = byId("setting-default-dte");
  if (dteSetting) {
    dteSetting.addEventListener("change", function () {
      var val = dteSetting.value || "120";
      updateUiSettings({ defaultDteWindow: val });
      if (dom.dteMaxSelect) {
        dom.dteMaxSelect.value = val;
        writeTickerPullPrefs(state.ticker);
        syncPullScopeSummary();
        if (state.chainData) {
          var activeSnap = dom.snapshotSelect ? dom.snapshotSelect.value : state.snapshotId || "";
          loadChain(state.ticker, activeSnap);
        }
      }
    });
    if (dom.dteMaxSelect) {
      dom.dteMaxSelect.addEventListener("change", function () {
        dteSetting.value = dom.dteMaxSelect.value;
        updateUiSettings({ defaultDteWindow: dom.dteMaxSelect.value });
      });
    }
  }

  // Group 4: Panel Behavior & Automation
  bindPullSettingControl("setting-strategy-auto-populate", dom.strategyAutoPopulate, {
    onSync: function () {
      var enabled = Boolean(dom.strategyAutoPopulate && dom.strategyAutoPopulate.checked);
      writePref(STRATEGY_AUTO_POPULATE_KEY, enabled ? "true" : "false");
      updateUiSettings({ strategyAutoPopulate: enabled });
    },
  });
  bindPullSettingControl("setting-corridor-auto-reprice", dom.corridorAutoReprice, {
    onSync: function () {
      updateUiSettings({
        corridorAutoReprice: Boolean(dom.corridorAutoReprice && dom.corridorAutoReprice.checked),
      });
    },
  });
  bindPullSettingControl("setting-corridor-window", dom.corridorWindowSelect, {
    onSync: function () {
      if (!dom.corridorWindowSelect) return;
      var parsedWin = parseInt(dom.corridorWindowSelect.value, 10);
      if (!Number.isNaN(parsedWin) && parsedWin >= 1) {
        updateUiSettings({ corridorWindow: parsedWin });
      }
    },
  });
  bindPullSettingControl("setting-walls-view", dom.wallsViewSelect, {
    onSync: function () {
      if (dom.wallsViewSelect) {
        updateUiSettings({ wallsView: dom.wallsViewSelect.value });
      }
      if (state.chainData && isPanelVisible("walls")) {
        renderWallsChart(state.chainData, themeVars());
      }
    },
  });
  bindPullSettingControl("setting-walls-show-anomalies", dom.wallsShowAnomalies, {
    onSync: function () {
      if (dom.wallsShowAnomalies) {
        updateUiSettings({ wallsShowAnomalies: Boolean(dom.wallsShowAnomalies.checked) });
      }
      if (state.chainData && isPanelVisible("walls")) {
        renderWallsChart(state.chainData, themeVars());
      }
    },
  });

  var ledgerSyncEl = byId("setting-ledger-sync-mode");
  if (ledgerSyncEl) {
    ledgerSyncEl.addEventListener("change", function () {
      state.ledgerSyncMode = String(ledgerSyncEl.value || "auto");
      if (dom.ledgerSyncMode) dom.ledgerSyncMode.value = state.ledgerSyncMode;
      saveLedgerPreferences();
    });
  }
  var ledgerGainEl = byId("setting-ledger-stock-gain");
  if (ledgerGainEl) {
    ledgerGainEl.addEventListener("change", function () {
      state.ledgerIncludeStockGain = Boolean(ledgerGainEl.checked);
      if (dom.ledgerStockGainToggle) {
        dom.ledgerStockGainToggle.checked = state.ledgerIncludeStockGain;
      }
      saveLedgerPreferences();
      loadLedger();
    });
  }

  function onBacktestDefaultChange() {
    var capEl = byId("setting-bt-capital");
    var commEl = byId("setting-bt-commission");
    var basisEl = byId("setting-bt-price-basis");
    var closeEl = byId("setting-bt-close-mode");
    var capVal = capEl && capEl.value ? Number(capEl.value) : 10000;
    var commVal = commEl && commEl.value !== "" ? Number(commEl.value) : 0.65;
    var nextBt = {
      initialCapital: Number.isFinite(capVal) && capVal >= 500 ? capVal : 10000,
      commission: Number.isFinite(commVal) && commVal >= 0 ? commVal : 0.65,
      priceBasis: basisEl ? basisEl.value : "AUTO_MID_LAST_CLOSE",
      closeMode: closeEl ? closeEl.value : "MID",
    };
    updateUiSettings({ backtestDefaults: nextBt });
    applyBacktestDefaultsFromSettings(nextBt);
  }
  ["setting-bt-capital", "setting-bt-commission", "setting-bt-price-basis", "setting-bt-close-mode"].forEach(
    function (id) {
      var node = byId(id);
      if (node) node.addEventListener("change", onBacktestDefaultChange);
    }
  );

  var liveIntEl = byId("setting-live-interval");
  if (liveIntEl) {
    liveIntEl.addEventListener("change", function () {
      var nextInt = normalizeLiveStreamInterval(liveIntEl.value);
      liveIntEl.value = String(nextInt);
      state.liveStreamIntervalSec = nextInt;
      updateUiSettings({ liveStreamIntervalSec: nextInt });
      if (typeof document !== "undefined" && typeof document.dispatchEvent === "function") {
        document.dispatchEvent(
          new CustomEvent("ibkr:live-interval-changed", { detail: { intervalSec: nextInt } })
        );
      }
    });
  }

  // Group 5: AI Prompt Language
  var aiLangEl = byId("setting-ai-prompt-lang");
  if (aiLangEl) {
    aiLangEl.addEventListener("change", function () {
      state.aiPromptLanguage = aiLangEl.value === "pl" ? "pl" : "en";
      updateUiSettings({ aiPromptLanguage: state.aiPromptLanguage });
      if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
        window.dispatchEvent(new CustomEvent("ibkr:ai-lang-changed"));
      }
    });
  }

  syncSettingsDrawerFromState();
}
