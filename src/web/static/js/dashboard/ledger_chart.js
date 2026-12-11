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
  if (nextStyleKey !== ctx.lastStyleKey && typeof window.Plotly.restyle === "function") {
    var scatterIndices = [];
    var scatterModes = [];
    var scatterSizes = [];
    var splitMarkerIndices = [];
    var splitMarkerSizes = [];
    var splitMarkerOpacities = [];
    for (var si = 0; si < el.data.length; si++) {
      var tr = el.data[si];
      if (!tr || tr.type !== "scatter") continue;
      var role = tr.meta && tr.meta.ledgerRole ? tr.meta.ledgerRole : "";
      if (role === "equity_split_line") continue;
      if (role === "equity_split_markers") {
        splitMarkerIndices.push(si);
        splitMarkerSizes.push(spec.primaryMarkerSize);
        splitMarkerOpacities.push(spec.traceMode === "lines+markers" ? 1 : 0);
        continue;
      }
      scatterIndices.push(si);
      scatterModes.push(spec.traceMode);
      scatterSizes.push(si === 0 ? spec.primaryMarkerSize : spec.secondaryMarkerSize);
    }
    ctx.lastStyleKey = nextStyleKey;
    if (scatterIndices.length > 0) {
      tasks.push(
        window.Plotly.restyle(
          el,
          {
            mode: scatterModes,
            "marker.size": scatterSizes,
          },
          scatterIndices
        )
      );
    }
    if (splitMarkerIndices.length > 0) {
      tasks.push(
        window.Plotly.restyle(
          el,
          {
            "marker.size": splitMarkerSizes,
            "marker.opacity": splitMarkerOpacities,
          },
          splitMarkerIndices
        )
      );
    }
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

function dispatchLedgerChartFilter(kind, value) {
  if (typeof document === "undefined" || typeof document.dispatchEvent !== "function") return;
  if (typeof window !== "undefined" && typeof window.CustomEvent === "function") {
    document.dispatchEvent(
      new window.CustomEvent("ibkr:ledger-chart-filter", {
        detail: { kind: kind, value: value },
      })
    );
  } else if (typeof CustomEvent === "function") {
    document.dispatchEvent(
      new CustomEvent("ibkr:ledger-chart-filter", {
        detail: { kind: kind, value: value },
      })
    );
  }
}

function attachLedgerPlotHandlers(el) {
  if (!el || el._ledgerClickAttached || typeof el.on !== "function") return;
  el._ledgerClickAttached = true;
  el.on("plotly_click", function (evData) {
    var ctx = el._ledgerClickCtx;
    if (!ctx || !evData || !Array.isArray(evData.points) || !evData.points.length) return;
    var pt = evData.points[0];
    var raw =
      pt && pt.customdata !== undefined && pt.customdata !== null
        ? pt.customdata
        : pt && pt.y !== undefined && pt.y !== null
          ? pt.y
          : "";
    var val = Array.isArray(raw) ? String(raw[0] || "") : String(raw || "");
    if (!val) return;
    dispatchLedgerChartFilter(ctx.kind, val);
  });
}

function scheduleLedgerTimelineSync(el, explicitRange) {
  if (!el) return;
  if (el._ledgerSyncRaf) {
    window.cancelAnimationFrame(el._ledgerSyncRaf);
  }
  el._ledgerSyncRaf = window.requestAnimationFrame(function () {
    el._ledgerSyncRaf = 0;
    syncLedgerTimelineForCurrentWidth(el, explicitRange);
  });
}

function attachLedgerTimelineHandlers(el) {
  attachLedgerPlotHandlers(el);
  if (!el) return;

  if (!el._ledgerResizeAttached) {
    el._ledgerResizeAttached = true;
    if (typeof window.ResizeObserver !== "undefined") {
      el._ledgerResizeObserver = new window.ResizeObserver(function () {
        scheduleLedgerTimelineSync(el, undefined);
      });
      el._ledgerResizeObserver.observe(el);
    } else {
      window.addEventListener("resize", function () {
        scheduleLedgerTimelineSync(el, undefined);
      });
    }
  }

  if (!el._ledgerRelayoutAttached && typeof el.on === "function") {
    el._ledgerRelayoutAttached = true;
    el.on("plotly_relayout", function (evData) {
      var ctx = el._ledgerTimelineCtx;
      if (!ctx || ctx.updating || !evData) return;
      if (evData["xaxis.autorange"] === true) {
        scheduleLedgerTimelineSync(el, null);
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
        scheduleLedgerTimelineSync(el, [r0, r1]);
      }
    });
  }
}

export function renderLedgerEmptyPlaceholder(message) {
  if (!dom.ledgerChartEl) return;
  dom.ledgerChartEl._ledgerTimelineCtx = null;
  dom.ledgerChartEl._ledgerClickCtx = null;
  if (typeof window.Plotly !== "undefined" && dom.ledgerChartEl.data) {
    window.Plotly.purge(dom.ledgerChartEl);
  }
  dom.ledgerChartEl._ledgerClickAttached = false;
  dom.ledgerChartEl._ledgerRelayoutAttached = false;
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

export function splitEquitySeriesAtZero(dates, values) {
  var xs = Array.isArray(dates) ? dates : [];
  var ys = Array.isArray(values) ? values : [];
  var len = Math.min(xs.length, ys.length);
  var hasPos = false;
  var hasNeg = false;
  var expanded = [];

  for (var i = 0; i < len; i++) {
    var y0 = Number(ys[i]);
    if (y0 > 0) hasPos = true;
    else if (y0 < 0) hasNeg = true;
    expanded.push({ x: xs[i], y: y0 });
    if (i + 1 < len) {
      var y1 = Number(ys[i + 1]);
      if ((y0 > 0 && y1 < 0) || (y0 < 0 && y1 > 0)) {
        var frac = Math.abs(y0) / (Math.abs(y0) + Math.abs(y1));
        var t0 = Date.parse(xs[i]);
        var t1 = Date.parse(xs[i + 1]);
        var xCross =
          Number.isFinite(t0) && Number.isFinite(t1) && t1 !== t0
            ? new Date(t0 + frac * (t1 - t0)).toISOString()
            : xs[i + 1];
        expanded.push({ x: xCross, y: 0 });
      }
    }
  }

  var posX = [];
  var posY = [];
  var negX = [];
  var negY = [];
  for (var k = 0; k < expanded.length; k++) {
    var pt = expanded[k];
    var prevY = k > 0 ? expanded[k - 1].y : null;
    var nextY = k + 1 < expanded.length ? expanded[k + 1].y : null;
    posX.push(pt.x);
    negX.push(pt.x);
    if (
      pt.y > 0 ||
      (pt.y === 0 && (!hasNeg || (prevY !== null && prevY > 0) || (nextY !== null && nextY > 0)))
    ) {
      posY.push(pt.y);
    } else {
      posY.push(null);
    }
    if (pt.y < 0 || (pt.y === 0 && ((prevY !== null && prevY < 0) || (nextY !== null && nextY < 0)))) {
      negY.push(pt.y);
    } else {
      negY.push(null);
    }
  }

  return {
    hasPos: hasPos,
    hasNeg: hasNeg,
    posX: posX,
    posY: posY,
    negX: negX,
    negY: negY,
  };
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

    var openChartMode = state.ledgerOpenChartMode === "ticker_dte" ? "ticker_dte" : "position";
    var yLabels = [];
    var xVals = [];
    var barColors = [];
    var hovers = [];
    var clickKeys = [];

    if (openChartMode === "ticker_dte") {
      var byTicker = {};
      var tickerList = [];
      for (var ti = 0; ti < valued.length; ti++) {
        var top = valued[ti];
        var sym = String(top.underlying || top.symbol || "").toUpperCase();
        if (!byTicker[sym]) {
          byTicker[sym] = {
            underlying: sym,
            pnl: 0,
            fees: 0,
            count: 0,
            minDte: null,
          };
          tickerList.push(byTicker[sym]);
        }
        var grp = byTicker[sym];
        grp.pnl += Number(top.unrealized_pnl_ex_fee || 0);
        grp.fees += Number(top.fees || 0);
        grp.count += 1;
        if (top.dte !== null && top.dte !== undefined && !Number.isNaN(Number(top.dte))) {
          var dteNum = Number(top.dte);
          grp.minDte = grp.minDte === null ? dteNum : Math.min(grp.minDte, dteNum);
        }
      }
      tickerList.sort(function (a, b) {
        return a.pnl - b.pnl;
      });
      for (var gi = 0; gi < tickerList.length; gi++) {
        var g = tickerList[gi];
        var dtePart = g.minDte !== null ? g.minDte + "d \u2022 " : "";
        yLabels.push(g.underlying + " (" + dtePart + g.count + " pos)");
        xVals.push(g.pnl);
        barColors.push(g.pnl >= 0 ? t.call : t.put);
        clickKeys.push(g.underlying);
        hovers.push(
          "<b>" +
            escapeHtml(g.underlying) +
            "</b><br>Open Positions: " +
            g.count +
            "<br>Nearest Expiry DTE: " +
            (g.minDte !== null ? g.minDte + "d" : "\u2014") +
            "<br>Total Unrealized MTM: " +
            fmtSignedMoney(g.pnl) +
            "<br>Fees: " +
            fmtMoney(g.fees)
        );
      }
      el._ledgerClickCtx = { kind: "ticker" };
    } else {
      var sortedOpen = valued.slice().sort(function (a, b) {
        return Number(a.unrealized_pnl_ex_fee) - Number(b.unrealized_pnl_ex_fee);
      });
      for (var i = 0; i < sortedOpen.length; i++) {
        var op = sortedOpen[i];
        var mtm = Number(op.unrealized_pnl_ex_fee);
        var lbl = buildOpenPositionChartLabel(op);
        yLabels.push(lbl);
        xVals.push(mtm);
        barColors.push(mtm >= 0 ? t.call : t.put);
        clickKeys.push(op.underlying || op.symbol);
        var hoverStr =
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
          fmtSignedMoney(mtm);
        if (op.dte !== null && op.dte !== undefined && !Number.isNaN(Number(op.dte))) {
          hoverStr += "<br>DTE: " + Number(op.dte) + "d";
        }
        if (
          op.profit_captured_pct !== null &&
          op.profit_captured_pct !== undefined &&
          !Number.isNaN(Number(op.profit_captured_pct))
        ) {
          hoverStr += "<br>Credit Captured: " + fmtNum(op.profit_captured_pct, 1) + "%";
        }
        hoverStr += "<br>Fees: " + fmtMoney(op.fees);
        hovers.push(hoverStr);
      }
      el._ledgerClickCtx = null;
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
          name: openChartMode === "ticker_dte" ? "Unrealized MTM by Ticker" : "Unrealized MTM",
          y: yLabels,
          x: xVals,
          marker: { color: barColors },
          customdata: clickKeys,
          text: hovers,
          hovertemplate: "%{text}<extra></extra>",
        },
      ],
      openLayout,
      { responsive: true, displayModeBar: false }
    );
    attachLedgerPlotHandlers(el);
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
    var gFilterKeys = [];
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
      gFilterKeys.push(br.key || br.label);
      pnlVals.push(totalPnl);
      pnlColors.push(totalPnl >= 0 ? t.call : t.put);
      premVals.push(netPrem);

      pnlHovers.push(
        "<b>" +
          escapeHtml(br.label) +
          "</b><br>Realized P&L (Ex-Fee): " +
          fmtSignedMoney(totalPnl) +
          "<br>Trades: " +
          br.trade_count +
          " \u2022 Rolls: " +
          br.roll_count +
          " \u2022 Win: " +
          wrTxt +
          "<br>Fees: " +
          fmtMoney(br.fees)
      );
      premHovers.push(
        "<b>" +
          escapeHtml(br.label) +
          "</b><br>Net Option Premium: " +
          fmtSignedMoney(netPrem) +
          "<br>Trades: " +
          br.trade_count +
          "<br>Fees: " +
          fmtMoney(br.fees)
      );
    }

    el._ledgerTimelineCtx = null;
    el._ledgerClickCtx = {
      kind: report.group_by === "strategy" ? "strategy" : "ticker",
    };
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
          customdata: gFilterKeys,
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
          customdata: gFilterKeys,
          text: premHovers,
          hovertemplate: "%{text}<extra></extra>",
        },
      ],
      barLayout,
      { responsive: true, displayModeBar: false }
    );
    attachLedgerPlotHandlers(el);
    schedulePlotlyResize(el);
    window.setTimeout(function () {
      schedulePlotlyResize(el);
    }, 60);
    return;
  }

  // Case 3: Cumulative Ex-Fee Realized P&L / Daily P&L / Drawdown (campaigns / executions)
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

  var chartMode =
    state.ledgerChartMode === "daily" || state.ledgerChartMode === "drawdown"
      ? state.ledgerChartMode
      : "equity";
  var showPremium = state.ledgerShowPremium !== false;
  var showAfterFee = Boolean(state.ledgerShowAfterFee);

  var dates = [];
  var cumPnl = [];
  var cumPrem = [];
  var cumAfterFee = [];
  var dayPnl = [];
  var dayColors = [];
  var drawdowns = [];

  var equityCustom = [];
  var premCustom = [];
  var afterFeeCustom = [];
  var dailyCustom = [];
  var ddCustom = [];

  for (var c = 0; c < pts.length; c++) {
    var pt = pts[c];
    var ptRealized = Number(pt.cumulative_realized_ex_fee || 0);
    var ptPrem = Number(pt.cumulative_premium_ex_fee || 0);
    var ptDayPnl = Number(pt.period_pnl_ex_fee || 0);
    var ptDayPrem = Number(pt.period_premium_ex_fee || 0);
    var ptFees = Number(pt.fees || 0);
    var ptCumFees = pt.cumulative_fees !== undefined ? Number(pt.cumulative_fees || 0) : 0;
    var ptAfterFee =
      pt.cumulative_after_fee !== undefined
        ? Number(pt.cumulative_after_fee || 0)
        : ptRealized - ptCumFees;
    var ptDd = pt.drawdown_ex_fee !== undefined ? Number(pt.drawdown_ex_fee || 0) : 0;

    dates.push(pt.date);
    cumPnl.push(ptRealized);
    cumPrem.push(ptPrem);
    cumAfterFee.push(ptAfterFee);
    dayPnl.push(ptDayPnl);
    dayColors.push(ptDayPnl >= 0 ? t.call : t.put);
    drawdowns.push(ptDd);

    equityCustom.push([
      fmtSignedMoney(ptRealized),
      fmtSignedMoney(ptDayPnl),
      ptFees > 1e-6 && !showAfterFee ? " \u2022 Fees: " + fmtMoney(ptFees) : "",
    ]);
    premCustom.push([
      fmtSignedMoney(ptPrem),
      fmtSignedMoney(ptDayPrem),
    ]);
    afterFeeCustom.push([
      fmtSignedMoney(ptAfterFee),
      fmtMoney(ptCumFees),
      fmtMoney(ptFees),
    ]);
    dailyCustom.push([
      fmtSignedMoney(ptDayPnl),
      fmtSignedMoney(ptDayPrem),
      fmtMoney(ptFees),
      fmtSignedMoney(ptRealized),
    ]);
    ddCustom.push([
      fmtSignedMoney(ptDd),
      fmtSignedMoney(ptRealized),
      fmtMoney(ptCumFees),
    ]);
  }

  var equitySplit = splitEquitySeriesAtZero(dates, cumPnl);
  var equityAllNeg = equitySplit.hasNeg && !equitySplit.hasPos;
  var lineColor = equityAllNeg ? t.put : t.call;

  var chartWidth = measureLedgerChartWidth(el);
  var axisSpec = computeLedgerDateAxisSpec(dates, chartWidth, null);
  var traceMode = axisSpec ? axisSpec.traceMode : "lines+markers";
  var primaryMarkerSize = axisSpec ? axisSpec.primaryMarkerSize : 6;
  var secondaryMarkerSize = axisSpec ? axisSpec.secondaryMarkerSize : 5;

  el._ledgerClickCtx = null;
  if (!el.data) el.innerHTML = "";
  el.classList.remove("is-idle");

  var yAxisLabel =
    chartMode === "daily"
      ? "Daily P&L ($)"
      : chartMode === "drawdown"
        ? "Drawdown ($)"
        : "Cumulative USD ($)";
  var lineLayout = baseLayout(t, "Activity Date (" + report.window + ")", yAxisLabel);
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

  var traces = [];
  if (chartMode === "daily") {
    traces.push({
      type: "bar",
      name: "Daily P&L (Ex-Fee)",
      x: dates,
      y: dayPnl,
      marker: { color: dayColors },
      customdata: dailyCustom,
      hovertemplate:
        "<b>Day P&L:</b> %{customdata[0]} (Premium %{customdata[1]} \u2022 Fees %{customdata[2]} \u2022 Cumul. %{customdata[3]})<extra></extra>",
    });
  } else if (chartMode === "drawdown") {
    traces.push({
      type: "scatter",
      mode: traceMode,
      name: "Drawdown (Ex-Fee)",
      x: dates,
      y: drawdowns,
      line: { color: t.put, width: 2 },
      marker: { color: t.put, size: primaryMarkerSize },
      fill: "tozeroy",
      fillcolor: t.putBg,
      customdata: ddCustom,
      hovertemplate:
        "<b>Drawdown (Ex-Fee):</b> %{customdata[0]} (Cumul. %{customdata[1]} \u2022 Cumul. Fees %{customdata[2]})<extra></extra>",
    });
  } else {
    if (equitySplit.hasPos && equitySplit.hasNeg) {
      var equityPointColors = cumPnl.map(function (v) {
        return v >= 0 ? t.call : t.put;
      });
      traces.push({
        type: "scatter",
        mode: "lines",
        name: "Realized (Ex-Fee)",
        legendgroup: "realized_ex_fee",
        showlegend: true,
        x: equitySplit.posX,
        y: equitySplit.posY,
        connectgaps: false,
        line: { color: t.call, width: 2.5 },
        fill: "tozeroy",
        fillcolor: t.callBg,
        hoverinfo: "skip",
        meta: { ledgerRole: "equity_split_line" },
      });
      traces.push({
        type: "scatter",
        mode: "lines",
        name: "Realized (Ex-Fee)",
        legendgroup: "realized_ex_fee",
        showlegend: false,
        x: equitySplit.negX,
        y: equitySplit.negY,
        connectgaps: false,
        line: { color: t.put, width: 2.5 },
        fill: "tozeroy",
        fillcolor: t.putBg,
        hoverinfo: "skip",
        meta: { ledgerRole: "equity_split_line" },
      });
      traces.push({
        type: "scatter",
        mode: "markers",
        name: "Realized (Ex-Fee)",
        legendgroup: "realized_ex_fee",
        showlegend: false,
        x: dates,
        y: cumPnl,
        marker: {
          color: equityPointColors,
          size: primaryMarkerSize,
          opacity: traceMode === "lines+markers" ? 1 : 0,
        },
        customdata: equityCustom,
        hovertemplate:
          "<b>Realized (Ex-Fee):</b> %{customdata[0]} (Day %{customdata[1]}%{customdata[2]})<extra></extra>",
        meta: { ledgerRole: "equity_split_markers" },
      });
    } else {
      traces.push({
        type: "scatter",
        mode: traceMode,
        name: "Realized (Ex-Fee)",
        x: dates,
        y: cumPnl,
        line: { color: lineColor, width: 2.5 },
        marker: { color: lineColor, size: primaryMarkerSize },
        fill: "tozeroy",
        fillcolor: equityAllNeg ? t.putBg : t.callBg,
        customdata: equityCustom,
        hovertemplate:
          "<b>Realized (Ex-Fee):</b> %{customdata[0]} (Day %{customdata[1]}%{customdata[2]})<extra></extra>",
      });
    }
    if (showPremium) {
      traces.push({
        type: "scatter",
        mode: traceMode,
        name: "Net Option Premium",
        x: dates,
        y: cumPrem,
        line: { color: t.dtePalette[0], width: 2, dash: "dot" },
        marker: { color: t.dtePalette[0], size: secondaryMarkerSize },
        customdata: premCustom,
        hovertemplate:
          "<b>Net Premium:</b> %{customdata[0]} (Day %{customdata[1]})<extra></extra>",
      });
    }
    if (showAfterFee) {
      traces.push({
        type: "scatter",
        mode: traceMode,
        name: "After-Fee Realized",
        x: dates,
        y: cumAfterFee,
        line: { color: t.warn, width: 2, dash: "dash" },
        marker: { color: t.warn, size: secondaryMarkerSize },
        customdata: afterFeeCustom,
        hovertemplate:
          "<b>After-Fee P&L:</b> %{customdata[0]} (Cumul. Fees %{customdata[1]} / Day %{customdata[2]})<extra></extra>",
      });
    }
  }

  window.Plotly.react(el, traces, lineLayout, { responsive: true, displayModeBar: false });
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
