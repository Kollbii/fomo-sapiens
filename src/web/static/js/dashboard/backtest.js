/* IBKR Options Analyzer dashboard — Backtest controls, execution, KPIs & step drill-down. */

import {
  dom,
  state,
} from "./state.js";
import {
  extractApiErrorMessage,
  showBanner,
  themeVars,
} from "./helpers.js";
import {
  ensurePanelVisible,
  isPanelVisible,
} from "./panels.js";
import {
  apiJson,
} from "./api_client.js";
import { loadUiSettings } from "./settings_store.js";
import {
  renderBacktestChart,
  renderBacktestEmptyPlaceholder,
} from "./backtest_charts.js";
import {
  addCustomBacktestLeg,
  copyStrategyLabLegsToBacktest,
  loadPaperTrades,
  removeCustomBacktestLeg,
  renderCustomLegsEditor,
  renderPaperTradesList,
  saveCurrentPaperTrade,
  setBacktestNotice,
  setPaperTradesExpanded,
  stopPaperTrade,
  syncPaperTradesFromLedger,
  togglePaperTradesDrawer,
} from "./backtest_paper.js";
import {
  SENSITIVITY_PARAM_LABELS,
  applySensitivityCellToSystematic,
  buildSharedBacktestConfig,
  serializeLegsForRequest,
  syncBacktestControlVisibility,
  syncCapitalAdequacyHint,
} from "./backtest_config.js";
import {
  initBacktestTablesSplitter,
  renderBacktestResult,
  renderTradeLog,
  toggleBacktestTradeExpand,
} from "./backtest_tables.js";
import {
  bindRobustnessEvents,
  markRobustnessStaleForTicker,
  rerenderRobustnessChartsOnTheme,
  runRobustnessAudit,
} from "./backtest_robustness.js";

export {
  SENSITIVITY_PARAM_LABELS,
  applySensitivityCellToSystematic,
  buildSharedBacktestConfig,
  syncBacktestControlVisibility,
  syncCapitalAdequacyHint,
};

var chainLoaderFn = null;
var backtestEntriesSeq = 0;

export function setBacktestChainLoader(fn) {
  chainLoaderFn = typeof fn === "function" ? fn : null;
}

function renderEntrySelectOptions(entries) {
  if (!dom.backtestEntrySelect) return;
  var prevEntry = dom.backtestEntrySelect.value;
  var prevEnd = dom.backtestEndSelect ? dom.backtestEndSelect.value : "";
  dom.backtestEntrySelect.innerHTML = "";
  if (dom.backtestEndSelect) {
    dom.backtestEndSelect.innerHTML = '<option value="">Latest Available</option>';
  }

  if (!entries || !entries.length) {
    var noneOpt = document.createElement("option");
    noneOpt.value = "";
    noneOpt.textContent = "No archived entries for " + state.ticker;
    dom.backtestEntrySelect.appendChild(noneOpt);
    return;
  }

  for (var i = 0; i < entries.length; i++) {
    var ent = entries[i];
    var covStr =
      ent.quote_coverage !== null && ent.quote_coverage !== undefined
        ? Math.round(Number(ent.quote_coverage) * 100) + "% cov"
        : "n/a cov";
    var opt = document.createElement("option");
    opt.value = ent.snapshot_id;
    opt.textContent =
      (ent.ts_et || ent.snapshot_id) +
      " \u2022 " +
      ent.contract_count +
      "c \u2022 " +
      covStr +
      (ent.usable ? "" : " [flagged]");
    if (ent.snapshot_id === prevEntry || (!prevEntry && ent.snapshot_id === state.snapshotId)) {
      opt.selected = true;
    }
    dom.backtestEntrySelect.appendChild(opt);

    if (dom.backtestEndSelect) {
      var endOpt = document.createElement("option");
      endOpt.value = ent.snapshot_id;
      endOpt.textContent = (ent.ts_et || ent.snapshot_id) + " (" + ent.snapshot_id + ")";
      if (ent.snapshot_id === prevEnd) endOpt.selected = true;
      dom.backtestEndSelect.appendChild(endOpt);
    }
  }
}

