"""Node.js ES-module tests for the Trade Ledger Chart vs. Detail Table split-pane resizer."""

from __future__ import annotations

from typing import Any

from tests.unit._js_dom_harness import run_node_scenario

NODE_HARNESS_PREAMBLE = """
const plotlyResizes = plotlyMock.resizeCalls;
const plotlyReactCalls = plotlyMock.reactCalls;
const plotlyRestyleCalls = plotlyMock.restyleCalls;

const ledgerCard = makeEl("article", "trade-ledger-card");
ledgerCard.setAttribute("data-panel-id", "trade_ledger");
const ledgerSplit = makeEl("div", "ledger-split", ledgerCard);
const ledgerChartToolbar = makeEl("div", "ledger-chart-toolbar", ledgerCard);
const ledgerChartModeGroup = makeEl("div", "ledger-chart-mode-group", ledgerChartToolbar);
for (const [mVal, isDefault] of [["equity", true], ["daily", false], ["drawdown", false]]) {
  const b = new FakeNode("button");
  b.setAttribute("data-ledger-chart-mode", mVal);
  if (isDefault) b.classList.add("active");
  ledgerChartModeGroup.appendChild(b);
}
const ledgerChartToggles = makeEl("div", "ledger-chart-toggles", ledgerChartToolbar);
const showPremEl = makeEl("input", "ledger-chart-show-premium", ledgerChartToggles);
showPremEl.checked = true;
const showFeeEl = makeEl("input", "ledger-chart-show-after-fee", ledgerChartToggles);
showFeeEl.checked = false;
const ledgerOpenChartModeGroup = makeEl("div", "ledger-open-chart-mode-group", ledgerChartToolbar);
ledgerOpenChartModeGroup.hidden = true;
for (const [omVal, isDefault] of [["position", true], ["ticker_dte", false]]) {
  const b = new FakeNode("button");
  b.setAttribute("data-ledger-open-chart-mode", omVal);
  if (isDefault) b.classList.add("active");
  ledgerOpenChartModeGroup.appendChild(b);
}
const ledgerChart = makeEl("div", "chart-ledger", ledgerCard);
const ledgerChartListeners = {};
ledgerChart.on = (evName, fn) => {
  if (!ledgerChartListeners[evName]) ledgerChartListeners[evName] = [];
  ledgerChartListeners[evName].push(fn);
};
ledgerChart._emitPlot = (evName, payload) => {
  for (const fn of ledgerChartListeners[evName] || []) fn(payload);
};

const ledgerSplitter = makeEl("div", "ledger-split-splitter", ledgerSplit);
makeEl("div", "ledger-kpi-strip", ledgerCard);
const ledgerTableToolbar = makeEl("div", "ledger-table-toolbar", ledgerCard);
makeEl("input", "ledger-search-input", ledgerTableToolbar);
const ledgerStatusFilter = makeEl("div", "ledger-status-filter", ledgerTableToolbar);
for (const [stVal, isDefault] of [
  ["ALL", true],
  ["OPEN", false],
  ["CLOSED", false],
  ["ASSIGNED", false],
  ["EXPIRED", false],
]) {
  const b = new FakeNode("button");
  b.setAttribute("data-ledger-status", stVal);
  if (isDefault) b.classList.add("active");
  ledgerStatusFilter.appendChild(b);
}
makeEl("button", "ledger-expand-all-btn", ledgerTableToolbar);
makeEl("button", "ledger-export-csv-btn", ledgerTableToolbar);
makeEl("div", "ledger-table-container", ledgerCard);
makeEl("thead", "ledger-table-head", ledgerCard);
makeEl("tbody", "ledger-table-body", ledgerCard);
const ledgerGroupGroup = makeEl("div", "ledger-group-group", ledgerCard);
const ledgerViewGroup = makeEl("div", "ledger-view-group", ledgerCard);
const ledgerWindowGroup = makeEl("div", "ledger-window-group", ledgerCard);
makeEl("select", "ledger-ticker-filter", ledgerCard);
makeEl("input", "ledger-stock-gain-toggle", ledgerCard);
makeEl("select", "ledger-sync-mode", ledgerCard);
makeEl("button", "btn-ledger-mtm", ledgerCard);

const origPurge = Plotly.purge.bind(Plotly);
Plotly.purge = (el) => {
  origPurge(el);
  if (el === ledgerChart) {
    for (const k of Object.keys(ledgerChartListeners)) {
      delete ledgerChartListeners[k];
    }
  }
};
domEnv.setCssVars({
  "--accent-call-bg": "rgba(15, 110, 79, 0.11)",
  "--accent-put-bg": "rgba(168, 32, 32, 0.11)",
});
domEnv.setSyncTimeout(true);
"""


def _run_node_scenario(script_body: str) -> dict[str, Any]:
    return run_node_scenario(NODE_HARNESS_PREAMBLE, script_body)


