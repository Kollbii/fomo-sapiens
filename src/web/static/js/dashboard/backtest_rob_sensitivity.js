/* IBKR Options Analyzer dashboard — Backtest Robustness: 2D Parameter Sensitivity Matrix renderer. */

import {
  dom,
  state,
} from "./state.js";
import { baseLayout } from "./charts.js";
import {
  fmtPct,
  signedMoney,
} from "./backtest_tables.js";
import { SENSITIVITY_PARAM_LABELS } from "./backtest_config.js";
import {
  OBJECTIVE_LABELS,
  DEFAULT_CHART_TITLES,
  isWheelOrCcStrategy,
  fmtNumOpt,
  fmtObjectiveValue,
  kpiCardHtml,
  setChartTitleEl,
  legendTopConfig,
  plotRobChart,
  purgeRobPlaceholder,
} from "./backtest_rob_helpers.js";

export function isAxisSupportedForStrategy(param, strat) {
  if (param === "target_delta") {
    return strat === "COVERED_CALL" || strat === "WHEEL";
  }
  if (param === "min_entry_ror_pct") {
    return strat === "BULL_PUT_SPREAD";
  }
  if (param === "min_entry_credit_dollars") {
    return (
      strat === "BULL_PUT_SPREAD" ||
      strat === "COVERED_CALL" ||
      strat === "WHEEL"
    );
  }
  return true;
}

function pickSupportedAxisFallback(strat, excludeParam) {
  var order = isWheelOrCcStrategy(strat)
    ? [
        "target_delta",
        "profit_target_pct",
        "stop_loss_pct",
        "exit_dte",
        "dte_bucket",
        "min_entry_credit_dollars",
      ]
    : [
        "profit_target_pct",
        "stop_loss_pct",
        "exit_dte",
        "dte_bucket",
        "min_entry_credit_dollars",
        "min_entry_ror_pct",
      ];
  for (var i = 0; i < order.length; i++) {
    var cand = order[i];
    if (cand !== excludeParam && isAxisSupportedForStrategy(cand, strat)) {
      return cand;
    }
  }
  return "profit_target_pct";
}

function applyAxisOptionSupport(selectEl, strat) {
  if (!selectEl || !selectEl.options || !selectEl.options.length) return;
  for (var i = 0; i < selectEl.options.length; i++) {
    var opt = selectEl.options[i];
    if (!opt.dataset) opt.dataset = {};
    if (!opt.dataset.baseLabel) {
      opt.dataset.baseLabel = String(opt.textContent || "").trim();
    }
    var supported = isAxisSupportedForStrategy(opt.value, strat);
    opt.disabled = !supported;
    opt.textContent = supported ? opt.dataset.baseLabel : opt.dataset.baseLabel + " (N/A)";
  }
}

export function syncSensitivityAxisOptions(strat, changedAxis) {
  var s = strat || (dom.backtestStrategySelect ? dom.backtestStrategySelect.value : "BULL_PUT_SPREAD");
  applyAxisOptionSupport(dom.btRobSensX, s);
  applyAxisOptionSupport(dom.btRobSensY, s);

  if (dom.btRobSensX && !isAxisSupportedForStrategy(dom.btRobSensX.value, s)) {
    dom.btRobSensX.value = pickSupportedAxisFallback(s, dom.btRobSensY ? dom.btRobSensY.value : "");
  }
  if (dom.btRobSensY && !isAxisSupportedForStrategy(dom.btRobSensY.value, s)) {
    dom.btRobSensY.value = pickSupportedAxisFallback(s, dom.btRobSensX ? dom.btRobSensX.value : "");
  }

  if (dom.btRobSensX && dom.btRobSensY && dom.btRobSensX.value === dom.btRobSensY.value) {
    if (changedAxis === "Y") {
      dom.btRobSensX.value = pickSupportedAxisFallback(s, dom.btRobSensY.value);
    } else {
      dom.btRobSensY.value = pickSupportedAxisFallback(s, dom.btRobSensX.value);
    }
  }
}

