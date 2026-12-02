/* IBKR Options Analyzer dashboard — DOM event bindings for controls, panels, table and Strategy Lab. */

import {
  STRATEGY_AUTO_POPULATE_KEY,
  dom,
  state,
} from "./state.js";
import {
  clearAlertBanner,
  currentTheme,
  isStrategyAutoPopulateEnabled,
  syncAutoFollowOptionLabels,
  syncPullScopeSummary,
  themeVars,
  updateThemeToggleLabel,
  writePref,
  writeTickerPullPrefs,
} from "./helpers.js";
import { updateUiSettings } from "./settings_store.js";
import {
  renderGreeksChart,
  renderWallsChart,
  syncWallsSplitCheckboxState,
} from "./charts.js";
import {
  ensurePanelVisible,
  isPanelVisible,
  renderAllCharts,
} from "./panels.js";
import {
  TABLE_COLUMN_BY_KEY,
  renderTable,
  resetAllTableFilters,
  syncDteBucketTabs,
  syncTableHeaderSortUI,
  updateHeaderFilterHighlights,
  writeTableSortPref,
} from "./chain_table.js";
import {
  addCustomStrategyLegRow,
  addSpecificStrategyLeg,
  autoBuildStrategy,
  buildSeedLegsFromChain,
  evaluateStrategyRequest,
  maybeAutoPopulateStrategy,
  renderStrategyLegsTable,
  renderStrategySlidersMax,
  resetStrategyEvaluationUI,
  setActiveStrategyPresetUI,
} from "./strategy_lab.js";
import {
  refreshCorridorQuotesOneShot,
  startCorridorStream,
  stopCorridorStream,
  syncCorridorWithStrategy,
} from "./corridor.js";
import {
  loadChain,
  refreshFromIBKR,
} from "./network.js";
import {
  exportVisibleLedgerCsv,
  formatStrategyLabel,
  importLedgerFile,
  loadLedger,
  refreshOpenLedgerMtm,
  renderLedgerChart,
  renderLedgerTable,
  saveLedgerPreferences,
  sortLedgerByColumn,
  syncLedgerControlStates,
  syncLedgerFromUI,
  toggleAllCampaignsExpand,
  toggleCampaignExpand,
  triggerLedgerReplay,
} from "./ledger.js";
import {
  copyWallsAiPrompt,
} from "./ai_prompt.js";
import {
  wireSnapshotPicker,
} from "./snapshots.js";
import {
  wireWatchlist,
} from "./watchlist.js";
import {
  bindBacktestEvents,
  rerenderBacktestChartOnTheme,
} from "./backtest.js";
import {
  wireWorkspaceControls,
} from "./workspace.js";

// ------------------------------------------------------------------ Event Bindings
function scrollElIntoView(el) {
  if (!el) return;
  var target = el.closest ? el.closest(".panel-card, .chain-panel") || el : el;
  if (typeof target.scrollIntoView !== "function") return;
  var stickyRect =
    dom.stickyContextBar && typeof dom.stickyContextBar.getBoundingClientRect === "function"
      ? dom.stickyContextBar.getBoundingClientRect()
      : null;
  var stickyH = stickyRect && stickyRect.height > 0 ? Math.round(stickyRect.height) : 46;
  var offsetPx = stickyH + 12;
  if (target.style) {
    target.style.scrollMarginTop = offsetPx + "px";
  }
  target.scrollIntoView({ behavior: "smooth", block: "start" });
}

export function handleKpiRibbonAction(action) {
  if (action === "walls") {
    ensurePanelVisible("walls");
    scrollElIntoView(document.querySelector('.panel-card[data-panel-id="walls"]'));
  } else if (action === "corridor") {
    ensurePanelVisible("corridor");
    scrollElIntoView(document.getElementById("wall-corridor-card"));
  } else if (action === "build-walls") {
    ensurePanelVisible("strategy");
    scrollElIntoView(document.getElementById("strategy-lab-card"));
    if (state.chainData) {
      autoBuildStrategy(state.strategyKind);
    }
  } else if (action === "anomalies") {
    ensurePanelVisible("anomalies");
    scrollElIntoView(document.querySelector('.panel-card[data-panel-id="anomalies"]'));
  } else if (action === "chain-unusual") {
    if (dom.filterUnusual) {
      dom.filterUnusual.checked = true;
    }
    if (state.chainData) {
      renderTable(state.chainData);
    }
    scrollElIntoView(document.getElementById("chain-table"));
  } else if (action === "chain") {
    scrollElIntoView(document.getElementById("chain-table"));
  }
}

