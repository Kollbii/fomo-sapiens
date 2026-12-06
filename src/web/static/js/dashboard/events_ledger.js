/* IBKR Options Analyzer dashboard — DOM event bindings for Trade Ledger & Roll Chains. */

import {
  dom,
  state,
} from "./state.js";
import {
  themeVars,
} from "./helpers.js";
import {
  ensurePanelVisible,
  isPanelVisible,
} from "./panels.js";
import {
  loadChain,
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

export function bindLedgerEvents() {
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
}