function updateSensitivityInspector(cell) {
  state.backtestRobustnessSelectedCell = cell || null;
  if (dom.btRobApplyCellBtn) {
    dom.btRobApplyCellBtn.disabled = !cell;
  }
  if (!dom.btRobSensCellInfo) return;
  if (!cell) {
    dom.btRobSensCellInfo.textContent =
      "Click any heatmap cell to inspect metrics and apply parameters to Systematic Study.";
    return;
  }
  var xLbl = SENSITIVITY_PARAM_LABELS[cell.x_param] || cell.x_param;
  var yLbl = SENSITIVITY_PARAM_LABELS[cell.y_param] || cell.y_param;
  dom.btRobSensCellInfo.textContent =
    xLbl +
    ": " +
    cell.x_label +
    " \u2022 " +
    yLbl +
    ": " +
    cell.y_label +
    " \u2022 Trades: " +
    cell.closed_trades +
    " \u2022 WR: " +
    fmtPct(cell.win_rate_pct, false) +
    " \u2022 Exp: " +
    signedMoney(cell.expectancy_dollars) +
    " \u2022 MaxDD: " +
    fmtPct(cell.max_drawdown_pct, false);
}

function parseCssColorRgb(colorStr) {
  var s = String(colorStr || "").trim();
  var hex3 = s.match(/^#([0-9a-f]{3})$/i);
  if (hex3) {
    var h = hex3[1];
    return [
      parseInt(h.charAt(0) + h.charAt(0), 16),
      parseInt(h.charAt(1) + h.charAt(1), 16),
      parseInt(h.charAt(2) + h.charAt(2), 16),
    ];
  }
  var hex6 = s.match(/^#([0-9a-f]{6})$/i);
  if (hex6) {
    var v = hex6[1];
    return [
      parseInt(v.slice(0, 2), 16),
      parseInt(v.slice(2, 4), 16),
      parseInt(v.slice(4, 6), 16),
    ];
  }
  var rgbM = s.match(/^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i);
  if (rgbM) {
    return [Number(rgbM[1]), Number(rgbM[2]), Number(rgbM[3])];
  }
  return null;
}

function relativeLuminance(rgb) {
  function lin(c) {
    var s = c / 255;
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  }
  return 0.2126 * lin(rgb[0]) + 0.7152 * lin(rgb[1]) + 0.0722 * lin(rgb[2]);
}

function contrastRatio(l1, l2) {
  var hi = Math.max(l1, l2);
  var lo = Math.min(l1, l2);
  return (hi + 0.05) / (lo + 0.05);
}

function interpolateRgb(rgbA, rgbB, frac) {
  var f = Math.max(0, Math.min(1, frac));
  return [
    Math.round(rgbA[0] + (rgbB[0] - rgbA[0]) * f),
    Math.round(rgbA[1] + (rgbB[1] - rgbA[1]) * f),
    Math.round(rgbA[2] + (rgbB[2] - rgbA[2]) * f),
  ];
}

export function pickHeatmapTextColor(val, zmin, zmax, t) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) {
    return t.ink;
  }
  var rgbLow = parseCssColorRgb(t.heatLow);
  var rgbMid = parseCssColorRgb(t.heatMid);
  var rgbHigh = parseCssColorRgb(t.heatHigh);
  var rgbInk = parseCssColorRgb(t.ink);
  var rgbBg = parseCssColorRgb(t.bg);
  if (!rgbLow || !rgbMid || !rgbHigh || !rgbInk || !rgbBg) {
    return t.ink;
  }
  var pos = zmax > zmin ? Math.max(0, Math.min(1, (Number(val) - zmin) / (zmax - zmin))) : 0.5;
  var cellRgb =
    pos <= 0.5
      ? interpolateRgb(rgbLow, rgbMid, pos / 0.5)
      : interpolateRgb(rgbMid, rgbHigh, (pos - 0.5) / 0.5);
  var lCell = relativeLuminance(cellRgb);
  var crInk = contrastRatio(lCell, relativeLuminance(rgbInk));
  var crBg = contrastRatio(lCell, relativeLuminance(rgbBg));
  return crBg > crInk ? t.bg : t.ink;
}