function updateBacktestTickerBadge(sym, entriesCount) {
  if (!dom.backtestTickerBadge) return;
  var tickerLabel = String(sym || state.ticker || "").trim().toUpperCase() || "—";
  var count =
    entriesCount !== undefined && entriesCount !== null
      ? Number(entriesCount)
      : Array.isArray(state.backtestEntries)
        ? state.backtestEntries.length
        : 0;
  dom.backtestTickerBadge.textContent = tickerLabel + " \u2022 " + count + " BARS";
}

export function applyBacktestDefaultsFromSettings(defaultsOverride) {
  var prefs = defaultsOverride || (loadUiSettings().backtestDefaults || {});
  if (dom.backtestInitialCapital && prefs.initialCapital !== undefined && prefs.initialCapital !== null) {
    dom.backtestInitialCapital.value = String(prefs.initialCapital);
  }
  if (dom.backtestCommission && prefs.commission !== undefined && prefs.commission !== null) {
    dom.backtestCommission.value = String(prefs.commission);
  }
  if (prefs.priceBasis) {
    state.backtestPriceBasis = String(prefs.priceBasis);
  }
  if (prefs.closeMode) {
    state.backtestCloseMode = String(prefs.closeMode);
  }
  syncBacktestControlVisibility();
  syncCapitalAdequacyHint();
}

export async function backtestOnSnapshotsLoaded(ticker) {
  var sym = String(ticker || state.ticker || "").trim().toUpperCase();
  if (!sym) return;
  var seq = ++backtestEntriesSeq;
  updateBacktestTickerBadge(sym, state.backtestEntries ? state.backtestEntries.length : 0);
  if (state.backtestRobustnessResult && state.backtestRobustnessResult.ticker !== sym) {
    markRobustnessStaleForTicker(sym);
  }
  try {
    var res = await apiJson("/api/backtest/entries/" + encodeURIComponent(sym));
    if (seq !== backtestEntriesSeq) return;
    if (res.ok && res.body) {
      state.backtestEntries = Array.isArray(res.body.entries) ? res.body.entries : [];
      state.backtestEntriesTicker = sym;
      renderEntrySelectOptions(state.backtestEntries);
      updateBacktestTickerBadge(sym, state.backtestEntries.length);
    }
  } catch (err) {
    if (seq !== backtestEntriesSeq) return;
    setBacktestNotice(
      "error",
      "Unable to load backtest entries: " + (err && err.message ? err.message : "network error")
    );
    if (dom.backtestStatusBadge) {
      dom.backtestStatusBadge.className = "badge badge--warn";
      dom.backtestStatusBadge.textContent = "ERROR";
    }
  }
  renderPaperTradesList();
  syncCapitalAdequacyHint();
}

function findPaperTradeById(tradeId) {
  var pid = String(tradeId || "").trim();
  if (!pid || !Array.isArray(state.backtestPaperTrades)) return null;
  for (var i = 0; i < state.backtestPaperTrades.length; i++) {
    if (state.backtestPaperTrades[i] && state.backtestPaperTrades[i].id === pid) {
      return state.backtestPaperTrades[i];
    }
  }
  return null;
}

function syncPaperTradeQtyInput(trade) {
  if (!trade || !dom.backtestQty) return;
  dom.backtestQty.value = String(trade.qty || 1);
}

function syncSelectedPaperTradeQty() {
  if (!dom.backtestPaperSelect) return;
  syncPaperTradeQtyInput(findPaperTradeById(dom.backtestPaperSelect.value));
}

function clearBacktestDateAndEndFilters() {
  if (dom.backtestStartDate) dom.backtestStartDate.value = "";
  if (dom.backtestEndDate) dom.backtestEndDate.value = "";
  if (dom.backtestEndSelect) dom.backtestEndSelect.value = "";
}

