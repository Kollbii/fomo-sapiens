/* IBKR Options Analyzer dashboard — Shared Backtest form configuration, visibility, and sensitivity apply bridge. */

import { dom, state } from "./state.js";
import { formatExpiryIso } from "./helpers.js";
import { readCustomLegsFromUI, setBacktestNotice } from "./backtest_paper.js";

var robustnessBridge = {
  syncControls: null,
  resizeCharts: null,
};

export function registerBacktestRobustnessBridge(hooks) {
  if (!hooks || typeof hooks !== "object") return;
  if (typeof hooks.syncControls === "function") robustnessBridge.syncControls = hooks.syncControls;
  if (typeof hooks.resizeCharts === "function") robustnessBridge.resizeCharts = hooks.resizeCharts;
}

export function setSegActive(groupEl, attrName, value) {
  if (!groupEl) return;
  var buttons = groupEl.querySelectorAll("button[" + attrName + "]");
  for (var i = 0; i < buttons.length; i++) {
    var btn = buttons[i];
    var active = btn.getAttribute(attrName) === value;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  }
}

export function optionalNumberInput(el, isInt) {
  if (!el) return null;
  var raw = String(el.value || "").trim();
  if (!raw) return null;
  var n = isInt ? parseInt(raw, 10) : Number(raw);
  return Number.isNaN(n) ? null : n;
}

export function optionalFilterNumberInput(el) {
  var n = optionalNumberInput(el, false);
  return n === null || n === 0 ? null : n;
}

export function serializeLegsForRequest() {
  return readCustomLegsFromUI().map(function (leg) {
    return {
      side: leg.side,
      right: leg.right,
      expiry: formatExpiryIso(leg.expiry),
      strike: Number(leg.strike),
      qty: Math.max(1, parseInt(leg.qty || 1, 10) || 1),
    };
  });
}

export function syncCapitalAdequacyHint() {
  if (!dom.backtestCapitalAdequacy) return;
  var strat = dom.backtestStrategySelect ? dom.backtestStrategySelect.value : "BULL_PUT_SPREAD";
  var isSingleNonAuto =
    state.backtestMode === "SINGLE_TRADE" && state.backtestSource !== "AUTO_BUILD";
  var isWheelOrCc = (strat === "COVERED_CALL" || strat === "WHEEL") && !isSingleNonAuto;
  var spot =
    state.chainData && state.chainData.underlying_price
      ? Number(state.chainData.underlying_price)
      : 0;
  var qty = Math.max(1, parseInt(dom.backtestQty ? dom.backtestQty.value : "1", 10) || 1);
  var initialCap =
    Number(dom.backtestInitialCapital ? dom.backtestInitialCapital.value : "10000") || 0;
  var requiredNotional = 100 * qty * spot;

  if (!isWheelOrCc || !(spot > 0) || !(initialCap < requiredNotional)) {
    dom.backtestCapitalAdequacy.hidden = true;
    return;
  }

  var suggestedCap = Math.max(100, Math.ceil(requiredNotional / 100) * 100);
  var shareCount = 100 * qty;
  dom.backtestCapitalAdequacy.hidden = false;
  if (dom.backtestCapitalAdequacyText) {
    dom.backtestCapitalAdequacyText.textContent =
      (strat === "WHEEL" ? "Wheel" : "Covered Call") +
      " requires " +
      shareCount +
      " shares @ $" +
      spot.toFixed(2) +
      " (~$" +
      Math.round(requiredNotional).toLocaleString("en-US") +
      " notional), exceeding Initial Capital ($" +
      Math.round(initialCap).toLocaleString("en-US") +
      ").";
  }
  if (dom.backtestMatchCapitalBtn) {
    dom.backtestMatchCapitalBtn.textContent = "Size to $" + suggestedCap.toLocaleString("en-US");
    if (!dom.backtestMatchCapitalBtn.dataset) dom.backtestMatchCapitalBtn.dataset = {};
    dom.backtestMatchCapitalBtn.dataset.suggestedCapital = String(suggestedCap);
  }
}

