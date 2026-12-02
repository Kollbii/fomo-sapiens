/* IBKR Options Analyzer dashboard — Trade Ledger formatting helpers & Plotly equity/PnL chart. */

import {
  dom,
  state,
} from "./state.js";
import {
  escapeHtml,
  fmtMoney,
  fmtNum,
  formatStrikeShort,
  themeVars,
} from "./helpers.js";
import { baseLayout } from "./charts.js";
import { schedulePlotlyResize } from "./grid_layout.js";

var STRATEGY_LABELS = {
  BULL_PUT_SPREAD: "BULL PUT SPREAD",
  BEAR_CALL_SPREAD: "BEAR CALL SPREAD",
  BULL_CALL_SPREAD: "BULL CALL SPREAD",
  BEAR_PUT_SPREAD: "BEAR PUT SPREAD",
  IRON_CONDOR: "IRON CONDOR",
  IRON_BUTTERFLY: "IRON BUTTERFLY",
  DIAGONAL_SPREAD: "DIAGONAL SPREAD",
  CALENDAR_SPREAD: "CALENDAR SPREAD",
  STRANGLE: "STRANGLE",
  STRADDLE: "STRADDLE",
  COVERED_CALL: "COVERED CALL",
  NAKED_CALL: "NAKED CALL",
  SHORT_PUT: "SHORT PUT",
  LONG_CALL: "LONG CALL",
  LONG_PUT: "LONG PUT",
  CUSTOM_COMBO: "CUSTOM COMBO",
  STOCK_LOT: "STOCK LOT",
};

// ------------------------------------------------------------------ Formatting & Prefs
export function formatStrategyLabel(rawKind) {
  var key = String(rawKind || "CUSTOM_COMBO").toUpperCase();
  return STRATEGY_LABELS[key] || key.replace(/_/g, " ");
}

export function fmtSignedMoney(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) {
    return "\u2014";
  }
  var n = Number(val);
  var absStr = "$" + Math.abs(n).toFixed(2);
  if (n > 1e-6) return "+" + absStr;
  if (n < -1e-6) return "-" + absStr;
  return "$0.00";
}

export function fmtSignedQty(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) {
    return "\u2014";
  }
  var n = Number(val);
  var numStr = Math.abs(n - Math.round(n)) < 1e-6 ? String(Math.round(n)) : n.toFixed(2);
  return n > 0 ? "+" + numStr : numStr;
}

export function pnlToneClass(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "";
  var n = Number(val);
  if (n > 1e-6) return "ledger-num-pos";
  if (n < -1e-6) return "ledger-num-neg";
  return "";
}

export function kpiToneClass(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "";
  var n = Number(val);
  if (n > 1e-6) return "is-positive";
  if (n < -1e-6) return "is-negative";
  return "";
}

export function formatShortUtc(rawIso) {
  var s = String(rawIso || "").trim();
  if (!s) return "\u2014";
  return s.replace("T", " ").replace(/:00Z$/, "Z");
}

export function formatCompactExpiry(rawExp) {
  var s = String(rawExp || "").trim();
  if (/^\d{8}$/.test(s)) {
    return s.slice(2, 4) + "-" + s.slice(4, 6) + "-" + s.slice(6, 8);
  }
  return s;
}

// ------------------------------------------------------------------ Plotly Chart
var LEDGER_DAY_MS = 86400000;
var LEDGER_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function pad2(num) {
  return (num < 10 ? "0" : "") + String(num);
}

function parseIsoDateUtcMs(val) {
  if (typeof val === "number") {
    return isFinite(val) ? val : NaN;
  }
  if (!val || typeof val !== "string") return NaN;
  var m = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?/.exec(val.trim());
  if (!m) return NaN;
  var y = parseInt(m[1], 10);
  var mon = parseInt(m[2], 10);
  var day = parseInt(m[3], 10);
  var hh = m[4] ? parseInt(m[4], 10) : 0;
  var mm = m[5] ? parseInt(m[5], 10) : 0;
  var ss = m[6] ? parseInt(m[6], 10) : 0;
  return Date.UTC(y, mon - 1, day, hh, mm, ss);
}

