/* IBKR Options Analyzer dashboard — Trade Ledger tables (roll chains, breakdowns, executions, open MTM) & splitter. */

import {
  LEDGER_SPLIT_KEY,
  dom,
  state,
} from "./state.js";
import {
  escapeHtml,
  fmtMoney,
  fmtNum,
  formatStrikeShort,
} from "./helpers.js";
import { createSplitPaneController } from "./split_pane.js";
import { schedulePlotlyResize } from "./grid_layout.js";
import { replayLedgerTradeInBacktester } from "./backtest.js";
import {
  fmtSignedMoney,
  fmtSignedQty,
  formatCompactExpiry,
  formatShortUtc,
  formatStrategyLabel,
  pnlToneClass,
} from "./ledger_chart.js";

// ------------------------------------------------------------------ Table Rendering
function buildTimelineStepHtml(step) {
  var badgeText = step.roll_label || step.action || "STEP";
  var badgeClass =
    step.action === "ROLL"
      ? "ledger-pill--rolls"
      : step.action === "CLOSE" || step.action === "EXPIRE"
        ? "ledger-pill--closed"
        : step.action === "ASSIGN" || step.action === "EXERCISE"
          ? "ledger-pill--assigned"
          : "ledger-pill--open";
  var qtyRaw = Number(step.contracts || 0);
  var qtyDecimals = Math.abs(qtyRaw - Math.round(qtyRaw)) < 1e-6 ? 0 : 2;
  var qtyUnit = step.asset_class === "STK" ? " shs" : "x";
  return (
    '<div class="ledger-timeline-step">' +
    '<span class="ledger-timeline-step-idx">#' +
    escapeHtml(step.step_index) +
    "</span>" +
    '<span class="ledger-timeline-step-ts">' +
    escapeHtml(formatShortUtc(step.executed_at)) +
    "</span>" +
    '<span><span class="ledger-pill ' +
    badgeClass +
    '">' +
    escapeHtml(badgeText) +
    "</span></span>" +
    '<span title="' +
    escapeHtml(step.summary || "") +
    '">' +
    escapeHtml(step.strike_summary || step.summary || "\u2014") +
    "</span>" +
    '<span class="ledger-timeline-step-num">' +
    escapeHtml(fmtNum(qtyRaw, qtyDecimals) + qtyUnit) +
    "</span>" +
    '<span class="ledger-timeline-step-num ' +
    pnlToneClass(step.cashflow_ex_fee) +
    '">' +
    escapeHtml(fmtSignedMoney(step.cashflow_ex_fee)) +
    "</span>" +
    '<span class="ledger-timeline-step-num ' +
    pnlToneClass(step.realized_pnl_ex_fee) +
    '">' +
    escapeHtml(fmtSignedMoney(step.realized_pnl_ex_fee)) +
    "</span>" +
    '<span class="ledger-timeline-step-num ledger-num-fee" title="' +
    escapeHtml(step.summary || "") +
    '">' +
    escapeHtml(fmtMoney(step.fees)) +
    "</span>" +
    "</div>"
  );
}

function buildCampaignTimelineRowHtml(camp) {
  var steps = camp.steps || [];
  var emptyCopy =
    camp.strategy_type === "STOCK_LOT"
      ? "No stock execution steps in this window."
      : "No individual option roll steps in this window.";
  var stepsHtml = steps.length
    ? steps.map(buildTimelineStepHtml).join("")
    : '<div class="ledger-timeline-empty">' + emptyCopy + "</div>";
  var timelinePrefix =
    camp.strategy_type === "STOCK_LOT"
      ? "Stock Execution Timeline \u2022 "
      : "Roll Chain Timeline \u2022 ";
  return (
    '<tr class="ledger-timeline-row" data-campaign-detail="' +
    escapeHtml(camp.campaign_id) +
    '">' +
    '<td colspan="9">' +
    '<div class="ledger-timeline">' +
    '<div class="ledger-timeline-title">' +
    timelinePrefix +
    escapeHtml(camp.underlying) +
    " \u2022 " +
    escapeHtml(formatStrategyLabel(camp.strategy_type)) +
    " (" +
    steps.length +
    " step" +
    (steps.length === 1 ? "" : "s") +
    ")</div>" +
    '<div class="ledger-timeline-steps">' +
    stepsHtml +
    "</div>" +
    "</div>" +
    "</td>" +
    "</tr>"
  );
}

