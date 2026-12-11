"""Node.js ES-module tests for AI Portfolio Advisor (`portfolio_advisor_prompt.js`)."""

from __future__ import annotations

from typing import Any

from tests.unit._js_dom_harness import run_node_scenario

NODE_PREAMBLE = """
const sampleReport = {
  as_of_utc: "2026-11-12T16:00:00Z",
  position_count: 3,
  underlying_count: 2,
  warnings: ["NVDA short call is ITM (+3.7%): elevated assignment risk."],
  account: {
    source: "GATEWAY_LIVE",
    currency: "USD",
    account_type: "MARGIN",
    account_count: 1,
    account_id: "U1234567",
    net_liquidation: 200000.0,
    total_cash_value: 75000.0,
    settled_cash: 70000.0,
    buying_power: 280000.0,
    available_funds: 110000.0,
    excess_liquidity: 115000.0,
    init_margin_req: 50000.0,
    maint_margin_req: 40000.0,
    leverage: 1.25,
    day_trades_remaining: 3,
    updated_at: "2026-11-12T15:55:00Z",
  },
  health: {
    margin_utilization_pct: 20.0,
    init_margin_pct: 25.0,
    cushion_pct: 57.5,
    cushion_tier: "HEALTHY",
    cash_pct_of_nav: 37.5,
    total_stock_mv: 28000.0,
    total_option_mv: -1550.0,
    total_unrealized_pnl: 1420.0,
    portfolio_net_delta_dollars: 19500.0,
    portfolio_net_theta_daily: 24.5,
    itm_short_count: 1,
    near_dte_count: 1,
    top_concentration_ticker: "NVDA",
    top_concentration_pct: 14.0,
  },
  groups: [
    {
      underlying: "AVGO",
      spot_price: 180.0,
      spot_source: "OPEN_STK",
      stock_shares: 50,
      stock_avg_cost: 170.0,
      option_contracts_net: 0,
      short_calls: 0,
      short_puts: 0,
      long_calls: 0,
      long_puts: 0,
      total_market_value: 9000.0,
      net_liq_pct: 4.5,
      total_unrealized_pnl: 500.0,
      net_delta_shares: 50.0,
      net_theta_daily: 0.0,
      nearest_dte: null,
      has_itm_short_option: false,
      has_near_dte_option: false,
      has_cached_chain: false,
      cached_chain_summary: null,
      legs: [
        {
          position_key: "STK:AVGO",
          symbol: "AVGO",
          underlying: "AVGO",
          asset_class: "STK",
          strategy_type: "STOCK_LOT",
          quantity: 50,
          avg_cost_price: 170.0,
          mark_price: 180.0,
          mark_source: "LIVE_GATEWAY",
          market_value: 9000.0,
          unrealized_pnl_ex_fee: 500.0,
          unrealized_pnl_pct: 5.88,
          net_liq_pct: 4.5,
        },
      ],
    },
    {
      underlying: "NVDA",
      spot_price: 140.0,
      spot_source: "CACHED_CHAIN",
      stock_shares: 100,
      stock_avg_cost: 120.0,
      option_contracts_net: -1,
      short_calls: 1,
      short_puts: 0,
      long_calls: 0,
      long_puts: 0,
      total_market_value: 13250.0,
      net_liq_pct: 6.6,
      total_unrealized_pnl: 1650.0,
      net_delta_shares: 38.0,
      net_theta_daily: 24.5,
      nearest_dte: 9,
      has_itm_short_option: true,
      has_near_dte_option: true,
      has_cached_chain: true,
      cached_chain_summary: {
        underlying: "NVDA",
        spot_price: 140.0,
        atm_iv: 0.42,
        primary_call_wall_strike: 150.0,
        primary_call_wall_oi: 18500,
        primary_put_wall_strike: 125.0,
        primary_put_wall_oi: 14200,
        expiry_count: 4,
        market_date: "2026-11-12",
      },
      legs: [
        {
          position_key: "STK:NVDA",
          symbol: "NVDA",
          underlying: "NVDA",
          asset_class: "STK",
          strategy_type: "STOCK_LOT",
          quantity: 100,
          avg_cost_price: 120.0,
          mark_price: 140.0,
          mark_source: "LIVE_GATEWAY",
          market_value: 14000.0,
          unrealized_pnl_ex_fee: 2000.0,
          unrealized_pnl_pct: 16.67,
          net_liq_pct: 7.0,
        },
        {
          position_key: "OPT:NVDA:20261121:135:C",
          symbol: "NVDA  261121C00135000",
          underlying: "NVDA",
          asset_class: "OPT",
          strategy_type: "COVERED_CALL",
          expiry: "20261121",
          strike: 135.0,
          right: "C",
          quantity: -1,
          dte: 9,
          avg_cost_price: 4.0,
          mark_price: 7.5,
          mark_source: "LIVE_GATEWAY",
          market_value: -750.0,
          unrealized_pnl_ex_fee: -350.0,
          unrealized_pnl_pct: -87.5,
          net_liq_pct: -0.38,
          moneyness: "ITM",
          itm_otm_pct: 3.57,
          intrinsic_value: 5.0,
          extrinsic_value: 2.5,
          extrinsic_total: 250.0,
          iv: 0.44,
          delta: 0.62,
          gamma: 0.0312,
          theta: -0.245,
          position_delta_shares: -62.0,
          position_theta_daily: 24.5,
          greeks_source: "CACHED_CHAIN",
        },
      ],
    },
  ],
};

const sampleLedger = {
  campaigns: [
    {
      campaign_id: "camp_nvda_cc",
      underlying: "NVDA",
      strategy_type: "COVERED_CALL",
      status: "OPEN",
      roll_count: 1,
      initial_summary: "130C",
      current_summary: "135C",
      net_premium_ex_fee: 400.0,
      realized_pnl_ex_fee: 120.0,
      unrealized_mtm_ex_fee: -350.0,
    },
  ],
};
"""