function formatUtcMsIso(ms) {
  var dt = new Date(ms);
  return (
    dt.getUTCFullYear() +
    "-" +
    pad2(dt.getUTCMonth() + 1) +
    "-" +
    pad2(dt.getUTCDate())
  );
}

function formatLedgerDateTickLabel(ms, isMonthly, includeYear) {
  var dt = new Date(ms);
  var mon = LEDGER_MONTHS[dt.getUTCMonth()];
  var yrShort = "'" + String(dt.getUTCFullYear()).slice(-2);
  if (isMonthly) {
    return includeYear ? mon + " " + yrShort : mon;
  }
  var base = mon + " " + dt.getUTCDate();
  return includeYear ? base + " " + yrShort : base;
}

function measureLedgerChartWidth(el) {
  var w = el && el.clientWidth ? el.clientWidth : 0;
  if (!w && el && typeof el.getBoundingClientRect === "function") {
    var rect = el.getBoundingClientRect();
    w = rect ? rect.width : 0;
  }
  return w > 0 ? w : 440;
}

function generateDayStepTicks(viewMinMs, viewMaxMs, stepDays, alignMonday) {
  var cur = Math.ceil(viewMinMs / LEDGER_DAY_MS) * LEDGER_DAY_MS;
  if (alignMonday) {
    var dow = new Date(cur).getUTCDay();
    var delta = (8 - dow) % 7;
    cur += delta * LEDGER_DAY_MS;
  }
  var ticks = [];
  var stepMs = stepDays * LEDGER_DAY_MS;
  while (cur <= viewMaxMs) {
    ticks.push(cur);
    cur += stepMs;
  }
  return ticks;
}

function generateMonthStepTicks(viewMinMs, viewMaxMs, stepMonths) {
  var startDt = new Date(viewMinMs);
  var y = startDt.getUTCFullYear();
  var m = startDt.getUTCMonth();
  var guard = 0;
  var ticks = [];
  while (guard < 480) {
    guard += 1;
    var candidate = Date.UTC(y, m, 1);
    if (candidate > viewMaxMs) break;
    if (candidate >= viewMinMs && (stepMonths <= 1 || m % stepMonths === 0)) {
      ticks.push(candidate);
    }
    m += 1;
    if (m >= 12) {
      y += Math.floor(m / 12);
      m = m % 12;
    }
  }
  return ticks;
}

function ticksFitPixelSpacing(ticksMs, viewSpanMs, effectiveWidth, minGapPx, maxTicks) {
  if (!ticksMs || ticksMs.length < 2 || ticksMs.length > maxTicks || viewSpanMs <= 0) {
    return false;
  }
  for (var i = 1; i < ticksMs.length; i++) {
    var gapPx = ((ticksMs[i] - ticksMs[i - 1]) / viewSpanMs) * effectiveWidth;
    if (gapPx < minGapPx) return false;
  }
  return true;
}

/**
 * Compute cleanly spaced date x-axis ticks and marker density for the current chart width.
 * Dynamically squeezes or expands tick count as container width or zoom window changes.
 */