function renderOnboardingRow(colspan, status) {
  var flexReady = Boolean(status && status.flex_configured);
  var text = flexReady
    ? "No ledger records match this window or ticker filter. Try switching timeframe to ALL or click Sync Flex / Gateway."
    : "No trade ledger data archived yet. Click Import XML / CSV to upload an IBKR Flex XML or Activity Statement CSV, or configure IBKR_FLEX_TOKEN in .env for one-click sync.";
  return '<tr><td colspan="' + colspan + '" class="ledger-table-empty">' + escapeHtml(text) + "</td></tr>";
}

function renderCampaignsTable(report, status) {
  dom.ledgerTableHead.innerHTML =
    "<tr>" +
    '<th class="text-left"></th>' +
    '<th class="text-left">Ticker</th>' +
    '<th class="text-left">Strategy</th>' +
    '<th class="text-left">Status</th>' +
    '<th class="text-left">Rolls</th>' +
    '<th class="text-left">Chain Summary</th>' +
    '<th class="num">Net Credit</th>' +
    '<th class="num">Realized P&amp;L</th>' +
    '<th class="num">Fees</th>' +
    "</tr>";

  var camps = report.campaigns || [];
  if (!camps.length) {
    dom.ledgerTableBody.innerHTML = renderOnboardingRow(9, status);
    return;
  }

  var html = "";
  for (var i = 0; i < camps.length; i++) {
    var c = camps[i];
    var expanded = Boolean(state.ledgerExpandedIds[c.campaign_id]);
    var statusMod = "ledger-pill--" + String(c.status || "OPEN").toLowerCase();
    var hasSteps = Boolean(c.steps && c.steps.length);
    var rollsHtml =
      c.roll_count > 0
        ? '<span class="ledger-pill ledger-pill--rolls">' +
          c.roll_count +
          " roll" +
          (c.roll_count === 1 ? "" : "s") +
          "</span>"
        : '<span class="ledger-num-fee">\u2014</span>';
    var chainSummary =
      c.current_summary && c.current_summary !== c.initial_summary
        ? c.initial_summary + " \u2192 " + c.current_summary
        : c.initial_summary;
    var totalPnl =
      Number(c.realized_pnl_ex_fee || 0) +
      (report.include_stock_gain ? Number(c.stock_realized_pnl_ex_fee || 0) : 0);
    var pnlSub =
      report.include_stock_gain && Math.abs(Number(c.stock_realized_pnl_ex_fee || 0)) > 1e-6
        ? '<span class="ledger-subnote">Opt ' +
          escapeHtml(fmtSignedMoney(c.realized_pnl_ex_fee)) +
          " / Stk " +
          escapeHtml(fmtSignedMoney(c.stock_realized_pnl_ex_fee)) +
          "</span>"
        : "";

    var campaignReplayHtml =
      c.status === "OPEN" && c.strategy_type !== "STOCK_LOT"
        ? ' <button type="button" class="btn btn-xs ledger-replay-btn" data-ledger-replay-campaign="' +
          escapeHtml(c.campaign_id) +
          '" data-ledger-replay-ticker="' +
          escapeHtml(c.underlying) +
          '" title="Replay P&L history in Backtester">Replay</button>'
        : "";
    html +=
      '<tr class="ledger-data-row ledger-campaign-row' +
      (expanded ? " is-expanded" : "") +
      '" data-campaign-row="' +
      escapeHtml(c.campaign_id) +
      '">' +
      '<td class="text-left">' +
      '<button type="button" class="ledger-expand-btn" data-campaign-toggle="' +
      escapeHtml(c.campaign_id) +
      '" aria-expanded="' +
      (expanded ? "true" : "false") +
      '" aria-label="' +
      (c.strategy_type === "STOCK_LOT"
        ? "Toggle stock execution timeline"
        : "Toggle roll chain timeline") +
      '"' +
      (hasSteps ? "" : " disabled") +
      ">" +
      (expanded ? "\u25BC" : "\u25B6") +
      "</button></td>" +
      '<td class="text-left"><strong>' +
      escapeHtml(c.underlying) +
      "</strong></td>" +
      '<td class="text-left"><span class="ledger-pill">' +
      escapeHtml(formatStrategyLabel(c.strategy_type)) +
      "</span></td>" +
      '<td class="text-left"><span class="ledger-pill ' +
      escapeHtml(statusMod) +
      '">' +
      escapeHtml(c.status) +
      "</span>" +
      campaignReplayHtml +
      "</td>" +
      '<td class="text-left">' +
      rollsHtml +
      "</td>" +
      '<td class="text-left ledger-chain-summary" title="' +
      escapeHtml(chainSummary) +
      '">' +
      escapeHtml(chainSummary) +
      "</td>" +
      '<td class="num ' +
      pnlToneClass(c.net_premium_ex_fee) +
      '">' +
      escapeHtml(fmtSignedMoney(c.net_premium_ex_fee)) +
      "</td>" +
      '<td class="num ' +
      pnlToneClass(totalPnl) +
      '">' +
      escapeHtml(fmtSignedMoney(totalPnl)) +
      pnlSub +
      "</td>" +
      '<td class="num ledger-num-fee">' +
      escapeHtml(fmtMoney(c.fees)) +
      "</td>" +
      "</tr>";

    if (expanded) {
      html += buildCampaignTimelineRowHtml(c);
    }
  }
  dom.ledgerTableBody.innerHTML = html;
}

