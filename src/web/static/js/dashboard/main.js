/* IBKR Options Analyzer dashboard — Entry point: boots the dashboard once the DOM is ready. */

import {
  state,
} from "./state.js";
import {
  loadUiSettings,
  normalizeLiveStreamInterval,
} from "./settings_store.js";
import {
  applyMdTypeBadge,
  applyTickerPullPrefsToControls,
  configuredDefaultMdType,
  syncPullScopeSummary,
  syncStrategyAutoPopulateUI,
  updateThemeToggleLabel,
} from "./helpers.js";
import {
  restoreWallsPreferences,
} from "./charts.js";
import {
  applyPanelVisibility,
  applyWorkspaceMode,
  readPanelVisibility,
  readWorkspaceMode,
} from "./panels.js";
import {
  restoreCorridorPreferences,
} from "./corridor.js";
import {
  readTableSortPref,
  syncTableHeaderSortUI,
} from "./chain_table.js";
import {
  fetchStatus,
  loadChain,
} from "./network.js";
import {
  initLedgerSplitter,
  loadLedger,
  restoreLedgerPreferences,
} from "./ledger.js";
import {
  bindEvents,
} from "./events.js";
import {
  initChartResizeHandling,
} from "./grid_layout.js";
import {
  initBacktestPanel,
  setBacktestChainLoader,
} from "./backtest.js";
import {
  initWatchlist,
} from "./watchlist.js";
import {
  initScreener,
} from "./screener.js";
import {
  initSettingsDrawer,
} from "./settings_drawer.js";
import {
  initPortfolioAdvisor,
} from "./portfolio_advisor.js";

// ------------------------------------------------------------------ Init
function init() {
  var uiSettings = loadUiSettings();
  state.showKpiStrip = uiSettings.showKpiStrip === true;
  state.showAllTab = uiSettings.showAllTab === true;
  state.aiPromptLanguage = uiSettings.aiPromptLanguage === "pl" ? "pl" : "en";
  state.liveStreamIntervalSec = normalizeLiveStreamInterval(uiSettings.liveStreamIntervalSec);

  updateThemeToggleLabel();
  restoreWallsPreferences();
  restoreCorridorPreferences();
  restoreLedgerPreferences();
  initLedgerSplitter();
  syncStrategyAutoPopulateUI();
  applyTickerPullPrefsToControls(state.ticker);
  if (uiSettings.defaultDteWindow && document.getElementById("dte-max-select")) {
    var dteSel = document.getElementById("dte-max-select");
    if (dteSel.querySelector('option[value="' + uiSettings.defaultDteWindow + '"]')) {
      dteSel.value = uiSettings.defaultDteWindow;
    }
  }
  syncPullScopeSummary();
  state.tableSort = readTableSortPref();
  syncTableHeaderSortUI();
  applyMdTypeBadge(configuredDefaultMdType());
  state.workspaceMode = readWorkspaceMode();
  applyPanelVisibility(readPanelVisibility(), { skipRender: true });
  applyWorkspaceMode(state.workspaceMode, { persist: false, skipRender: true });
  bindEvents();
  initChartResizeHandling();
  setBacktestChainLoader(loadChain);
  initSettingsDrawer();
  fetchStatus();
  loadChain(state.ticker, "");
  initPortfolioAdvisor();
  loadLedger();
  initBacktestPanel();
  initWatchlist();
  initScreener();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