export function computeLedgerDateAxisSpec(dates, containerWidth, visibleRange) {
  if (!Array.isArray(dates) || !dates.length) return null;
  var ptsMs = [];
  for (var i = 0; i < dates.length; i++) {
    var ms = parseIsoDateUtcMs(dates[i]);
    if (isFinite(ms) && (!ptsMs.length || ms > ptsMs[ptsMs.length - 1])) {
      ptsMs.push(ms);
    }
  }
  if (!ptsMs.length) return null;

  var dataMinMs = ptsMs[0];
  var dataMaxMs = ptsMs[ptsMs.length - 1];
  var viewMinMs = dataMinMs;
  var viewMaxMs = dataMaxMs;
  if (Array.isArray(visibleRange) && visibleRange.length === 2) {
    var r0 = parseIsoDateUtcMs(visibleRange[0]);
    var r1 = parseIsoDateUtcMs(visibleRange[1]);
    if (isFinite(r0) && isFinite(r1) && r0 !== r1) {
      var rLow = Math.min(r0, r1);
      var rHigh = Math.max(r0, r1);
      if (rHigh >= dataMinMs && rLow <= dataMaxMs) {
        viewMinMs = Math.max(dataMinMs, rLow);
        viewMaxMs = Math.min(dataMaxMs, rHigh);
      }
    }
  }

  var safeWidth = isFinite(Number(containerWidth)) && Number(containerWidth) > 0 ? Number(containerWidth) : 440;
  var innerWidth = Math.max(160, safeWidth - 86);
  var effectiveWidth = innerWidth * 0.92;
  var minGapPx = innerWidth < 300 ? 62 : 68;
  var maxTicks = Math.max(2, Math.min(12, Math.floor(effectiveWidth / minGapPx) + 1));

  var visiblePts = [];
  for (var v = 0; v < ptsMs.length; v++) {
    if (ptsMs[v] >= viewMinMs && ptsMs[v] <= viewMaxMs) {
      visiblePts.push(ptsMs[v]);
    }
  }
  var visibleCount = Math.max(1, visiblePts.length);
  var pxPerPoint = visibleCount > 1 ? effectiveWidth / (visibleCount - 1) : effectiveWidth;
  var traceMode = "lines+markers";
  var primaryMarkerSize = 6;
  var secondaryMarkerSize = 5;
  if (visibleCount > 28 && pxPerPoint < 7.5) {
    traceMode = "lines";
    primaryMarkerSize = 3;
    secondaryMarkerSize = 3;
  } else if (visibleCount > 28 && pxPerPoint < 13) {
    traceMode = "lines+markers";
    primaryMarkerSize = 4;
    secondaryMarkerSize = 3.5;
  }

  var spanMs = Math.max(0, viewMaxMs - viewMinMs);
  if (spanMs <= 0) {
    var singleIso = formatUtcMsIso(viewMinMs);
    return {
      tickvals: [singleIso],
      ticktext: [formatLedgerDateTickLabel(viewMinMs, false, true)],
      range:
        ptsMs.length === 1
          ? [formatUtcMsIso(viewMinMs - LEDGER_DAY_MS), formatUtcMsIso(viewMinMs + LEDGER_DAY_MS)]
          : null,
      traceMode: "lines+markers",
      primaryMarkerSize: 6,
      secondaryMarkerSize: 5,
      pxPerPoint: effectiveWidth,
    };
  }

  var chosenTicks = null;
  var isMonthly = false;

  if (ticksFitPixelSpacing(visiblePts, spanMs, effectiveWidth, minGapPx, maxTicks)) {
    chosenTicks = visiblePts;
    isMonthly = false;
  }

  if (!chosenTicks) {
    var spanDays = spanMs / LEDGER_DAY_MS;
    if (spanDays <= 160) {
      var daySchedules = [
        [1, false],
        [2, false],
        [3, false],
        [5, false],
        [7, true],
        [10, false],
        [14, true],
        [21, true],
      ];
      for (var dIdx = 0; dIdx < daySchedules.length; dIdx++) {
        var dCand = generateDayStepTicks(viewMinMs, viewMaxMs, daySchedules[dIdx][0], daySchedules[dIdx][1]);
        if (ticksFitPixelSpacing(dCand, spanMs, effectiveWidth, minGapPx, maxTicks)) {
          chosenTicks = dCand;
          isMonthly = false;
          break;
        }
      }
    }
  }

  if (!chosenTicks) {
    var monthSteps = [1, 2, 3, 4, 6, 12, 24];
    for (var mIdx = 0; mIdx < monthSteps.length; mIdx++) {
      var mCand = generateMonthStepTicks(viewMinMs, viewMaxMs, monthSteps[mIdx]);
      if (ticksFitPixelSpacing(mCand, spanMs, effectiveWidth, minGapPx, maxTicks)) {
        chosenTicks = mCand;
        isMonthly = true;
        break;
      }
    }
  }

  if (!chosenTicks) {
    var fallbackTicks = [];
    for (var f = 0; f < maxTicks; f++) {
      var rawMs = viewMinMs + (spanMs * f) / (maxTicks - 1);
      var snappedMs = Math.round(rawMs / LEDGER_DAY_MS) * LEDGER_DAY_MS;
      if (!fallbackTicks.length || snappedMs > fallbackTicks[fallbackTicks.length - 1]) {
        fallbackTicks.push(snappedMs);
      }
    }
    chosenTicks = ticksFitPixelSpacing(fallbackTicks, spanMs, effectiveWidth, minGapPx, maxTicks)
      ? fallbackTicks
      : [viewMinMs, viewMaxMs];
    isMonthly = false;
  }

  var multiYear = new Date(viewMinMs).getUTCFullYear() !== new Date(viewMaxMs).getUTCFullYear();
  var tickvals = [];
  var ticktext = [];
  var prevTickYear = null;
  for (var tIdx = 0; tIdx < chosenTicks.length; tIdx++) {
    var tMs = chosenTicks[tIdx];
    var dtTick = new Date(tMs);
    var tickYear = dtTick.getUTCFullYear();
    var yearChanged = prevTickYear !== null && tickYear !== prevTickYear;
    var showYear = isMonthly
      ? tIdx === 0 || dtTick.getUTCMonth() === 0 || yearChanged
      : multiYear && (tIdx === 0 || yearChanged);
    tickvals.push(formatUtcMsIso(tMs));
    ticktext.push(formatLedgerDateTickLabel(tMs, isMonthly, showYear));
    prevTickYear = tickYear;
  }

  return {
    tickvals: tickvals,
    ticktext: ticktext,
    range: null,
    traceMode: traceMode,
    primaryMarkerSize: primaryMarkerSize,
    secondaryMarkerSize: secondaryMarkerSize,
    pxPerPoint: pxPerPoint,
  };
}

