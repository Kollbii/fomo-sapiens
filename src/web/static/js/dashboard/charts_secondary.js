/* IBKR Options Analyzer dashboard — Secondary Plotly charts (IV smile, anomalies, multi-DTE Greeks) & shared chart helpers. */

import {
  CHART_IDS,
  dom,
} from "./state.js";
import {
  fmtNum,
  formatExpiryIso,
} from "./helpers.js";

// ------------------------------------------------------------------ Plotly Charts
export function renderCorridorEmptyPlaceholder() {
  if (!dom.corridorChartEl) return;
  if (typeof window.Plotly !== "undefined" && dom.corridorChartEl.data) {
    window.Plotly.purge(dom.corridorChartEl);
  }
  dom.corridorChartEl.classList.add("is-idle");
  dom.corridorChartEl.innerHTML =
    '<div class="strategy-empty-state">Load an option snapshot to preview the Put/Call Wall \u00b110 strike corridor, or click <strong>Refresh Corridor Quotes</strong>.</div>';
}

export function renderStrategyEmptyPlaceholder() {
  if (!dom.strategyChartEl) return;
  if (typeof window.Plotly !== "undefined" && dom.strategyChartEl.data) {
    window.Plotly.purge(dom.strategyChartEl);
  }
  dom.strategyChartEl.classList.add("is-idle");
  dom.strategyChartEl.innerHTML =
    '<div class="strategy-empty-state">Click a preset or <strong>Auto-Build from Walls</strong> / <strong>Evaluate / Re-Price</strong> to plot T+0, Midpoint, Expiration &amp; Simulated P&amp;L curves.</div>';
}

