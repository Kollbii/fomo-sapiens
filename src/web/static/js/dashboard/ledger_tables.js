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

// ------------------------------------------------------------------ Filtering, Sorting & CSV
function normalizeSearchQuery(raw) {
  return String(raw || "").trim().toLowerCase();
}

function matchesSearchParts(parts, query) {
  if (!query) return true;
  var haystack = parts
    .filter(function (p) {
      return p !== null && p !== undefined && p !== "";
    })
    .join(" ")
    .toLowerCase();
  return haystack.indexOf(query) !== -1;
}

export function filterCampaigns(camps) {
  var list = Array.isArray(camps) ? camps : [];
  var statusFilter = String(state.ledgerStatusFilter || "ALL").toUpperCase();
  var query = normalizeSearchQuery(state.ledgerSearchQuery);
  return list.filter(function (c) {
    if (statusFilter !== "ALL" && String(c.status || "").toUpperCase() !== statusFilter) {
      return false;
    }
    if (!query) return true;
    var stepText = (c.steps || [])
      .map(function (s) {
        return (s.strike_summary || "") + " " + (s.summary || "");
      })
      .join(" ");
    return matchesSearchParts(
      [
        c.underlying,
        c.strategy_type,
        formatStrategyLabel(c.strategy_type),
        c.status,
        c.initial_summary,
        c.current_summary,
        stepText,
      ],
      query
    );
  });
}

export function filterBreakdowns(rows) {
  var list = Array.isArray(rows) ? rows : [];
  var query = normalizeSearchQuery(state.ledgerSearchQuery);
  if (!query) return list.slice();
  return list.filter(function (r) {
    return matchesSearchParts([r.key, r.label, formatStrategyLabel(r.key)], query);
  });
}

export function filterExecutions(execs) {
  var list = Array.isArray(execs) ? execs : [];
  var query = normalizeSearchQuery(state.ledgerSearchQuery);
  if (!query) return list.slice();
  return list.filter(function (ex) {
    return matchesSearchParts(
      [
        ex.underlying,
        ex.symbol,
        ex.strategy_type,
        formatStrategyLabel(ex.strategy_type),
        ex.side,
        ex.event_code,
        ex.source,
        ex.executed_at,
      ],
      query
    );
  });
}

export function filterOpenPositions(positions) {
  var list = Array.isArray(positions) ? positions : [];
  var query = normalizeSearchQuery(state.ledgerSearchQuery);
  if (!query) return list.slice();
  return list.filter(function (op) {
    return matchesSearchParts(
      [
        op.underlying,
        op.symbol,
        op.strategy_type,
        formatStrategyLabel(op.strategy_type),
        op.expiry,
        op.strike,
        op.right,
        op.mark_source,
      ],
      query
    );
  });
}

function isSortNullish(val) {
  if (val === null || val === undefined || val === "") return true;
  if (typeof val === "number" && Number.isNaN(val)) return true;
  return false;
}

export function sortRows(rows, colKey, dir, getters) {
  if (!Array.isArray(rows)) return [];
  if (!colKey || !getters || typeof getters[colKey] !== "function") {
    return rows.slice();
  }
  var getter = getters[colKey];
  var factor = dir === "asc" ? 1 : -1;
  var wrapped = rows.map(function (row, idx) {
    return { row: row, idx: idx, val: getter(row) };
  });
  wrapped.sort(function (a, b) {
    var aNull = isSortNullish(a.val);
    var bNull = isSortNullish(b.val);
    if (aNull && bNull) return a.idx - b.idx;
    if (aNull) return 1;
    if (bNull) return -1;
    if (typeof a.val === "number" && typeof b.val === "number") {
      if (a.val !== b.val) return (a.val - b.val) * factor;
      return a.idx - b.idx;
    }
    var cmp = String(a.val).localeCompare(String(b.val), undefined, { sensitivity: "base" });
    if (cmp !== 0) return cmp * factor;
    return a.idx - b.idx;
  });
  return wrapped.map(function (item) {
    return item.row;
  });
}