def test_ledger_splitter_drag_persist_reset_keyboard_and_plotly_resize() -> None:
    result = _run_node_scenario(
        """
        const { state, LEDGER_SPLIT_KEY } = await import(modUrl("state.js"));
        const ledger = await import(modUrl("ledger.js"));

        // 1. Pure clamping & coordinate conversion helpers
        assert.equal(ledger.DEFAULT_LEDGER_SPLIT_PCT, 40);
        assert.equal(ledger.MIN_LEDGER_SPLIT_PCT, 22);
        assert.equal(ledger.MAX_LEDGER_SPLIT_PCT, 62);
        assert.equal(ledger.clampLedgerSplitPct("bad"), 40);
        assert.equal(ledger.clampLedgerSplitPct(5), 22);
        assert.equal(ledger.clampLedgerSplitPct(95), 62);
        assert.equal(ledger.clampLedgerSplitPct(44.26), 44.3);

        assert.equal(ledger.computeLedgerSplitPct(500, { left: 100, width: 1000 }), 40);
        assert.equal(ledger.computeLedgerSplitPct(120, { left: 100, width: 1000 }), 22);
        assert.equal(ledger.computeLedgerSplitPct(980, { left: 100, width: 1000 }), 62);
        assert.equal(ledger.computeLedgerSplitPct(500, { left: 0, width: 0 }), 40);

        // 2. Default init sets 40% / 60% split
        ledgerSplit._rectFn = () => ({
          left: 100, top: 0, right: 1100, bottom: 400, width: 1000, height: 400,
        });
        ledger.initLedgerSplitter();
        assert.equal(state.ledgerSplitPct, 40);
        assert.equal(ledgerSplit.style.getPropertyValue("--ledger-chart-col"), "40%");
        assert.equal(ledgerSplitter.getAttribute("aria-valuenow"), "40");

        // Enable plotted state to verify Plotly.Plots.resize triggers on resize
        ledgerChart.data = [{ x: ["2026-11-01"], y: [100] }];
        plotlyResizes.length = 0;

        // 3. Pointer drag updates CSS variable, aria-valuenow, triggers Plotly resize, and persists
        ledgerSplitter.dispatchEvent({
          type: "pointerdown", button: 0, pointerId: 2, clientX: 500,
        });
        assert.equal(ledgerSplitter.classList.contains("is-dragging"), true);
        assert.equal(ledgerSplit.classList.contains("is-dragging"), true);

        ledgerSplitter.dispatchEvent({ type: "pointermove", pointerId: 2, clientX: 550 });
        assert.equal(state.ledgerSplitPct, 45);
        assert.equal(ledgerSplit.style.getPropertyValue("--ledger-chart-col"), "45%");
        assert.equal(ledgerSplitter.getAttribute("aria-valuenow"), "45");
        assert.ok(plotlyResizes.includes("chart-ledger"));

        plotlyResizes.length = 0;
        ledgerSplitter.dispatchEvent({ type: "pointerup", pointerId: 2, clientX: 550 });
        assert.equal(ledgerSplitter.classList.contains("is-dragging"), false);
        assert.equal(ledgerSplit.classList.contains("is-dragging"), false);
        assert.deepEqual(JSON.parse(store[LEDGER_SPLIT_KEY]), { leftPct: 45 });
        assert.ok(plotlyResizes.includes("chart-ledger"));

        // 4. Re-init restores persisted split preference without duplicating event listeners
        state.ledgerSplitPct = 40;
        ledger.initLedgerSplitter();
        assert.equal(state.ledgerSplitPct, 45);
        assert.equal(ledgerSplit.style.getPropertyValue("--ledger-chart-col"), "45%");

        // 5. Double-click resets to 40% and clears preference
        ledgerSplitter.dispatchEvent({ type: "dblclick" });
        assert.equal(state.ledgerSplitPct, 40);
        assert.equal(ledgerSplit.style.getPropertyValue("--ledger-chart-col"), "40%");
        assert.equal(ledgerSplitter.getAttribute("aria-valuenow"), "40");
        assert.equal(store[LEDGER_SPLIT_KEY], undefined);

        // 6. Keyboard support: ArrowRight, ArrowLeft, Home, End, Enter, Space
        ledgerSplitter.dispatchEvent({ type: "keydown", key: "ArrowRight" });
        assert.equal(state.ledgerSplitPct, 42);
        assert.deepEqual(JSON.parse(store[LEDGER_SPLIT_KEY]), { leftPct: 42 });

        ledgerSplitter.dispatchEvent({ type: "keydown", key: "ArrowLeft" });
        assert.equal(state.ledgerSplitPct, 40);

        ledgerSplitter.dispatchEvent({ type: "keydown", key: "Home" });
        assert.equal(state.ledgerSplitPct, 22);

        ledgerSplitter.dispatchEvent({ type: "keydown", key: "End" });
        assert.equal(state.ledgerSplitPct, 62);

        ledgerSplitter.dispatchEvent({ type: "keydown", key: "Enter" });
        assert.equal(state.ledgerSplitPct, 40);
        assert.equal(store[LEDGER_SPLIT_KEY], undefined);

        ledgerSplitter.dispatchEvent({ type: "keydown", key: "ArrowRight" });
        assert.equal(state.ledgerSplitPct, 42);
        ledgerSplitter.dispatchEvent({ type: "keydown", key: " " });
        assert.equal(state.ledgerSplitPct, 40);
        assert.equal(store[LEDGER_SPLIT_KEY], undefined);

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True


def test_ledger_chart_modes_zero_duplication_tooltips_and_open_ticker_dte() -> None:
    result = _run_node_scenario(
        """
        const { state } = await import(modUrl("state.js"));
        const { renderLedgerChart } = await import(modUrl("ledger_chart.js"));

        const chartPoints = [
          {
            date: "2026-11-01",
            label: "2026-11-01",
            cumulative_realized_ex_fee: 300,
            cumulative_premium_ex_fee: 450,
            period_pnl_ex_fee: 300,
            period_premium_ex_fee: 450,
            fees: 2.2,
            cumulative_fees: 2.2,
            cumulative_after_fee: 297.8,
            drawdown_ex_fee: 0,
          },
          {
            date: "2026-11-05",
            label: "2026-11-05",
            cumulative_realized_ex_fee: 220,
            cumulative_premium_ex_fee: 520,
            period_pnl_ex_fee: -80,
            period_premium_ex_fee: 70,
            fees: 1.5,
            cumulative_fees: 3.7,
            cumulative_after_fee: 216.3,
            drawdown_ex_fee: -80,
          },
        ];

        // 1. Equity mode with Net Premium + After-Fee enabled
        state.ledgerChartMode = "equity";
        state.ledgerShowPremium = true;
        state.ledgerShowAfterFee = true;
        renderLedgerChart({
          window: "1M",
          ticker: "ALL",
          group_by: "campaigns",
          view: "realized",
          chart_points: chartPoints,
        });

        let lastCall = plotlyReactCalls[plotlyReactCalls.length - 1];
        assert.equal(lastCall.traces.length, 3);
        assert.equal(lastCall.traces[0].name, "Realized (Ex-Fee)");
        assert.equal(lastCall.traces[1].name, "Net Option Premium");
        assert.equal(lastCall.traces[2].name, "After-Fee Realized");
        assert.equal(lastCall.traces[0].fillcolor, "rgba(15, 110, 79, 0.11)");
        for (const tr of lastCall.traces) {
          assert.ok(!tr.hovertemplate.includes("2026-11-01"));
          assert.ok(!tr.hovertemplate.includes("2026-11-05"));
          for (const cd of tr.customdata) {
            assert.ok(!cd.join(" ").includes("2026-11-"));
          }
        }
        assert.notEqual(lastCall.traces[0].hovertemplate, lastCall.traces[1].hovertemplate);
        assert.notEqual(lastCall.traces[1].hovertemplate, lastCall.traces[2].hovertemplate);

        // 2. Daily P&L bar mode
        state.ledgerChartMode = "daily";
        renderLedgerChart({
          window: "1M",
          ticker: "ALL",
          group_by: "campaigns",
          view: "realized",
          chart_points: chartPoints,
        });
        lastCall = plotlyReactCalls[plotlyReactCalls.length - 1];
        assert.equal(lastCall.traces.length, 1);
        assert.equal(lastCall.traces[0].type, "bar");
        assert.deepEqual(lastCall.traces[0].y, [300, -80]);
        assert.ok(lastCall.traces[0].hovertemplate.includes("Day P&L"));

        // 3. Drawdown area mode
        state.ledgerChartMode = "drawdown";
        renderLedgerChart({
          window: "1M",
          ticker: "ALL",
          group_by: "campaigns",
          view: "realized",
          chart_points: chartPoints,
        });
        lastCall = plotlyReactCalls[plotlyReactCalls.length - 1];
        assert.equal(lastCall.traces.length, 1);
        assert.equal(lastCall.traces[0].type, "scatter");
        assert.equal(lastCall.traces[0].fillcolor, "rgba(168, 32, 32, 0.11)");
        assert.deepEqual(lastCall.traces[0].y, [0, -80]);

        // 4. Case 2: By Strategy distinct tooltips + bar click filter CustomEvent
        const filterEvents = [];
        document.addEventListener("ibkr:ledger-chart-filter", (ev) => filterEvents.push(ev.detail));
        renderLedgerChart({
          window: "1M",
          ticker: "ALL",
          group_by: "strategy",
          view: "realized",
          include_stock_gain: false,
          breakdowns: [
            {
              key: "BULL_PUT_SPREAD",
              label: "BULL PUT SPREAD",
              trade_count: 3,
              roll_count: 1,
              win_count: 2,
              loss_count: 1,
              win_rate_pct: 66.7,
              net_premium_ex_fee: 400,
              realized_pnl_ex_fee: 280,
              stock_realized_pnl_ex_fee: 0,
              fees: 4.5,
            },
          ],
        });
        lastCall = plotlyReactCalls[plotlyReactCalls.length - 1];
        assert.equal(lastCall.traces.length, 2);
        assert.notEqual(lastCall.traces[0].text[0], lastCall.traces[1].text[0]);
        assert.ok(lastCall.traces[0].text[0].includes("Realized P&L (Ex-Fee)"));
        assert.ok(lastCall.traces[1].text[0].includes("Net Option Premium"));

        ledgerChart._emitPlot("plotly_click", {
          points: [{ customdata: "BULL_PUT_SPREAD", y: "BULL PUT SPREAD" }],
        });
        assert.deepEqual(filterEvents[0], { kind: "strategy", value: "BULL_PUT_SPREAD" });

        // 5. Case 1: Open MTM position + ticker_dte mode
        const openPositions = [
          {
            position_key: "p1",
            underlying: "NVDA",
            asset_class: "OPT",
            strategy_type: "SHORT_PUT",
            symbol: "NVDA 261218P00130000",
            expiry: "20261218",
            strike: 130,
            right: "P",
            quantity: -2,
            avg_cost_price: 4.0,
            mark_price: 1.5,
            mark_source: "LIVE_GATEWAY",
            unrealized_pnl_ex_fee: 500,
            fees: 2.2,
            dte: 6,
            profit_captured_pct: 62.5,
          },
          {
            position_key: "p2",
            underlying: "NVDA",
            asset_class: "OPT",
            strategy_type: "COVERED_CALL",
            symbol: "NVDA 261224C00150000",
            expiry: "20261224",
            strike: 150,
            right: "C",
            quantity: -1,
            avg_cost_price: 2.0,
            mark_price: 2.5,
            mark_source: "FLEX_MARK",
            unrealized_pnl_ex_fee: -50,
            fees: 1.1,
            dte: 12,
            profit_captured_pct: -25.0,
          },
        ];
        state.ledgerOpenChartMode = "position";
        renderLedgerChart({
          window: "1M",
          ticker: "ALL",
          group_by: "campaigns",
          view: "open_mtm",
          open_positions: openPositions,
        });
        lastCall = plotlyReactCalls[plotlyReactCalls.length - 1];
        assert.ok(lastCall.traces[0].text[1].includes("DTE: 6d"));
        assert.ok(lastCall.traces[0].text[1].includes("Credit Captured: 62.5%"));

        state.ledgerOpenChartMode = "ticker_dte";
        renderLedgerChart({
          window: "1M",
          ticker: "ALL",
          group_by: "campaigns",
          view: "open_mtm",
          open_positions: openPositions,
        });
        lastCall = plotlyReactCalls[plotlyReactCalls.length - 1];
        assert.equal(lastCall.traces[0].x[0], 450);
        assert.ok(lastCall.traces[0].y[0].includes("NVDA"));
        assert.ok(lastCall.traces[0].y[0].includes("6d"));
        ledgerChart._emitPlot("plotly_click", { points: [{ customdata: "NVDA" }] });
        assert.deepEqual(filterEvents[1], { kind: "ticker", value: "NVDA" });

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True


def test_ledger_kpis_6_cards_for_realized_and_open_mtm() -> None:
    result = _run_node_scenario(
        """
        const { state, dom } = await import(modUrl("state.js"));
        const ledger = await import(modUrl("ledger.js"));

        const realizedPayload = {
          status: {
            flex_configured: true,
            gateway_sync_enabled: false,
            execution_count: 4,
            open_position_count: 1,
          },
          report: {
            window: "1M",
            ticker: "ALL",
            group_by: "campaigns",
            view: "realized",
            include_stock_gain: false,
            available_tickers: ["NVDA", "AVGO"],
            kpis: {
              realized_pnl_ex_fee: 640,
              stock_pnl_ex_fee: 0,
              total_pnl_ex_fee: 640,
              net_premium_ex_fee: 720,
              fees: 12.5,
              win_rate_pct: 75.0,
              closed_count: 4,
              open_count: 1,
              roll_count: 2,
              unrealized_mtm_ex_fee: null,
              profit_factor: 3.25,
              avg_win_ex_fee: 260,
              avg_loss_ex_fee: -140,
              expectancy_ex_fee: 160,
              max_drawdown_ex_fee: -140,
              best_campaign_pnl: 400,
              worst_campaign_pnl: -140,
              fee_drag_pct: 1.6,
            },
            campaigns: [],
            breakdowns: [],
            executions: [],
            open_positions: [],
            chart_points: [],
          },
        };

        nextFetchImpl = async () => ({
          ok: true,
          status: 200,
          text: async () => JSON.stringify(realizedPayload),
        });
        await ledger.loadLedger();
        const kpiHtml = dom.ledgerKpiStrip.innerHTML;
        assert.equal((kpiHtml.match(/ledger-kpi-card/g) || []).length >= 6, true);
        assert.equal(kpiHtml.split('<div class="ledger-kpi-card').length - 1, 6);
        assert.ok(kpiHtml.includes("Profit Factor"));
        assert.ok(kpiHtml.includes("3.25"));
        assert.ok(kpiHtml.includes("Max Drawdown &amp; Range"));
        assert.ok(kpiHtml.includes("Fee Drag: 1.6% of wins"));
        assert.equal(dom.ledgerChartToolbar.hidden, false);
        assert.equal(dom.ledgerChartModeGroup.hidden, false);
        assert.equal(dom.ledgerOpenChartModeGroup.hidden, true);
        assert.equal(dom.ledgerStatusFilter.hidden, false);

        // Switch to strategy breakdown -> chart toolbar & campaign-only controls hide
        state.ledgerGroupBy = "strategy";
        ledger.syncLedgerControlStates({
          window: "1M",
          ticker: "ALL",
          group_by: "strategy",
          view: "realized",
          available_tickers: ["NVDA"],
        });
        assert.equal(dom.ledgerChartToolbar.hidden, true);
        assert.equal(dom.ledgerStatusFilter.hidden, true);
        assert.equal(dom.ledgerExpandAllBtn.hidden, true);

        // Open MTM view -> 6 KPI cards + open chart mode group visible
        state.ledgerView = "open_mtm";
        const openPayload = {
          status: realizedPayload.status,
          report: {
            window: "1M",
            ticker: "ALL",
            group_by: "campaigns",
            view: "open_mtm",
            include_stock_gain: false,
            available_tickers: ["NVDA"],
            kpis: {
              realized_pnl_ex_fee: 0,
              stock_pnl_ex_fee: 0,
              total_pnl_ex_fee: 0,
              net_premium_ex_fee: 0,
              fees: 0,
              win_rate_pct: null,
              closed_count: 0,
              open_count: 1,
              roll_count: 0,
              unrealized_mtm_ex_fee: 450,
              expiring_soon_count: 1,
              next_expiry: "20261218",
              next_expiry_dte: 5,
              avg_credit_captured_pct: 62.5,
              tp50_ready_count: 1,
            },
            campaigns: [],
            breakdowns: [],
            executions: [],
            open_positions: [
              {
                position_key: "p1",
                underlying: "NVDA",
                asset_class: "OPT",
                strategy_type: "SHORT_PUT",
                symbol: "NVDA 261218P00130000",
                expiry: "20261218",
                strike: 130,
                right: "P",
                quantity: -2,
                avg_cost_price: 4.0,
                mark_price: 1.5,
                mark_source: "LIVE_GATEWAY",
                cost_basis_ex_fee: -800,
                market_value: -300,
                unrealized_pnl_ex_fee: 500,
                fees: 2.2,
                dte: 5,
                profit_captured_pct: 62.5,
              },
            ],
            chart_points: [],
          },
        };
        nextFetchImpl = async () => ({
          ok: true,
          status: 200,
          text: async () => JSON.stringify(openPayload),
        });
        await ledger.loadLedger();
        const openKpiHtml = dom.ledgerKpiStrip.innerHTML;
        assert.equal(openKpiHtml.split('<div class="ledger-kpi-card').length - 1, 6);
        assert.ok(openKpiHtml.includes("Avg Credit Captured"));
        assert.ok(openKpiHtml.includes("62.5%"));
        assert.ok(openKpiHtml.includes("Expiring Soon (&lt;=7d)"));
        assert.ok(openKpiHtml.includes("ledger-kpi-card--warn"));
        assert.equal(dom.ledgerChartToolbar.hidden, false);
        assert.equal(dom.ledgerChartModeGroup.hidden, true);
        assert.equal(dom.ledgerOpenChartModeGroup.hidden, false);

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True


def test_ledger_tables_filter_sort_expand_all_open_mtm_and_csv() -> None:
    result = _run_node_scenario(
        """
        const { state, dom } = await import(modUrl("state.js"));
        const tables = await import(modUrl("ledger_tables.js"));

        const payload = {
          status: { flex_configured: true },
          report: {
            window: "ALL",
            ticker: "ALL",
            group_by: "campaigns",
            view: "realized",
            include_stock_gain: false,
            campaigns: [
              {
                campaign_id: "c1",
                underlying: "NVDA",
                strategy_type: "BULL_PUT_SPREAD",
                status: "CLOSED",
                roll_count: 1,
                initial_summary: "130/125P",
                current_summary: "135/130P",
                net_premium_ex_fee: 410,
                realized_pnl_ex_fee: 320,
                stock_realized_pnl_ex_fee: 0,
                fees: 4.2,
                steps: [
                  {
                    step_index: 1,
                    executed_at: "2026-11-01T14:30:00Z",
                    action: "OPEN",
                    asset_class: "OPT",
                    roll_label: "OPEN",
                    summary: "Sell 130/125P",
                    strike_summary: "130/125P",
                    contracts: 2,
                    cashflow_ex_fee: 300,
                    realized_pnl_ex_fee: 0,
                    fees: 2.1,
                  },
                ],
              },
              {
                campaign_id: "c2",
                underlying: "AVGO",
                strategy_type: "COVERED_CALL",
                status: "OPEN",
                roll_count: 0,
                initial_summary: "180C",
                current_summary: "180C",
                net_premium_ex_fee: 150,
                realized_pnl_ex_fee: 500,
                stock_realized_pnl_ex_fee: 0,
                fees: 1.5,
                steps: [],
              },
            ],
            breakdowns: [],
            executions: [],
            open_positions: [
              {
                position_key: "op1",
                underlying: "NVDA",
                asset_class: "OPT",
                strategy_type: "SHORT_PUT",
                symbol: "NVDA 261218P00130000",
                expiry: "20261218",
                strike: 130,
                right: "P",
                quantity: -2,
                avg_cost_price: 4.0,
                mark_price: 1.6,
                mark_source: "LIVE_GATEWAY",
                market_value: -320,
                unrealized_pnl_ex_fee: 480,
                fees: 2.1,
                dte: 5,
                profit_captured_pct: 60.0,
              },
              {
                position_key: "op2",
                underlying: "AAPL",
                asset_class: "STK",
                strategy_type: "STOCK_LOT",
                symbol: "AAPL",
                quantity: 100,
                avg_cost_price: 220,
                mark_price: null,
                mark_source: "NONE",
                market_value: null,
                unrealized_pnl_ex_fee: null,
                fees: 1.0,
                dte: null,
                profit_captured_pct: null,
              },
            ],
          },
        };
        state.ledgerData = payload;

        // 1. Expand All + timeline column headers
        tables.toggleAllCampaignsExpand();
        assert.equal(state.ledgerExpandedIds.c1, true);
        assert.equal(dom.ledgerExpandAllBtn.textContent, "Collapse All");
        assert.ok(dom.ledgerTableBody.innerHTML.includes("ledger-timeline-head"));
        assert.ok(dom.ledgerTableBody.innerHTML.includes("data-ledger-desk-ticker=\\"NVDA\\""));

        tables.toggleAllCampaignsExpand();
        assert.equal(state.ledgerExpandedIds.c1, undefined);
        assert.equal(dom.ledgerExpandAllBtn.textContent, "Expand All");

        // 2. Column sort + aria-sort
        tables.sortLedgerByColumn("realized_pnl", "desc");
        assert.ok(dom.ledgerTableHead.innerHTML.includes('aria-sort="descending"'));
        const posAvgo = dom.ledgerTableBody.innerHTML.indexOf("AVGO");
        const posNvda = dom.ledgerTableBody.innerHTML.indexOf("NVDA");
        assert.ok(posAvgo !== -1 && posNvda !== -1 && posAvgo < posNvda);

        // 3. Status + search filter + CSV export
        state.ledgerStatusFilter = "CLOSED";
        state.ledgerSearchQuery = '135/130P';
        tables.renderLedgerTable(payload);
        assert.ok(dom.ledgerTableBody.innerHTML.includes("NVDA"));
        assert.ok(!dom.ledgerTableBody.innerHTML.includes("AVGO"));
        const csvCamps = tables.buildVisibleLedgerCsv(payload);
        assert.ok(csvCamps.includes("Campaign ID,Ticker,Strategy"));
        assert.ok(csvCamps.includes("NVDA"));
        assert.ok(!csvCamps.includes("AVGO"));

        // 4. Open MTM 11-col table + nulls-last sorting + DTE/% Capt. styling
        state.ledgerStatusFilter = "ALL";
        state.ledgerSearchQuery = "";
        state.ledgerSort = { col: null, dir: "desc" };
        payload.report.view = "open_mtm";
        tables.sortLedgerByColumn("dte", "asc");
        assert.ok(dom.ledgerTableHead.innerHTML.includes("DTE"));
        assert.ok(dom.ledgerTableHead.innerHTML.includes("% Capt."));
        assert.ok(dom.ledgerTableBody.innerHTML.includes("ledger-dte-urgent"));
        assert.ok(dom.ledgerTableBody.innerHTML.includes("ledger-captured-ready"));
        assert.ok(dom.ledgerTableBody.innerHTML.includes('data-ledger-desk-ticker="AAPL"'));
        // Null DTE (AAPL) sorts last even in asc order
        assert.ok(
          dom.ledgerTableBody.innerHTML.indexOf("NVDA 261218P00130000") <
            dom.ledgerTableBody.innerHTML.indexOf("AAPL")
        );

        tables.sortLedgerByColumn("dte", "desc");
        // Null DTE (AAPL) still sorts last in desc order
        assert.ok(
          dom.ledgerTableBody.innerHTML.indexOf("NVDA 261218P00130000") <
            dom.ledgerTableBody.innerHTML.indexOf("AAPL")
        );

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True


def test_ledger_chart_reattaches_after_purge_and_table_sort_retains_focus() -> None:
    result = _run_node_scenario(
        """
        const { state, dom } = await import(modUrl("state.js"));
        const { renderLedgerChart, renderLedgerEmptyPlaceholder } = await import(
          modUrl("ledger_chart.js")
        );
        const { sortLedgerByColumn } = await import(modUrl("ledger_tables.js"));

        let resizeInitCount = 0;
        window.ResizeObserver = class FakeResizeObserver {
          constructor() {
            resizeInitCount += 1;
          }
          observe() {}
        };

        const pts = [
          {
            date: "2026-11-01",
            label: "2026-11-01",
            cumulative_realized_ex_fee: 100,
            cumulative_premium_ex_fee: 120,
            period_pnl_ex_fee: 100,
            period_premium_ex_fee: 120,
            fees: 1.0,
            cumulative_fees: 1.0,
            cumulative_after_fee: 99.0,
            drawdown_ex_fee: 0,
          },
        ];

        // 1. Initial timeline render attaches ResizeObserver + plotly_click + plotly_relayout
        renderLedgerChart({
          window: "1M",
          ticker: "ALL",
          group_by: "campaigns",
          view: "realized",
          chart_points: pts,
        });
        assert.equal(resizeInitCount, 1);
        assert.equal(dom.ledgerChartEl._ledgerResizeAttached, true);
        assert.equal(dom.ledgerChartEl._ledgerClickAttached, true);
        assert.equal(dom.ledgerChartEl._ledgerRelayoutAttached, true);

        // 2. Empty placeholder purges Plotly & resets Plotly listener flags, keeping ResizeObserver
        renderLedgerEmptyPlaceholder("Empty");
        assert.equal(dom.ledgerChartEl._ledgerClickAttached, false);
        assert.equal(dom.ledgerChartEl._ledgerRelayoutAttached, false);
        assert.equal(dom.ledgerChartEl._ledgerResizeAttached, true);

        // 3. Returning to plotted state re-attaches Plotly handlers without duping ResizeObserver
        const filterEvents = [];
        document.addEventListener("ibkr:ledger-chart-filter", (ev) => filterEvents.push(ev.detail));
        renderLedgerChart({
          window: "1M",
          ticker: "ALL",
          group_by: "ticker",
          view: "realized",
          include_stock_gain: false,
          breakdowns: [
            {
              key: "NVDA",
              label: "NVDA",
              trade_count: 1,
              roll_count: 0,
              win_count: 1,
              loss_count: 0,
              win_rate_pct: 100,
              net_premium_ex_fee: 120,
              realized_pnl_ex_fee: 100,
              stock_realized_pnl_ex_fee: 0,
              fees: 1.0,
            },
          ],
        });
        assert.equal(resizeInitCount, 1);
        assert.equal(dom.ledgerChartEl._ledgerClickAttached, true);
        dom.ledgerChartEl._emitPlot("plotly_click", { points: [{ customdata: "NVDA" }] });
        assert.deepEqual(filterEvents, [{ kind: "ticker", value: "NVDA" }]);

        // 4. Focus retention across sortLedgerByColumn re-render
        const preBtn = new FakeNode("button");
        preBtn.setAttribute("data-ledger-sort", "realized_pnl");
        dom.ledgerTableHead.appendChild(preBtn);
        preBtn.focus();
        assert.equal(document.activeElement, preBtn);

        let refocused = false;
        const postBtn = new FakeNode("button");
        postBtn.setAttribute("data-ledger-sort", "realized_pnl");
        postBtn.focus = () => {
          refocused = true;
          document.activeElement = postBtn;
        };
        const origQuerySelector = dom.ledgerTableHead.querySelector.bind(dom.ledgerTableHead);
        dom.ledgerTableHead.querySelector = (sel) => {
          if (sel === '[data-ledger-sort="realized_pnl"]') return postBtn;
          return origQuerySelector(sel);
        };

        state.ledgerData = {
          status: { flex_configured: true },
          report: {
            window: "ALL",
            ticker: "ALL",
            group_by: "campaigns",
            view: "realized",
            include_stock_gain: false,
            campaigns: [],
          },
        };
        sortLedgerByColumn("realized_pnl", "desc");
        assert.equal(refocused, true);
        assert.equal(document.activeElement, postBtn);

        // 5. Open-roll Realized P&L context note + tooltip for open rolled campaigns
        const { loadLedger } = await import(modUrl("ledger.js"));
        nextFetchImpl = async () => ({
          ok: true,
          status: 200,
          text: async () =>
            JSON.stringify({
              status: { flex_configured: true, execution_count: 4, position_count: 1 },
              report: {
                window: "1M",
                ticker: "ALL",
                group_by: "campaigns",
                view: "realized",
                include_stock_gain: false,
                available_tickers: ["NVDA", "AVGO"],
                kpis: {
                  realized_pnl_ex_fee: -1000,
                  stock_pnl_ex_fee: 0,
                  total_pnl_ex_fee: -1000,
                  fees: 5.0,
                  net_premium_ex_fee: 900,
                  win_rate_pct: 100.0,
                  closed_count: 1,
                  open_count: 1,
                  roll_count: 1,
                  max_drawdown_ex_fee: -1200,
                },
                campaigns: [
                  {
                    campaign_id: "NVDA-OPEN",
                    underlying: "NVDA",
                    strategy_type: "SHORT_PUT",
                    status: "OPEN",
                    opened_at: "2026-11-10T12:00:00Z",
                    last_activity_at: "2026-11-12T12:00:00Z",
                    roll_count: 1,
                    initial_summary: "Dec24 $155P",
                    current_summary: "Feb19 $150P",
                    net_premium_ex_fee: 535,
                    realized_pnl_ex_fee: -1200,
                    stock_realized_pnl_ex_fee: 0,
                    fees: 2.0,
                    steps: [],
                  },
                  {
                    campaign_id: "AVGO-CLOSED",
                    underlying: "AVGO",
                    strategy_type: "BULL_PUT_SPREAD",
                    status: "CLOSED",
                    opened_at: "2026-11-05T12:00:00Z",
                    last_activity_at: "2026-11-09T12:00:00Z",
                    roll_count: 0,
                    initial_summary: "Nov20 $170/$165P",
                    current_summary: "Nov20 $170/$165P",
                    net_premium_ex_fee: 200,
                    realized_pnl_ex_fee: 200,
                    stock_realized_pnl_ex_fee: 0,
                    fees: 3.0,
                    steps: [],
                  },
                ],
                chart_points: [],
                breakdowns: [],
                executions: [],
                open_positions: [],
              },
            }),
        });
        await loadLedger();
        assert.ok(dom.ledgerKpiStrip.innerHTML.includes("Open rolls: -$1200.00"));
        assert.ok(
          dom.ledgerKpiStrip.innerHTML.includes(
            "still-open rolled campaign; replacement open credits stay unrealized until closed."
          )
        );

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True


def test_ledger_equity_zero_crossing_split_green_red() -> None:
    result = _run_node_scenario(
        """
        const { state } = await import(modUrl("state.js"));
        const {
          renderLedgerChart,
          splitEquitySeriesAtZero,
        } = await import(modUrl("ledger_chart.js"));

        domEnv.setCssVars({
          "--accent-call": "#0F6E4F",
          "--accent-put": "#A82020",
        });

        // 1. Pure helper interpolates exact zero crossings cleanly
        const split = splitEquitySeriesAtZero(
          ["2026-07-01", "2026-07-03", "2026-09-01", "2026-09-05", "2026-11-01", "2026-11-03"],
          [-400, 400, -800, 1600, 1000, -1000]
        );
        assert.equal(split.hasPos, true);
        assert.equal(split.hasNeg, true);
        // Four zero crossings inserted => 6 + 4 = 10 samples
        assert.equal(split.posX.length, 10);
        assert.equal(split.negX.length, 10);
        // Midpoint crossing between 2026-07-01 (-400) and 2026-07-03 (+400) is 2026-07-02
        assert.equal(split.posX[1], "2026-07-02T00:00:00.000Z");
        assert.equal(split.posY[0], null);
        assert.equal(split.posY[1], 0);
        assert.equal(split.posY[2], 400);
        assert.equal(split.negY[0], -400);
        assert.equal(split.negY[1], 0);
        assert.equal(split.negY[2], null);
        for (const v of split.posY) {
          assert.ok(v === null || v >= 0);
        }
        for (const v of split.negY) {
          assert.ok(v === null || v <= 0);
        }

        // 2. Mixed-sign equity renders separate green (+), red (-), and marker hover traces
        const mixedPoints = [
          {
            date: "2026-07-01",
            cumulative_realized_ex_fee: -400,
            cumulative_premium_ex_fee: 100,
            period_pnl_ex_fee: -400,
            period_premium_ex_fee: 100,
            fees: 1.0,
            cumulative_fees: 1.0,
            cumulative_after_fee: -401,
            drawdown_ex_fee: -400,
          },
          {
            date: "2026-07-03",
            cumulative_realized_ex_fee: 400,
            cumulative_premium_ex_fee: 950,
            period_pnl_ex_fee: 800,
            period_premium_ex_fee: 850,
            fees: 1.0,
            cumulative_fees: 2.0,
            cumulative_after_fee: 398,
            drawdown_ex_fee: 0,
          },
          {
            date: "2026-07-05",
            cumulative_realized_ex_fee: -200,
            cumulative_premium_ex_fee: 1000,
            period_pnl_ex_fee: -600,
            period_premium_ex_fee: 50,
            fees: 1.0,
            cumulative_fees: 3.0,
            cumulative_after_fee: -203,
            drawdown_ex_fee: -600,
          },
        ];

        state.ledgerChartMode = "equity";
        state.ledgerShowPremium = false;
        state.ledgerShowAfterFee = false;
        renderLedgerChart({
          window: "ALL",
          ticker: "ALL",
          group_by: "campaigns",
          view: "realized",
          chart_points: mixedPoints,
        });

        let lastCall = plotlyReactCalls[plotlyReactCalls.length - 1];
        assert.equal(lastCall.traces.length, 3);
        const posTrace = lastCall.traces[0];
        const negTrace = lastCall.traces[1];
        const markerTrace = lastCall.traces[2];

        assert.equal(posTrace.mode, "lines");
        assert.equal(posTrace.showlegend, true);
        assert.equal(posTrace.legendgroup, "realized_ex_fee");
        assert.equal(posTrace.line.color, "#0F6E4F");
        assert.equal(posTrace.fillcolor, "rgba(15, 110, 79, 0.11)");
        assert.equal(posTrace.hoverinfo, "skip");

        assert.equal(negTrace.mode, "lines");
        assert.equal(negTrace.showlegend, false);
        assert.equal(negTrace.legendgroup, "realized_ex_fee");
        assert.equal(negTrace.line.color, "#A82020");
        assert.equal(negTrace.fillcolor, "rgba(168, 32, 32, 0.11)");
        assert.equal(negTrace.hoverinfo, "skip");

        assert.equal(markerTrace.mode, "markers");
        assert.equal(markerTrace.showlegend, false);
        assert.equal(markerTrace.legendgroup, "realized_ex_fee");
        assert.deepEqual(markerTrace.y, [-400, 400, -200]);
        assert.deepEqual(markerTrace.marker.color, ["#A82020", "#0F6E4F", "#A82020"]);
        assert.ok(markerTrace.hovertemplate.includes("Realized (Ex-Fee)"));

        // 3. All-negative keeps single red trace
        renderLedgerChart({
          window: "ALL",
          ticker: "ALL",
          group_by: "campaigns",
          view: "realized",
          chart_points: [mixedPoints[0], mixedPoints[2]],
        });
        lastCall = plotlyReactCalls[plotlyReactCalls.length - 1];
        assert.equal(lastCall.traces.length, 1);
        assert.equal(lastCall.traces[0].line.color, "#A82020");
        assert.equal(lastCall.traces[0].fillcolor, "rgba(168, 32, 32, 0.11)");

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True
