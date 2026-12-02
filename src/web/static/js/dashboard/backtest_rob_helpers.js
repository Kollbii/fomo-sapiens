/* IBKR Options Analyzer dashboard — Shared helpers for Backtest Robustness Suite renderers. */

import { state } from "./state.js";
import { escapeHtml } from "./helpers.js";
import {
  fmtPct,
  signedMoney,
} from "./backtest_tables.js";

export var OBJECTIVE_LABELS = {
  expectancy_dollars: "Expectancy ($)",
  return_on_risk_pct: "RoR %",
  total_return_pct: "Total Return %",
  profit_factor: "Profit Factor",
  sharpe: "Sharpe",
  calmar: "Calmar",
  win_rate_pct: "Win Rate %",
};

export var WFO_MODE_LABELS = {
  PURGED_WFO: "Purged Walk-Forward",
  FIXED_WINDOWS: "Fixed Windows",
};

export function isWheelOrCcStrategy(strat) {
  return strat === "COVERED_CALL" || strat === "WHEEL";
}

export function optionalInt(el) {
  if (!el) return null;
  var raw = String(el.value || "").trim();
  if (!raw) return null;
  var n = parseInt(raw, 10);
  return Number.isNaN(n) ? null : n;
}

export function optionalFloat(el) {
  if (!el) return null;
  var raw = String(el.value || "").trim();
  if (!raw) return null;
  var n = Number(raw);
  return Number.isNaN(n) ? null : n;
}

export function fmtNumOpt(val, digits) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "\u2014";
  return Number(val).toFixed(digits === undefined ? 2 : digits);
}

export function fmtObjectiveValue(objective, val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "\u2014";
  var n = Number(val);
  if (objective === "expectancy_dollars") return signedMoney(n);
  if (
    objective === "return_on_risk_pct" ||
    objective === "total_return_pct" ||
    objective === "win_rate_pct"
  ) {
    return fmtPct(n, objective !== "win_rate_pct");
  }
  return n.toFixed(2);
}

export function kpiCardHtml(label, value, sub, cls, tip) {
  var headHtml = tip
    ? '<div class="backtest-kpi__head">' +
      '<span class="backtest-kpi__label">' +
      escapeHtml(label) +
      "</span>" +
      '<button type="button" class="bt-info-btn" data-tip="' +
      escapeHtml(tip) +
      '" aria-label="Info: ' +
      escapeHtml(label) +
      '">i</button>' +
      "</div>"
    : '<span class="backtest-kpi__label">' + escapeHtml(label) + "</span>";
  return (
    '<div class="backtest-kpi">' +
    headHtml +
    '<span class="backtest-kpi__value ' +
    (cls || "") +
    '">' +
    escapeHtml(value) +
    "</span>" +
    (sub ? '<span class="backtest-kpi__sub">' + escapeHtml(sub) + "</span>" : "") +
    "</div>"
  );
}

export var DEFAULT_CHART_TITLES = {
  cohorts: "All-Days Entry-Date Invariant Equity & Drawdown",
  sensitivity: "2D Sensitivity Heatmap",
  walkforward: "Stitched Out-of-Sample vs Baseline Equity",
  mcFan: "Stationary Block Bootstrap Fan (P5 / P25 / P50 / P75 / P95)",
  mcDd: "Simulated Max Drawdown Distribution",
};

export function setChartTitleEl(el, text) {
  if (el) el.textContent = text;
}

export function legendTopConfig(t) {
  return {
    orientation: "h",
    x: 0,
    xanchor: "left",
    y: 1.02,
    yanchor: "bottom",
    bgcolor: t.transparent,
    font: { size: 10, color: t.ink },
  };
}

export function plotRobChart(el, traces, layout) {
  if (!el || typeof window.Plotly === "undefined") return;
  el.classList.remove("is-idle");
  if (!el.data) {
    el.innerHTML = "";
  }
  window.Plotly.react(el, traces, layout, {
    responsive: true,
    displayModeBar: false,
  });
}

export function purgeRobPlaceholder(el, msgHtml) {
  if (!el) return;
  if (typeof window.Plotly !== "undefined" && el.data) {
    window.Plotly.purge(el);
  }
  el._robSensitivityClickBound = false;
  el.classList.add("is-idle");
  el.innerHTML = '<div class="strategy-empty-state">' + msgHtml + "</div>";
}