export function renderSensitivitySection(sens, t) {
  if (!sens) {
    setChartTitleEl(dom.btRobSensChartTitle, DEFAULT_CHART_TITLES.sensitivity);
    if (dom.btRobSensKpis) dom.btRobSensKpis.innerHTML = "";
    purgeRobPlaceholder(
      dom.btRobSensChart,
      "Click <strong>Run Full Audit</strong> or <strong>Re-run Surface</strong> to render the 2D parameter plateau heatmap."
    );
    updateSensitivityInspector(null);
    return;
  }

  if (dom.btRobSensKpis) {
    var scoreCls =
      sens.plateau_stability_score >= 60
        ? "is-pos"
        : sens.plateau_stability_score >= 35
          ? "is-warn"
          : "is-neg";
    var optText = sens.optimal_cell
      ? sens.optimal_cell.x_label + " \u00D7 " + sens.optimal_cell.y_label
      : "\u2014";
    var optSub = sens.optimal_cell
      ? fmtObjectiveValue(sens.objective, sens.optimal_cell.objective_value)
      : "No valid optimal cell";
    var baseSub = sens.baseline_cell
      ? sens.baseline_cell.x_label + " \u00D7 " + sens.baseline_cell.y_label
      : "\u2014";
    dom.btRobSensKpis.innerHTML = [
      kpiCardHtml(
        "Plateau Score",
        sens.plateau_stability_score.toFixed(0) + " / 100",
        sens.valid_cells_count + " / " + sens.total_cells_count + " valid cells",
        scoreCls,
        "Measures neighborhood consistency around the top cell (0-100). Higher scores (>= 60) indicate a broad, resilient parameter plateau."
      ),
      kpiCardHtml(
        "Profitable Grid",
        fmtPct(sens.profitable_cells_pct, false),
        "Baseline: " + baseSub,
        sens.profitable_cells_pct >= 50 ? "is-pos" : "is-warn",
        "Percentage of valid parameter combinations that produced positive net expectancy."
      ),
      kpiCardHtml(
        "Deflated Sharpe (DSR)",
        fmtNumOpt(sens.deflated_sharpe_ratio, 2),
        sens.multiple_testing_warning ? "Multiple-testing warning" : "Haircut-adjusted",
        sens.multiple_testing_warning ? "is-warn" : "",
        "Bailey & Lopez de Prado Sharpe haircut accounting for multiple testing across the 25 or 49 grid trials."
      ),
      kpiCardHtml(
        "Optimal Cell",
        optText,
        optSub,
        "",
        "Best 2D parameter pair ranked by smoothed neighborhood score to avoid isolated single-cell spikes."
      ),
    ].join("");
  }

  if (dom.btRobSensChart) {
    var cells = Array.isArray(sens.cells) ? sens.cells : [];
    if (!cells.length) {
      setChartTitleEl(dom.btRobSensChartTitle, DEFAULT_CHART_TITLES.sensitivity);
      purgeRobPlaceholder(dom.btRobSensChart, "No sensitivity cells returned.");
      updateSensitivityInspector(null);
      return;
    }

    var nx = sens.x_values.length;
    var ny = sens.y_values.length;
    var xIndices = [];
    for (var xi = 0; xi < nx; xi++) xIndices.push(xi);
    var yIndices = [];
    for (var yi0 = 0; yi0 < ny; yi0++) yIndices.push(yi0);
    var xLabels = [];
    var yLabels = [];
    var zMatrix = [];
    var hoverMatrix = [];
    var cellLookup = {};
    var numericVals = [];

    for (var yi = 0; yi < ny; yi++) {
      zMatrix.push(new Array(nx).fill(null));
      hoverMatrix.push(new Array(nx).fill(""));
    }

    for (var i = 0; i < cells.length; i++) {
      var c = cells[i];
      if (!xLabels[c.x_index]) xLabels[c.x_index] = c.x_label;
      if (!yLabels[c.y_index]) yLabels[c.y_index] = c.y_label;
      zMatrix[c.y_index][c.x_index] = c.objective_value;
      if (
        c.objective_value !== null &&
        c.objective_value !== undefined &&
        Number.isFinite(Number(c.objective_value))
      ) {
        numericVals.push(Number(c.objective_value));
      }
      var valStr = fmtObjectiveValue(sens.objective, c.objective_value);
      var tag = c.is_baseline ? " [BASE]" : c.is_optimal ? " [OPT]" : "";
      hoverMatrix[c.y_index][c.x_index] =
        "<b>" +
        (SENSITIVITY_PARAM_LABELS[sens.x_param] || sens.x_param) +
        ": " +
        c.x_label +
        " \u2022 " +
        (SENSITIVITY_PARAM_LABELS[sens.y_param] || sens.y_param) +
        ": " +
        c.y_label +
        "</b>" +
        tag +
        "<br>Objective (" +
        (OBJECTIVE_LABELS[sens.objective] || sens.objective) +
        "): " +
        valStr +
        "<br>Smoothed Score: " +
        fmtNumOpt(c.smoothed_score, 2) +
        "<br>Closed Trades: " +
        c.closed_trades +
        "<br>Win Rate: " +
        fmtPct(c.win_rate_pct, false) +
        "<br>Expectancy: " +
        signedMoney(c.expectancy_dollars) +
        "<br>MaxDD: " +
        fmtPct(c.max_drawdown_pct, false);
      cellLookup[c.x_index + ":" + c.y_index] = c;
    }
    for (var lx = 0; lx < nx; lx++) {
      if (xLabels[lx] === undefined) xLabels[lx] = String(sens.x_values[lx]);
    }
    for (var ly = 0; ly < ny; ly++) {
      if (yLabels[ly] === undefined) yLabels[ly] = String(sens.y_values[ly]);
    }

    var signedObj =
      sens.objective !== "win_rate_pct" && sens.objective !== "profit_factor";
    var minZ = numericVals.length ? Math.min.apply(null, numericVals) : 0;
    var maxZ = numericVals.length ? Math.max.apply(null, numericVals) : 1;
    var zmin;
    var zmax;
    if (signedObj) {
      var maxAbs = numericVals.length ? Math.max(Math.abs(minZ), Math.abs(maxZ)) : 1;
      if (maxAbs === 0) maxAbs = 1;
      zmin = -maxAbs;
      zmax = maxAbs;
    } else {
      zmin = minZ;
      zmax = maxZ;
      if (zmin === zmax) {
        zmin = zmin - 1;
        zmax = zmax + 1;
      }
    }

    var annotations = [];
    for (var ai = 0; ai < cells.length; ai++) {
      var ac = cells[ai];
      var aValStr = fmtObjectiveValue(sens.objective, ac.objective_value);
      var aBadge = "";
      if (ac.is_optimal && ac.is_baseline) {
        aBadge = "<br><b>\u2605 OPT \u2022 BASE</b>";
      } else if (ac.is_optimal) {
        aBadge = "<br><b>\u2605 OPT</b>";
      } else if (ac.is_baseline) {
        aBadge = "<br><b>BASE</b>";
      }
      var annText = (ac.is_optimal || ac.is_baseline ? "<b>" + aValStr + "</b>" : aValStr) + aBadge;
      annotations.push({
        x: ac.x_index,
        y: ac.y_index,
        xref: "x",
        yref: "y",
        text: annText,
        showarrow: false,
        align: "center",
        captureevents: false,
        font: {
          family: t.fontMono,
          size: 10,
          color: pickHeatmapTextColor(ac.objective_value, zmin, zmax, t),
        },
      });
    }

    var heatmapTrace = {
      type: "heatmap",
      x: xIndices,
      y: yIndices,
      z: zMatrix,
      zmin: zmin,
      zmax: zmax,
      texttemplate: undefined,
      customdata: hoverMatrix,
      hovertemplate: "%{customdata}<extra></extra>",
      colorscale: [
        [0, t.heatLow],
        [0.5, t.heatMid],
        [1, t.heatHigh],
      ],
      colorbar: {
        title: { text: OBJECTIVE_LABELS[sens.objective] || sens.objective, font: { size: 10, color: t.ink } },
        tickfont: { size: 10, color: t.ink, family: t.fontMono },
      },
      xgap: 2,
      ygap: 2,
    };
    if (signedObj) {
      heatmapTrace.zmid = 0;
    }

    var traces = [heatmapTrace];
    if (sens.baseline_cell) {
      traces.push({
        type: "scatter",
        mode: "markers",
        name: "Baseline",
        x: [sens.baseline_cell.x_index],
        y: [sens.baseline_cell.y_index],
        marker: { symbol: "square-open", size: 18, color: t.ink, line: { width: 2, color: t.ink } },
        hoverinfo: "skip",
      });
    }
    if (sens.optimal_cell) {
      traces.push({
        type: "scatter",
        mode: "markers",
        name: "Optimal",
        x: [sens.optimal_cell.x_index],
        y: [sens.optimal_cell.y_index],
        marker: { symbol: "diamond-open", size: 18, color: t.accentFocus, line: { width: 2, color: t.accentFocus } },
        hoverinfo: "skip",
      });
    }

    setChartTitleEl(
      dom.btRobSensChartTitle,
      "2D Sensitivity Heatmap (" +
        (OBJECTIVE_LABELS[sens.objective] || sens.objective) +
        ")"
    );

    var hLayout = baseLayout(
      t,
      SENSITIVITY_PARAM_LABELS[sens.x_param] || sens.x_param,
      SENSITIVITY_PARAM_LABELS[sens.y_param] || sens.y_param,
      []
    );
    hLayout.hovermode = "closest";
    hLayout.xaxis = Object.assign({}, hLayout.xaxis, {
      type: "linear",
      tickmode: "array",
      tickvals: xIndices,
      ticktext: xLabels,
      range: [-0.5, nx - 0.5],
      showgrid: false,
      zeroline: false,
    });
    hLayout.yaxis = Object.assign({}, hLayout.yaxis, {
      type: "linear",
      tickmode: "array",
      tickvals: yIndices,
      ticktext: yLabels,
      range: [-0.5, ny - 0.5],
      showgrid: false,
      zeroline: false,
    });
    hLayout.margin = { t: 36, r: 92, b: 48, l: 74 };
    hLayout.legend = legendTopConfig(t);
    hLayout.annotations = annotations;

    plotRobChart(dom.btRobSensChart, traces, hLayout);
    dom.btRobSensChart._robSensitivityLookup = {
      x_param: sens.x_param,
      y_param: sens.y_param,
      byIdx: cellLookup,
    };
    if (!dom.btRobSensChart._robSensitivityClickBound && typeof dom.btRobSensChart.on === "function") {
      dom.btRobSensChart._robSensitivityClickBound = true;
      dom.btRobSensChart.on("plotly_click", function (ev) {
        if (!ev || !ev.points || !ev.points.length) return;
        var pt = ev.points[0];
        var meta = dom.btRobSensChart._robSensitivityLookup;
        if (!meta) return;
        var colIdx = null;
        var rowIdx = null;
        if (typeof pt.x === "number" && typeof pt.y === "number") {
          colIdx = Math.round(pt.x);
          rowIdx = Math.round(pt.y);
        } else if (Array.isArray(pt.pointNumber)) {
          rowIdx = pt.pointNumber[0];
          colIdx = pt.pointNumber[1];
        }
        if (rowIdx === null || colIdx === null) return;
        var picked = meta.byIdx[colIdx + ":" + rowIdx];
        if (!picked) return;
        updateSensitivityInspector(
          Object.assign({}, picked, { x_param: meta.x_param, y_param: meta.y_param })
        );
      });
    }
    if (sens.optimal_cell) {
      updateSensitivityInspector(
        Object.assign({}, sens.optimal_cell, { x_param: sens.x_param, y_param: sens.y_param })
      );
    } else {
      updateSensitivityInspector(null);
    }
  }
}