function buildLedgerAxisKey(spec) {
  return spec ? spec.tickvals.join(",") + "|" + spec.ticktext.join(",") : "";
}

function buildLedgerStyleKey(spec) {
  return spec ? spec.traceMode + "|" + spec.primaryMarkerSize + "|" + spec.secondaryMarkerSize : "";
}

function syncLedgerTimelineForCurrentWidth(el, explicitRange) {
  if (
    !el ||
    !el._ledgerTimelineCtx ||
    !el.data ||
    !el.layout ||
    !el.layout.xaxis ||
    el.layout.xaxis.type !== "date" ||
    typeof window.Plotly === "undefined"
  ) {
    return;
  }
  var cardEl = el.closest ? el.closest(".panel-card") : null;
  if (cardEl && cardEl.classList.contains("is-hidden")) return;

  var measuredW = el.clientWidth || (el.getBoundingClientRect ? el.getBoundingClientRect().width : 0);
  if (!measuredW || measuredW <= 0) return;

  var ctx = el._ledgerTimelineCtx;
  var visibleRange = explicitRange;
  if (explicitRange === undefined) {
    var xAxis = el._fullLayout && el._fullLayout.xaxis ? el._fullLayout.xaxis : el.layout.xaxis;
    visibleRange =
      xAxis && !xAxis.autorange && Array.isArray(xAxis.range) && xAxis.range.length === 2
        ? xAxis.range
        : null;
  }

  var spec = computeLedgerDateAxisSpec(ctx.dates, measuredW, visibleRange);
  if (!spec) return;

  var nextKey = buildLedgerAxisKey(spec);
  var nextStyleKey = buildLedgerStyleKey(spec);
  if (nextKey === ctx.lastKey && nextStyleKey === ctx.lastStyleKey) return;

  ctx.updating = true;
  var tasks = [];
  if (nextKey !== ctx.lastKey && typeof window.Plotly.relayout === "function") {
    ctx.lastKey = nextKey;
    tasks.push(
      window.Plotly.relayout(el, {
        "xaxis.tickmode": "array",
        "xaxis.tickvals": spec.tickvals,
        "xaxis.ticktext": spec.ticktext,
      })
    );
  }
  if (
    nextStyleKey !== ctx.lastStyleKey &&
    typeof window.Plotly.restyle === "function" &&
    el.data.length >= 2
  ) {
    ctx.lastStyleKey = nextStyleKey;
    tasks.push(
      window.Plotly.restyle(
        el,
        {
          mode: [spec.traceMode, spec.traceMode],
          "marker.size": [spec.primaryMarkerSize, spec.secondaryMarkerSize],
        },
        [0, 1]
      )
    );
  }
  var finish = function () {
    ctx.updating = false;
  };
  if (tasks.length && tasks[0] && typeof tasks[0].then === "function") {
    Promise.all(tasks).then(finish, finish);
  } else {
    finish();
  }
}