export function syncBacktestControlVisibility() {
  var isSingle = state.backtestMode === "SINGLE_TRADE";
  var isRobustness = state.backtestMode === "ROBUSTNESS";
  var source = state.backtestSource;
  var cadence = dom.backtestCadenceSelect ? dom.backtestCadenceSelect.value : "WHEN_FLAT";
  var strat = dom.backtestStrategySelect ? dom.backtestStrategySelect.value : "BULL_PUT_SPREAD";

  if (dom.backtestSingleControls) dom.backtestSingleControls.hidden = !isSingle;

  var sysEls = document.querySelectorAll("[data-bt-systematic]");
  for (var i = 0; i < sysEls.length; i++) {
    sysEls[i].hidden = isSingle;
  }

  var sysOnlyEls = document.querySelectorAll("[data-bt-systematic-only]");
  for (var k = 0; k < sysOnlyEls.length; k++) {
    sysOnlyEls[k].hidden = isSingle || isRobustness;
  }

  var weekdayEl = document.querySelector("[data-bt-weekday]");
  if (weekdayEl) weekdayEl.hidden = isSingle || isRobustness || cadence !== "WEEKLY_DAY";

  var everyNEl = document.querySelector("[data-bt-every-n]");
  if (everyNEl) everyNEl.hidden = isSingle || isRobustness || cadence !== "EVERY_N_DAYS";

  if (dom.backtestCadenceLegacyHint) {
    dom.backtestCadenceLegacyHint.hidden =
      isSingle || isRobustness || cadence !== "WEEKLY_DAY";
  }

  var entryFiltersEl = document.querySelector("[data-bt-entry-filters]");
  var isWheelOrCc = strat === "COVERED_CALL" || strat === "WHEEL";
  if (entryFiltersEl) {
    entryFiltersEl.hidden = isSingle || !(strat === "BULL_PUT_SPREAD" || isWheelOrCc);
  }
  if (dom.backtestEntryFiltersLabel) {
    dom.backtestEntryFiltersLabel.textContent = isWheelOrCc
      ? "Credit Entry Filter"
      : "BPS Entry Filters";
  }
  var minRorWrap = document.querySelector("[data-bt-min-ror-wrap]");
  if (minRorWrap) minRorWrap.hidden = isWheelOrCc;

  if (dom.backtestWheelControls) {
    dom.backtestWheelControls.hidden = !isWheelOrCc || (isSingle && source !== "AUTO_BUILD");
  }
  var strikeMode = dom.backtestStrikeModeSelect
    ? dom.backtestStrikeModeSelect.value
    : "TARGET_DELTA";
  var targetDeltaWrap = document.querySelector("[data-bt-target-delta-wrap]");
  if (targetDeltaWrap) targetDeltaWrap.hidden = strikeMode !== "TARGET_DELTA";
  var ccItmWrap = document.querySelector("[data-bt-cc-itm-wrap]");
  if (ccItmWrap) ccItmWrap.hidden = strat !== "COVERED_CALL";
  if (dom.backtestRollCreditSelect) {
    dom.backtestRollCreditSelect.disabled = !(
      dom.backtestRollToggle && dom.backtestRollToggle.checked
    );
  }

  var entryWrap = document.querySelector("[data-bt-entry-wrap]");
  if (entryWrap) entryWrap.hidden = !isSingle || source === "PAPER_TRADE";

  var endWrap = document.querySelector("[data-bt-end-wrap]");
  if (endWrap) endWrap.hidden = !isSingle;

  var paperWrap = document.querySelector("[data-bt-paper-wrap]");
  if (paperWrap) paperWrap.hidden = !isSingle || source !== "PAPER_TRADE";

  if (dom.backtestLegsBox) {
    dom.backtestLegsBox.hidden =
      isRobustness || !(strat === "CUSTOM" || (isSingle && source === "LEGS"));
  }

  if (dom.backtestKpis) dom.backtestKpis.hidden = isRobustness;
  if (dom.backtestChartToolbar) dom.backtestChartToolbar.hidden = isRobustness;
  if (dom.backtestChartEl) dom.backtestChartEl.hidden = isRobustness;
  if (dom.backtestTablesGrid) dom.backtestTablesGrid.hidden = isRobustness;
  if (dom.backtestAssumptions) dom.backtestAssumptions.hidden = isRobustness;
  if (dom.backtestRobustnessPanel) dom.backtestRobustnessPanel.hidden = !isRobustness;

  if (dom.backtestSavePaperBtn) {
    dom.backtestSavePaperBtn.hidden = isRobustness;
    dom.backtestSavePaperBtn.disabled = isRobustness;
  }
  if (dom.backtestRunBtn) {
    dom.backtestRunBtn.textContent = isRobustness ? "RUN FULL AUDIT" : "RUN BACKTEST";
  }

  var simMode =
    state.backtestResult && state.backtestResult.simulation
      ? state.backtestResult.simulation.mode
      : null;
  var showChartViewToggle = simMode ? simMode === "SYSTEMATIC" : !isSingle;
  if (dom.backtestChartViewGroup) {
    dom.backtestChartViewGroup.hidden = isRobustness || !showChartViewToggle;
  }

  setSegActive(dom.backtestModeGroup, "data-bt-mode", state.backtestMode);
  setSegActive(dom.backtestSourceGroup, "data-bt-source", state.backtestSource);
  setSegActive(dom.backtestPriceBasisGroup, "data-bt-price-basis", state.backtestPriceBasis);
  setSegActive(dom.backtestCloseModeGroup, "data-bt-close-mode", state.backtestCloseMode);
  setSegActive(dom.backtestTpSlBasisGroup, "data-bt-tpsl-basis", state.backtestTpSlBasis);
  setSegActive(dom.backtestChartViewGroup, "data-bt-chart-view", state.backtestChartView);

  if (typeof robustnessBridge.syncControls === "function") robustnessBridge.syncControls();
  syncCapitalAdequacyHint();
  if (isRobustness && typeof robustnessBridge.resizeCharts === "function") {
    robustnessBridge.resizeCharts();
  }
}