export function bindEvents() {
  if (dom.kpiStrip) {
    dom.kpiStrip.addEventListener("click", function (ev) {
      var trigger =
        ev.target && ev.target.closest ? ev.target.closest("[data-kpi-action]") : null;
      if (!trigger) return;
      handleKpiRibbonAction(trigger.getAttribute("data-kpi-action"));
    });
    dom.kpiStrip.addEventListener("keydown", function (ev) {
      if (ev.key !== "Enter" && ev.key !== " ") return;
      var trigger =
        ev.target && ev.target.closest ? ev.target.closest("[data-kpi-action]") : null;
      if (!trigger || trigger.tagName === "BUTTON") return;
      if (ev.preventDefault) ev.preventDefault();
      handleKpiRibbonAction(trigger.getAttribute("data-kpi-action"));
    });
  }
  if (dom.themeToggle) {
    dom.themeToggle.addEventListener("click", function () {
      var next = currentTheme() === "terminal" ? "print" : "terminal";
      document.documentElement.setAttribute("data-theme", next);
      writePref("ibkr_options_theme", next);
      updateUiSettings({ theme: next });
      document.dispatchEvent(new CustomEvent("ibkr:theme-changed", { detail: { theme: next } }));
      updateThemeToggleLabel();
      if (state.chainData) {
        renderAllCharts(state.chainData);
      }
      if (state.ledgerData && state.ledgerData.report && isPanelVisible("trade_ledger")) {
        renderLedgerChart(state.ledgerData.report, themeVars());
      }
      rerenderBacktestChartOnTheme();
    });
  }
  wireSnapshotPicker();
  bindBacktestEvents();

  wireWatchlist();
  wireWorkspaceControls();

  if (dom.snapshotSelect) {
    dom.snapshotSelect.addEventListener("change", function () {
      var snapId = dom.snapshotSelect.value;
      loadChain(state.ticker, snapId);
    });
  }

  if (dom.refreshBtn) {
    dom.refreshBtn.addEventListener("click", refreshFromIBKR);
  }

  if (dom.alertBanner) {
    dom.alertBanner.addEventListener("click", function (ev) {
      var closeBtn =
        ev.target && ev.target.closest ? ev.target.closest("#alert-banner-close, .alert-banner-close") : null;
      if (closeBtn) {
        clearAlertBanner();
      }
    });
  }

  [dom.rangeSelect, dom.stepSelect, dom.includeShortDteToggle].forEach(function (ctrl) {
    if (ctrl) {
      ctrl.addEventListener("change", function () {
        writeTickerPullPrefs(state.ticker);
        syncPullScopeSummary();
      });
    }
  });

  if (dom.dteMaxSelect) {
    dom.dteMaxSelect.addEventListener("change", function () {
      writeTickerPullPrefs(state.ticker);
      syncPullScopeSummary();
      var activeSnap = dom.snapshotSelect ? dom.snapshotSelect.value : state.snapshotId || "";
      loadChain(state.ticker, activeSnap);
    });
  }

  if (dom.wallsCopyAiBtn) {
    dom.wallsCopyAiBtn.addEventListener("click", copyWallsAiPrompt);
  }

  if (dom.greeksMetricSelect) {
    dom.greeksMetricSelect.addEventListener("change", function () {
      if (state.chainData && isPanelVisible("greeks")) {
        renderGreeksChart(state.chainData, themeVars());
      }
    });
  }

  function onWallsControlChange(ev) {
    if (dom.wallsViewSelect) writePref("ibkr_walls_view", dom.wallsViewSelect.value);
    if (dom.wallsMetricSelect) writePref("ibkr_walls_metric", dom.wallsMetricSelect.value);
    if (dom.wallsSplitDte) writePref("ibkr_walls_split_dte", dom.wallsSplitDte.checked);
    if (dom.wallsShowAnomalies) {
      writePref("ibkr_walls_show_anomalies", dom.wallsShowAnomalies.checked);
    }
    updateUiSettings({
      wallsView: dom.wallsViewSelect ? dom.wallsViewSelect.value : "ladder",
      wallsMetric: dom.wallsMetricSelect ? dom.wallsMetricSelect.value : "auto",
      wallsSplitDte: Boolean(dom.wallsSplitDte && dom.wallsSplitDte.checked),
      wallsShowAnomalies: dom.wallsShowAnomalies ? Boolean(dom.wallsShowAnomalies.checked) : true,
    });
    syncWallsSplitCheckboxState();
    if (state.chainData && isPanelVisible("walls")) {
      renderWallsChart(state.chainData, themeVars());
    }
    if (ev && ev.target === dom.wallsDteSelect && state.chainData) {
      syncAutoFollowOptionLabels(state.chainData);
      var willAutoBuild = Boolean(
        dom.strategyExpirySelect &&
          !dom.strategyExpirySelect.value &&
          state.strategyKind !== "CUSTOM" &&
          (isStrategyAutoPopulateEnabled() || Boolean(state.strategyEvaluation))
      );
      if (willAutoBuild) {
        autoBuildStrategy(state.strategyKind, { silent: true });
      } else if (
        state.strategyKind !== "CUSTOM" &&
        !state.strategyEvaluation &&
        !state.strategyEvaluationDirty
      ) {
        state.strategyLegs = buildSeedLegsFromChain(state.chainData);
        renderStrategyLegsTable();
      }
      if (!dom.corridorExpirySelect || !dom.corridorExpirySelect.value) {
        syncCorridorWithStrategy();
      }
    }
  }

  [
    dom.wallsViewSelect,
    dom.wallsMetricSelect,
    dom.wallsDteSelect,
    dom.wallsSplitDte,
    dom.wallsShowAnomalies,
  ].forEach(function (ctrl) {
    if (ctrl) {
      ctrl.addEventListener("change", onWallsControlChange);
    }
  });

  if (dom.filterUnusual) {
    dom.filterUnusual.addEventListener("change", function () {
      updateHeaderFilterHighlights();
      syncDteBucketTabs(state.chainData);
      renderTable(state.chainData);
    });
  }

  if (dom.dteBucketTabs) {
    dom.dteBucketTabs.addEventListener("click", function (ev) {
      var btn =
        ev.target && ev.target.closest ? ev.target.closest("[data-dte-bucket]") : null;
      if (!btn || btn.disabled) return;
      var bucketVal = btn.getAttribute("data-dte-bucket") || "ALL";
      state.tableDteFilter = bucketVal;
      if (dom.thFilterExpiry) {
        dom.thFilterExpiry.value = "";
        state.tableFilters.expiry = "";
        updateHeaderFilterHighlights();
      }
      syncDteBucketTabs(state.chainData);
      renderTable(state.chainData);
    });
  }

  if (dom.tableResetFiltersBtn) {
    dom.tableResetFiltersBtn.addEventListener("click", resetAllTableFilters);
  }

  if (dom.tableBody) {
    dom.tableBody.addEventListener("click", function (ev) {
      var legBtn =
        ev.target && ev.target.closest ? ev.target.closest(".chain-add-leg-btn") : null;
      if (!legBtn) return;
      addSpecificStrategyLeg(
        legBtn.getAttribute("data-leg-expiry"),
        legBtn.getAttribute("data-leg-right"),
        legBtn.getAttribute("data-leg-strike")
      );
    });
  }

  if (dom.chainTableHead) {
    dom.chainTableHead.addEventListener("click", function (ev) {
      var sortBtn =
        ev.target && ev.target.closest ? ev.target.closest(".th-sort-btn[data-sort-col]") : null;
      if (!sortBtn) return;
      var col = sortBtn.getAttribute("data-sort-col");
      var colDef = col ? TABLE_COLUMN_BY_KEY[col] : null;
      if (!colDef) return;

      var firstDir = colDef.defaultDir || "asc";
      var secondDir = firstDir === "asc" ? "desc" : "asc";
      if (!state.tableSort || state.tableSort.col !== col) {
        state.tableSort = { col: col, dir: firstDir };
      } else if (state.tableSort.dir === firstDir) {
        state.tableSort = { col: col, dir: secondDir };
      } else {
        state.tableSort = { col: null, dir: null };
      }
      writeTableSortPref(state.tableSort);
      syncTableHeaderSortUI();
      renderTable(state.chainData);
    });

    function onHeaderFilterChange(ev) {
      var target = ev.target;
      if (!target || !target.getAttribute) return;
      var col = target.getAttribute("data-filter-col");
      if (!col || !TABLE_COLUMN_BY_KEY[col]) return;

      var val = String(target.value || "").trim();
      state.tableFilters[col] = val;

      if (col === "expiry") {
        state.tableDteFilter = val || "ALL";
        syncDteBucketTabs(state.chainData);
      }

      updateHeaderFilterHighlights();
      renderTable(state.chainData);
    }

    dom.chainTableHead.addEventListener("input", function (ev) {
      if (ev.target && ev.target.classList && ev.target.classList.contains("th-filter-input")) {
        onHeaderFilterChange(ev);
      }
    });

    dom.chainTableHead.addEventListener("change", function (ev) {
      if (ev.target && ev.target.classList && ev.target.classList.contains("th-filter-select")) {
        onHeaderFilterChange(ev);
      }
    });
  }

  if (dom.strategyPresetPills) {
    dom.strategyPresetPills.addEventListener("click", function (ev) {
      var btn =
        ev.target && ev.target.closest ? ev.target.closest("[data-strategy-preset]") : null;
      if (!btn) return;
      var preset = btn.getAttribute("data-strategy-preset") || "BULL_PUT_SPREAD";
      setActiveStrategyPresetUI(preset);
      if (preset === "CUSTOM") {
        if (!state.strategyLegs.length && state.chainData) {
          state.strategyLegs = buildSeedLegsFromChain(state.chainData);
          renderStrategyLegsTable();
        }
        if (dom.strategyRationale) {
          dom.strategyRationale.textContent =
            "Custom leg builder active. Edit strikes/rights below and click Evaluate / Re-Price.";
        }
        syncCorridorWithStrategy();
        return;
      }
      autoBuildStrategy(preset);
    });
  }

  if (dom.strategyAutoBuildBtn) {
    dom.strategyAutoBuildBtn.addEventListener("click", function () {
      autoBuildStrategy(state.strategyKind);
    });
  }

  if (dom.strategyEvaluateBtn) {
    dom.strategyEvaluateBtn.addEventListener("click", function () {
      evaluateStrategyRequest();
    });
  }

  if (dom.strategyAddLegBtn) {
    dom.strategyAddLegBtn.addEventListener("click", function () {
      addCustomStrategyLegRow();
    });
  }

  if (dom.strategyExpirySelect) {
    dom.strategyExpirySelect.addEventListener("change", function () {
      if (!state.chainData) return;
      syncAutoFollowOptionLabels(state.chainData);
      if (state.strategyKind !== "CUSTOM" || !state.strategyLegs.length) {
        autoBuildStrategy(state.strategyKind, { silent: true });
      }
      syncCorridorWithStrategy();
    });
  }

  if (dom.strategyAutoPopulate) {
    dom.strategyAutoPopulate.addEventListener("change", function () {
      var enabled = Boolean(dom.strategyAutoPopulate.checked);
      writePref(STRATEGY_AUTO_POPULATE_KEY, enabled ? "true" : "false");
      updateUiSettings({ strategyAutoPopulate: enabled });
      if (
        dom.strategyAutoPopulate.checked &&
        state.chainData &&
        !state.strategyEvaluation &&
        !state.strategyBusy
      ) {
        maybeAutoPopulateStrategy(state.chainData);
      }
    });
  }

  if (dom.strategyResetBtn) {
    dom.strategyResetBtn.addEventListener("click", function () {
      resetStrategyEvaluationUI(true);
    });
  }

  if (dom.strategyDaysSlider) {
    dom.strategyDaysSlider.addEventListener("input", function () {
      renderStrategySlidersMax(dom.strategyDaysSlider.max);
    });
    dom.strategyDaysSlider.addEventListener("change", function () {
      renderStrategySlidersMax(dom.strategyDaysSlider.max);
      if (state.chainData && state.strategyLegs.length) {
        evaluateStrategyRequest();
      }
    });
  }

  if (dom.strategyIvSlider) {
    dom.strategyIvSlider.addEventListener("input", function () {
      renderStrategySlidersMax(dom.strategyDaysSlider ? dom.strategyDaysSlider.max : 120);
    });
    dom.strategyIvSlider.addEventListener("change", function () {
      renderStrategySlidersMax(dom.strategyDaysSlider ? dom.strategyDaysSlider.max : 120);
      if (state.chainData && state.strategyLegs.length) {
        evaluateStrategyRequest();
      }
    });
  }

  function onCorridorControlChange() {
    if (state.corridorStreaming || state.corridorStreamSource) {
      stopCorridorStream({ silent: true });
    }
    if (state.chainData) {
      syncAutoFollowOptionLabels(state.chainData);
      syncCorridorWithStrategy({ forcePreview: true });
    }
  }

  if (dom.corridorExpirySelect) {
    dom.corridorExpirySelect.addEventListener("change", onCorridorControlChange);
  }
  if (dom.corridorWindowSelect) {
    dom.corridorWindowSelect.addEventListener("change", function () {
      state.corridorWindowUserSet = true;
      var parsedWin = parseInt(dom.corridorWindowSelect.value, 10);
      if (!Number.isNaN(parsedWin) && parsedWin >= 1) {
        updateUiSettings({ corridorWindow: parsedWin });
      }
      onCorridorControlChange();
    });
  }
  if (dom.corridorRefreshBtn) {
    dom.corridorRefreshBtn.addEventListener("click", refreshCorridorQuotesOneShot);
  }
  if (dom.corridorStreamToggle) {
    dom.corridorStreamToggle.addEventListener("change", function () {
      if (dom.corridorStreamToggle.checked) {
        startCorridorStream();
      } else {
        stopCorridorStream();
      }
    });
  }
  if (dom.corridorAutoReprice) {
    dom.corridorAutoReprice.addEventListener("change", function () {
      updateUiSettings({ corridorAutoReprice: Boolean(dom.corridorAutoReprice.checked) });
      if (
        dom.corridorAutoReprice.checked &&
        state.chainData &&
        state.strategyLegs.length &&
        state.corridorFrame &&
        (state.corridorStreaming || state.corridorFrame.mode !== "PREVIEW")
      ) {
        evaluateStrategyRequest({ silent: true });
      }
    });
  }

  // Trade Ledger bindings
  if (dom.ledgerWindowGroup) {
    dom.ledgerWindowGroup.addEventListener("click", function (ev) {
      var btn =
        ev.target && ev.target.closest ? ev.target.closest("[data-ledger-window]") : null;
      if (!btn) return;
      var win = btn.getAttribute("data-ledger-window");
      if (!win || win === state.ledgerWindow) return;
      state.ledgerWindow = win;
      saveLedgerPreferences();
      syncLedgerControlStates(state.ledgerData ? state.ledgerData.report : null);
      loadLedger();
    });
  }

  if (dom.ledgerViewGroup) {
    dom.ledgerViewGroup.addEventListener("click", function (ev) {
      var btn =
        ev.target && ev.target.closest ? ev.target.closest("[data-ledger-view]") : null;
      if (!btn) return;
      var viewVal = btn.getAttribute("data-ledger-view");
      if (!viewVal || viewVal === state.ledgerView) return;
      state.ledgerView = viewVal;
      saveLedgerPreferences();
      syncLedgerControlStates(state.ledgerData ? state.ledgerData.report : null);
      loadLedger();
    });
  }

  if (dom.ledgerGroupGroup) {
    dom.ledgerGroupGroup.addEventListener("click", function (ev) {
      if (state.ledgerView === "open_mtm") return;
      var btn =
        ev.target && ev.target.closest ? ev.target.closest("[data-ledger-group]") : null;
      if (!btn || btn.disabled) return;
      var grp = btn.getAttribute("data-ledger-group");
      if (!grp || grp === state.ledgerGroupBy) return;
      state.ledgerGroupBy = grp;
      saveLedgerPreferences();
      syncLedgerControlStates(state.ledgerData ? state.ledgerData.report : null);
      loadLedger();
    });
  }

  if (dom.ledgerStockGainToggle) {
    dom.ledgerStockGainToggle.addEventListener("change", function () {
      state.ledgerIncludeStockGain = Boolean(dom.ledgerStockGainToggle.checked);
      saveLedgerPreferences();
      loadLedger();
    });
  }

  if (dom.ledgerTickerFilter) {
    dom.ledgerTickerFilter.addEventListener("change", function () {
      state.ledgerTicker = String(dom.ledgerTickerFilter.value || "ALL").toUpperCase();
      saveLedgerPreferences();
      loadLedger();
    });
  }

  if (dom.ledgerSyncMode) {
    dom.ledgerSyncMode.addEventListener("change", function () {
      state.ledgerSyncMode = String(dom.ledgerSyncMode.value || "auto");
      saveLedgerPreferences();
    });
  }

  if (dom.ledgerSyncBtn) {
    dom.ledgerSyncBtn.addEventListener("click", syncLedgerFromUI);
  }

  if (dom.ledgerImportBtn && dom.ledgerImportFile) {
    dom.ledgerImportBtn.addEventListener("click", function () {
      dom.ledgerImportFile.click();
    });
    dom.ledgerImportFile.addEventListener("change", function () {
      var files = dom.ledgerImportFile.files;
      if (files && files[0]) {
        importLedgerFile(files[0]);
      }
    });
  }

  if (dom.ledgerMtmBtn) {
    dom.ledgerMtmBtn.addEventListener("click", refreshOpenLedgerMtm);
  }

  function rerenderLedgerChartOnly() {
    if (state.ledgerData && state.ledgerData.report && isPanelVisible("trade_ledger")) {
      renderLedgerChart(state.ledgerData.report, themeVars());
    }
  }

  if (dom.ledgerChartModeGroup) {
    dom.ledgerChartModeGroup.addEventListener("click", function (ev) {
      var btn =
        ev.target && ev.target.closest ? ev.target.closest("[data-ledger-chart-mode]") : null;
      if (!btn) return;
      var modeVal = btn.getAttribute("data-ledger-chart-mode");
      if (!modeVal || modeVal === state.ledgerChartMode) return;
      state.ledgerChartMode = modeVal;
      saveLedgerPreferences();
      syncLedgerControlStates(state.ledgerData ? state.ledgerData.report : null);
      rerenderLedgerChartOnly();
    });
  }

  if (dom.ledgerChartShowPremium) {
    dom.ledgerChartShowPremium.addEventListener("change", function () {
      state.ledgerShowPremium = Boolean(dom.ledgerChartShowPremium.checked);
      saveLedgerPreferences();
      syncLedgerControlStates(state.ledgerData ? state.ledgerData.report : null);
      rerenderLedgerChartOnly();
    });
  }

  if (dom.ledgerChartShowAfterFee) {
    dom.ledgerChartShowAfterFee.addEventListener("change", function () {
      state.ledgerShowAfterFee = Boolean(dom.ledgerChartShowAfterFee.checked);
      saveLedgerPreferences();
      syncLedgerControlStates(state.ledgerData ? state.ledgerData.report : null);
      rerenderLedgerChartOnly();
    });
  }

  if (dom.ledgerOpenChartModeGroup) {
    dom.ledgerOpenChartModeGroup.addEventListener("click", function (ev) {
      var btn =
        ev.target && ev.target.closest ? ev.target.closest("[data-ledger-open-chart-mode]") : null;
      if (!btn) return;
      var openModeVal = btn.getAttribute("data-ledger-open-chart-mode");
      if (!openModeVal || openModeVal === state.ledgerOpenChartMode) return;
      state.ledgerOpenChartMode = openModeVal;
      saveLedgerPreferences();
      syncLedgerControlStates(state.ledgerData ? state.ledgerData.report : null);
      rerenderLedgerChartOnly();
    });
  }

  if (dom.ledgerSearchInput) {
    dom.ledgerSearchInput.addEventListener("input", function () {
      state.ledgerSearchQuery = String(dom.ledgerSearchInput.value || "");
      if (state.ledgerData) {
        renderLedgerTable(state.ledgerData);
      }
    });
  }

  if (dom.ledgerStatusFilter) {
    dom.ledgerStatusFilter.addEventListener("click", function (ev) {
      var btn =
        ev.target && ev.target.closest ? ev.target.closest("[data-ledger-status]") : null;
      if (!btn) return;
      var stVal = btn.getAttribute("data-ledger-status") || "ALL";
      if (stVal === state.ledgerStatusFilter) return;
      state.ledgerStatusFilter = stVal;
      syncLedgerControlStates(state.ledgerData ? state.ledgerData.report : null);
      if (state.ledgerData) {
        renderLedgerTable(state.ledgerData);
      }
    });
  }

  if (dom.ledgerExpandAllBtn) {
    dom.ledgerExpandAllBtn.addEventListener("click", toggleAllCampaignsExpand);
  }

  if (dom.ledgerExportCsvBtn) {
    dom.ledgerExportCsvBtn.addEventListener("click", exportVisibleLedgerCsv);
  }

  if (dom.ledgerTableHead) {
    dom.ledgerTableHead.addEventListener("click", function (ev) {
      var sortBtn =
        ev.target && ev.target.closest ? ev.target.closest("[data-ledger-sort]") : null;
      if (!sortBtn) return;
      sortLedgerByColumn(
        sortBtn.getAttribute("data-ledger-sort"),
        sortBtn.getAttribute("data-ledger-default-dir") || "desc"
      );
    });
  }

  document.addEventListener("ibkr:ledger-chart-filter", function (ev) {
    var detail = ev && ev.detail ? ev.detail : null;
    if (!detail || !detail.kind || !detail.value) return;
    if (detail.kind === "ticker") {
      var clickedTicker = String(detail.value || "").trim().toUpperCase();
      if (!clickedTicker) return;
      state.ledgerTicker = state.ledgerTicker === clickedTicker ? "ALL" : clickedTicker;
      saveLedgerPreferences();
      syncLedgerControlStates(state.ledgerData ? state.ledgerData.report : null);
      loadLedger();
    } else if (detail.kind === "strategy") {
      var targetQuery = formatStrategyLabel(detail.value);
      var currentQuery = String(state.ledgerSearchQuery || "").trim().toLowerCase();
      var nextQuery = currentQuery === targetQuery.toLowerCase() ? "" : targetQuery;
      state.ledgerSearchQuery = nextQuery;
      if (state.ledgerView !== "realized" || state.ledgerGroupBy !== "campaigns") {
        state.ledgerView = "realized";
        state.ledgerGroupBy = "campaigns";
        saveLedgerPreferences();
        syncLedgerControlStates(state.ledgerData ? state.ledgerData.report : null);
        loadLedger();
      } else {
        syncLedgerControlStates(state.ledgerData ? state.ledgerData.report : null);
        if (state.ledgerData) {
          renderLedgerTable(state.ledgerData);
        }
      }
    }
  });

  if (dom.ledgerTableBody) {
    dom.ledgerTableBody.addEventListener("click", function (ev) {
      var deskBtn =
        ev.target && ev.target.closest ? ev.target.closest("[data-ledger-desk-ticker]") : null;
      if (deskBtn && !deskBtn.disabled) {
        ev.preventDefault();
        ev.stopPropagation();
        var deskTicker = deskBtn.getAttribute("data-ledger-desk-ticker");
        if (deskTicker) {
          ensurePanelVisible("walls");
          loadChain(deskTicker, "");
        }
        return;
      }
      var replayBtn =
        ev.target && ev.target.closest
          ? ev.target.closest("[data-ledger-replay-campaign], [data-ledger-replay-pos]")
          : null;
      if (replayBtn && !replayBtn.disabled) {
        ev.preventDefault();
        ev.stopPropagation();
        triggerLedgerReplay({
          campaignId: replayBtn.getAttribute("data-ledger-replay-campaign") || "",
          positionKey: replayBtn.getAttribute("data-ledger-replay-pos") || "",
          ticker: replayBtn.getAttribute("data-ledger-replay-ticker") || "",
        });
        return;
      }
      var toggleBtn =
        ev.target && ev.target.closest ? ev.target.closest("[data-campaign-toggle]") : null;
      if (toggleBtn && !toggleBtn.disabled) {
        ev.stopPropagation();
        toggleCampaignExpand(toggleBtn.getAttribute("data-campaign-toggle"));
        return;
      }
      var row = ev.target && ev.target.closest ? ev.target.closest("[data-campaign-row]") : null;
      if (row) {
        var btn = row.querySelector("[data-campaign-toggle]");
        if (btn && !btn.disabled) {
          toggleCampaignExpand(row.getAttribute("data-campaign-row"));
        }
      }
    });
  }

  window.addEventListener("pagehide", function () {
    if (state.corridorStreaming || state.corridorStreamSource) {
      if (navigator.sendBeacon) {
        navigator.sendBeacon("/api/corridor/stop");
      }
      stopCorridorStream({ silent: true, skipRemoteStop: true });
    }
  });
}