function attachLedgerTimelineHandlers(el) {
  if (!el || el._ledgerHandlersAttached) return;
  el._ledgerHandlersAttached = true;

  function scheduleSync(explicitRange) {
    if (el._ledgerSyncRaf) {
      window.cancelAnimationFrame(el._ledgerSyncRaf);
    }
    el._ledgerSyncRaf = window.requestAnimationFrame(function () {
      el._ledgerSyncRaf = 0;
      syncLedgerTimelineForCurrentWidth(el, explicitRange);
    });
  }

  if (typeof window.ResizeObserver !== "undefined") {
    el._ledgerResizeObserver = new window.ResizeObserver(function () {
      scheduleSync(undefined);
    });
    el._ledgerResizeObserver.observe(el);
  } else {
    window.addEventListener("resize", function () {
      scheduleSync(undefined);
    });
  }

  if (typeof el.on === "function") {
    el.on("plotly_relayout", function (evData) {
      var ctx = el._ledgerTimelineCtx;
      if (!ctx || ctx.updating || !evData) return;
      if (evData["xaxis.autorange"] === true) {
        scheduleSync(null);
        return;
      }
      var r0 =
        evData["xaxis.range[0]"] !== undefined
          ? evData["xaxis.range[0]"]
          : Array.isArray(evData["xaxis.range"])
            ? evData["xaxis.range"][0]
            : undefined;
      var r1 =
        evData["xaxis.range[1]"] !== undefined
          ? evData["xaxis.range[1]"]
          : Array.isArray(evData["xaxis.range"])
            ? evData["xaxis.range"][1]
            : undefined;
      if (r0 !== undefined && r1 !== undefined) {
        scheduleSync([r0, r1]);
      }
    });
  }
}

export function renderLedgerEmptyPlaceholder(message) {
  if (!dom.ledgerChartEl) return;
  dom.ledgerChartEl._ledgerTimelineCtx = null;
  if (typeof window.Plotly !== "undefined" && dom.ledgerChartEl.data) {
    window.Plotly.purge(dom.ledgerChartEl);
  }
  dom.ledgerChartEl.classList.add("is-idle");
  dom.ledgerChartEl.innerHTML =
    '<div class="ledger-empty-state">' +
    escapeHtml(
      message ||
        "No trade ledger data yet. Click Sync Flex / Gateway or Import XML / CSV to inspect P&L, roll chains, and open MTM."
    ) +
    "</div>";
}

function buildOpenPositionChartLabel(op) {
  if (op.asset_class === "OPT" && op.expiry && op.strike !== null && op.strike !== undefined) {
    return (
      op.underlying +
      " " +
      formatCompactExpiry(op.expiry) +
      " " +
      formatStrikeShort(op.strike, "") +
      (op.right || "") +
      " (" +
      fmtSignedQty(op.quantity) +
      ")"
    );
  }
  return op.underlying + " STK (" + fmtSignedQty(op.quantity) + ")";
}