export function buildSharedBacktestConfig() {
  var mode = state.backtestMode;
  var strat = dom.backtestStrategySelect ? dom.backtestStrategySelect.value : "BULL_PUT_SPREAD";
  var dteMinParsed = parseInt(dom.backtestDteMin ? dom.backtestDteMin.value : "30", 10);
  var dteMaxParsed = parseInt(dom.backtestDteMax ? dom.backtestDteMax.value : "60", 10);
  var cfg = {
    strategy_kind: strat,
    target_dte_min: Number.isNaN(dteMinParsed) ? 30 : dteMinParsed,
    target_dte_max: Number.isNaN(dteMaxParsed) ? 60 : dteMaxParsed,
    entry_cadence: dom.backtestCadenceSelect ? dom.backtestCadenceSelect.value : "WHEN_FLAT",
    entry_weekday: parseInt(dom.backtestWeekdaySelect ? dom.backtestWeekdaySelect.value : "4", 10),
    entry_every_n_days: parseInt(dom.backtestEveryNDays ? dom.backtestEveryNDays.value : "5", 10) || 5,
    initial_capital:
      Number(dom.backtestInitialCapital ? dom.backtestInitialCapital.value : "10000") || 10000,
    max_open_trades: parseInt(dom.backtestMaxOpen ? dom.backtestMaxOpen.value : "1", 10) || 1,
    qty: parseInt(dom.backtestQty ? dom.backtestQty.value : "1", 10) || 1,
    commission_per_contract: Number(dom.backtestCommission ? dom.backtestCommission.value : "0.65"),
    price_basis: state.backtestPriceBasis,
    close_price_mode: state.backtestCloseMode,
    tp_sl_basis: state.backtestTpSlBasis,
    profit_target_pct: optionalNumberInput(dom.backtestTpPct, false),
    stop_loss_pct: optionalNumberInput(dom.backtestSlPct, false),
    exit_dte: optionalNumberInput(dom.backtestExitDte, true),
    min_entry_credit_dollars:
      mode !== "SINGLE_TRADE" ? optionalFilterNumberInput(dom.backtestMinCredit) : null,
    min_entry_ror_pct:
      mode !== "SINGLE_TRADE" && strat === "BULL_PUT_SPREAD"
        ? optionalFilterNumberInput(dom.backtestMinRor)
        : null,
    strike_selection_mode: dom.backtestStrikeModeSelect
      ? dom.backtestStrikeModeSelect.value
      : "TARGET_DELTA",
    target_delta: Number(dom.backtestTargetDelta ? dom.backtestTargetDelta.value : "0.30") || 0.3,
    cc_strike_floor: dom.backtestCcFloorSelect ? dom.backtestCcFloorSelect.value : "COST_BASIS",
    stock_stop_mode: dom.backtestStockStopSelect
      ? dom.backtestStockStopSelect.value
      : "OPTION_ONLY",
    cc_itm_mode: dom.backtestCcItmSelect ? dom.backtestCcItmSelect.value : "CALL_AWAY_AND_REBUY",
    roll_enabled: Boolean(dom.backtestRollToggle && dom.backtestRollToggle.checked),
    roll_credit_mode: dom.backtestRollCreditSelect
      ? dom.backtestRollCreditSelect.value
      : "CREDIT_ONLY",
  };
  if (Number.isNaN(cfg.entry_weekday)) cfg.entry_weekday = 4;
  if (Number.isNaN(cfg.commission_per_contract)) cfg.commission_per_contract = 0.65;
  return cfg;
}