function buildBacktestPayload() {
  var mode = state.backtestMode;
  var cfg = buildSharedBacktestConfig();
  var strat = cfg.strategy_kind;

  var payload = {
    mode: mode,
    ticker: state.ticker,
    start_date: dom.backtestStartDate && dom.backtestStartDate.value ? dom.backtestStartDate.value : null,
    end_date: dom.backtestEndDate && dom.backtestEndDate.value ? dom.backtestEndDate.value : null,
    config: cfg,
  };

  if (mode === "SINGLE_TRADE") {
    payload.source = state.backtestSource;
    if (state.backtestSource === "PAPER_TRADE") {
      var selectedPaperId =
        dom.backtestPaperSelect && dom.backtestPaperSelect.value ? dom.backtestPaperSelect.value : null;
      payload.paper_trade_id = selectedPaperId;
      var selectedPaper = findPaperTradeById(selectedPaperId);
      if (selectedPaper && selectedPaper.ticker) {
        payload.ticker = selectedPaper.ticker;
      }
      if (!selectedPaper) {
        delete cfg.qty;
      }
    } else {
      payload.entry_snapshot_id =
        (dom.backtestEntrySelect && dom.backtestEntrySelect.value) || state.snapshotId || null;
      if (dom.backtestEndSelect && dom.backtestEndSelect.value) {
        payload.end_snapshot_id = dom.backtestEndSelect.value;
      }
      if (state.backtestSource === "LEGS" || strat === "CUSTOM") {
        payload.legs = serializeLegsForRequest();
      }
    }
  } else if (strat === "CUSTOM") {
    payload.legs = serializeLegsForRequest();
  }
  return payload;
}

export async function runBacktestStudy() {
  if (state.backtestMode === "ROBUSTNESS") {
    return runRobustnessAudit(null);
  }
  if (state.backtestBusy) return;
  state.backtestBusy = true;
  if (dom.backtestRunBtn) dom.backtestRunBtn.disabled = true;
  if (dom.backtestStatusBadge) {
    dom.backtestStatusBadge.className = "badge badge--amber";
    dom.backtestStatusBadge.textContent = "RUNNING...";
  }
  try {
    var res = await apiJson("/api/backtest/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(buildBacktestPayload()),
    });
    if (!res.ok || !res.body) {
      var errMsg = extractApiErrorMessage(res.body, "Backtest execution failed.");
      setBacktestNotice("error", errMsg);
      if (dom.backtestStatusBadge) {
        dom.backtestStatusBadge.className = "badge badge--warn";
        dom.backtestStatusBadge.textContent = "ERROR";
      }
      return;
    }
    state.backtestSelectedTradeId = "";
    state.backtestExpandedTradeIds = {};
    renderBacktestResult(res.body);
    syncBacktestControlVisibility();
  } catch (err) {
    setBacktestNotice(
      "error",
      "Backtest execution failed: " + (err && err.message ? err.message : "network error")
    );
    if (dom.backtestStatusBadge) {
      dom.backtestStatusBadge.className = "badge badge--warn";
      dom.backtestStatusBadge.textContent = "ERROR";
    }
  } finally {
    state.backtestBusy = false;
    if (dom.backtestRunBtn) dom.backtestRunBtn.disabled = false;
  }
}

export function rerenderBacktestChartOnTheme() {
  if (!isPanelVisible("backtest")) return;
  if (state.backtestResult) {
    renderBacktestChart(state.backtestResult, themeVars());
  }
  rerenderRobustnessChartsOnTheme();
}

function findMatchedLedgerPaperTrade(trades, campaignId, positionKey, ticker) {
  if (!Array.isArray(trades) || !trades.length) return null;
  var cid = String(campaignId || "").trim();
  var pkey = String(positionKey || "").trim();
  var sym = String(ticker || "").trim().toUpperCase();

  function pickBest(candidates) {
    if (!candidates.length) return null;
    for (var i = 0; i < candidates.length; i++) {
      if (candidates[i].source === "LEDGER" && candidates[i].status === "ACTIVE") {
        return candidates[i];
      }
    }
    for (var j = 0; j < candidates.length; j++) {
      if (candidates[j].source === "LEDGER") return candidates[j];
    }
    for (var k = 0; k < candidates.length; k++) {
      if (candidates[k].status === "ACTIVE") return candidates[k];
    }
    return candidates[0];
  }

  if (cid) {
    var byCampaign = trades.filter(function (pt) {
      return pt.ledger_campaign_id === cid && (!sym || pt.ticker === sym);
    });
    var bestCamp = pickBest(byCampaign);
    if (bestCamp) return bestCamp;
  }
  if (pkey) {
    var byPos = trades.filter(function (pt) {
      return pt.ledger_campaign_id === pkey && (!sym || pt.ticker === sym);
    });
    var bestPos = pickBest(byPos);
    if (bestPos) return bestPos;
  }
  if (!cid && !pkey && sym) {
    var byTicker = trades.filter(function (pt) {
      return pt.source === "LEDGER" && pt.ticker === sym;
    });
    return pickBest(byTicker);
  }
  return null;
}