function renderBreakdownTable(report, status) {
  var groupColLabel = report.group_by === "strategy" ? "Strategy" : "Ticker";
  dom.ledgerTableHead.innerHTML =
    "<tr>" +
    '<th class="text-left">' +
    groupColLabel +
    "</th>" +
    '<th class="num">Trades</th>' +
    '<th class="num">Rolls</th>' +
    '<th class="num">Win Rate</th>' +
    '<th class="num">Net Premium</th>' +
    '<th class="num">Realized P&amp;L</th>' +
    '<th class="num">Fees</th>' +
    "</tr>";

  var rows = report.breakdowns || [];
  if (!rows.length) {
    dom.ledgerTableBody.innerHTML = renderOnboardingRow(7, status);
    return;
  }

  var html = "";
  for (var i = 0; i < rows.length; i++) {
    var r = rows[i];
    var totalPnl =
      Number(r.realized_pnl_ex_fee || 0) +
      (report.include_stock_gain ? Number(r.stock_realized_pnl_ex_fee || 0) : 0);
    var wrTxt =
      r.win_rate_pct !== null && r.win_rate_pct !== undefined
        ? fmtNum(r.win_rate_pct, 1) + "% (" + r.win_count + "W/" + r.loss_count + "L)"
        : "\u2014";
    html +=
      '<tr class="ledger-data-row">' +
      '<td class="text-left"><strong>' +
      escapeHtml(r.label) +
      "</strong></td>" +
      '<td class="num">' +
      escapeHtml(String(r.trade_count)) +
      "</td>" +
      '<td class="num">' +
      escapeHtml(String(r.roll_count)) +
      "</td>" +
      '<td class="num">' +
      escapeHtml(wrTxt) +
      "</td>" +
      '<td class="num ' +
      pnlToneClass(r.net_premium_ex_fee) +
      '">' +
      escapeHtml(fmtSignedMoney(r.net_premium_ex_fee)) +
      "</td>" +
      '<td class="num ' +
      pnlToneClass(totalPnl) +
      '">' +
      escapeHtml(fmtSignedMoney(totalPnl)) +
      "</td>" +
      '<td class="num ledger-num-fee">' +
      escapeHtml(fmtMoney(r.fees)) +
      "</td>" +
      "</tr>";
  }
  dom.ledgerTableBody.innerHTML = html;
}