export function renderLedgerChart(report, theme) {
  var el = dom.ledgerChartEl;
  if (!el) return;
  if (!report) {
    renderLedgerEmptyPlaceholder();
    return;
  }
  var t = theme || themeVars();
  if (typeof window.Plotly === "undefined") {
    return;
  }

  // Case 1: Open & Unrealized MTM horizontal bar breakdown
  if (report.view === "open_mtm") {
    var valued = (report.open_positions || []).filter(function (op) {
      return op.unrealized_pnl_ex_fee !== null && op.unrealized_pnl_ex_fee !== undefined;
    });
    if (!valued.length) {
      var msg =
        report.open_positions && report.open_positions.length
          ? "Open positions loaded without mark prices yet. Click Refresh Open MTM to fetch live quotes."
          : "No open option or stock positions currently tracked in the ledger.";
      renderLedgerEmptyPlaceholder(msg);
      return;
    }

    var sortedOpen = valued.slice().sort(function (a, b) {
      return Number(a.unrealized_pnl_ex_fee) - Number(b.unrealized_pnl_ex_fee);
    });
    var yLabels = [];
    var xVals = [];
    var barColors = [];
    var hovers = [];
    for (var i = 0; i < sortedOpen.length; i++) {
      var op = sortedOpen[i];
      var mtm = Number(op.unrealized_pnl_ex_fee);
      var lbl = buildOpenPositionChartLabel(op);
      yLabels.push(lbl);
      xVals.push(mtm);
      barColors.push(mtm >= 0 ? t.call : t.put);
      hovers.push(
        "<b>" +
          escapeHtml(op.symbol) +
          "</b><br>Strategy: " +
          escapeHtml(formatStrategyLabel(op.strategy_type)) +
          "<br>Qty: " +
          fmtSignedQty(op.quantity) +
          " @ Avg " +
          fmtMoney(op.avg_cost_price) +
          "<br>Mark (" +
          escapeHtml(op.mark_source) +
          "): " +
          fmtMoney(op.mark_price) +
          "<br>Unrealized MTM: " +
          fmtSignedMoney(mtm) +
          "<br>Fees: " +
          fmtMoney(op.fees)
      );
    }

    el._ledgerTimelineCtx = null;
    if (!el.data) el.innerHTML = "";
    el.classList.remove("is-idle");
    var openLayout = baseLayout(t, "Unrealized MTM (Ex-Fee, $)", "");
    openLayout.hovermode = "closest";
    openLayout.xaxis.tickprefix = "$";
    openLayout.yaxis.automargin = true;
    openLayout.margin = { t: 26, r: 22, b: 44, l: 130 };
    openLayout.shapes = [
      {
        type: "line",
        x0: 0,
        x1: 0,
        y0: 0,
        y1: 1,
        yref: "paper",
        line: { color: t.muted, width: 1.5, dash: "dot" },
      },
    ];
    window.Plotly.react(
      el,
      [
        {
          type: "bar",
          orientation: "h",
          name: "Unrealized MTM",
          y: yLabels,
          x: xVals,
          marker: { color: barColors },
          text: hovers,
          hovertemplate: "%{text}<extra></extra>",
        },
      ],
      openLayout,
      { responsive: true, displayModeBar: false }
    );
    schedulePlotlyResize(el);
    window.setTimeout(function () {
      schedulePlotlyResize(el);
    }, 60);
    return;
  }

  // Case 2: By Strategy or By Ticker horizontal comparison
  if (report.group_by === "strategy" || report.group_by === "ticker") {
    var rows = report.breakdowns || [];
    if (!rows.length) {
      renderLedgerEmptyPlaceholder(
        "No closed or active ledger groups in window " +
          report.window +
          (report.ticker !== "ALL" ? " for " + report.ticker : "") +
          "."
      );
      return;
    }

    // Reverse sorted descending array so highest profit sits at the top of horizontal bars.
    var ascRows = rows.slice().reverse();
    var gLabels = [];
    var pnlVals = [];
    var pnlColors = [];
    var premVals = [];
    var pnlHovers = [];
    var premHovers = [];
    for (var b = 0; b < ascRows.length; b++) {
      var br = ascRows[b];
      var totalPnl =
        Number(br.realized_pnl_ex_fee || 0) +
        (report.include_stock_gain ? Number(br.stock_realized_pnl_ex_fee || 0) : 0);
      var netPrem = Number(br.net_premium_ex_fee || 0);
      var wrTxt =
        br.win_rate_pct !== null && br.win_rate_pct !== undefined
          ? fmtNum(br.win_rate_pct, 1) + "%"
          : "\u2014";
      gLabels.push(br.label);
      pnlVals.push(totalPnl);
      pnlColors.push(totalPnl >= 0 ? t.call : t.put);
      premVals.push(netPrem);

      var hoverCore =
        "<b>" +
        escapeHtml(br.label) +
        "</b><br>Trades: " +
        br.trade_count +
        " \u2022 Rolls: " +
        br.roll_count +
        " \u2022 Win: " +
        wrTxt +
        "<br>Realized P&L (Ex-Fee): " +
        fmtSignedMoney(totalPnl) +
        "<br>Net Premium: " +
        fmtSignedMoney(netPrem) +
        "<br>Fees: " +
        fmtMoney(br.fees);
      pnlHovers.push(hoverCore);
      premHovers.push(hoverCore);
    }

    el._ledgerTimelineCtx = null;
    if (!el.data) el.innerHTML = "";
    el.classList.remove("is-idle");
    var barLayout = baseLayout(t, "USD ($)", "");
    barLayout.barmode = "group";
    barLayout.hovermode = "closest";
    barLayout.xaxis.tickprefix = "$";
    barLayout.yaxis.automargin = true;
    barLayout.margin = { t: 40, r: 22, b: 44, l: 135 };
    barLayout.shapes = [
      {
        type: "line",
        x0: 0,
        x1: 0,
        y0: 0,
        y1: 1,
        yref: "paper",
        line: { color: t.muted, width: 1.5, dash: "dot" },
      },
    ];
    window.Plotly.react(
      el,
      [
        {
          type: "bar",
          orientation: "h",
          name: "Realized P&L (Ex-Fee)",
          y: gLabels,
          x: pnlVals,
          marker: { color: pnlColors },
          text: pnlHovers,
          hovertemplate: "%{text}<extra></extra>",
        },
        {
          type: "bar",
          orientation: "h",
          name: "Net Option Premium",
          y: gLabels,
          x: premVals,
          marker: { color: t.dtePalette[0], opacity: 0.72 },
          text: premHovers,
          hovertemplate: "%{text}<extra></extra>",
        },
      ],
      barLayout,
      { responsive: true, displayModeBar: false }
    );
    schedulePlotlyResize(el);
    window.setTimeout(function () {
      schedulePlotlyResize(el);
    }, 60);
    return;
  }

  // Case 3: Cumulative Ex-Fee Realized P&L + Net Option Premium curve (campaigns / executions)
  var pts = report.chart_points || [];
  if (!pts.length) {
    renderLedgerEmptyPlaceholder(
      report.status && report.status.execution_count === 0
        ? "No trade ledger executions yet. Click Sync Flex / Gateway or Import XML / CSV."
        : "No cumulative ledger activity in " +
            report.window +
            (report.ticker !== "ALL" ? " for " + report.ticker : "") +
            ". Try widening the timeframe to ALL."
    );
    return;
  }

  var dates = [];
  var cumPnl = [];
  var cumPrem = [];
  var pnlPointHover = [];
  var premPointHover = [];
  for (var c = 0; c < pts.length; c++) {
    var pt = pts[c];
    dates.push(pt.date);
    cumPnl.push(pt.cumulative_realized_ex_fee);
    cumPrem.push(pt.cumulative_premium_ex_fee);
    var detailHover =
      "<b>" +
      escapeHtml(pt.date) +
      "</b><br>Cumul. Realized (Ex-Fee): " +
      fmtSignedMoney(pt.cumulative_realized_ex_fee) +
      "<br>Cumul. Net Premium: " +
      fmtSignedMoney(pt.cumulative_premium_ex_fee) +
      "<br>Day P&L: " +
      fmtSignedMoney(pt.period_pnl_ex_fee) +
      " \u2022 Fees: " +
      fmtMoney(pt.fees);
    pnlPointHover.push(detailHover);
    premPointHover.push(detailHover);
  }

  var finalPnl = cumPnl[cumPnl.length - 1] || 0;
  var lineColor = finalPnl >= 0 ? t.call : t.put;

  var chartWidth = measureLedgerChartWidth(el);
  var axisSpec = computeLedgerDateAxisSpec(dates, chartWidth, null);
  var traceMode = axisSpec ? axisSpec.traceMode : "lines+markers";
  var primaryMarkerSize = axisSpec ? axisSpec.primaryMarkerSize : 6;
  var secondaryMarkerSize = axisSpec ? axisSpec.secondaryMarkerSize : 5;

  if (!el.data) el.innerHTML = "";
  el.classList.remove("is-idle");
  var lineLayout = baseLayout(t, "Activity Date (" + report.window + ")", "Cumulative USD ($)");
  lineLayout.margin = { t: 40, r: 24, b: 56, l: 62 };
  lineLayout.yaxis.tickprefix = "$";
  lineLayout.xaxis.type = "date";
  lineLayout.xaxis.title = {
    text: "Activity Date (" + report.window + ")",
    standoff: 10,
    font: { size: 11, color: t.muted },
  };
  lineLayout.xaxis.tickfont = { size: 10, color: t.ink };
  lineLayout.xaxis.ticks = "outside";
  lineLayout.xaxis.ticklen = 4;
  lineLayout.xaxis.tickcolor = t.grid;
  lineLayout.xaxis.automargin = false;
  if (axisSpec) {
    lineLayout.xaxis.tickmode = "array";
    lineLayout.xaxis.tickvals = axisSpec.tickvals;
    lineLayout.xaxis.ticktext = axisSpec.ticktext;
    if (axisSpec.range) {
      lineLayout.xaxis.range = axisSpec.range;
    }
  }
  lineLayout.shapes = [
    {
      type: "line",
      x0: 0,
      x1: 1,
      xref: "paper",
      y0: 0,
      y1: 0,
      line: { color: t.muted, width: 1.5, dash: "dot" },
    },
  ];
  window.Plotly.react(
    el,
    [
      {
        type: "scatter",
        mode: traceMode,
        name: "Cumul. Realized P&L (Ex-Fee)",
        x: dates,
        y: cumPnl,
        line: { color: lineColor, width: 2.5 },
        marker: { color: lineColor, size: primaryMarkerSize },
        fill: "tozeroy",
        fillcolor: finalPnl >= 0 ? "rgba(16, 185, 129, 0.12)" : "rgba(239, 68, 68, 0.12)",
        text: pnlPointHover,
        hovertemplate: "%{text}<extra></extra>",
      },
      {
        type: "scatter",
        mode: traceMode,
        name: "Cumul. Net Option Premium",
        x: dates,
        y: cumPrem,
        line: { color: t.dtePalette[0], width: 2, dash: "dot" },
        marker: { color: t.dtePalette[0], size: secondaryMarkerSize },
        text: premPointHover,
        hovertemplate: "%{text}<extra></extra>",
      },
    ],
    lineLayout,
    { responsive: true, displayModeBar: false }
  );
  el._ledgerTimelineCtx = {
    dates: dates,
    lastKey: buildLedgerAxisKey(axisSpec),
    lastStyleKey: buildLedgerStyleKey(axisSpec),
    updating: false,
  };
  attachLedgerTimelineHandlers(el);
  schedulePlotlyResize(el);
  window.setTimeout(function () {
    schedulePlotlyResize(el);
    syncLedgerTimelineForCurrentWidth(el);
  }, 60);
}
