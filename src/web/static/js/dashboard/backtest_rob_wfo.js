/* IBKR Options Analyzer dashboard — Backtest Robustness: Purged Walk-Forward OOS renderer. */

import { dom } from "./state.js";
import { escapeHtml } from "./helpers.js";
import { baseLayout } from "./charts.js";
import { fmtPct } from "./backtest_tables.js";
import { SENSITIVITY_PARAM_LABELS } from "./backtest_config.js";
import {
  WFO_MODE_LABELS,
  DEFAULT_CHART_TITLES,
  fmtNumOpt,
  kpiCardHtml,
  setChartTitleEl,
  legendTopConfig,
  plotRobChart,
  purgeRobPlaceholder,
} from "./backtest_rob_helpers.js";

export function renderWalkForwardSection(wf, t) {
  if (!wf) {
    setChartTitleEl(dom.btRobWfoChartTitle, DEFAULT_CHART_TITLES.walkforward);
    if (dom.btRobWfoKpis) dom.btRobWfoKpis.innerHTML = "";
    if (dom.btRobWfoWarn) {
      dom.btRobWfoWarn.hidden = true;
      dom.btRobWfoWarn.textContent = "";
    }
    purgeRobPlaceholder(
      dom.btRobWfoChart,
      "Click <strong>Run Full Audit</strong> or <strong>Re-run WFO</strong> to plot stitched out-of-sample vs baseline equity."
    );
    if (dom.btRobWfoTable) {
      var emptyBody = dom.btRobWfoTable.querySelector("tbody");
      if (emptyBody) {
        emptyBody.innerHTML =
          '<tr><td colspan="10" class="text-left">Run audit to inspect walk-forward folds and parameter drift.</td></tr>';
      }
    }
    return;
  }

  if (dom.btRobWfoKpis) {
    var oosCls = wf.oos_total_return_pct >= 0 ? "is-pos" : "is-neg";
    var baseCls = wf.baseline_oos_total_return_pct >= 0 ? "is-pos" : "is-neg";
    dom.btRobWfoKpis.innerHTML = [
      kpiCardHtml(
        "WFE %",
        fmtPct(wf.wfe_pct, false),
        "OOS / IS efficiency",
        wf.wfe_pct !== null && wf.wfe_pct >= 50 ? "is-pos" : "",
        "Walk-Forward Efficiency = annualized Out-of-Sample return divided by In-Sample return. >= 50% suggests parameters generalize."
      ),
      kpiCardHtml(
        "Stitched OOS Ret",
        fmtPct(wf.oos_total_return_pct, true),
        "OOS MaxDD " + fmtPct(-Math.abs(Number(wf.oos_max_drawdown_pct || 0)), false),
        oosCls,
        "Compounded return across unseen Out-of-Sample windows using each fold's IS-selected parameters."
      ),
      kpiCardHtml(
        "Baseline OOS Ret",
        fmtPct(wf.baseline_oos_total_return_pct, true),
        "Fixed config benchmark",
        baseCls,
        "Return of your fixed baseline parameters over the exact same OOS windows for comparison against re-optimized folds."
      ),
      kpiCardHtml(
        "Positive Windows",
        fmtPct(wf.positive_windows_pct, false),
        (Array.isArray(wf.folds) ? wf.folds.length : 0) + " fold(s)",
        wf.positive_windows_pct !== null && wf.positive_windows_pct >= 50 ? "is-pos" : "is-warn",
        "Share of OOS test folds that finished with positive net return."
      ),
      kpiCardHtml(
        "Param Drift",
        fmtNumOpt(wf.parameter_drift_ratio, 2),
        "Fold-to-fold stability",
        "",
        "Normalized jump in selected optimal parameters from fold to fold. Lower values indicate a stable regime."
      ),
    ].join("");
  }

  if (dom.btRobWfoWarn) {
    if (wf.warning_message) {
      dom.btRobWfoWarn.hidden = false;
      dom.btRobWfoWarn.textContent = wf.warning_message;
    } else {
      dom.btRobWfoWarn.hidden = true;
      dom.btRobWfoWarn.textContent = "";
    }
  }

  if (dom.btRobWfoChart) {
    var oosCurve = Array.isArray(wf.stitched_oos_curve) ? wf.stitched_oos_curve : [];
    var baseCurve = Array.isArray(wf.stitched_baseline_curve) ? wf.stitched_baseline_curve : [];
    if (!oosCurve.length) {
      setChartTitleEl(dom.btRobWfoChartTitle, DEFAULT_CHART_TITLES.walkforward);
      purgeRobPlaceholder(
        dom.btRobWfoChart,
        escapeHtml(wf.warning_message || "Insufficient daily bars for walk-forward stitching.")
      );
    } else {
      setChartTitleEl(
        dom.btRobWfoChartTitle,
        "Stitched Out-of-Sample vs Baseline Equity (" + (WFO_MODE_LABELS[wf.mode] || wf.mode) + ")"
      );
      var oosX = oosCurve.map(function (p) {
        return p.market_date;
      });
      var oosY = oosCurve.map(function (p) {
        return Number(p.equity_dollars);
      });
      var traces = [
        {
          type: "scatter",
          mode: "lines",
          name: "Stitched OOS ($)",
          x: oosX,
          y: oosY,
          line: { color: t.call, width: 2.5 },
          hovertemplate: "<b>%{x}</b><br>OOS Equity: $%{y:,.2f}<extra></extra>",
        },
      ];
      if (baseCurve.length) {
        traces.push({
          type: "scatter",
          mode: "lines",
          name: "Baseline OOS ($)",
          x: baseCurve.map(function (p) {
            return p.market_date;
          }),
          y: baseCurve.map(function (p) {
            return Number(p.equity_dollars);
          }),
          line: { color: t.muted, width: 1.8, dash: "dash" },
          hovertemplate: "<b>%{x}</b><br>Baseline Equity: $%{y:,.2f}<extra></extra>",
        });
      }

      var wLayout = baseLayout(t, "OOS Trading Date", "Stitched Equity ($)", []);
      wLayout.xaxis.type = "date";
      wLayout.margin = { t: 36, r: 24, b: 42, l: 64 };
      wLayout.legend = legendTopConfig(t);

      var folds = Array.isArray(wf.folds) ? wf.folds : [];
      for (var f = 0; f < folds.length; f++) {
        var fld = folds[f];
        if (f > 0) {
          wLayout.shapes.push({
            type: "line",
            x0: fld.oos_start_date,
            x1: fld.oos_start_date,
            y0: 0,
            y1: 1,
            yref: "paper",
            line: { color: t.heatZeroLine, width: 1, dash: "dot" },
          });
        }
        wLayout.annotations.push({
          x: fld.oos_start_date,
          y: f % 2 === 0 ? 0.98 : 0.88,
          yshift: 0,
          yref: "paper",
          xanchor: "left",
          yanchor: "top",
          text: "F" + (fld.fold_index + 1) + " " + fld.regime,
          showarrow: false,
          font: { size: 10, color: t.muted, family: t.fontMono },
          bgcolor: t.bg,
          borderpad: 2,
        });
      }
      plotRobChart(dom.btRobWfoChart, traces, wLayout);
    }
  }

  if (dom.btRobWfoTable) {
    var tbody = dom.btRobWfoTable.querySelector("tbody");
    var foldsRows = Array.isArray(wf.folds) ? wf.folds : [];
    if (tbody) {
      if (!foldsRows.length) {
        tbody.innerHTML =
          '<tr><td colspan="10" class="text-left">' +
          escapeHtml(wf.warning_message || "No walk-forward folds generated.") +
          "</td></tr>";
      } else {
        tbody.innerHTML = foldsRows
          .map(function (fld) {
            var pPairs = Object.keys(fld.selected_params || {}).map(function (k) {
              return (SENSITIVITY_PARAM_LABELS[k] || k) + "=" + fld.selected_params[k];
            });
            var oosCls = fld.oos_return_pct >= 0 ? "is-pos" : "is-neg";
            var isCls = fld.is_return_pct >= 0 ? "is-pos" : "is-neg";
            return (
              "<tr>" +
              "<td>#" +
              escapeHtml(fld.fold_index + 1) +
              "</td>" +
              '<td class="text-left">' +
              escapeHtml(fld.is_start_date + " \u2192 " + fld.is_end_date) +
              "</td>" +
              '<td class="text-left">' +
              escapeHtml(fld.oos_start_date + " \u2192 " + fld.oos_end_date) +
              "</td>" +
              '<td class="text-left">' +
              escapeHtml(fld.regime) +
              "</td>" +
              '<td class="text-left">' +
              escapeHtml(pPairs.length ? pPairs.join(", ") : "\u2014") +
              "</td>" +
              '<td class="backtest-pnl ' +
              isCls +
              '">' +
              escapeHtml(fmtPct(fld.is_return_pct, true)) +
              "</td>" +
              '<td class="backtest-pnl ' +
              oosCls +
              '">' +
              escapeHtml(fmtPct(fld.oos_return_pct, true)) +
              "</td>" +
              "<td>" +
              escapeHtml(fmtPct(fld.baseline_oos_return_pct, true)) +
              "</td>" +
              "<td>" +
              escapeHtml(fmtPct(-Math.abs(Number(fld.oos_max_drawdown_pct || 0)), false)) +
              "</td>" +
              "<td>" +
              escapeHtml(fld.oos_trades) +
              "</td>" +
              "</tr>"
            );
          })
          .join("");
      }
    }
  }
}