export var SENSITIVITY_PARAM_LABELS = {
  profit_target_pct: "Profit Target %",
  stop_loss_pct: "Stop Loss %",
  exit_dte: "Exit DTE",
  dte_bucket: "DTE Window",
  target_delta: "Target Delta",
  min_entry_credit_dollars: "Min Credit ($)",
  min_entry_ror_pct: "Min RoR (%)",
};

function applySingleSensitivityParam(paramName, rawValue) {
  if (!paramName) return;
  if (paramName === "profit_target_pct" && dom.backtestTpPct) {
    dom.backtestTpPct.value = Number(rawValue) <= 0 ? "" : String(rawValue);
  } else if (paramName === "stop_loss_pct" && dom.backtestSlPct) {
    dom.backtestSlPct.value = Number(rawValue) <= 0 ? "" : String(rawValue);
  } else if (paramName === "exit_dte" && dom.backtestExitDte) {
    dom.backtestExitDte.value = String(Math.round(Number(rawValue)));
  } else if (paramName === "dte_bucket") {
    var parts = String(rawValue || "").replace(":", "-").split("-");
    if (parts.length === 2) {
      if (dom.backtestDteMin) dom.backtestDteMin.value = String(parseInt(parts[0], 10));
      if (dom.backtestDteMax) dom.backtestDteMax.value = String(parseInt(parts[1], 10));
    }
  } else if (paramName === "target_delta" && dom.backtestTargetDelta) {
    dom.backtestTargetDelta.value = String(rawValue);
    if (dom.backtestStrikeModeSelect) {
      dom.backtestStrikeModeSelect.value = "TARGET_DELTA";
    }
  } else if (paramName === "min_entry_credit_dollars" && dom.backtestMinCredit) {
    dom.backtestMinCredit.value = Number(rawValue) <= 0 ? "" : String(rawValue);
  } else if (paramName === "min_entry_ror_pct" && dom.backtestMinRor) {
    dom.backtestMinRor.value = Number(rawValue) <= 0 ? "" : String(rawValue);
  }
}

export function applySensitivityCellToSystematic(cell) {
  if (!cell) return;
  applySingleSensitivityParam(cell.x_param, cell.x_value);
  applySingleSensitivityParam(cell.y_param, cell.y_value);
  state.backtestMode = "SYSTEMATIC";
  syncBacktestControlVisibility();
  var xLabelName = SENSITIVITY_PARAM_LABELS[cell.x_param] || cell.x_param;
  var yLabelName = SENSITIVITY_PARAM_LABELS[cell.y_param] || cell.y_param;
  setBacktestNotice(
    "info",
    "Applied cell (" +
      xLabelName +
      " = " +
      cell.x_label +
      ", " +
      yLabelName +
      " = " +
      cell.y_label +
      ") to Systematic Study controls. Click RUN BACKTEST to inspect trades."
  );
}