function renderExecutionsTable(report, status) {
  dom.ledgerTableHead.innerHTML =
    "<tr>" +
    '<th class="text-left">Executed UTC</th>' +
    '<th class="text-left">Ticker</th>' +
    '<th class="text-left">Strategy / Symbol</th>' +
    '<th class="text-left">Side</th>' +
    '<th class="num">Qty</th>' +
    '<th class="num">Price</th>' +
    '<th class="num">Proceeds (Ex-Fee)</th>' +
    '<th class="num">Fees</th>' +
    '<th class="text-left">O/C</th>' +
    '<th class="text-left">Event</th>' +
    '<th class="text-left">Source</th>' +
    "</tr>";

  var execs = report.executions || [];
  if (!execs.length) {
    dom.ledgerTableBody.innerHTML = renderOnboardingRow(11, status);
    return;
  }

  var html = "";
  for (var i = 0; i < execs.length; i++) {
    var ex = execs[i];
    var sideCls = ex.side === "SLD" ? "ledger-num-pos" : "ledger-num-neg";
    html +=
      '<tr class="ledger-data-row">' +
      '<td class="text-left">' +
      escapeHtml(formatShortUtc(ex.executed_at)) +
      "</td>" +
      '<td class="text-left"><strong>' +
      escapeHtml(ex.underlying) +
      "</strong></td>" +
      '<td class="text-left">' +
      escapeHtml(ex.symbol) +
      '<span class="ledger-subnote">' +
      escapeHtml(formatStrategyLabel(ex.strategy_type)) +
      "</span></td>" +
      '<td class="text-left ' +
      sideCls +
      '">' +
      escapeHtml(ex.side) +
      "</td>" +
      '<td class="num">' +
      escapeHtml(fmtNum(ex.quantity, Math.abs(ex.quantity - Math.round(ex.quantity)) < 1e-6 ? 0 : 2)) +
      "</td>" +
      '<td class="num">' +
      escapeHtml(fmtMoney(ex.price)) +
      "</td>" +
      '<td class="num ' +
      pnlToneClass(ex.proceeds_ex_fee) +
      '">' +
      escapeHtml(fmtSignedMoney(ex.proceeds_ex_fee)) +
      "</td>" +
      '<td class="num ledger-num-fee">' +
      escapeHtml(fmtMoney(ex.commission)) +
      "</td>" +
      '<td class="text-left">' +
      escapeHtml(ex.open_close || "\u2014") +
      "</td>" +
      '<td class="text-left"><span class="ledger-pill">' +
      escapeHtml(ex.event_code) +
      "</span></td>" +
      '<td class="text-left">' +
      escapeHtml(ex.source) +
      "</td>" +
      "</tr>";
  }
  dom.ledgerTableBody.innerHTML = html;
}

function renderOpenMtmTable(report, status) {
  dom.ledgerTableHead.innerHTML =
    "<tr>" +
    '<th class="text-left">Symbol</th>' +
    '<th class="text-left">Strategy</th>' +
    '<th class="num">Qty</th>' +
    '<th class="num">Avg Cost</th>' +
    '<th class="num">Mark Price</th>' +
    '<th class="text-left">Source</th>' +
    '<th class="num">Market Value</th>' +
    '<th class="num">Unrealized P&amp;L</th>' +
    '<th class="num">Fees</th>' +
    "</tr>";

  var positions = report.open_positions || [];
  if (!positions.length) {
    dom.ledgerTableBody.innerHTML = renderOnboardingRow(9, status);
    return;
  }

  var html = "";
  for (var i = 0; i < positions.length; i++) {
    var op = positions[i];
    var srcMod =
      op.mark_source === "LIVE_GATEWAY"
        ? "ledger-pill--live"
        : op.mark_source === "FLEX_MARK"
          ? "ledger-pill--flex"
          : "ledger-pill--none";
    var subDesc =
      op.asset_class === "OPT" && op.expiry
        ? formatCompactExpiry(op.expiry) +
          " " +
          formatStrikeShort(op.strike, "") +
          (op.right || "")
        : op.asset_class;
    var opReplayHtml = "";
    if (op.asset_class === "OPT") {
      var replayTargetAttr = op.campaign_id
        ? 'data-ledger-replay-campaign="' + escapeHtml(op.campaign_id) + '"'
        : 'data-ledger-replay-pos="' + escapeHtml(op.position_key) + '"';
      opReplayHtml =
        ' <button type="button" class="btn btn-xs ledger-replay-btn" ' +
        replayTargetAttr +
        ' data-ledger-replay-ticker="' +
        escapeHtml(op.underlying) +
        '" title="Replay P&L history in Backtester">Replay</button>';
    }
    html +=
      '<tr class="ledger-data-row">' +
      '<td class="text-left"><strong>' +
      escapeHtml(op.symbol) +
      '</strong><span class="ledger-subnote">' +
      escapeHtml(subDesc) +
      "</span></td>" +
      '<td class="text-left"><span class="ledger-pill">' +
      escapeHtml(formatStrategyLabel(op.strategy_type)) +
      "</span>" +
      opReplayHtml +
      "</td>" +
      '<td class="num ' +
      pnlToneClass(op.quantity) +
      '">' +
      escapeHtml(fmtSignedQty(op.quantity)) +
      "</td>" +
      '<td class="num">' +
      escapeHtml(fmtMoney(op.avg_cost_price)) +
      "</td>" +
      '<td class="num">' +
      escapeHtml(op.mark_price !== null && op.mark_price !== undefined ? fmtMoney(op.mark_price) : "\u2014") +
      "</td>" +
      '<td class="text-left"><span class="ledger-pill ' +
      srcMod +
      '">' +
      escapeHtml(op.mark_source) +
      "</span></td>" +
      '<td class="num">' +
      escapeHtml(
        op.market_value !== null && op.market_value !== undefined
          ? fmtSignedMoney(op.market_value)
          : "\u2014"
      ) +
      "</td>" +
      '<td class="num ' +
      pnlToneClass(op.unrealized_pnl_ex_fee) +
      '">' +
      escapeHtml(fmtSignedMoney(op.unrealized_pnl_ex_fee)) +
      "</td>" +
      '<td class="num ledger-num-fee">' +
      escapeHtml(fmtMoney(op.fees)) +
      "</td>" +
      "</tr>";
  }
  dom.ledgerTableBody.innerHTML = html;
}