export function purgeCharts() {
  if (typeof window.Plotly !== "undefined") {
    for (var i = 0; i < CHART_IDS.length; i++) {
      var el = document.getElementById(CHART_IDS[i]);
      if (el) {
        window.Plotly.purge(el);
        el.innerHTML = "";
      }
    }
  }
  renderCorridorEmptyPlaceholder();
  renderStrategyEmptyPlaceholder();
  if (dom.wallsBasisLabel) {
    dom.wallsBasisLabel.textContent = "NO DATA";
  }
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

export function renderIvSmileChart(data, t) {
  var el = document.getElementById("chart-iv-smile");
  if (!el || typeof window.Plotly === "undefined") return;

  var expiries = data.profiles.expiries || [];
  var traces = [];

  for (var i = 0; i < expiries.length; i++) {
    var b = expiries[i];
    var xs = [];
    var ys = [];
    var rows = b.strikes || [];
    for (var j = 0; j < rows.length; j++) {
      var r = rows[j];
      var ivVals = [];
      if (r.call_iv !== null && r.call_iv !== undefined) ivVals.push(r.call_iv);
      if (r.put_iv !== null && r.put_iv !== undefined) ivVals.push(r.put_iv);
      if (ivVals.length > 0) {
        var meanIv =
          ivVals.reduce(function (acc, v) {
            return acc + v;
          }, 0) / ivVals.length;
        xs.push(r.strike);
        ys.push(Number((meanIv * 100).toFixed(2)));
      }
    }
    traces.push({
      type: "scatter",
      mode: "lines+markers",
      name: b.dte + "d (" + formatExpiryIso(b.expiry) + ")",
      x: xs,
      y: ys,
      line: { color: t.dtePalette[i % t.dtePalette.length], width: 2 },
      marker: { size: 5 },
    });
  }

  var markers = [
    makeVerticalMarker(data.meta.underlying_price, "SPOT", t.ink, 0.99, "dash", t),
  ];
  var layout = baseLayout(t, "Strike ($)", "Implied Volatility (%)", markers);
  window.Plotly.react(el, traces, layout, { responsive: true, displayModeBar: false });
}

export function renderAnomaliesChart(data, t) {
  var el = document.getElementById("chart-anomalies");
  if (!el || typeof window.Plotly === "undefined") return;

  var anomalyMap = {};
  var anoms = data.anomalies.anomalies || [];
  for (var i = 0; i < anoms.length; i++) {
    var a = anoms[i];
    anomalyMap[a.option_conid + "|" + a.expiry + "|" + a.strike + "|" + a.right] = a;
  }

  var normalX = [];
  var normalY = [];
  var normalText = [];
  var anomX = [];
  var anomY = [];
  var anomText = [];
  var anomSizes = [];

  var contracts = data.contracts || [];
  for (var j = 0; j < contracts.length; j++) {
    var c = contracts[j];
    var vol = c.volume !== null && c.volume !== undefined ? Number(c.volume) : 0;
    var oi = c.open_interest !== null && c.open_interest !== undefined ? Number(c.open_interest) : 0;
    var ratio = oi > 0 ? vol / oi : vol > 0 ? vol : 0;
    var key = c.option_conid + "|" + c.expiry + "|" + c.strike + "|" + c.right;
    var flag = anomalyMap[key];
    var label =
      c.expiry +
      " $" +
      c.strike +
      " " +
      c.right +
      " | Vol: " +
      vol +
      " / OI: " +
      oi +
      " (" +
      ratio.toFixed(2) +
      "x)";
    if (flag) {
      anomX.push(c.strike);
      anomY.push(vol);
      anomText.push(label + " | Z=" + fmtNum(flag.volume_zscore, 2));
      anomSizes.push(Math.min(22, Math.max(9, 8 + ratio * 2)));
    } else if (vol > 0) {
      normalX.push(c.strike);
      normalY.push(vol);
      normalText.push(label);
    }
  }

  var traces = [
    {
      type: "scatter",
      mode: "markers",
      name: "Standard Volume",
      x: normalX,
      y: normalY,
      text: normalText,
      hoverinfo: "text",
      marker: { color: t.muted, size: 6, opacity: 0.55 },
    },
    {
      type: "scatter",
      mode: "markers",
      name: "Unusual (Vol>OI / Z-Score)",
      x: anomX,
      y: anomY,
      text: anomText,
      hoverinfo: "text",
      marker: {
        color: t.anomaly,
        size: anomSizes.length ? anomSizes : 10,
        symbol: "diamond",
        line: { width: 1, color: t.ink },
      },
    },
  ];

  var markers = [
    makeVerticalMarker(data.meta.underlying_price, "SPOT", t.ink, 0.99, "dash", t),
  ];
  var layout = baseLayout(t, "Strike ($)", "Contract Volume", markers);
  layout.hovermode = "closest";
  window.Plotly.react(el, traces, layout, { responsive: true, displayModeBar: false });
}

export function renderGreeksChart(data, t) {
  var el = document.getElementById("chart-greeks");
  if (!el || typeof window.Plotly === "undefined") return;

  var metric = dom.greeksMetricSelect ? dom.greeksMetricSelect.value : "gamma";
  var expiries = data.profiles.expiries || [];
  var traces = [];

  for (var i = 0; i < expiries.length; i++) {
    var b = expiries[i];
    var xs = [];
    var ys = [];
    var rows = b.strikes || [];
    for (var j = 0; j < rows.length; j++) {
      var r = rows[j];
      var callVal = r["call_" + metric];
      var putVal = r["put_" + metric];
      var combined = null;
      if (callVal !== null && callVal !== undefined && putVal !== null && putVal !== undefined) {
        combined = metric === "delta" ? (callVal + putVal) / 2 : (callVal + putVal) / 2;
      } else if (callVal !== null && callVal !== undefined) {
        combined = callVal;
      } else if (putVal !== null && putVal !== undefined) {
        combined = putVal;
      }
      if (combined !== null) {
        xs.push(r.strike);
        ys.push(combined);
      }
    }
    traces.push({
      type: "scatter",
      mode: "lines+markers",
      name: b.dte + "d (" + formatExpiryIso(b.expiry) + ")",
      x: xs,
      y: ys,
      line: { color: t.dtePalette[i % t.dtePalette.length], width: 2 },
      marker: { size: 4 },
    });
  }

  var markers = [
    makeVerticalMarker(data.meta.underlying_price, "SPOT", t.ink, 0.99, "dash", t),
  ];
  var yTitle = "Avg Call/Put " + metric.toUpperCase();
  var layout = baseLayout(t, "Strike ($)", yTitle, markers);
  window.Plotly.react(el, traces, layout, { responsive: true, displayModeBar: false });
}
