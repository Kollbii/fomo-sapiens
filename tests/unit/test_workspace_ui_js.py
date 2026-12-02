"""Node.js ES-module tests for Workspace Mode Tabs, Pull Scope Popover, and Sticky Context Bar."""

from __future__ import annotations

from typing import Any

from tests.unit._js_dom_harness import run_node_scenario

NODE_PREAMBLE = """
const scrollCalls = [];
const scrollIntoViewCalls = [];
globalThis.__scrollIntoViewCalls = scrollIntoViewCalls;

const docNode = new FakeNode("#document");
const htmlEl = new FakeNode("html");
htmlEl.setAttribute("data-theme", "print");
const bodyEl = new FakeNode("body");
docNode.appendChild(htmlEl);
docNode.appendChild(bodyEl);

const byId = {};
function makeEl(tag, id, cls = "") {
  const el = new FakeNode(tag, id);
  if (cls) el.className = cls;
  if (id) byId[id] = el;
  bodyEl.appendChild(el);
  return el;
}

const controlBar = makeEl("section", "", "control-bar");
const workspaceTabs = makeEl("div", "workspace-tabs");
controlBar.appendChild(workspaceTabs);
for (const mode of ["screener", "desk", "portfolio", "backtest", "all"]) {
  const b = new FakeNode("button");
  b.className = "workspace-tab";
  b.setAttribute("data-workspace-tab", mode);
  if (mode === "all") b.hidden = true;
  workspaceTabs.appendChild(b);
}

const stickyBar = makeEl("aside", "sticky-context-bar", "sticky-context-bar");
stickyBar.setAttribute("aria-hidden", "true");
stickyBar.inert = true;
const stickyTabs = makeEl("div", "sticky-workspace-tabs");
stickyBar.appendChild(stickyTabs);
for (const mode of ["screener", "desk", "portfolio", "backtest", "all"]) {
  const b = new FakeNode("button");
  b.className = "workspace-tab workspace-tab--compact";
  b.setAttribute("data-workspace-tab", mode);
  stickyTabs.appendChild(b);
}
const stickyTicker = makeEl("strong", "sticky-ticker");
const stickySpot = makeEl("span", "sticky-spot");
const stickyWalls = makeEl("span", "sticky-walls");
const stickySnap = makeEl("span", "sticky-snap");
const stickyRefresh = makeEl("button", "sticky-refresh-btn");
const stickyTop = makeEl("button", "sticky-top-btn");
stickyBar.appendChild(stickyTicker);
stickyBar.appendChild(stickySpot);
stickyBar.appendChild(stickyWalls);
stickyBar.appendChild(stickySnap);
stickyBar.appendChild(stickyRefresh);
stickyBar.appendChild(stickyTop);

const pullPicker = makeEl("div", "pull-scope-picker");
const pullToggle = makeEl("button", "pull-scope-toggle");
const pullSummary = makeEl("span", "pull-scope-summary");
const pullPanel = makeEl("div", "pull-scope-panel");
pullPanel.hidden = true;
pullPicker.appendChild(pullToggle);
pullToggle.appendChild(pullSummary);
pullPicker.appendChild(pullPanel);

const rangeSel = makeEl("select", "range-pct-select");
rangeSel.value = "0.2";
const stepSel = makeEl("select", "strike-step-select");
stepSel.value = "auto";
const dteSel = makeEl("select", "dte-max-select");
dteSel.value = "120";
const shortDteCb = makeEl("input", "include-short-dte-toggle");
shortDteCb.checked = true;

const settingsDrawer = makeEl("aside", "settings-drawer");
for (const pid of ["walls", "iv_smile", "anomalies", "greeks", "corridor", "strategy"]) {
  const cb = new FakeNode("input");
  cb.type = "checkbox";
  cb.setAttribute("data-setting-panel", pid);
  settingsDrawer.appendChild(cb);
}
const allPanels = [
  "walls",
  "iv_smile",
  "anomalies",
  "greeks",
  "corridor",
  "strategy",
  "trade_ledger",
  "backtest",
  "best_option",
];

const chartGrid = makeEl("section", "", "chart-grid");
for (const pid of allPanels) {
  const card = new FakeNode("article");
  card.className = "panel-card";
  card.setAttribute("data-panel-id", pid);
  if (pid === "corridor") {
    card.id = "wall-corridor-card";
    byId[card.id] = card;
  }
  if (pid === "strategy") {
    card.id = "strategy-lab-card";
    byId[card.id] = card;
  }
  chartGrid.appendChild(card);
}

const kpiStrip = makeEl("section", "", "kpi-strip");
const kpiSpot = makeEl("article", "kpi-spot", "kpi-card kpi-card--spot");
const spotVal = new FakeNode("strong");
spotVal.className = "kpi-value";
const spotSub = new FakeNode("span");
spotSub.className = "kpi-sub";
kpiSpot.appendChild(spotVal);
kpiSpot.appendChild(spotSub);
kpiStrip.appendChild(kpiSpot);

const kpiWallsRibbon = makeEl("article", "kpi-walls-ribbon", "kpi-card kpi-card--walls-ribbon");
const kpiCorridorCaption = makeEl("span", "kpi-corridor-caption", "kpi-corridor-caption");
const kpiPutWall = makeEl("div", "kpi-put-wall", "kpi-wall-node kpi-wall-node--put");
kpiPutWall.setAttribute("data-kpi-action", "walls");
const pwVal = new FakeNode("strong");
pwVal.className = "kpi-value";
const pwSub = new FakeNode("span");
pwSub.className = "kpi-sub";
kpiPutWall.appendChild(pwVal);
kpiPutWall.appendChild(pwSub);
const kpiCorridorGauge = makeEl("div", "kpi-corridor-gauge", "kpi-corridor-gauge");
kpiCorridorGauge.setAttribute("data-kpi-action", "walls");
const kpiCorridorPin = makeEl("span", "kpi-corridor-pin", "kpi-corridor-pin");
kpiCorridorGauge.appendChild(kpiCorridorPin);
const kpiCallWall = makeEl("div", "kpi-call-wall", "kpi-wall-node kpi-wall-node--call");
kpiCallWall.setAttribute("data-kpi-action", "walls");
const cwVal = new FakeNode("strong");
cwVal.className = "kpi-value";
const cwSub = new FakeNode("span");
cwSub.className = "kpi-sub";
kpiCallWall.appendChild(cwVal);
kpiCallWall.appendChild(cwSub);
kpiWallsRibbon.appendChild(kpiCorridorCaption);
kpiWallsRibbon.appendChild(kpiPutWall);
kpiWallsRibbon.appendChild(kpiCorridorGauge);
kpiWallsRibbon.appendChild(kpiCallWall);
kpiStrip.appendChild(kpiWallsRibbon);

const kpiAnomalies = makeEl("article", "kpi-anomalies", "kpi-card kpi-card--anomaly");
const anomVal = new FakeNode("strong");
anomVal.className = "kpi-value";
const anomSub = new FakeNode("span");
anomSub.className = "kpi-sub";
const kpiAnomalyTop = makeEl("button", "kpi-anomaly-top", "kpi-anomaly-top");
kpiAnomalyTop.setAttribute("data-kpi-action", "chain-unusual");
kpiAnomalies.appendChild(anomVal);
kpiAnomalies.appendChild(anomSub);
kpiAnomalies.appendChild(kpiAnomalyTop);
kpiStrip.appendChild(kpiAnomalies);

const filterUnusual = makeEl("input", "filter-unusual");
makeEl("table", "chain-table");
makeEl("tbody", "chain-table-body");
makeEl("span", "table-row-count");
makeEl("div", "dte-bucket-tabs");

globalThis.Node = FakeNode;
globalThis.Element = FakeNode;

const outsideBtn = makeEl("button", "outside-el");
const customEvents = [];

let observerCallback = null;
globalThis.window = {
  document: docNode,
  localStorage: {
    getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: (k) => { delete store[k]; },
  },
  IntersectionObserver: function FakeObserver(cb) {
    observerCallback = cb;
    return { observe() {} };
  },
  scrollTo: (opts) => scrollCalls.push(opts),
  addEventListener: () => {},
  requestAnimationFrame: () => {},
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout: () => {},
  getComputedStyle: () => ({ getPropertyValue: () => "#111111" }),
  Plotly: { Plots: { resize() {} }, purge() {}, react() {} },
};

globalThis.document = {
  documentElement: htmlEl,
  body: bodyEl,
  readyState: "complete",
  getElementById: (id) => byId[id] || null,
  querySelector: (sel) => docNode.querySelector(sel),
  querySelectorAll: (sel) => docNode.querySelectorAll(sel),
  createElement: (tag) => new FakeNode(tag),
  addEventListener: (t, fn) => docNode.addEventListener(t, fn),
  dispatchEvent: (ev) => {
    customEvents.push(ev);
    return docNode.dispatchEvent(ev);
  },
};
globalThis.CustomEvent = globalThis.CustomEvent;
"""