async function activateAndReplayPaperTrade(matched) {
  if (!matched) return;
  setPaperTradesExpanded(false);
  ensurePanelVisible("backtest");
  var filterVal = dom.backtestPaperFilter ? dom.backtestPaperFilter.value : "ACTIVE";
  var inVisibleList = (state.backtestPaperTrades || []).some(function (t) {
    return t.id === matched.id;
  });
  if (!inVisibleList || (filterVal !== "ALL" && filterVal !== matched.status)) {
    if (dom.backtestPaperFilter && filterVal !== "ALL" && filterVal !== matched.status) {
      dom.backtestPaperFilter.value = "ALL";
    }
    await loadPaperTrades();
  }
  if (dom.backtestCard && typeof dom.backtestCard.scrollIntoView === "function") {
    dom.backtestCard.scrollIntoView({ behavior: "smooth", block: "start" });
  }
  clearBacktestDateAndEndFilters();
  var switchedTicker = Boolean(matched.ticker && matched.ticker !== state.ticker);
  if (switchedTicker && chainLoaderFn) {
    await chainLoaderFn(matched.ticker, "");
  }
  state.backtestMode = "SINGLE_TRADE";
  state.backtestSource = "PAPER_TRADE";
  syncBacktestControlVisibility();
  if (dom.backtestPaperSelect) {
    dom.backtestPaperSelect.value = matched.id;
    if (dom.backtestPaperSelect.value !== matched.id && typeof document !== "undefined") {
      var fallbackOpt = document.createElement("option");
      fallbackOpt.value = matched.id;
      fallbackOpt.textContent = matched.id + (matched.ticker ? " \u2022 " + matched.ticker : "");
      fallbackOpt.selected = true;
      dom.backtestPaperSelect.appendChild(fallbackOpt);
      dom.backtestPaperSelect.value = matched.id;
    }
  }
  syncPaperTradeQtyInput(matched);
  clearBacktestDateAndEndFilters();
  setBacktestNotice("", "");
  await runBacktestStudy();
  if (switchedTicker && !state.chainData && state.backtestResult) {
    var stratLabel = matched.ledger_strategy_label || matched.strategy_kind;
    showBanner(
      "info",
      "Replaying Ledger trade " +
        matched.id +
        " (" +
        matched.ticker +
        " \u2022 " +
        stratLabel +
        ") using synthetic Ledger MTM fallback.",
      { ticker: matched.ticker, phase: "PAPER_TRADE" }
    );
  }
}

export async function replayLedgerTradeInBacktester(options) {
  var opts = options && typeof options === "object" ? options : {};
  var campaignId = opts.campaignId ? String(opts.campaignId).trim() : "";
  var positionKey = opts.positionKey ? String(opts.positionKey).trim() : "";
  var ticker = opts.ticker ? String(opts.ticker).trim().toUpperCase() : "";

  var matched = findMatchedLedgerPaperTrade(
    state.backtestPaperTrades,
    campaignId,
    positionKey,
    ticker
  );
  if (!matched) {
    var listRes = await apiJson("/api/backtest/paper-trades");
    if (listRes.ok && listRes.body && Array.isArray(listRes.body.trades)) {
      matched = findMatchedLedgerPaperTrade(
        listRes.body.trades,
        campaignId,
        positionKey,
        ticker
      );
    }
  }
  if (!matched) {
    var syncBody = await syncPaperTradesFromLedger();
    var syncedTrades =
      syncBody && Array.isArray(syncBody.trades)
        ? syncBody.trades
        : state.backtestPaperTrades;
    matched = findMatchedLedgerPaperTrade(syncedTrades, campaignId, positionKey, ticker);
  }
  if (!matched) {
    var label = ticker || campaignId || positionKey || "position";
    var warnMsg =
      "No replayable option Paper Trade found for Trade Ledger " +
      label +
      " (stock-only lots or groups > 8 legs are skipped).";
    showBanner("warn", warnMsg, { ticker: ticker || state.ticker, phase: "PAPER_TRADE" });
    setBacktestNotice("warn", warnMsg);
    return;
  }
  await activateAndReplayPaperTrade(matched);
}