function buildSortableHeaderCell(label, colKey, alignClass, defaultDir) {
  var sortState = state.ledgerSort || { col: null, dir: "desc" };
  var isActive = sortState.col === colKey;
  var ariaSort = isActive ? (sortState.dir === "asc" ? "ascending" : "descending") : "none";
  var ind = isActive ? (sortState.dir === "asc" ? "\u25B2" : "\u25BC") : "\u21C5";
  return (
    '<th class="' +
    alignClass +
    '" aria-sort="' +
    ariaSort +
    '">' +
    '<button type="button" class="ledger-th-sort-btn" data-ledger-sort="' +
    escapeHtml(colKey) +
    '" data-ledger-default-dir="' +
    escapeHtml(defaultDir || "desc") +
    '">' +
    escapeHtml(label) +
    '<span class="ledger-sort-ind" aria-hidden="true">' +
    ind +
    "</span></button></th>"
  );
}

export function sortLedgerByColumn(colKey, defaultDir) {
  if (!colKey) return;
  var initialDir = defaultDir === "asc" ? "asc" : "desc";
  var oppositeDir = initialDir === "asc" ? "desc" : "asc";
  var cur = state.ledgerSort || { col: null, dir: "desc" };
  if (cur.col !== colKey) {
    state.ledgerSort = { col: colKey, dir: initialDir };
  } else if (cur.dir === initialDir) {
    state.ledgerSort = { col: colKey, dir: oppositeDir };
  } else {
    state.ledgerSort = { col: null, dir: "desc" };
  }
  if (state.ledgerData) {
    renderLedgerTable(state.ledgerData);
  }
}

function syncExpandAllButtonLabel(visibleCampaigns) {
  if (!dom.ledgerExpandAllBtn) return;
  var expandable = (visibleCampaigns || []).filter(function (c) {
    return Boolean(c.steps && c.steps.length);
  });
  dom.ledgerExpandAllBtn.disabled = expandable.length === 0;
  var allExpanded =
    expandable.length > 0 &&
    expandable.every(function (c) {
      return Boolean(state.ledgerExpandedIds[c.campaign_id]);
    });
  dom.ledgerExpandAllBtn.textContent = allExpanded ? "Collapse All" : "Expand All";
}

export function toggleAllCampaignsExpand() {
  if (!state.ledgerData || !state.ledgerData.report) return;
  var visible = filterCampaigns(state.ledgerData.report.campaigns || []);
  var expandable = visible.filter(function (c) {
    return Boolean(c.steps && c.steps.length);
  });
  if (!expandable.length) return;
  var allExpanded = expandable.every(function (c) {
    return Boolean(state.ledgerExpandedIds[c.campaign_id]);
  });
  for (var i = 0; i < expandable.length; i++) {
    var cid = expandable[i].campaign_id;
    if (allExpanded) {
      delete state.ledgerExpandedIds[cid];
    } else {
      state.ledgerExpandedIds[cid] = true;
    }
  }
  renderLedgerTable(state.ledgerData);
}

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
  var headHtml = steps.length
    ? '<div class="ledger-timeline-head">' +
      "<span>#</span>" +
      "<span>Executed UTC</span>" +
      "<span>Action</span>" +
      "<span>Strikes</span>" +
      '<span class="ledger-timeline-head-num">Qty</span>' +
      '<span class="ledger-timeline-head-num">Cashflow</span>' +
      '<span class="ledger-timeline-head-num">' +
      escapeHtml("Realized P&L") +
      "</span>" +
      '<span class="ledger-timeline-head-num">Fees</span>' +
      "</div>"
    : "";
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
    headHtml +
    '<div class="ledger-timeline-steps">' +
    stepsHtml +
    "</div>" +
    "</div>" +
    "</td>" +
    "</tr>"
  );
}

function renderOnboardingRow(colspan, status, hasRawRows) {
  if (hasRawRows) {
    return (
      '<tr><td colspan="' +
      colspan +
      '" class="ledger-table-empty">No ledger rows match the current search or status filter.</td></tr>'
    );
  }
  var flexReady = Boolean(status && status.flex_configured);
  var text = flexReady
    ? "No ledger records match this window or ticker filter. Try switching timeframe to ALL or click Sync Flex / Gateway."
    : "No trade ledger data archived yet. Click Import XML / CSV to upload an IBKR Flex XML or Activity Statement CSV, or configure IBKR_FLEX_TOKEN in .env for one-click sync.";
  return '<tr><td colspan="' + colspan + '" class="ledger-table-empty">' + escapeHtml(text) + "</td></tr>";
}

