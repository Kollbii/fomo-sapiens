/* IBKR Options Analyzer dashboard — Shared Plotly theme variables, layout factory, resize, and idle helpers. */

import { dom } from "./state.js";

var rafByCanvasId = {};

export function currentTheme() {
  return document.documentElement.getAttribute("data-theme") === "terminal"
    ? "terminal"
    : "print";
}

export function themeVars() {
  var styles = window.getComputedStyle(document.documentElement);
  function cssVar(name, fallback) {
    var val = styles.getPropertyValue(name);
    return val ? val.trim() : fallback;
  }
  var isTerminal = currentTheme() === "terminal";
  return {
    isTerminal: isTerminal,
    bg: cssVar("--plotly-bg", isTerminal ? "#11161F" : "#FFFFFF"),
    grid: cssVar("--plotly-grid", isTerminal ? "#1E2636" : "#E8E4DA"),
    ink: cssVar("--plotly-ink", isTerminal ? "#EAECEF" : "#111111"),
    muted: cssVar("--text-muted", isTerminal ? "#8B97AA" : "#5C5C5C"),
    call: cssVar("--accent-call", isTerminal ? "#10B981" : "#0F6E4F"),
    put: cssVar("--accent-put", isTerminal ? "#F25555" : "#A82020"),
    callBg: cssVar(
      "--accent-call-bg",
      isTerminal ? "rgba(16, 185, 129, 0.14)" : "rgba(15, 110, 79, 0.11)"
    ),
    putBg: cssVar(
      "--accent-put-bg",
      isTerminal ? "rgba(239, 68, 68, 0.14)" : "rgba(168, 32, 32, 0.11)"
    ),
    legBuy: cssVar("--corridor-leg-buy", isTerminal ? "#F59E0B" : "#B45309"),
    legSell: cssVar("--corridor-leg-sell", isTerminal ? "#FB923C" : "#EA580C"),
    anomaly: cssVar("--accent-anomaly", isTerminal ? "#FB923C" : "#B83B0A"),
    warn: cssVar("--accent-warn", isTerminal ? "#F59E0B" : "#9A4306"),
    accentFocus: cssVar("--accent-focus", isTerminal ? "#38BDF8" : "#1D4ED8"),
    fanOuter: cssVar(
      "--bt-fan-outer-fill",
      isTerminal ? "rgba(56, 189, 248, 0.12)" : "rgba(29, 78, 216, 0.10)"
    ),
    fanInner: cssVar(
      "--bt-fan-inner-fill",
      isTerminal ? "rgba(56, 189, 248, 0.22)" : "rgba(29, 78, 216, 0.20)"
    ),
    heatLow: cssVar("--bt-heat-low", isTerminal ? "#EF4444" : "#A82020"),
    heatMid: cssVar("--bt-heat-mid", isTerminal ? "#1E2636" : "#F3EFE6"),
    heatHigh: cssVar("--bt-heat-high", isTerminal ? "#10B981" : "#0F6E4F"),
    heatZeroLine: cssVar(
      "--bt-heat-zero-line",
      isTerminal ? "rgba(160, 170, 184, 0.35)" : "rgba(74, 74, 74, 0.35)"
    ),
    transparent: cssVar("--bt-transparent", "rgba(0, 0, 0, 0)"),
    fontMono: cssVar("--font-mono", "monospace"),
    dtePalette: isTerminal
      ? ["#38BDF8", "#10B981", "#F59E0B", "#A78BFA", "#F472B6"]
      : ["#1D4ED8", "#0F6E4F", "#B45309", "#6D28D9", "#A82020"],
    callDteShades: isTerminal
      ? ["#059669", "#10B981", "#34D399", "#6EE7B7", "#A7F3D0"]
      : ["#0B4F38", "#0F6E4F", "#1B8A64", "#3FA682", "#72C0A4"],
    putDteShades: isTerminal
      ? ["#DC2626", "#EF4444", "#F87171", "#FCA5A5", "#FECACA"]
      : ["#7F1616", "#A82020", "#C53B3B", "#DC6363", "#EA9292"],
  };
}

