/* IBKR Options Analyzer dashboard — Backtest Robustness: Stationary Bootstrap Monte Carlo & Slippage renderer. */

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

export function renderMonteCarloSection(mc, t) {
  if (!mc) {
    setChartTitleEl(dom.btRobMcFanChartTitle, DEFAULT_CHART_TITLES.mcFan);
    setChartTitleEl(dom.btRobMcDdChartTitle, DEFAULT_CHART_TITLES.mcDd);
    if (dom.btRobMcKpis) dom.btRobMcKpis.innerHTML = "";
    purgeRobPlaceholder(
      dom.btRobMcFanChart,
      "Click <strong>Run Full Audit</strong> or <strong>Re-run MC</strong> to plot P5/P25/P50/P75/P95 equity fan."
    );
    purgeRobPlaceholder(dom.btRobMcDdChart, "Simulated max drawdown distribution will appear here.");
    if (dom.btRobMcSlippageTable) {
      var emptyBody = dom.btRobMcSlippageTable.querySelector("tbody");
      if (emptyBody) {
        emptyBody.innerHTML =
          '<tr><td colspan="8" class="text-left">Run audit to evaluate Mid \u2194 Natural spread fill stress.</td></tr>';
      }
    }
    return;
  }

  if (dom.btRobMcKpis) {
    var slip = mc.slippage_stress;
    var slipVal =
      slip && slip.edge_survives_50pct_slippage !== null && slip.edge_survives_50pct_slippage !== undefined
        ? slip.edge_survives_50pct_slippage
          ? "SURVIVES"
          : "FAILS"
        : "\u2014";
    var slipCls =
      slip && slip.edge_survives_50pct_slippage === true
        ? "is-pos"
        : slip && slip.edge_survives_50pct_slippage === false
          ? "is-neg"
          : "";
    var slipSub =
      slip && slip.blended_expectancy_dollars !== null && slip.blended_expectancy_dollars !== undefined
        ? "50% slip exp " + signedMoney(slip.blended_expectancy_dollars)
        : "No spread cohorts";
    var ciText =
      mc.trade_expectancy_ci_low_dollars !== null && mc.trade_expectancy_ci_high_dollars !== null
        ? signedMoney(mc.trade_expectancy_ci_low_dollars) +
          " .. " +
          signedMoney(mc.trade_expectancy_ci_high_dollars)
        : "\u2014";

    dom.btRobMcKpis.innerHTML = [
      kpiCardHtml(
        "Prob Profit",
        fmtPct(mc.prob_profit_pct, false),
        mc.num_paths + " paths \u2022 block " + mc.block_size,
        mc.prob_profit_pct >= 60 ? "is-pos" : mc.prob_profit_pct >= 45 ? "is-warn" : "is-neg",
        "Fraction of stationary block-bootstrap paths finishing above initial capital."
      ),
      kpiCardHtml(
        "Risk of Ruin",
        fmtPct(mc.risk_of_ruin_pct, false),
        "MaxDD >= " + mc.ruin_drawdown_pct.toFixed(0) + "%",
        mc.risk_of_ruin_pct <= 15 ? "is-pos" : mc.risk_of_ruin_pct <= 35 ? "is-warn" : "is-neg",
        "Share of simulated paths that suffer a drawdown >= your Ruin MaxDD % threshold."
      ),
      kpiCardHtml(
        "Median Return",
        fmtPct(mc.terminal_return_p50_pct, true),
        "P05 " + fmtPct(mc.terminal_return_p05_pct, true) + " / P95 " + fmtPct(mc.terminal_return_p95_pct, true),
        mc.terminal_return_p50_pct >= 0 ? "is-pos" : "is-neg",
        "50th-percentile terminal return across simulated paths, bounded by 5th and 95th percentiles."
      ),
      kpiCardHtml(
        "P95 MaxDD",
        fmtPct(-Math.abs(mc.max_dd_p95_pct), false),
        "P50 " + fmtPct(-Math.abs(mc.max_dd_p50_pct), false),
        "is-neg",
        "95th-percentile worst drawdown across simulated paths (only 5% of scenarios drew down further)."
      ),
      kpiCardHtml(
        "CVaR 5%",
        fmtPct(mc.cvar_5_return_pct, true),
        "Tail terminal return",
        mc.cvar_5_return_pct >= 0 ? "is-pos" : "is-neg",
        "Conditional Value at Risk: average return of the worst 5% tail of simulated paths."
      ),
      kpiCardHtml(
        "Trade Exp 95% CI",
        ciText,
        mc.trade_count + " closed trades",
        "",
        "95% bootstrap confidence interval on per-trade net expectancy."
      ),
      kpiCardHtml(
        "50% Slippage Edge",
        slipVal,
        slipSub,
        slipCls,
        "Checks whether closed-cohort expectancy stays positive when paying 50% of the bid-ask spread on entry and exit."
      ),
    ].join("");
  }

  if (dom.btRobMcFanChart) {
    var fan = mc.fan_series;
    if (fan && Array.isArray(fan.bar_offsets) && fan.bar_offsets.length) {
      setChartTitleEl(dom.btRobMcFanChartTitle, DEFAULT_CHART_TITLES.mcFan);
      var fLayout = baseLayout(t, "Forward Bar Offset", "Simulated Equity ($)", []);
      fLayout.margin = { t: 36, r: 24, b: 42, l: 64 };
      fLayout.legend = legendTopConfig(t);
      var fanTraces = [
        {
          type: "scatter",
          mode: "lines",
          name: "P5",
          x: fan.bar_offsets,
          y: fan.p05,
          line: { color: t.put, width: 1, dash: "dot" },
          hovertemplate: "Bar %{x}<br>P05: $%{y:,.2f}<extra></extra>",
        },
        {
          type: "scatter",
          mode: "lines",
          name: "P5\u2013P95 Band",
          x: fan.bar_offsets,
          y: fan.p95,
          fill: "tonexty",
          fillcolor: t.fanOuter,
          line: { color: t.call, width: 1, dash: "dot" },
          hovertemplate: "Bar %{x}<br>P95: $%{y:,.2f}<extra></extra>",
        },
        {
          type: "scatter",
          mode: "lines",
          name: "P25",
          x: fan.bar_offsets,
          y: fan.p25,
          line: { color: t.muted, width: 0 },
          showlegend: false,
          hoverinfo: "skip",
        },
        {
          type: "scatter",
          mode: "lines",
          name: "P25\u2013P75 Band",
          x: fan.bar_offsets,
          y: fan.p75,
          fill: "tonexty",
          fillcolor: t.fanInner,
          line: { color: t.muted, width: 0 },
          hovertemplate: "Bar %{x}<br>P75: $%{y:,.2f}<extra></extra>",
        },
        {
          type: "scatter",
          mode: "lines",
          name: "Median (P50)",
          x: fan.bar_offsets,
          y: fan.p50,
          line: { color: t.accentFocus, width: 2.5 },
          hovertemplate: "Bar %{x}<br>Median: $%{y:,.2f}<extra></extra>",
        },
      ];
      plotRobChart(dom.btRobMcFanChart, fanTraces, fLayout);
    } else {
      setChartTitleEl(dom.btRobMcFanChartTitle, DEFAULT_CHART_TITLES.mcFan);
      purgeRobPlaceholder(dom.btRobMcFanChart, "Insufficient bars for Monte Carlo fan chart.");
    }
  }

  if (dom.btRobMcDdChart) {
    var hist = Array.isArray(mc.max_dd_histogram) ? mc.max_dd_histogram : [];
    if (hist.length) {
      setChartTitleEl(
        dom.btRobMcDdChartTitle,
        "Simulated Max Drawdown Distribution (Ruin >= " + mc.ruin_drawdown_pct.toFixed(0) + "%)"
      );
      var labels = [];
      var freqs = [];
      var colors = [];
      var hovers = [];
      for (var h = 0; h < hist.length; h++) {
        var bin = hist[h];
        labels.push(bin.bin_start_pct.toFixed(1) + "\u2013" + bin.bin_end_pct.toFixed(1) + "%");
        freqs.push(Number(bin.frequency_pct));
        colors.push(bin.bin_end_pct >= mc.ruin_drawdown_pct ? t.put : t.accentFocus);
        hovers.push(
          "<b>MaxDD " +
            bin.bin_start_pct.toFixed(1) +
            "% \u2013 " +
            bin.bin_end_pct.toFixed(1) +
            "%</b><br>Paths: " +
            bin.count +
            " (" +
            bin.frequency_pct.toFixed(1) +
            "%)"
        );
      }
      var ddLayout = baseLayout(t, "Max Drawdown Bin (%)", "Frequency (%)", []);
      ddLayout.xaxis.type = "category";
      ddLayout.xaxis.tickangle = -30;
      ddLayout.showlegend = false;
      ddLayout.margin = { t: 16, r: 22, b: 64, l: 54 };
      plotRobChart(
        dom.btRobMcDdChart,
        [
          {
            type: "bar",
            name: "Path Frequency %",
            x: labels,
            y: freqs,
            marker: { color: colors },
            text: hovers,
            hoverinfo: "text",
          },
        ],
        ddLayout
      );
    } else {
      setChartTitleEl(dom.btRobMcDdChartTitle, DEFAULT_CHART_TITLES.mcDd);
      purgeRobPlaceholder(dom.btRobMcDdChart, "No drawdown distribution bins generated.");
    }
  }

  if (dom.btRobMcSlippageTable) {
    var tbody = dom.btRobMcSlippageTable.querySelector("tbody");
    var scenarios =
      mc.slippage_stress && Array.isArray(mc.slippage_stress.scenarios)
        ? mc.slippage_stress.scenarios
        : [];
    if (tbody) {
      if (!scenarios.length) {
        tbody.innerHTML =
          '<tr><td colspan="8" class="text-left">No spread slippage stress scenarios generated (requires closed spread cohorts).</td></tr>';
      } else {
        tbody.innerHTML = scenarios
          .map(function (sc) {
            var eCls =
              sc.expectancy_dollars === null || sc.expectancy_dollars === undefined
                ? ""
                : sc.expectancy_dollars >= 0
                  ? "is-pos"
                  : "is-neg";
            var pCls = sc.total_net_pnl_dollars >= 0 ? "is-pos" : "is-neg";
            return (
              "<tr>" +
              '<td class="text-left">' +
              escapeHtml(sc.label) +
              "</td>" +
              "<td>" +
              escapeHtml(Math.round(Number(sc.natural_fraction) * 100) + "%") +
              "</td>" +
              "<td>" +
              escapeHtml(sc.closed_trades) +
              "</td>" +
              "<td>" +
              escapeHtml(fmtPct(sc.win_rate_pct, false)) +
              "</td>" +
              '<td class="backtest-pnl ' +
              eCls +
              '">' +
              escapeHtml(signedMoney(sc.expectancy_dollars)) +
              "</td>" +
              "<td>" +
              escapeHtml(fmtNumOpt(sc.profit_factor, 2)) +
              "</td>" +
              "<td>" +
              escapeHtml(fmtPct(sc.total_return_pct, true)) +
              "</td>" +
              '<td class="backtest-pnl ' +
              pCls +
              '">' +
              escapeHtml(signedMoney(sc.total_net_pnl_dollars)) +
              "</td>" +
              "</tr>"
            );
          })
          .join("");
      }
    }
  }
}