export function renderLedgerTable(payload) {
  if (!dom.ledgerTableHead || !dom.ledgerTableBody || !payload || !payload.report) return;
  var report = payload.report;
  var status = payload.status || null;
  if (report.view === "open_mtm") {
    renderOpenMtmTable(report, status);
  } else if (report.group_by === "strategy" || report.group_by === "ticker") {
    renderBreakdownTable(report, status);
  } else if (report.group_by === "executions") {
    renderExecutionsTable(report, status);
  } else {
    renderCampaignsTable(report, status);
  }
}

export function toggleCampaignExpand(campaignId) {
  if (!campaignId) return;
  if (state.ledgerExpandedIds[campaignId]) {
    delete state.ledgerExpandedIds[campaignId];
  } else {
    state.ledgerExpandedIds[campaignId] = true;
  }
  if (state.ledgerData) {
    renderLedgerTable(state.ledgerData);
  }
}

export function triggerLedgerReplay(options) {
  return replayLedgerTradeInBacktester(options);
}

// ------------------------------------------------------------------ Split-Pane Resizer
export var DEFAULT_LEDGER_SPLIT_PCT = 34;
export var MIN_LEDGER_SPLIT_PCT = 22;
export var MAX_LEDGER_SPLIT_PCT = 62;

var ledgerSplitCtrl = createSplitPaneController({
  defaultPct: DEFAULT_LEDGER_SPLIT_PCT,
  minPct: MIN_LEDGER_SPLIT_PCT,
  maxPct: MAX_LEDGER_SPLIT_PCT,
  storageKey: LEDGER_SPLIT_KEY,
  cssVar: "--ledger-chart-col",
  wiredFlag: "ledgerSplitterWired",
  getGrid: function () {
    return dom.ledgerSplit;
  },
  getSplitter: function () {
    return dom.ledgerSplitSplitter;
  },
  getStatePct: function () {
    return state.ledgerSplitPct;
  },
  setStatePct: function (val) {
    state.ledgerSplitPct = val;
  },
  onResize: function () {
    schedulePlotlyResize(dom.ledgerChartEl);
  },
});

export function clampLedgerSplitPct(pct) {
  return ledgerSplitCtrl.clamp(pct);
}

export function computeLedgerSplitPct(clientX, splitRect) {
  return ledgerSplitCtrl.compute(clientX, splitRect);
}

export function readLedgerSplitPref() {
  return ledgerSplitCtrl.readPref();
}

export function writeLedgerSplitPref(pct) {
  return ledgerSplitCtrl.writePref(pct);
}

export function clearLedgerSplitPref() {
  ledgerSplitCtrl.clearPref();
}

export function applyLedgerSplitPct(pct) {
  return ledgerSplitCtrl.apply(pct);
}

export function initLedgerSplitter() {
  ledgerSplitCtrl.init();
}