def _run_node(script_body: str) -> dict[str, Any]:
    return run_node_scenario(NODE_PREAMBLE, script_body)


def test_workspace_modes_and_sticky_controls() -> None:
    result = _run_node(
        """
        const stateMod = await import(modUrl("state.js"));
        const helpersMod = await import(modUrl("helpers.js"));
        const panelsMod = await import(modUrl("panels.js"));
        const badgesMod = await import(modUrl("badges.js"));
        const workspaceMod = await import(modUrl("workspace.js"));

        const { WORKSPACE_MODE_KEY, dom, state } = stateMod;
        const { syncPullScopeSummary } = helpersMod;
        const {
          normalizeWorkspaceMode,
          isPanelInWorkspace,
          workspaceForPanel,
          isPanelVisible,
          applyPanelVisibility,
          applyWorkspaceMode,
          ensurePanelVisible,
        } = panelsMod;
        const { syncStickyContextBar } = badgesMod;
        const { wireWorkspaceControls } = workspaceMod;

        assert.equal(normalizeWorkspaceMode("PORTFOLIO"), "portfolio");
        assert.equal(normalizeWorkspaceMode("invalid"), "screener");
        assert.equal(isPanelInWorkspace("best_option", "screener"), true);
        assert.equal(isPanelInWorkspace("best_option", "desk"), false);
        assert.equal(isPanelInWorkspace("trade_ledger", "desk"), false);
        assert.equal(workspaceForPanel("best_option"), "screener");
        assert.equal(workspaceForPanel("trade_ledger"), "portfolio");
        assert.equal(workspaceForPanel("backtest"), "backtest");
        assert.equal(workspaceForPanel("strategy"), "desk");

        applyPanelVisibility(state.panelVisibility, { skipRender: true });
        applyWorkspaceMode("screener", { persist: false, skipRender: true });
        assert.equal(htmlEl.getAttribute("data-workspace-mode"), "screener");
        assert.equal(htmlEl.getAttribute("data-show-kpi-strip"), "false");
        assert.equal(isPanelVisible("best_option"), true);
        assert.equal(isPanelVisible("walls"), false);
        assert.equal(workspaceTabs.querySelector('[data-workspace-tab="all"]').hidden, true);

        applyWorkspaceMode("desk", { persist: false, skipRender: true });
        assert.equal(htmlEl.getAttribute("data-workspace-mode"), "desk");
        assert.equal(isPanelVisible("best_option"), false);
        assert.equal(isPanelVisible("walls"), true);
        assert.equal(isPanelVisible("trade_ledger"), false);
        assert.equal(isPanelVisible("iv_smile"), false);
        assert.equal(
          settingsDrawer.querySelector('[data-setting-panel="walls"]').checked,
          true
        );

        customEvents.length = 0;
        applyWorkspaceMode("portfolio", { persist: true, skipRender: true });
        assert.equal(store[WORKSPACE_MODE_KEY], "portfolio");
        assert.equal(htmlEl.getAttribute("data-workspace-mode"), "portfolio");
        assert.equal(isPanelVisible("trade_ledger"), true);
        assert.equal(isPanelVisible("best_option"), false);

        ensurePanelVisible("best_option");
        assert.equal(state.workspaceMode, "screener");
        const visFired = customEvents.some(
          (e) => e.type === "ibkr:panel-visibility" && e.detail.visible === true
        );
        assert.equal(visFired, true);

        ensurePanelVisible("backtest");
        assert.equal(state.workspaceMode, "backtest");
        assert.equal(isPanelVisible("backtest"), true);

        ensurePanelVisible("strategy");
        assert.equal(state.workspaceMode, "desk");
        assert.equal(isPanelVisible("strategy"), true);

        // "all" tab requires state.showAllTab === true
        applyWorkspaceMode("all", { persist: true, skipRender: true });
        assert.equal(state.workspaceMode, "screener");
        state.showAllTab = true;
        applyWorkspaceMode("all", { persist: true, skipRender: true });
        assert.equal(state.workspaceMode, "all");
        assert.equal(workspaceTabs.querySelector('[data-workspace-tab="all"]').hidden, false);
        assert.equal(isPanelVisible("trade_ledger"), true);
        assert.equal(isPanelVisible("backtest"), true);
        assert.equal(isPanelVisible("best_option"), true);

        // Sticky bar telemetry update
        syncStickyContextBar({
          meta: { underlying_price: 149.3, market_date: "2026-11-19", market_data_type: 1 },
          walls: {
            aggregate_primary_call_wall: { strike: 200 },
            aggregate_primary_put_wall: { strike: 100 },
          },
        });
        assert.equal(stickySpot.textContent, "$149.30");
        assert.equal(stickyWalls.textContent, "CW $200 | PW $100");
        assert.equal(stickySnap.textContent, "2026-11-19 \\u2022 T1");

        // Wire workspace controls: Pull-Scope summary + popover open/close/Escape + observer
        wireWorkspaceControls();
        assert.equal(
          pullSummary.textContent,
          "Auto \\u2022 \\u00B120% \\u2022 30\\u2013120d (+0\\u201329d)",
        );

        stepSel.value = "5";
        shortDteCb.checked = false;
        syncPullScopeSummary();
        assert.equal(pullSummary.textContent, "$5 \\u2022 \\u00B120% \\u2022 30\\u2013120d");

        pullToggle.dispatchEvent({ type: "click" });
        assert.equal(pullPanel.hidden, false);
        assert.equal(pullToggle.getAttribute("aria-expanded"), "true");

        docNode.dispatchEvent({ type: "keydown", key: "Escape" });
        assert.equal(pullPanel.hidden, true);
        assert.equal(pullToggle.getAttribute("aria-expanded"), "false");
        assert.equal(pullToggle.focused, true);

        pullToggle.dispatchEvent({ type: "click" });
        assert.equal(pullPanel.hidden, false);
        outsideBtn.dispatchEvent({ type: "click" });
        assert.equal(pullPanel.hidden, true);

        // Sticky context bar appears when control bar scrolls past top
        observerCallback([{ isIntersecting: false, boundingClientRect: { bottom: -10 } }]);
        assert.equal(stickyBar.classList.contains("is-visible"), true);
        assert.equal(stickyBar.getAttribute("aria-hidden"), "false");
        assert.equal(stickyBar.inert, false);

        stickyTop.dispatchEvent({ type: "click" });
        assert.equal(scrollCalls.length, 1);

        observerCallback([{ isIntersecting: true, boundingClientRect: { bottom: 200 } }]);
        assert.equal(stickyBar.classList.contains("is-visible"), false);
        assert.equal(stickyBar.getAttribute("aria-hidden"), "true");
        assert.equal(stickyBar.inert, true);

        // Clicking compact tab switches workspace mode
        const portTab = dom.stickyWorkspaceTabs.querySelector('[data-workspace-tab="portfolio"]');
        portTab.dispatchEvent({ type: "click" });
        assert.equal(state.workspaceMode, "portfolio");

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True


def test_helpers_json_prefs_and_formatters() -> None:
    result = _run_node(
        """
        const {
          PRESET_STRATEGY_LABELS,
          formatExpiryIso,
          formatStrategyShortLabel,
          formatStrikeShort,
          readJsonPref,
          removePref,
          writeJsonPref,
        } = await import(modUrl("helpers.js"));

        assert.equal(readJsonPref("missing_key", "fallback"), "fallback");
        writeJsonPref("test_json_pref_v1", { a: 1, b: ["x"] });
        assert.deepEqual(readJsonPref("test_json_pref_v1", null), { a: 1, b: ["x"] });

        store["corrupt_json_pref"] = "{not-json";
        assert.deepEqual(readJsonPref("corrupt_json_pref", { ok: false }), { ok: false });

        removePref("test_json_pref_v1");
        assert.equal(readJsonPref("test_json_pref_v1", null), null);

        // Graceful fallback when localStorage throws
        const origStorage = globalThis.window.localStorage;
        globalThis.window.localStorage = {
          getItem() { throw new Error("blocked"); },
          setItem() { throw new Error("quota"); },
          removeItem() { throw new Error("blocked"); },
        };
        assert.equal(readJsonPref("any", "safe"), "safe");
        writeJsonPref("any", { x: 1 });
        removePref("any");
        globalThis.window.localStorage = origStorage;

        // Strike & expiry formatters
        assert.equal(formatStrikeShort(120), "$120");
        assert.equal(formatStrikeShort(120.5), "$120.50");
        assert.equal(formatStrikeShort(null), "\\u2014");
        assert.equal(formatStrikeShort(null, ""), "");
        assert.equal(formatExpiryIso("20261218"), "2026-12-18");
        assert.equal(formatExpiryIso("2026-12-18"), "2026-12-18");

        // Strategy label formatting & preset validation exclusion
        assert.equal(formatStrategyShortLabel("BULL_PUT_SPREAD"), "Bull Put");
        assert.equal(formatStrategyShortLabel("CUSTOM"), "Custom");
        assert.equal(formatStrategyShortLabel(null), "\\u2014");
        assert.equal(formatStrategyShortLabel("NEW_KIND"), "NEW KIND");
        assert.equal(Object.prototype.hasOwnProperty.call(PRESET_STRATEGY_LABELS, "CUSTOM"), false);

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True


def test_row4_market_ribbon_formatting_and_guided_flow_actions() -> None:
    result = _run_node(
        """
        const stateMod = await import(modUrl("state.js"));
        const badgesMod = await import(modUrl("badges.js"));
        const panelsMod = await import(modUrl("panels.js"));
        const eventsMod = await import(modUrl("events.js"));

        const { state, dom } = stateMod;
        const {
          computeCorridorSpotPct,
          formatKpiContractScope,
          formatTopAnomalySummary,
          formatWallBasisShort,
          renderKpis,
        } = badgesMod;
        const { applyPanelVisibility, applyWorkspaceMode, isPanelVisible } = panelsMod;
        const { bindEvents, handleKpiRibbonAction } = eventsMod;

        // 1. Pure helpers
        assert.equal(formatWallBasisShort("OPEN_INTEREST"), "OI");
        assert.equal(formatWallBasisShort("VOLUME"), "Vol");

        assert.equal(
          formatKpiContractScope(
            { snapshot_id: "s1", market_date: "2026-11-20", contract_count: 160 },
            [{ snapshot_id: "s1", market_date: "2026-11-20", contract_count: 440 }],
          ),
          "160/440c",
        );
        assert.equal(
          formatKpiContractScope(
            { snapshot_id: "s2", market_date: "2026-11-20", contract_count: 440 },
            [{ snapshot_id: "s2", market_date: "2026-11-20", contract_count: 440 }],
          ),
          "440c",
        );

        const pos = computeCorridorSpotPct(137.79, 100, 200);
        assert.equal(pos.valid, true);
        assert.equal(pos.pinPct, 37.8);
        assert.equal(computeCorridorSpotPct(90, 100, 200).pinPct, 4);
        assert.equal(computeCorridorSpotPct(250, 100, 200).pinPct, 96);
        assert.equal(computeCorridorSpotPct(100, 200, 100).valid, false);

        assert.equal(
          formatTopAnomalySummary({
            total_flagged: 26,
            anomalies: [
              { strike: 150, right: "C", dte: 28, vol_oi_ratio: 2.8, volume_zscore: 4.1 },
            ],
          }),
          "Top: $150C (28d) \\u2022 2.8\\u00D7 Vol/OI",
        );
        assert.equal(
          formatTopAnomalySummary({ total_flagged: 0, anomalies: [] }),
          "0 flagged contracts",
        );

        // 2. renderKpis populates compact corridor ribbon with human labels
        state.snapshots = [
          { snapshot_id: "snap1", market_date: "2026-11-20", contract_count: 440 },
        ];
        const sample = {
          meta: {
            snapshot_id: "snap1",
            underlying: "NVDA",
            underlying_price: 137.79,
            market_date: "2026-11-20",
            contract_count: 160,
            range_pct: 0.5,
            strike_step: 5,
            source: "CACHE",
          },
          walls: {
            primary_basis: "OPEN_INTEREST",
            total_call_oi: 1730000,
            total_put_oi: 1000000,
            aggregate_primary_put_wall: {
              strike: 100,
              distance_from_spot_pct: -27.4,
              metric_value: 241696,
            },
            aggregate_primary_call_wall: {
              strike: 200,
              distance_from_spot_pct: 45.1,
              metric_value: 417950,
            },
          },
          anomalies: {
            total_flagged: 26,
            vol_gt_oi_count: 18,
            high_zscore_count: 9,
            anomalies: [
              { strike: 150, right: "C", dte: 28, vol_oi_ratio: 2.8, volume_zscore: 4.1 },
            ],
          },
        };
        renderKpis(sample);

        assert.equal(dom.kpiSpot.querySelector(".kpi-value").textContent, "$137.79");
        assert.ok(dom.kpiSpot.querySelector(".kpi-sub").textContent.includes("160/440c"));
        assert.equal(dom.kpiPutWall.querySelector(".kpi-value").textContent, "$100");
        assert.ok(dom.kpiPutWall.querySelector(".kpi-sub").textContent.includes("OI 241,696"));
        assert.ok(!dom.kpiPutWall.querySelector(".kpi-sub").textContent.includes("OPEN_INTEREST"));
        assert.equal(dom.kpiCallWall.querySelector(".kpi-value").textContent, "$200");
        assert.ok(dom.kpiCallWall.querySelector(".kpi-sub").textContent.includes("OI 417,950"));
        assert.equal(dom.kpiCorridorPin.style.left, "37.8%");
        assert.equal(
          dom.kpiCorridorCaption.textContent,
          "Spot 38% of range \\u2022 C/P OI 1.73\\u00D7",
        );
        assert.equal(dom.kpiAnomalies.querySelector(".kpi-value").textContent, "26");
        assert.equal(dom.kpiAnomalyTop.textContent, "Top: $150C (28d) \\u2022 2.8\\u00D7 Vol/OI");

        // 3. Guided flow actions reveal hidden panels, filter unusual chain rows, and scroll
        applyWorkspaceMode("desk", { persist: false, skipRender: true });
        applyPanelVisibility(
          { ...state.panelVisibility, walls: false, anomalies: false, corridor: false },
          { skipRender: true },
        );
        bindEvents();

        scrollIntoViewCalls.length = 0;
        stickyBar.getBoundingClientRect = () => ({
          left: 0,
          top: 0,
          right: 1000,
          bottom: 46,
          width: 1000,
          height: 46,
        });
        const wallsBtn = new FakeNode("button");
        wallsBtn.setAttribute("data-kpi-action", "walls");
        kpiWallsRibbon.appendChild(wallsBtn);
        wallsBtn.dispatchEvent({ type: "click" });
        assert.equal(isPanelVisible("walls"), true);
        assert.ok(scrollIntoViewCalls.includes("walls"));
        const wallsCardEl = document.querySelector('.panel-card[data-panel-id="walls"]');
        assert.equal(wallsCardEl.style.scrollMarginTop, "58px");

        handleKpiRibbonAction("corridor");
        assert.equal(isPanelVisible("corridor"), true);
        assert.ok(scrollIntoViewCalls.includes("wall-corridor-card"));
        assert.equal(document.getElementById("wall-corridor-card").style.scrollMarginTop, "58px");

        handleKpiRibbonAction("anomalies");
        assert.equal(isPanelVisible("anomalies"), true);
        assert.ok(scrollIntoViewCalls.includes("anomalies"));

        assert.equal(dom.filterUnusual.checked, false);
        handleKpiRibbonAction("chain-unusual");
        assert.equal(dom.filterUnusual.checked, true);
        assert.ok(scrollIntoViewCalls.includes("chain-table"));
        assert.equal(document.getElementById("chain-table").style.scrollMarginTop, "58px");

        // Keyboard Enter on role="button" wall node triggers action
        scrollIntoViewCalls.length = 0;
        dom.kpiPutWall.dispatchEvent({ type: "keydown", key: "Enter" });
        assert.ok(scrollIntoViewCalls.includes("walls"));

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True


def test_network_404_capabilities_reset_chain_seq_and_grid_layout_reset() -> None:
    result = _run_node(
        """
        window.fetch = (url, init) => nextFetchImpl(url, init);
        const alertBanner = makeEl("div", "alert-banner");
        alertBanner.hidden = true;
        makeEl("select", "snapshot-select");

        // Add .chart-canvas children (including a card with 2 canvases) and .panel-title to cards
        const resizeCalls = [];
        window.requestAnimationFrame = (cb) => {
          cb(16);
          return 1;
        };
        window.cancelAnimationFrame = () => {};
        window.Plotly.Plots.resize = (el) => {
          resizeCalls.push(el.id);
        };
        const wallsCard = chartGrid.querySelector('.panel-card[data-panel-id="walls"]');
        wallsCard.id = "walls-card";
        byId["walls-card"] = wallsCard;
        wallsCard.classList.add("panel-card--span-6");
        const wallsTitle = new FakeNode("h2");
        wallsTitle.className = "panel-title";
        wallsCard.appendChild(wallsTitle);
        const canvasA = new FakeNode("div", "chart-walls-a");
        canvasA.className = "chart-canvas";
        canvasA.data = [{ x: [1], y: [2] }];
        const canvasB = new FakeNode("div", "chart-walls-b");
        canvasB.className = "chart-canvas";
        canvasB.data = [{ x: [1], y: [2] }];
        wallsCard.appendChild(canvasA);
        wallsCard.appendChild(canvasB);

        const { state, dom } = await import(modUrl("state.js"));
        const { GRID_LAYOUT_KEY } = await import(modUrl("settings_store.js"));
        const net = await import(modUrl("network.js"));
        const grid = await import(modUrl("grid_layout.js"));

        // 1. Grid layout: init, cycle span to 8/12, resetAllGridLayouts clears savedLayout
        //    and restores "6/12", resizing ALL .chart-canvas children on the card.
        grid.initChartResizeHandling();
        const spanBtn = wallsCard.querySelector(".panel-span-btn");
        assert.ok(spanBtn);
        assert.equal(spanBtn.textContent, "6/12");

        spanBtn.dispatchEvent({ type: "click" });
        assert.equal(spanBtn.textContent, "8/12");
        assert.ok(JSON.parse(store[GRID_LAYOUT_KEY])["walls-card"]);

        resizeCalls.length = 0;
        grid.resetAllGridLayouts();
        assert.equal(store[GRID_LAYOUT_KEY], undefined);
        assert.equal(spanBtn.textContent, "6/12");
        assert.ok(resizeCalls.includes("chart-walls-a"));
        assert.ok(resizeCalls.includes("chart-walls-b"));

        // Re-clicking spanBtn starts cleanly from 6/12 -> 8/12 (closure savedLayout was cleared)
        spanBtn.dispatchEvent({ type: "click" });
        const persisted = JSON.parse(store[GRID_LAYOUT_KEY]);
        assert.equal(persisted["walls-card"].span, 8);
        assert.equal(Object.keys(persisted).length, 1);

        // 2. network.js HTTP 404 calls resetControlCapabilities without throwing
        for (const v of ["0.1", "0.2"]) {
          const o = new FakeNode("option");
          o.value = v;
          o.textContent = v;
          rangeSel.appendChild(o);
        }
        rangeSel.options[0].disabled = true;
        rangeSel.options[0].textContent = "0.1 (N/A)";
        nextFetchImpl = async (url) => {
          const u = String(url);
          if (u.startsWith("/api/snapshots/")) {
            return {
              ok: true,
              status: 200,
              text: async () => JSON.stringify({ snapshots: [] }),
            };
          }
          if (u.startsWith("/api/chain/")) {
            return {
              ok: false,
              status: 404,
              text: async () => JSON.stringify({ detail: "Not found" }),
            };
          }
          if (u.startsWith("/api/status")) {
            return {
              ok: true,
              status: 200,
              text: async () => JSON.stringify({ connected: false }),
            };
          }
          return { ok: true, status: 200, text: async () => JSON.stringify({ entries: [] }) };
        };
        await net.loadChain("AAPL", "");
        assert.equal(state.chainData, null);
        assert.equal(rangeSel.options[0].disabled, false);
        assert.ok(alertBanner.innerHTML.includes("No cached snapshot exists for AAPL"));

        // 3. Stale chainLoadSeq drops slow first response
        let resolveSlowChain;
        nextFetchImpl = async (url) => {
          const u = String(url);
          if (u.startsWith("/api/snapshots/")) {
            return {
              ok: true,
              status: 200,
              text: async () => JSON.stringify({ snapshots: [] }),
            };
          }
          if (u.startsWith("/api/chain/NVDA")) {
            return await new Promise((res) => {
              resolveSlowChain = () =>
                res({
                  ok: true,
                  status: 200,
                  text: async () => JSON.stringify({
                    meta: {
                      underlying: "NVDA",
                      snapshot_id: "slow-nvda",
                      underlying_price: 150,
                      notices: [],
                    },
                    contracts: [],
                    walls: {},
                  }),
                });
            });
          }
          if (u.startsWith("/api/chain/MSFT")) {
            return {
              ok: true,
              status: 200,
              text: async () => JSON.stringify({
                meta: {
                  underlying: "MSFT",
                  snapshot_id: "fast-msft",
                  underlying_price: 400,
                  notices: [],
                },
                contracts: [],
                walls: {},
              }),
            };
          }
          return {
            ok: true,
            status: 200,
            text: async () => JSON.stringify({ entries: [], trades: [] }),
          };
        };

        const pSlow = net.loadChain("NVDA", "");
        await new Promise((r) => setTimeout(r, 10));
        const pFast = net.loadChain("MSFT", "");
        await pFast;
        assert.equal(state.ticker, "MSFT");
        assert.equal(state.chainData.meta.snapshot_id, "fast-msft");
        resolveSlowChain();
        await pSlow;
        // Slow NVDA response must NOT overwrite active MSFT chainData
        assert.equal(state.ticker, "MSFT");
        assert.equal(state.chainData.meta.snapshot_id, "fast-msft");

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True