async function replayPaperTradeFromList(pid) {
  var tradeId = String(pid || "").trim();
  if (!tradeId) return;
  var matched = findPaperTradeById(tradeId);
  if (!matched) {
    await loadPaperTrades();
    matched = findPaperTradeById(tradeId);
  }
  if (matched) {
    await activateAndReplayPaperTrade(matched);
    return;
  }
  setPaperTradesExpanded(false);
  state.backtestMode = "SINGLE_TRADE";
  state.backtestSource = "PAPER_TRADE";
  syncBacktestControlVisibility();
  if (dom.backtestPaperSelect) dom.backtestPaperSelect.value = tradeId;
  clearBacktestDateAndEndFilters();
  setBacktestNotice("", "");
  await runBacktestStudy();
}

async function reloadPaperTradesAndSyncQty(loaderFn, forceSync) {
  var prevId = dom.backtestPaperSelect ? dom.backtestPaperSelect.value : "";
  await loaderFn();
  var nextId = dom.backtestPaperSelect ? dom.backtestPaperSelect.value : "";
  if (
    state.backtestMode === "SINGLE_TRADE" &&
    state.backtestSource === "PAPER_TRADE" &&
    nextId &&
    (forceSync || nextId !== prevId)
  ) {
    syncSelectedPaperTradeQty();
  }
}

function wireSegGroup(groupEl, attrName, stateKey, fallback) {
  if (!groupEl) return;
  groupEl.addEventListener("click", function (ev) {
    var btn = ev.target && ev.target.closest ? ev.target.closest("[" + attrName + "]") : null;
    if (!btn) return;
    var prevMode = state.backtestMode;
    var prevSource = state.backtestSource;
    state[stateKey] = btn.getAttribute(attrName) || fallback;
    syncBacktestControlVisibility();
    if (
      (stateKey === "backtestMode" || stateKey === "backtestSource") &&
      (prevMode !== state.backtestMode || prevSource !== state.backtestSource) &&
      state.backtestMode === "SINGLE_TRADE" &&
      state.backtestSource === "PAPER_TRADE"
    ) {
      syncSelectedPaperTradeQty();
    }
  });
}

function positionInfoTooltip(btn) {
  if (!btn || !btn.classList || !btn.classList.contains("bt-info-btn")) return;
  btn.classList.remove("is-tip-left", "is-tip-right", "is-tip-below");
  if (typeof btn.getBoundingClientRect !== "function") return;
  var rect = btn.getBoundingClientRect();
  var cardRect =
    dom.backtestCard && typeof dom.backtestCard.getBoundingClientRect === "function"
      ? dom.backtestCard.getBoundingClientRect()
      : null;
  var vw = typeof window !== "undefined" && window.innerWidth ? window.innerWidth : 1280;
  var minLeft = cardRect ? Math.max(8, cardRect.left + 8) : 8;
  var maxRight = cardRect && cardRect.right ? Math.min(vw - 8, cardRect.right - 8) : vw - 8;
  var minTop = cardRect ? Math.max(8, cardRect.top + 8) : 8;
  var tipHalfW = 145;
  var tipH = 95;
  if (rect.left - tipHalfW < minLeft) {
    btn.classList.add("is-tip-left");
  } else if (rect.right + tipHalfW > maxRight) {
    btn.classList.add("is-tip-right");
  }
  if (rect.top - tipH < minTop) {
    btn.classList.add("is-tip-below");
  }
}

