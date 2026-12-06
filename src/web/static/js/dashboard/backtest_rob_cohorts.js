/* IBKR Options Analyzer dashboard — Backtest Robustness: All-Days Cohort & Weekday renderer. */

import { dom } from "./state.js";
import { escapeHtml } from "./helpers.js";
import { baseLayout } from "./charts.js";
import {
  fmtPct,
  signedMoney,
} from "./backtest_tables.js";
import {
  DEFAULT_CHART_TITLES,
  fmtNumOpt,
  kpiCardHtml,
  setChartTitleEl,
  legendTopConfig,
  plotRobChart,
  purgeRobPlaceholder,
} from "./backtest_rob_helpers.js";

export function renderCohortsSection(cohorts, t) {
  if (!cohorts) {
    setChartTitleEl(dom.btRobCohortsChartTitle, DEFAULT_CHART_TITLES.cohorts);
    if (dom.btRobCohortsKpis) dom.btRobCohortsKpis.innerHTML = "";
    purgeRobPlaceholder(
      dom.btRobCohortsChart,
      "Click <strong>Run Full Audit</strong> or <strong>Re-run Cohorts</strong> to evaluate daily cohort equity &amp; weekday invariance."
    );
    if (dom.btRobCohortsTable) {
      var emptyBody = dom.btRobCohortsTable.querySelector("tbody");
      if (emptyBody) {
        emptyBody.innerHTML =
          '<tr><td colspan="8" class="text-left">Run audit to inspect Mon\u2013Fri weekday stability and rolling start cohorts.</td></tr>';
      }
    }
    return;
  }

  if (dom.btRobCohortsKpis) {
    var expCls =
      cohorts.expectancy_dollars === null || cohorts.expectancy_dollars === undefined
        ? ""
        : cohorts.expectancy_dollars >= 0
          ? "is-pos"
          : "is-neg";
    var retCls = cohorts.portfolio_total_return_pct >= 0 ? "is-pos" : "is-neg";
    var kpis = [
      kpiCardHtml(
        "Closed Cohorts",
        String(cohorts.closed_cohorts) + " / " + String(cohorts.entered_cohorts),
        cohorts.open_cohorts + " open \u2022 " + cohorts.avg_concurrent_positions.toFixed(1) + " avg conc.",
        "",
        "Number of overlapping entry cohorts that reached exit vs. total cohorts entered across all trading days."
      ),
      kpiCardHtml(
        "Cohort Win Rate",
        fmtPct(cohorts.win_rate_pct, false),
        "PF " + fmtNumOpt(cohorts.profit_factor, 2),
        "",
        "Percentage of closed cohorts with positive net P&L; PF is gross wins divided by gross losses."
      ),
      kpiCardHtml(
        "Cohort Expectancy",
        signedMoney(cohorts.expectancy_dollars),
        "Avg RoR " + fmtPct(cohorts.avg_return_on_risk_pct, true),
        expCls,
        "Mean net P&L per closed cohort across all entry days, removing entry-weekday timing luck."
      ),
      kpiCardHtml(
        "All-Days Return",
        fmtPct(cohorts.portfolio_total_return_pct, true),
        signedMoney(cohorts.total_net_pnl_dollars),
        retCls,
        "Total return on initial capital when averaging/combining all daily entry cohorts."
      ),
      kpiCardHtml(
        "Portfolio MaxDD",
        fmtPct(-Math.abs(Number(cohorts.portfolio_max_drawdown_pct || 0)), false),
        "Sharpe " + fmtNumOpt(cohorts.portfolio_sharpe, 2),
        "is-neg",
        "Worst peak-to-trough drawdown across the combined all-days equity curve; Sharpe is annualized daily return / volatility."
      ),
    ];
    if (cohorts.mode === "ROLLING_START_STATEFUL" && cohorts.rolling_return_p50_pct !== null) {
      kpis.push(
        kpiCardHtml(
          "Rolling Median Ret",
          fmtPct(cohorts.rolling_return_p50_pct, true),
          "P10 " + fmtPct(cohorts.rolling_return_p10_pct, true) + " / P90 " + fmtPct(cohorts.rolling_return_p90_pct, true),
          cohorts.rolling_return_p50_pct >= 0 ? "is-pos" : "is-neg",
          "Median horizon return across staggered rolling start dates for stateful Covered Call / Wheel cycles."
        )
      );
    } else {
      kpis.push(
        kpiCardHtml(
          "Weekday Skew",
          cohorts.weekday_skew_detected ? "DETECTED" : "NONE",
          cohorts.weekday_skew_detected ? "Check Mon\u2013Fri table" : "Entry day invariant",
          cohorts.weekday_skew_detected ? "is-warn" : "is-pos",
          "Flags whether strategy performance differs sharply between Mon\u2013Fri entry weekdays (timing luck risk)."
        )
      );
    }
    dom.btRobCohortsKpis.innerHTML = kpis.join("");
  }

  if (dom.btRobCohortsChart) {
    var curve = Array.isArray(cohorts.equity_curve) ? cohorts.equity_curve : [];
    var rolling = Array.isArray(cohorts.rolling_cohorts) ? cohorts.rolling_cohorts : [];
    if (cohorts.mode === "ROLLING_START_STATEFUL" && rolling.length) {
      var rDates = [];
      var rRets = [];
      var rColors = [];
      var rHover = [];
      for (var i = 0; i < rolling.length; i++) {
        var rc = rolling[i];
        rDates.push(rc.start_date);
        rRets.push(Number(rc.total_return_pct));
        rColors.push(rc.total_return_pct >= 0 ? t.call : t.put);
        rHover.push(
          "<b>Start " +
            rc.start_date +
            " \u2192 " +
            rc.end_date +
            "</b><br>Return: " +
            fmtPct(rc.total_return_pct, true) +
            "<br>Net P&L: " +
            signedMoney(rc.net_pnl_dollars) +
            "<br>MaxDD: " +
            fmtPct(rc.max_drawdown_pct, false) +
            "<br>Trades: " +
            rc.trade_count
        );
      }
      setChartTitleEl(
        dom.btRobCohortsChartTitle,
        "Rolling Start-Date Cohort Returns (" + rolling.length + " starts)"
      );
      var rollingLayout = baseLayout(t, "Cohort Start Date", "Horizon Return (%)", []);
      rollingLayout.xaxis.type = "date";
      rollingLayout.showlegend = false;
      rollingLayout.margin = { t: 16, r: 24, b: 42, l: 58 };
      if (cohorts.rolling_return_p50_pct !== null && cohorts.rolling_return_p50_pct !== undefined) {
        rollingLayout.shapes.push({
          type: "line",
          xref: "paper",
          x0: 0,
          x1: 1,
          y0: Number(cohorts.rolling_return_p50_pct),
          y1: Number(cohorts.rolling_return_p50_pct),
          line: { color: t.accentFocus, width: 1.6, dash: "dash" },
        });
      }
      plotRobChart(
        dom.btRobCohortsChart,
        [
          {
            type: "bar",
            name: "Cohort Return %",
            x: rDates,
            y: rRets,
            marker: { color: rColors },
            text: rHover,
            hoverinfo: "text",
          },
        ],
        rollingLayout
      );
    } else if (curve.length) {
      var xDates = [];
      var eqY = [];
      var ddY = [];
      var maxAbsDd = 0;
      for (var c = 0; c < curve.length; c++) {
        xDates.push(curve[c].market_date);
        eqY.push(Number(curve[c].equity_dollars));
        var ddVal = -Math.abs(Number(curve[c].drawdown_pct || 0));
        ddY.push(ddVal);
        maxAbsDd = Math.max(maxAbsDd, Math.abs(ddVal));
      }
      setChartTitleEl(dom.btRobCohortsChartTitle, DEFAULT_CHART_TITLES.cohorts);
      var cLayout = baseLayout(t, "Trading Date", "All-Days Portfolio Equity ($)", []);
      cLayout.xaxis.type = "date";
      cLayout.margin = { t: 36, r: 58, b: 42, l: 64 };
      cLayout.legend = legendTopConfig(t);
      cLayout.yaxis2 = {
        title: { text: "Drawdown %", font: { size: 11, color: t.muted } },
        overlaying: "y",
        side: "right",
        showgrid: false,
        range: [-Math.max(5, maxAbsDd * 3.2), 0],
        tickfont: { color: t.muted },
      };
      plotRobChart(
        dom.btRobCohortsChart,
        [
          {
            type: "bar",
            name: "Drawdown %",
            x: xDates,
            y: ddY,
            marker: { color: t.put, opacity: 0.35 },
            hovertemplate: "<b>%{x}</b><br>Drawdown: %{y:.2f}%<extra></extra>",
            yaxis: "y2",
          },
          {
            type: "scatter",
            mode: "lines",
            name: "All-Days Equity ($)",
            x: xDates,
            y: eqY,
            line: { color: t.call, width: 2.3 },
            hovertemplate: "<b>%{x}</b><br>Equity: $%{y:,.2f}<extra></extra>",
            yaxis: "y",
          },
        ],
        cLayout
      );
    } else {
      setChartTitleEl(dom.btRobCohortsChartTitle, DEFAULT_CHART_TITLES.cohorts);
      purgeRobPlaceholder(dom.btRobCohortsChart, "No equity curve points available for the selected date window.");
    }
  }

  if (dom.btRobCohortsTable) {
    var tbody = dom.btRobCohortsTable.querySelector("tbody");
    var rows = Array.isArray(cohorts.weekday_stability) ? cohorts.weekday_stability : [];
    if (tbody) {
      if (!rows.length) {
        tbody.innerHTML =
          '<tr><td colspan="8" class="text-left">No weekday cohort trades closed in this sample.</td></tr>';
      } else {
        tbody.innerHTML = rows
          .map(function (r) {
            var pnlCls = r.total_net_pnl_dollars >= 0 ? "is-pos" : "is-neg";
            var eCls =
              r.expectancy_dollars === null || r.expectancy_dollars === undefined
                ? ""
                : r.expectancy_dollars >= 0
                  ? "is-pos"
                  : "is-neg";
            var warnCls = cohorts.weekday_skew_detected && r.expectancy_dollars !== null && r.expectancy_dollars < 0 ? ' class="bt-rob-row-warn"' : "";
            return (
              "<tr" +
              warnCls +
              ">" +
              '<td class="text-left">' +
              escapeHtml(r.weekday_name) +
              "</td>" +
              "<td>" +
              escapeHtml(r.attempted_entries) +
              "</td>" +
              "<td>" +
              escapeHtml(r.closed_trades) +
              "</td>" +
              "<td>" +
              escapeHtml(fmtPct(r.win_rate_pct, false)) +
              "</td>" +
              '<td class="backtest-pnl ' +
              eCls +
              '">' +
              escapeHtml(signedMoney(r.expectancy_dollars)) +
              "</td>" +
              "<td>" +
              escapeHtml(fmtPct(r.avg_return_on_risk_pct, true)) +
              "</td>" +
              "<td>" +
              escapeHtml(fmtNumOpt(r.profit_factor, 2)) +
              "</td>" +
              '<td class="backtest-pnl ' +
              pnlCls +
              '">' +
              escapeHtml(signedMoney(r.total_net_pnl_dollars)) +
              "</td>" +
              "</tr>"
            );
          })
          .join("");
      }
    }
  }
}