export function makeVerticalMarker(xVal, label, color, yPos, dash, theme) {
  if (xVal === null || xVal === undefined || Number.isNaN(Number(xVal))) {
    return { shape: null, annotation: null };
  }
  var bgFill = theme && theme.bg ? theme.bg : "rgba(255,255,255,0.92)";
  var fontFam = theme && theme.fontMono ? theme.fontMono : "monospace";
  return {
    shape: {
      type: "line",
      x0: xVal,
      x1: xVal,
      y0: 0,
      y1: 1,
      yref: "paper",
      line: { color: color, width: 2, dash: dash || "dash" },
    },
    annotation: {
      x: xVal,
      y: yPos !== undefined ? yPos : 0.99,
      yref: "paper",
      text: "<b>" + label + "</b>",
      showarrow: false,
      font: { size: 11, color: color, family: fontFam },
      bgcolor: bgFill,
      bordercolor: color,
      borderwidth: 1.5,
      borderpad: 3,
      yanchor: "top",
    },
  };
}

export function baseLayout(t, xTitle, yTitle, markers) {
  var shapes = [];
  var annotations = [];
  if (markers && markers.length) {
    for (var i = 0; i < markers.length; i++) {
      if (markers[i] && markers[i].shape) shapes.push(markers[i].shape);
      if (markers[i] && markers[i].annotation) annotations.push(markers[i].annotation);
    }
  }
  return {
    autosize: true,
    paper_bgcolor: t.bg,
    plot_bgcolor: t.bg,
    font: { family: t.fontMono, size: 11, color: t.ink },
    margin: { t: 28, r: 22, b: 44, l: 54 },
    xaxis: {
      title: { text: xTitle, font: { size: 11, color: t.muted } },
      gridcolor: t.grid,
      zerolinecolor: t.grid,
      tickfont: { color: t.ink },
    },
    yaxis: {
      title: { text: yTitle, font: { size: 11, color: t.muted } },
      gridcolor: t.grid,
      zerolinecolor: t.grid,
      tickfont: { color: t.ink },
    },
    legend: {
      orientation: "h",
      y: 1.12,
      x: 0,
      font: { size: 10, color: t.ink },
    },
    shapes: shapes,
    annotations: annotations,
    hovermode: "x unified",
    hoverlabel: {
      align: "left",
      font: { family: t.fontMono, size: 11 },
    },
  };
}

export function schedulePlotlyResize(canvasEl) {
  if (!canvasEl || typeof window.Plotly === "undefined" || !canvasEl.data) return;
  var cardEl = canvasEl.closest ? canvasEl.closest(".panel-card") : null;
  if (cardEl && cardEl.classList.contains("is-hidden")) return;
  var cid = canvasEl.id || "chart";
  if (rafByCanvasId[cid]) {
    window.cancelAnimationFrame(rafByCanvasId[cid]);
  }
  rafByCanvasId[cid] = window.requestAnimationFrame(function () {
    var cardNow = canvasEl.closest ? canvasEl.closest(".panel-card") : null;
    if (cardNow && cardNow.classList.contains("is-hidden")) return;
    var rect = canvasEl.getBoundingClientRect ? canvasEl.getBoundingClientRect() : null;
    if (rect && (rect.width <= 0 || rect.height <= 0)) return;
    if (window.Plotly && window.Plotly.Plots && canvasEl.data) {
      window.Plotly.Plots.resize(canvasEl);
    }
  });
}

export function safePlotlyReact(canvasEl, traces, layout, config) {
  if (!canvasEl || typeof window.Plotly === "undefined") return;
  canvasEl.classList.remove("is-idle");
  if (!canvasEl.data) {
    canvasEl.innerHTML = "";
  }
  window.Plotly.react(
    canvasEl,
    traces,
    layout,
    config || { responsive: true, displayModeBar: false }
  );
}

export function renderChartIdlePlaceholder(canvasEl, htmlMessage) {
  if (!canvasEl) return;
  if (typeof window.Plotly !== "undefined" && canvasEl.data) {
    window.Plotly.purge(canvasEl);
  }
  canvasEl.classList.add("is-idle");
  canvasEl.innerHTML = '<div class="strategy-empty-state">' + htmlMessage + "</div>";
}

export function updateThemeToggleLabel() {
  if (!dom.themeToggle) return;
  dom.themeToggle.textContent =
    currentTheme() === "terminal" ? "PRINT EDITION" : "TERMINAL THEME";
}