export function bindBacktestEvents() {
  if (dom.backtestCard) {
    dom.backtestCard.addEventListener("mouseover", function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest(".bt-info-btn") : null;
      if (btn) positionInfoTooltip(btn);
    });
    dom.backtestCard.addEventListener("focusin", function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest(".bt-info-btn") : null;
      if (btn) positionInfoTooltip(btn);
    });
  }

  wireSegGroup(dom.backtestModeGroup, "data-bt-mode", "backtestMode", "SYSTEMATIC");
  wireSegGroup(dom.backtestSourceGroup, "data-bt-source", "backtestSource", "AUTO_BUILD");
  wireSegGroup(dom.backtestPriceBasisGroup, "data-bt-price-basis", "backtestPriceBasis", "AUTO_MID_LAST_CLOSE");
  wireSegGroup(dom.backtestCloseModeGroup, "data-bt-close-mode", "backtestCloseMode", "MID");
  wireSegGroup(dom.backtestTpSlBasisGroup, "data-bt-tpsl-basis", "backtestTpSlBasis", "CREDIT_DEBIT_PCT");

  if (dom.backtestInitialCapital) {
    dom.backtestInitialCapital.addEventListener("input", syncCapitalAdequacyHint);
    dom.backtestInitialCapital.addEventListener("change", syncCapitalAdequacyHint);
  }
  if (dom.backtestQty) {
    dom.backtestQty.addEventListener("input", syncCapitalAdequacyHint);
    dom.backtestQty.addEventListener("change", syncCapitalAdequacyHint);
  }
  if (dom.backtestMatchCapitalBtn) {
    dom.backtestMatchCapitalBtn.addEventListener("click", function () {
      var spot =
        state.chainData && state.chainData.underlying_price
          ? Number(state.chainData.underlying_price)
          : 0;
      var qty = Math.max(1, parseInt(dom.backtestQty ? dom.backtestQty.value : "1", 10) || 1);
      var target =
        spot > 0
          ? Math.max(100, Math.ceil((100 * qty * spot) / 100) * 100)
          : Number(
              (dom.backtestMatchCapitalBtn.dataset &&
                dom.backtestMatchCapitalBtn.dataset.suggestedCapital) ||
                10000
            );
      if (dom.backtestInitialCapital && target >= 100) {
        dom.backtestInitialCapital.value = String(target);
      }
      syncCapitalAdequacyHint();
    });
  }

  if (dom.backtestCadenceSelect) dom.backtestCadenceSelect.addEventListener("change", syncBacktestControlVisibility);
  if (dom.backtestStrategySelect) {
    dom.backtestStrategySelect.addEventListener("change", function () {
      var strat = dom.backtestStrategySelect.value;
      if ((strat === "COVERED_CALL" || strat === "WHEEL") && dom.backtestCadenceSelect) {
        dom.backtestCadenceSelect.value = "WHEN_FLAT";
      }
      syncBacktestControlVisibility();
    });
  }
  if (dom.backtestStrikeModeSelect) {
    dom.backtestStrikeModeSelect.addEventListener("change", syncBacktestControlVisibility);
  }
  if (dom.backtestRollToggle) {
    dom.backtestRollToggle.addEventListener("change", syncBacktestControlVisibility);
  }
  if (dom.backtestForm) {
    dom.backtestForm.addEventListener("submit", function (ev) {
      ev.preventDefault();
      runBacktestStudy();
    });
  }
  if (dom.backtestRunBtn) dom.backtestRunBtn.addEventListener("click", runBacktestStudy);
  if (dom.backtestSavePaperBtn) dom.backtestSavePaperBtn.addEventListener("click", saveCurrentPaperTrade);
  if (dom.backtestImportLabBtn) dom.backtestImportLabBtn.addEventListener("click", copyStrategyLabLegsToBacktest);
  if (dom.backtestAddLegBtn) dom.backtestAddLegBtn.addEventListener("click", addCustomBacktestLeg);
  if (dom.backtestLegsBody) {
    dom.backtestLegsBody.addEventListener("click", function (ev) {
      var remBtn = ev.target && ev.target.closest ? ev.target.closest("[data-bt-leg-remove]") : null;
      if (!remBtn) return;
      var idx = parseInt(remBtn.getAttribute("data-bt-leg-remove") || "-1", 10);
      if (idx >= 0) removeCustomBacktestLeg(idx);
    });
  }
  if (dom.backtestPaperSelect) dom.backtestPaperSelect.addEventListener("change", syncSelectedPaperTradeQty);
  if (dom.backtestPaperToggle) {
    dom.backtestPaperToggle.addEventListener("click", togglePaperTradesDrawer);
  }
  if (dom.backtestPaperTickerFilter) {
    dom.backtestPaperTickerFilter.addEventListener("change", function () {
      state.backtestPaperTickerFilter = dom.backtestPaperTickerFilter.value || "ALL";
      renderPaperTradesList();
    });
  }
  if (dom.backtestPaperFilter) {
    dom.backtestPaperFilter.addEventListener("change", function () {
      reloadPaperTradesAndSyncQty(loadPaperTrades);
    });
  }
  if (dom.backtestPaperSyncLedgerBtn) {
    dom.backtestPaperSyncLedgerBtn.addEventListener("click", function () {
      reloadPaperTradesAndSyncQty(syncPaperTradesFromLedger, true);
    });
  }
  if (dom.backtestPaperRefreshBtn) {
    dom.backtestPaperRefreshBtn.addEventListener("click", function () {
      reloadPaperTradesAndSyncQty(loadPaperTrades);
    });
  }
  if (dom.backtestPaperList) {
    dom.backtestPaperList.addEventListener("click", function (ev) {
      var stopBtn = ev.target && ev.target.closest ? ev.target.closest("[data-paper-stop]") : null;
      if (stopBtn) {
        stopPaperTrade(stopBtn.getAttribute("data-paper-stop"));
        return;
      }
      var replayBtn = ev.target && ev.target.closest ? ev.target.closest("[data-paper-replay]") : null;
      if (replayBtn) {
        replayPaperTradeFromList(replayBtn.getAttribute("data-paper-replay") || "");
      }
    });
  }
  if (dom.backtestChartViewGroup) {
    dom.backtestChartViewGroup.addEventListener("click", function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest("[data-bt-chart-view]") : null;
      if (!btn) return;
      state.backtestChartView = btn.getAttribute("data-bt-chart-view") || "EQUITY";
      syncBacktestControlVisibility();
      if (state.backtestResult && state.backtestResult.simulation) {
        renderBacktestChart(state.backtestResult, themeVars());
      }
    });
  }
  if (dom.backtestTradesBody) {
    dom.backtestTradesBody.addEventListener("click", function (ev) {
      var target = ev.target;
      if (!target || !target.closest) return;
      var toggleBtn = target.closest("[data-bt-trade-toggle]");
      if (toggleBtn) {
        ev.stopPropagation();
        var toggleId = toggleBtn.getAttribute("data-bt-trade-toggle") || "";
        if (toggleId && state.backtestResult && state.backtestResult.simulation) {
          toggleBacktestTradeExpand(toggleId);
          renderTradeLog(state.backtestResult.simulation);
        }
        return;
      }
      if (target.closest(".backtest-trade-detail-row")) return;
      var row = target.closest("tr.backtest-trade-row[data-trade-id]");
      if (!row || !state.backtestResult || !state.backtestResult.simulation) return;
      state.backtestSelectedTradeId = row.getAttribute("data-trade-id") || "";
      renderTradeLog(state.backtestResult.simulation);
      renderBacktestChart(state.backtestResult, themeVars());
    });
  }
  initBacktestTablesSplitter();
  bindRobustnessEvents();
  if (dom.backtestConfigToggle && dom.backtestForm) {
    dom.backtestConfigToggle.addEventListener("click", function () {
      var nextHidden = !dom.backtestForm.hidden;
      dom.backtestForm.hidden = nextHidden;
      dom.backtestConfigToggle.setAttribute("aria-expanded", nextHidden ? "false" : "true");
      dom.backtestConfigToggle.textContent = nextHidden ? "Show Config" : "Hide Config";
    });
  }
}

export function initBacktestPanel() {
  setPaperTradesExpanded(false);
  renderCustomLegsEditor();
  applyBacktestDefaultsFromSettings();
  updateBacktestTickerBadge(state.ticker, 0);
  renderBacktestEmptyPlaceholder();
  loadPaperTrades();
}