function buildDeskJumpBtnHtml(ticker) {
  if (!ticker) return "";
  return (
    ' <button type="button" class="btn btn-xs ledger-desk-btn" data-ledger-desk-ticker="' +
    escapeHtml(ticker) +
    '" title="' +
    escapeHtml("Inspect chain & walls on Ticker Desk") +
    '">Desk</button>'
  );
}

function campaignSortGetters(includeStockGain) {
  return {
    underlying: function (c) {
      return c.underlying;
    },
    strategy: function (c) {
      return formatStrategyLabel(c.strategy_type);
    },
    status: function (c) {
      return c.status;
    },
    roll_count: function (c) {
      return Number(c.roll_count || 0);
    },
    chain_summary: function (c) {
      return c.current_summary && c.current_summary !== c.initial_summary
        ? c.initial_summary + " \u2192 " + c.current_summary
        : c.initial_summary;
    },
    net_premium_ex_fee: function (c) {
      return Number(c.net_premium_ex_fee || 0);
    },
    realized_pnl: function (c) {
      return (
        Number(c.realized_pnl_ex_fee || 0) +
        (includeStockGain ? Number(c.stock_realized_pnl_ex_fee || 0) : 0)
      );
    },
    fees: function (c) {
      return Number(c.fees || 0);
    },
  };
}

function getVisibleCampaigns(report) {
  var filtered = filterCampaigns(report.campaigns || []);
  var sortState = state.ledgerSort || { col: null, dir: "desc" };
  return sortRows(
    filtered,
    sortState.col,
    sortState.dir,
    campaignSortGetters(Boolean(report.include_stock_gain))
  );
}