def _run_node(script_body: str) -> dict[str, Any]:
    return run_node_scenario(NODE_PREAMBLE, script_body)


def test_portfolio_advisor_prompt_en_pl_focus_and_privacy() -> None:
    result = _run_node(
        """
        const { state } = await import(modUrl("state.js"));
        const {
          PORTFOLIO_SCENARIO_PRESETS,
          buildPortfolioAiPrompt,
          countPromptWords,
          estimatePromptTokens,
        } = await import(modUrl("portfolio_advisor_prompt.js"));

        // 1. All 4 scenario presets exist in EN & PL
        assert.deepEqual(
          Object.keys(PORTFOLIO_SCENARIO_PRESETS),
          ["health", "covered_call_close", "roll_vs_assign", "margin_stress"]
        );
        for (const key of Object.keys(PORTFOLIO_SCENARIO_PRESETS)) {
          assert.ok(PORTFOLIO_SCENARIO_PRESETS[key].en.question.length > 20);
          assert.ok(PORTFOLIO_SCENARIO_PRESETS[key].pl.question.length > 20);
        }

        // 2. Blank question emits [YOUR QUESTION HERE] placeholder (EN) & zero account IDs
        const blankEn = buildPortfolioAiPrompt(sampleReport, {
          lang: "en",
          ledgerReport: sampleLedger,
        });
        assert.ok(blankEn.includes("SECTION 1: ACCOUNT STANDING & MARGIN HEALTH"));
        assert.ok(blankEn.includes("SECTION 2: PORTFOLIO RISK RADAR & AGGREGATES"));
        assert.ok(blankEn.includes("SECTION 3: OPEN POSITIONS GROUPED BY UNDERLYING"));
        assert.ok(blankEn.includes("SECTION 4: OPEN ROLL CAMPAIGNS & FOCUSED TICKER CONTEXT"));
        assert.ok(blankEn.includes("SECTION 5: USER QUESTION"));
        assert.ok(blankEn.includes("REQUIRED DUAL-LENS ANALYSIS STRUCTURE"));
        assert.ok(blankEn.includes("[YOUR QUESTION HERE]"));
        assert.ok(blankEn.includes("$200,000.00"));
        assert.ok(!blankEn.includes("U1234567"));

        // 3. Polish language uses state.aiPromptLanguage fallback & Polish placeholder
        state.aiPromptLanguage = "pl";
        const blankPl = buildPortfolioAiPrompt(sampleReport, { ledgerReport: sampleLedger });
        assert.ok(blankPl.includes("ROLA:"));
        assert.ok(blankPl.includes("[TWOJE PYTANIE TUTAJ]"));
        assert.ok(!blankPl.includes("U1234567"));

        // 4. Custom user question + row Ask AI focus + cached chain attachment
        const focusedPrompt = buildPortfolioAiPrompt(sampleReport, {
          lang: "en",
          question: "Should I sell 100 shares of NVDA and buy back the 135C?",
          focusUnderlying: "NVDA",
          focusLegKey: "OPT:NVDA:20261121:135:C",
          ledgerReport: sampleLedger,
        });
        assert.ok(focusedPrompt.includes("Focused Ticker: NVDA"));
        assert.ok(focusedPrompt.includes("[FOCUSED] NVDA"));
        assert.ok(focusedPrompt.includes("[TARGET LEG] NVDA  261121C00135000"));
        assert.ok(focusedPrompt.includes("Call Wall: $150.00 (OI 18500)"));
        assert.ok(
          focusedPrompt.includes("Should I sell 100 shares of NVDA and buy back the 135C?")
        );
        // NVDA appears before AVGO in Section 3 when focused
        assert.ok(focusedPrompt.indexOf("[FOCUSED] NVDA") < focusedPrompt.indexOf("AVGO | Spot"));
        assert.ok(!focusedPrompt.includes("U1234567"));

        // 5. Context checkboxes omit sections cleanly
        const omittedPrompt = buildPortfolioAiPrompt(sampleReport, {
          lang: "en",
          includePositions: false,
          includeCampaigns: false,
          includeCachedChain: false,
          ledgerReport: sampleLedger,
        });
        assert.ok(!omittedPrompt.includes("[TARGET LEG]"));
        assert.ok(!omittedPrompt.includes("camp_nvda_cc"));
        assert.ok(!omittedPrompt.includes("Call Wall: $150.00"));

        // 6. Token & word counters
        assert.equal(estimatePromptTokens(""), 0);
        assert.equal(countPromptWords(""), 0);
        assert.ok(estimatePromptTokens(focusedPrompt) > countPromptWords(focusedPrompt));

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True


def test_portfolio_live_stream_ticks_dirty_prompt_and_pause_resume() -> None:
    result = _run_node(
        """
        // Setup minimal Portfolio Advisor DOM elements before importing state/modules
        makeEl("div", "alert-banner").hidden = true;
        const card = makeEl(
          "article",
          "portfolio-advisor-card",
          "panel-card panel-card--portfolio"
        );
        card.setAttribute("data-panel-id", "portfolio_advisor");
        const bodyWrap = makeEl("div", "portfolio-advisor-body");
        card.appendChild(bodyWrap);
        const statusBadge = makeEl("span", "portfolio-status-badge");
        const subsBadge = makeEl("span", "portfolio-subs-badge");
        subsBadge.hidden = true;
        const liveBadge = makeEl("span", "portfolio-live-badge");
        liveBadge.hidden = true;
        const switchWrap = makeEl(
          "label",
          "",
          "corridor-stream-switch corridor-stream-switch--network"
        );
        const streamToggle = makeEl("input", "portfolio-stream-toggle");
        streamToggle.type = "checkbox";
        switchWrap.appendChild(streamToggle);
        const collapseBtn = makeEl("button", "portfolio-collapse-btn");

        const kpiNav = makeEl("strong", "portfolio-kpi-nav");
        const kpiNavSub = makeEl("span", "portfolio-kpi-nav-sub");
        const kpiCash = makeEl("strong", "portfolio-kpi-cash");
        const kpiCashSub = makeEl("span", "portfolio-kpi-cash-sub");
        const kpiBp = makeEl("strong", "portfolio-kpi-bp");
        const kpiBpSub = makeEl("span", "portfolio-kpi-bp-sub");
        const kpiMargin = makeEl("strong", "portfolio-kpi-margin");
        const kpiMarginSub = makeEl("span", "portfolio-kpi-margin-sub");
        const kpiCushionCard = makeEl("div", "portfolio-kpi-cushion-card");
        const kpiCushion = makeEl("strong", "portfolio-kpi-cushion");
        const kpiCushionSub = makeEl("span", "portfolio-kpi-cushion-sub");
        const cushionBar = makeEl("div", "portfolio-cushion-bar");
        const cushionFill = makeEl("div", "portfolio-cushion-fill");
        const kpiExposure = makeEl("strong", "portfolio-kpi-exposure");
        const kpiExposureSub = makeEl("span", "portfolio-kpi-exposure-sub");
        const riskRadar = makeEl("div", "portfolio-risk-radar");

        const searchInput = makeEl("input", "portfolio-search-input");
        const holdingsBody = makeEl("tbody", "portfolio-holdings-body");
        const focusPill = makeEl("span", "portfolio-prompt-focus-pill");
        const focusClear = makeEl("button", "portfolio-prompt-focus-clear");
        const scenarioChips = makeEl("div", "portfolio-scenario-chips");
        const promptQuestion = makeEl("textarea", "portfolio-prompt-question");
        const ctxPos = makeEl("input", "portfolio-ctx-positions");
        ctxPos.checked = true;
        const ctxCamp = makeEl("input", "portfolio-ctx-campaigns");
        ctxCamp.checked = true;
        const ctxChain = makeEl("input", "portfolio-ctx-chain");
        ctxChain.checked = true;
        const staleBadge = makeEl("span", "portfolio-prompt-stale-badge");
        staleBadge.hidden = true;
        const editHint = makeEl("span", "portfolio-prompt-edit-hint");
        editHint.hidden = true;
        const resetEditBtn = makeEl("button", "portfolio-prompt-reset-edit");
        resetEditBtn.hidden = true;
        const promptPreview = makeEl("textarea", "portfolio-prompt-preview");
        const promptStats = makeEl("span", "portfolio-prompt-stats");
        const promptResetBtn = makeEl("button", "btn-portfolio-prompt-reset");

        nextFetchImpl = async (url, init) => {
          fetchCalls.push({ url: String(url), init: init || {} });
          if (String(url).startsWith("/api/portfolio/stop")) {
            return {
              ok: true,
              status: 200,
              text: async () => JSON.stringify({ stopped_subscriptions: 1 }),
            };
          }
          return {
            ok: true,
            status: 200,
            text: async () =>
              JSON.stringify({
                report: sampleReport,
                gateway_sync_enabled: false,
                last_account_sync_at: null,
                last_positions_sync_at: null,
              }),
          };
        };

        const { dom, state } = await import(modUrl("state.js"));
        const panelsMod = await import(modUrl("panels.js"));
        const liveMod = await import(modUrl("portfolio_advisor_live.js"));
        const advMod = await import(modUrl("portfolio_advisor.js"));

        // 1. Pure tick-direction helper
        const nextTickReport = JSON.parse(JSON.stringify(sampleReport));
        nextTickReport.account.net_liquidation = 201500.0;
        nextTickReport.health.cushion_pct = 55.0;
        nextTickReport.groups[1].spot_price = 142.0;
        nextTickReport.groups[1].legs[1].mark_price = 6.9;
        const dirs = liveMod.computePortfolioTickDirections(sampleReport, nextTickReport, [
          "kpi:nav",
          "kpi:cushion",
          "spot:NVDA",
          "leg:OPT:NVDA:20261121:135:C",
        ]);
        assert.deepEqual(dirs, {
          "kpi:nav": "up",
          "kpi:cushion": "down",
          "spot:NVDA": "up",
          "leg:OPT:NVDA:20261121:135:C": "down",
        });

        // 2. Init in portfolio workspace, open live stream, verify open + frame + tick classes
        panelsMod.applyWorkspaceMode("portfolio", { persist: false, skipRender: true });
        advMod.initPortfolioAdvisor();
        await new Promise((r) => setTimeout(r, 15));

        assert.equal(state.liveStreamIntervalSec, 3);
        streamToggle.checked = true;
        streamToggle.dispatchEvent({ type: "change" });
        assert.equal(eventSources.length, 1);
        assert.ok(eventSources[0].url.includes("/api/portfolio/stream?interval_sec=3"));

        eventSources[0].emit(
          "open",
          JSON.stringify({
            stream_id: "portfolio-s1",
            lines_budget: 90,
            option_lines_budget: 88,
            interval_sec: 3,
          })
        );
        assert.equal(subsBadge.hidden, false);
        assert.equal(liveBadge.hidden, false);
        assert.equal(liveBadge.textContent, "LIVE \\u2022 3s");

        eventSources[0].emit(
          "frame",
          JSON.stringify({
            stream_id: "portfolio-s1",
            sequence: 1,
            updated_ts_utc: "2026-11-12T16:00:05Z",
            interval_sec: 3,
            market_data_type: 3,
            market_data_label: "Delayed",
            lines_used: 4,
            lines_budget: 90,
            option_lines_budget: 88,
            subscribed_position_keys: ["STK:NVDA", "OPT:NVDA:20261121:135:C"],
            overflow_position_keys: ["STK:AVGO"],
            changed_keys: ["kpi:nav", "kpi:cushion", "spot:NVDA", "leg:OPT:NVDA:20261121:135:C"],
            report: nextTickReport,
          })
        );
        assert.equal(subsBadge.textContent, "4 / 90 SUBS");
        assert.equal(kpiNav.classList.contains("is-tick-up"), true);
        assert.equal(kpiCushion.classList.contains("is-tick-down"), true);
        assert.equal(staleBadge.hidden, true);
        assert.ok(promptPreview.value.includes("$201,500.00"));

        // 3. Manual edit protection: dirty preview stays untouched & staleBadge appears
        promptPreview.value = "My custom manual prompt";
        promptPreview.dispatchEvent({ type: "input" });
        assert.equal(state.portfolioPromptDirty, true);

        const thirdReport = JSON.parse(JSON.stringify(nextTickReport));
        thirdReport.account.net_liquidation = 202250.0;
        eventSources[0].emit(
          "frame",
          JSON.stringify({
            stream_id: "portfolio-s1",
            sequence: 2,
            updated_ts_utc: "2026-11-12T16:00:08Z",
            interval_sec: 3,
            market_data_type: 3,
            market_data_label: "Delayed",
            lines_used: 4,
            lines_budget: 90,
            option_lines_budget: 88,
            changed_keys: ["kpi:nav"],
            report: thirdReport,
          })
        );
        assert.equal(promptPreview.value, "My custom manual prompt");
        assert.equal(staleBadge.hidden, false);

        // Re-sync clears dirty & staleBadge
        resetEditBtn.dispatchEvent({ type: "click" });
        assert.equal(state.portfolioPromptDirty, false);
        assert.equal(staleBadge.hidden, true);
        assert.ok(promptPreview.value.includes("$202,250.00"));

        // 4. Interval change restarts stream with new interval_sec
        state.liveStreamIntervalSec = 10;
        document.dispatchEvent(
          new CustomEvent("ibkr:live-interval-changed", { detail: { intervalSec: 10 } })
        );
        assert.equal(eventSources.length, 2);
        assert.ok(eventSources[1].url.includes("/api/portfolio/stream?interval_sec=10"));
        assert.equal(eventSources[0].closed, true);

        // 5. Collapse pauses stream and uncollapse auto-resumes
        collapseBtn.dispatchEvent({ type: "click" });
        assert.equal(state.portfolioCollapsed, true);
        assert.equal(eventSources[1].closed, true);
        assert.equal(state.portfolioStreamWanted, true);
        assert.ok(liveBadge.textContent.includes("LIVE PAUSED"));

        collapseBtn.dispatchEvent({ type: "click" });
        assert.equal(state.portfolioCollapsed, false);
        assert.equal(eventSources.length, 3);

        // 6. Gateway offline disables toggle cleanly
        liveMod.stopPortfolioLiveStream({ remote: false, silent: true, clearWanted: true });
        state.status = { connected: false };
        document.dispatchEvent(
          new CustomEvent("ibkr:status-updated", { detail: { connected: false } })
        );
        assert.equal(streamToggle.disabled, true);

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True


def test_portfolio_ibkr_clean_table_density_columns_and_sorting() -> None:
    result = _run_node(
        """
        makeEl("div", "alert-banner").hidden = true;
        const card = makeEl(
          "article",
          "portfolio-advisor-card",
          "panel-card panel-card--portfolio"
        );
        card.setAttribute("data-panel-id", "portfolio_advisor");
        makeEl("div", "portfolio-advisor-body");
        makeEl("strong", "portfolio-kpi-nav");
        const kpiNavDay = makeEl("span", "portfolio-kpi-nav-day");
        makeEl("span", "portfolio-kpi-nav-sub");

        const densityGroup = makeEl("div", "portfolio-density-group");
        const btnCompact = makeEl("button", "", "ledger-seg-btn");
        btnCompact.setAttribute("data-portfolio-density", "compact");
        const btnStandard = makeEl("button", "", "ledger-seg-btn active");
        btnStandard.setAttribute("data-portfolio-density", "standard");
        const btnComfy = makeEl("button", "", "ledger-seg-btn");
        btnComfy.setAttribute("data-portfolio-density", "comfortable");
        densityGroup.appendChild(btnCompact);
        densityGroup.appendChild(btnStandard);
        densityGroup.appendChild(btnComfy);

        const colBtn = makeEl("button", "portfolio-columns-btn");
        const colMenu = makeEl("div", "portfolio-columns-menu");
        colMenu.hidden = true;
        const tableEl = makeEl("table", "portfolio-holdings-table");
        const theadEl = makeEl("thead", "portfolio-holdings-head");
        const tbodyEl = makeEl("tbody", "portfolio-holdings-body");

        const enriched = JSON.parse(JSON.stringify(sampleReport));
        enriched.health.total_daily_pnl = 620.0;
        enriched.health.total_daily_pnl_pct = 0.31;
        enriched.health.daily_pnl_source = "IBKR_PNL";
        enriched.groups[0].spot_change = -1.5;
        enriched.groups[0].spot_change_pct = -0.81;
        enriched.groups[0].total_daily_pnl = -150.0;
        enriched.groups[0].total_daily_pnl_pct = -0.81;
        enriched.groups[0].total_unrealized_pnl_pct = 4.65;
        enriched.groups[0].legs[0].daily_change = -1.5;
        enriched.groups[0].legs[0].daily_change_pct = -0.81;
        enriched.groups[0].legs[0].daily_pnl = -150.0;
        enriched.groups[0].legs[0].daily_pnl_pct = -0.81;

        enriched.groups[1].spot_change = 3.2;
        enriched.groups[1].spot_change_pct = 2.34;
        enriched.groups[1].total_daily_pnl = 410.0;
        enriched.groups[1].total_daily_pnl_pct = 3.19;
        enriched.groups[1].total_unrealized_pnl_pct = 13.10;
        enriched.groups[1].legs[0].daily_change = 3.2;
        enriched.groups[1].legs[0].daily_change_pct = 2.34;
        enriched.groups[1].legs[0].daily_pnl = 320.0;
        enriched.groups[1].legs[0].daily_pnl_pct = 2.34;
        enriched.groups[1].legs[1].daily_change = -0.9;
        enriched.groups[1].legs[1].daily_change_pct = -10.71;
        enriched.groups[1].legs[1].daily_pnl = 90.0;
        enriched.groups[1].legs[1].daily_pnl_pct = 10.71;

        nextFetchImpl = async () => ({
          ok: true,
          status: 200,
          text: async () => JSON.stringify({ report: enriched, gateway_sync_enabled: true }),
        });

        const { state } = await import(modUrl("state.js"));
        const panelsMod = await import(modUrl("panels.js"));
        const advMod = await import(modUrl("portfolio_advisor.js"));

        panelsMod.applyWorkspaceMode("portfolio", { persist: false, skipRender: true });
        advMod.initPortfolioAdvisor();
        await new Promise((r) => setTimeout(r, 20));

        // 1. Net Liquidation card displays Day P&L & source tooltip + tone class
        assert.ok(kpiNavDay.textContent.includes("+$620.00"));
        assert.ok(kpiNavDay.textContent.includes("+0.31%"));
        assert.equal(kpiNavDay.classList.contains("portfolio-num-pos"), true);
        assert.ok(kpiNavDay.title.includes("IBKR Gateway"));

        // 2. IBKR Clean default: 7 columns, no Net Liq %, no Net Delta/Theta, no OPEN_STK noise
        assert.ok(theadEl.innerHTML.includes('data-col-key="day_pnl"'));
        assert.ok(theadEl.innerHTML.includes('data-col-key="unrl_pnl"'));
        assert.ok(!theadEl.innerHTML.includes('data-col-key="net_liq_pct"'));
        assert.ok(!theadEl.innerHTML.includes('data-col-key="greeks"'));
        assert.ok(!tbodyEl.innerHTML.includes("OPEN_STK"));
        assert.ok(tbodyEl.innerHTML.includes("+$410.00"));
        assert.ok(tbodyEl.innerHTML.includes("+3.19%"));
        assert.ok(tbodyEl.innerHTML.includes("+$1,650.00"));
        assert.ok(tbodyEl.innerHTML.includes("+13.10%"));

        // 3. Expand NVDA -> leg rows include Day P&L & Unrl P&L dual cells
        state.portfolioExpandedGroups.NVDA = true;
        btnCompact.dispatchEvent({ type: "click" });
        assert.equal(state.portfolioDensity, "compact");
        assert.equal(tableEl.getAttribute("data-density"), "compact");
        assert.equal(window.localStorage.getItem("ibkr_portfolio_density_v1"), "compact");
        assert.ok(tbodyEl.innerHTML.includes("+$90.00"));
        assert.ok(tbodyEl.innerHTML.includes("+10.71%"));

        // 4. Open Columns popover, switch to Full Quant, and verify persisted column visibility
        colBtn.dispatchEvent({ type: "click" });
        assert.equal(colMenu.hidden, false);
        assert.ok(colMenu.innerHTML.includes('data-portfolio-preset="full_quant"'));
        colMenu.dispatchEvent({
          type: "click",
          target: {
            closest(sel) {
              return sel === "[data-portfolio-preset]"
                ? { getAttribute: () => "full_quant" }
                : null;
            },
          },
        });
        assert.ok(theadEl.innerHTML.includes('data-col-key="net_liq_pct"'));
        assert.ok(theadEl.innerHTML.includes('data-col-key="greeks"'));
        assert.ok(tbodyEl.innerHTML.includes("CACHED_CHAIN"));
        const savedDisplay = JSON.parse(window.localStorage.getItem("ibkr_portfolio_display_v1"));
        assert.equal(savedDisplay.columns.greeks, true);
        assert.equal(savedDisplay.showSources, true);

        // Toggle Net Liq % off via checkbox
        colMenu.dispatchEvent({
          type: "change",
          target: {
            checked: false,
            getAttribute(name) {
              return name === "data-portfolio-col-toggle" ? "net_liq_pct" : null;
            },
          },
        });
        assert.ok(!theadEl.innerHTML.includes('data-col-key="net_liq_pct"'));

        // 5. Click-to-sort header by day_pnl (desc puts NVDA first, asc puts AVGO first)
        theadEl.dispatchEvent({
          type: "click",
          target: {
            closest(sel) {
              return sel === "[data-portfolio-sort]"
                ? { getAttribute: () => "day_pnl" }
                : null;
            },
          },
        });
        assert.equal(state.portfolioSort.col, "day_pnl");
        assert.equal(state.portfolioSort.dir, "desc");
        const idxNvdaDesc = tbodyEl.innerHTML.indexOf('data-portfolio-group-row="NVDA"');
        const idxAvgoDesc = tbodyEl.innerHTML.indexOf('data-portfolio-group-row="AVGO"');
        assert.ok(idxNvdaDesc !== -1 && idxAvgoDesc !== -1 && idxNvdaDesc < idxAvgoDesc);

        theadEl.dispatchEvent({
          type: "click",
          target: {
            closest(sel) {
              return sel === "[data-portfolio-sort]"
                ? { getAttribute: () => "day_pnl" }
                : null;
            },
          },
        });
        assert.equal(state.portfolioSort.dir, "asc");
        const idxNvdaAsc = tbodyEl.innerHTML.indexOf('data-portfolio-group-row="NVDA"');
        const idxAvgoAsc = tbodyEl.innerHTML.indexOf('data-portfolio-group-row="AVGO"');
        assert.ok(idxAvgoAsc < idxNvdaAsc);

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True