function renderCampaignsTable(report, status) {
  dom.ledgerTableHead.innerHTML =
    "<tr>" +
    '<th class="text-left"></th>' +
    buildSortableHeaderCell("Ticker", "underlying", "text-left", "asc") +
    buildSortableHeaderCell("Strategy", "strategy", "text-left", "asc") +
    buildSortableHeaderCell("Status", "status", "text-left", "asc") +
    buildSortableHeaderCell("Rolls", "roll_count", "text-left", "desc") +
    buildSortableHeaderCell("Chain Summary", "chain_summary", "text-left", "asc") +
    buildSortableHeaderCell("Net Credit", "net_premium_ex_fee", "num", "desc") +
    buildSortableHeaderCell("Realized P&L", "realized_pnl", "num", "desc") +
    buildSortableHeaderCell("Fees", "fees", "num", "desc") +
    "</tr>";

  var rawCamps = report.campaigns || [];
  var camps = getVisibleCampaigns(report);
  syncExpandAllButtonLabel(camps);
  if (!camps.length) {
    dom.ledgerTableBody.innerHTML = renderOnboardingRow(9, status, rawCamps.length > 0);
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
    var deskBtnHtml = buildDeskJumpBtnHtml(c.underlying);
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
      "</strong>" +
      deskBtnHtml +
      "</td>" +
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

function breakdownSortGetters(includeStockGain) {
  return {
    label: function (r) {
      return r.label;
    },
    trade_count: function (r) {
      return Number(r.trade_count || 0);
    },
    roll_count: function (r) {
      return Number(r.roll_count || 0);
    },
    win_rate_pct: function (r) {
      return r.win_rate_pct !== null && r.win_rate_pct !== undefined
        ? Number(r.win_rate_pct)
        : null;
    },
    net_premium_ex_fee: function (r) {
      return Number(r.net_premium_ex_fee || 0);
    },
    realized_pnl: function (r) {
      return (
        Number(r.realized_pnl_ex_fee || 0) +
        (includeStockGain ? Number(r.stock_realized_pnl_ex_fee || 0) : 0)
      );
    },
    fees: function (r) {
      return Number(r.fees || 0);
    },
  };
}

function getVisibleBreakdowns(report) {
  var filtered = filterBreakdowns(report.breakdowns || []);
  var sortState = state.ledgerSort || { col: null, dir: "desc" };
  return sortRows(
    filtered,
    sortState.col,
    sortState.dir,
    breakdownSortGetters(Boolean(report.include_stock_gain))
  );
}

function renderBreakdownTable(report, status) {
  var groupColLabel = report.group_by === "strategy" ? "Strategy" : "Ticker";
  dom.ledgerTableHead.innerHTML =
    "<tr>" +
    buildSortableHeaderCell(groupColLabel, "label", "text-left", "asc") +
    buildSortableHeaderCell("Trades", "trade_count", "num", "desc") +
    buildSortableHeaderCell("Rolls", "roll_count", "num", "desc") +
    buildSortableHeaderCell("Win Rate", "win_rate_pct", "num", "desc") +
    buildSortableHeaderCell("Net Premium", "net_premium_ex_fee", "num", "desc") +
    buildSortableHeaderCell("Realized P&L", "realized_pnl", "num", "desc") +
    buildSortableHeaderCell("Fees", "fees", "num", "desc") +
    "</tr>";

  var rawRows = report.breakdowns || [];
  var rows = getVisibleBreakdowns(report);
  if (!rows.length) {
    dom.ledgerTableBody.innerHTML = renderOnboardingRow(7, status, rawRows.length > 0);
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
    var deskBtnHtml = report.group_by === "ticker" ? buildDeskJumpBtnHtml(r.key || r.label) : "";
    html +=
      '<tr class="ledger-data-row">' +
      '<td class="text-left"><strong>' +
      escapeHtml(r.label) +
      "</strong>" +
      deskBtnHtml +
      "</td>" +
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

function executionSortGetters() {
  return {
    executed_at: function (ex) {
      return ex.executed_at;
    },
    underlying: function (ex) {
      return ex.underlying;
    },
    symbol: function (ex) {
      return ex.symbol;
    },
    side: function (ex) {
      return ex.side;
    },
    quantity: function (ex) {
      return Number(ex.quantity || 0);
    },
    price: function (ex) {
      return Number(ex.price || 0);
    },
    proceeds_ex_fee: function (ex) {
      return Number(ex.proceeds_ex_fee || 0);
    },
    commission: function (ex) {
      return Number(ex.commission || 0);
    },
    open_close: function (ex) {
      return ex.open_close || "";
    },
    event_code: function (ex) {
      return ex.event_code;
    },
    source: function (ex) {
      return ex.source;
    },
  };
}

function getVisibleExecutions(report) {
  var filtered = filterExecutions(report.executions || []);
  var sortState = state.ledgerSort || { col: null, dir: "desc" };
  return sortRows(filtered, sortState.col, sortState.dir, executionSortGetters());
}

function renderExecutionsTable(report, status) {
  dom.ledgerTableHead.innerHTML =
    "<tr>" +
    buildSortableHeaderCell("Executed UTC", "executed_at", "text-left", "desc") +
    buildSortableHeaderCell("Ticker", "underlying", "text-left", "asc") +
    buildSortableHeaderCell("Strategy / Symbol", "symbol", "text-left", "asc") +
    buildSortableHeaderCell("Side", "side", "text-left", "asc") +
    buildSortableHeaderCell("Qty", "quantity", "num", "desc") +
    buildSortableHeaderCell("Price", "price", "num", "desc") +
    buildSortableHeaderCell("Proceeds (Ex-Fee)", "proceeds_ex_fee", "num", "desc") +
    buildSortableHeaderCell("Fees", "commission", "num", "desc") +
    buildSortableHeaderCell("O/C", "open_close", "text-left", "asc") +
    buildSortableHeaderCell("Event", "event_code", "text-left", "asc") +
    buildSortableHeaderCell("Source", "source", "text-left", "asc") +
    "</tr>";

  var rawExecs = report.executions || [];
  var execs = getVisibleExecutions(report);
  if (!execs.length) {
    dom.ledgerTableBody.innerHTML = renderOnboardingRow(11, status, rawExecs.length > 0);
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

function openPositionSortGetters() {
  return {
    symbol: function (op) {
      return op.symbol;
    },
    strategy: function (op) {
      return formatStrategyLabel(op.strategy_type);
    },
    dte: function (op) {
      return op.dte !== null && op.dte !== undefined ? Number(op.dte) : null;
    },
    quantity: function (op) {
      return Number(op.quantity || 0);
    },
    avg_cost_price: function (op) {
      return Number(op.avg_cost_price || 0);
    },
    mark_price: function (op) {
      return op.mark_price !== null && op.mark_price !== undefined ? Number(op.mark_price) : null;
    },
    mark_source: function (op) {
      return op.mark_source;
    },
    market_value: function (op) {
      return op.market_value !== null && op.market_value !== undefined
        ? Number(op.market_value)
        : null;
    },
    unrealized_pnl_ex_fee: function (op) {
      return op.unrealized_pnl_ex_fee !== null && op.unrealized_pnl_ex_fee !== undefined
        ? Number(op.unrealized_pnl_ex_fee)
        : null;
    },
    profit_captured_pct: function (op) {
      return op.profit_captured_pct !== null && op.profit_captured_pct !== undefined
        ? Number(op.profit_captured_pct)
        : null;
    },
    fees: function (op) {
      return Number(op.fees || 0);
    },
  };
}

function getVisibleOpenPositions(report) {
  var filtered = filterOpenPositions(report.open_positions || []);
  var sortState = state.ledgerSort || { col: null, dir: "desc" };
  return sortRows(filtered, sortState.col, sortState.dir, openPositionSortGetters());
}

function renderOpenMtmTable(report, status) {
  dom.ledgerTableHead.innerHTML =
    "<tr>" +
    buildSortableHeaderCell("Symbol", "symbol", "text-left", "asc") +
    buildSortableHeaderCell("Strategy", "strategy", "text-left", "asc") +
    buildSortableHeaderCell("DTE", "dte", "num", "asc") +
    buildSortableHeaderCell("Qty", "quantity", "num", "desc") +
    buildSortableHeaderCell("Avg Cost", "avg_cost_price", "num", "desc") +
    buildSortableHeaderCell("Mark Price", "mark_price", "num", "desc") +
    buildSortableHeaderCell("Source", "mark_source", "text-left", "asc") +
    buildSortableHeaderCell("Market Value", "market_value", "num", "desc") +
    buildSortableHeaderCell("Unrealized P&L", "unrealized_pnl_ex_fee", "num", "desc") +
    buildSortableHeaderCell("% Capt.", "profit_captured_pct", "num", "desc") +
    buildSortableHeaderCell("Fees", "fees", "num", "desc") +
    "</tr>";

  var rawPositions = report.open_positions || [];
  var positions = getVisibleOpenPositions(report);
  if (!positions.length) {
    dom.ledgerTableBody.innerHTML = renderOnboardingRow(11, status, rawPositions.length > 0);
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
    var deskBtnHtml = buildDeskJumpBtnHtml(op.underlying);

    var dteText = "\u2014";
    var dteCls = "";
    if (op.dte !== null && op.dte !== undefined && !Number.isNaN(Number(op.dte))) {
      var dteNum = Number(op.dte);
      dteText = dteNum + "d";
      if (dteNum <= 7) dteCls = " ledger-dte-urgent";
      else if (dteNum <= 14) dteCls = " ledger-dte-soon";
    }

    var capText = "\u2014";
    var capCls = "";
    if (
      op.profit_captured_pct !== null &&
      op.profit_captured_pct !== undefined &&
      !Number.isNaN(Number(op.profit_captured_pct))
    ) {
      var capVal = Number(op.profit_captured_pct);
      capText = fmtNum(capVal, 1) + "%";
      if (op.asset_class === "OPT" && Number(op.quantity || 0) < 0 && capVal >= 50) {
        capCls = " ledger-captured-ready";
      } else {
        capCls = " " + pnlToneClass(capVal);
      }
    }

    html +=
      '<tr class="ledger-data-row">' +
      '<td class="text-left"><strong>' +
      escapeHtml(op.symbol) +
      "</strong>" +
      deskBtnHtml +
      '<span class="ledger-subnote">' +
      escapeHtml(subDesc) +
      "</span></td>" +
      '<td class="text-left"><span class="ledger-pill">' +
      escapeHtml(formatStrategyLabel(op.strategy_type)) +
      "</span>" +
      opReplayHtml +
      "</td>" +
      '<td class="num' +
      dteCls +
      '">' +
      escapeHtml(dteText) +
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
      '<td class="num' +
      capCls +
      '">' +
      escapeHtml(capText) +
      "</td>" +
      '<td class="num ledger-num-fee">' +
      escapeHtml(fmtMoney(op.fees)) +
      "</td>" +
      "</tr>";
  }
  dom.ledgerTableBody.innerHTML = html;
}

function csvEscapeCell(val) {
  if (val === null || val === undefined) return "";
  var str = String(val);
  if (/[",\r\n]/.test(str)) {
    return '"' + str.replace(/"/g, '""') + '"';
  }
  return str;
}

function toCsvLine(cells) {
  return cells.map(csvEscapeCell).join(",");
}

export function buildVisibleLedgerCsv(payload) {
  if (!payload || !payload.report) return "";
  var report = payload.report;
  var lines = [];

  if (report.view === "open_mtm") {
    lines.push(
      toCsvLine([
        "Symbol",
        "Ticker",
        "Strategy",
        "DTE",
        "Qty",
        "Avg Cost",
        "Mark Price",
        "Source",
        "Market Value",
        "Unrealized P&L (Ex-Fee)",
        "Credit Captured %",
        "Fees",
      ])
    );
    var positions = getVisibleOpenPositions(report);
    for (var i = 0; i < positions.length; i++) {
      var op = positions[i];
      lines.push(
        toCsvLine([
          op.symbol,
          op.underlying,
          formatStrategyLabel(op.strategy_type),
          op.dte !== null && op.dte !== undefined ? op.dte : "",
          op.quantity,
          op.avg_cost_price,
          op.mark_price !== null && op.mark_price !== undefined ? op.mark_price : "",
          op.mark_source,
          op.market_value !== null && op.market_value !== undefined ? op.market_value : "",
          op.unrealized_pnl_ex_fee !== null && op.unrealized_pnl_ex_fee !== undefined
            ? op.unrealized_pnl_ex_fee
            : "",
          op.profit_captured_pct !== null && op.profit_captured_pct !== undefined
            ? op.profit_captured_pct
            : "",
          op.fees,
        ])
      );
    }
    return lines.join("\r\n");
  }

  if (report.group_by === "strategy" || report.group_by === "ticker") {
    lines.push(
      toCsvLine([
        report.group_by === "strategy" ? "Strategy" : "Ticker",
        "Trades",
        "Rolls",
        "Win Count",
        "Loss Count",
        "Win Rate %",
        "Net Premium (Ex-Fee)",
        "Realized P&L (Ex-Fee)",
        "Fees",
      ])
    );
    var rows = getVisibleBreakdowns(report);
    for (var b = 0; b < rows.length; b++) {
      var br = rows[b];
      var brTotal =
        Number(br.realized_pnl_ex_fee || 0) +
        (report.include_stock_gain ? Number(br.stock_realized_pnl_ex_fee || 0) : 0);
      lines.push(
        toCsvLine([
          br.label,
          br.trade_count,
          br.roll_count,
          br.win_count,
          br.loss_count,
          br.win_rate_pct !== null && br.win_rate_pct !== undefined ? br.win_rate_pct : "",
          br.net_premium_ex_fee,
          brTotal,
          br.fees,
        ])
      );
    }
    return lines.join("\r\n");
  }

  if (report.group_by === "executions") {
    lines.push(
      toCsvLine([
        "Executed UTC",
        "Ticker",
        "Symbol",
        "Strategy",
        "Side",
        "Qty",
        "Price",
        "Proceeds (Ex-Fee)",
        "Fees",
        "O/C",
        "Event",
        "Source",
      ])
    );
    var execs = getVisibleExecutions(report);
    for (var e = 0; e < execs.length; e++) {
      var ex = execs[e];
      lines.push(
        toCsvLine([
          ex.executed_at,
          ex.underlying,
          ex.symbol,
          formatStrategyLabel(ex.strategy_type),
          ex.side,
          ex.quantity,
          ex.price,
          ex.proceeds_ex_fee,
          ex.commission,
          ex.open_close || "",
          ex.event_code,
          ex.source,
        ])
      );
    }
    return lines.join("\r\n");
  }

  lines.push(
    toCsvLine([
      "Campaign ID",
      "Ticker",
      "Strategy",
      "Status",
      "Rolls",
      "Chain Summary",
      "Net Credit (Ex-Fee)",
      "Realized P&L (Ex-Fee)",
      "Fees",
    ])
  );
  var camps = getVisibleCampaigns(report);
  for (var c = 0; c < camps.length; c++) {
    var camp = camps[c];
    var campSummary =
      camp.current_summary && camp.current_summary !== camp.initial_summary
        ? camp.initial_summary + " -> " + camp.current_summary
        : camp.initial_summary;
    var campTotal =
      Number(camp.realized_pnl_ex_fee || 0) +
      (report.include_stock_gain ? Number(camp.stock_realized_pnl_ex_fee || 0) : 0);
    lines.push(
      toCsvLine([
        camp.campaign_id,
        camp.underlying,
        formatStrategyLabel(camp.strategy_type),
        camp.status,
        camp.roll_count,
        campSummary,
        camp.net_premium_ex_fee,
        campTotal,
        camp.fees,
      ])
    );
  }
  return lines.join("\r\n");
}

export function exportVisibleLedgerCsv() {
  if (!state.ledgerData || !state.ledgerData.report) return "";
  var csvText = buildVisibleLedgerCsv(state.ledgerData);
  var report = state.ledgerData.report;
  var viewSlug = String(report.view || "realized").toLowerCase();
  var grpSlug = report.view === "open_mtm" ? "positions" : String(report.group_by || "campaigns").toLowerCase();
  var winSlug = String(report.window || "all").toLowerCase();
  var filename = "ledger_" + viewSlug + "_" + grpSlug + "_" + winSlug + ".csv";

  if (typeof window !== "undefined" && typeof window.Blob === "function" && window.URL && typeof window.URL.createObjectURL === "function") {
    var blob = new window.Blob([csvText], { type: "text/csv;charset=utf-8;" });
    var url = window.URL.createObjectURL(blob);
    var link = document.createElement("a");
    link.href = url;
    link.setAttribute("download", filename);
    if (document.body && typeof document.body.appendChild === "function") {
      document.body.appendChild(link);
    }
    if (typeof link.click === "function") {
      link.click();
    }
    if (document.body && typeof document.body.removeChild === "function" && link.parentNode === document.body) {
      document.body.removeChild(link);
    }
    if (typeof window.URL.revokeObjectURL === "function") {
      window.URL.revokeObjectURL(url);
    }
  }
  return csvText;
}

export function renderLedgerTable(payload) {
  if (!dom.ledgerTableHead || !dom.ledgerTableBody || !payload || !payload.report) return;
  var activeSortCol = null;
  if (
    typeof document !== "undefined" &&
    document.activeElement &&
    typeof document.activeElement.getAttribute === "function" &&
    typeof dom.ledgerTableHead.contains === "function" &&
    dom.ledgerTableHead.contains(document.activeElement)
  ) {
    activeSortCol = document.activeElement.getAttribute("data-ledger-sort");
  }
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
  if (activeSortCol && typeof dom.ledgerTableHead.querySelector === "function") {
    var refocusBtn = dom.ledgerTableHead.querySelector(
      '[data-ledger-sort="' + activeSortCol + '"]'
    );
    if (refocusBtn && typeof refocusBtn.focus === "function") {
      refocusBtn.focus();
    }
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
export var DEFAULT_LEDGER_SPLIT_PCT = 40;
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
