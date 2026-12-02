"""Node.js ES-module tests for Settings Drawer (`settings_store.js`, `settings_drawer.js`)."""

from __future__ import annotations

from typing import Any

from tests.unit._js_dom_harness import run_node_scenario

NODE_PREAMBLE = """
const docNode = new FakeNode("#document");
const htmlEl = new FakeNode("html");
htmlEl.setAttribute("data-theme", "print");
htmlEl.setAttribute("data-workspace-mode", "screener");
htmlEl.setAttribute("data-show-kpi-strip", "false");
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

const gearBtn = makeEl("button", "settings-gear-btn");
const backdrop = makeEl("div", "settings-backdrop");
backdrop.hidden = true;
const drawer = makeEl("aside", "settings-drawer");
drawer.hidden = true;
drawer.inert = true;
const closeBtn = makeEl("button", "settings-close-btn");
drawer.appendChild(closeBtn);

const showKpiCb = makeEl("input", "setting-show-kpi-strip");
showKpiCb.type = "checkbox";
drawer.appendChild(showKpiCb);

const showAllCb = makeEl("input", "setting-show-all-tab");
showAllCb.type = "checkbox";
drawer.appendChild(showAllCb);

for (const pid of ["walls", "iv_smile", "anomalies", "greeks", "corridor", "strategy"]) {
  const cb = new FakeNode("input");
  cb.type = "checkbox";
  cb.setAttribute("data-setting-panel", pid);
  drawer.appendChild(cb);
}

const resetLayoutBtn = makeEl("button", "setting-reset-layout");
const resetAllBtn = makeEl("button", "setting-reset-all");
drawer.appendChild(resetLayoutBtn);
drawer.appendChild(resetAllBtn);

const themePrintBtn = makeEl("button", "setting-theme-print");
themePrintBtn.setAttribute("data-setting-theme", "print");
const themeTermBtn = makeEl("button", "setting-theme-terminal");
themeTermBtn.setAttribute("data-setting-theme", "terminal");
drawer.appendChild(themePrintBtn);
drawer.appendChild(themeTermBtn);

const sRange = makeEl("select", "setting-range-pct");
sRange.innerHTML = "";
const cRange = makeEl("select", "range-pct-select");
cRange.value = "0.2";
const sStep = makeEl("select", "setting-strike-step");
const cStep = makeEl("select", "strike-step-select");
cStep.value = "auto";
const sDte = makeEl("select", "setting-default-dte");
const cDte = makeEl("select", "dte-max-select");
cDte.value = "120";
const sShortDte = makeEl("input", "setting-include-short-dte");
sShortDte.type = "checkbox";
const cShortDte = makeEl("input", "include-short-dte-toggle");
cShortDte.type = "checkbox";
cShortDte.checked = true;

const sStratAuto = makeEl("input", "setting-strategy-auto-populate");
sStratAuto.type = "checkbox";
const cStratAuto = makeEl("input", "strategy-auto-populate");
cStratAuto.type = "checkbox";
cStratAuto.checked = true;

const sCorAuto = makeEl("input", "setting-corridor-auto-reprice");
sCorAuto.type = "checkbox";
const cCorAuto = makeEl("input", "corridor-auto-reprice");
cCorAuto.type = "checkbox";
const sCorWin = makeEl("select", "setting-corridor-window");
const cCorWin = makeEl("select", "corridor-window-select");
cCorWin.value = "10";

const sWallsView = makeEl("select", "setting-walls-view");
const cWallsView = makeEl("select", "walls-view-select");
cWallsView.value = "ladder";
const sWallsAnom = makeEl("input", "setting-walls-show-anomalies");
sWallsAnom.type = "checkbox";
const cWallsAnom = makeEl("input", "walls-show-anomalies");
cWallsAnom.type = "checkbox";
cWallsAnom.checked = true;

const sLedgerSync = makeEl("select", "setting-ledger-sync-mode");
const cLedgerSync = makeEl("select", "ledger-sync-mode");
const sLedgerGain = makeEl("input", "setting-ledger-stock-gain");
sLedgerGain.type = "checkbox";
const cLedgerGain = makeEl("input", "ledger-stock-gain-toggle");
cLedgerGain.type = "checkbox";

const sBtCap = makeEl("input", "setting-bt-capital");
const sBtComm = makeEl("input", "setting-bt-commission");
const sBtBasis = makeEl("select", "setting-bt-price-basis");
const sBtClose = makeEl("select", "setting-bt-close-mode");
const btCap = makeEl("input", "backtest-initial-capital");
btCap.value = "10000";
const btComm = makeEl("input", "backtest-commission");
btComm.value = "0.65";

const sAiLang = makeEl("select", "setting-ai-prompt-lang");
drawer.appendChild(sRange);
drawer.appendChild(sStep);
drawer.appendChild(sDte);
drawer.appendChild(sShortDte);
drawer.appendChild(sStratAuto);
drawer.appendChild(sCorAuto);
drawer.appendChild(sCorWin);
drawer.appendChild(sWallsView);
drawer.appendChild(sWallsAnom);
drawer.appendChild(sLedgerSync);
drawer.appendChild(sLedgerGain);
drawer.appendChild(sBtCap);
drawer.appendChild(sBtComm);
drawer.appendChild(sBtBasis);
drawer.appendChild(sBtClose);
drawer.appendChild(sAiLang);

makeEl("button", "theme-toggle");
const pullSummary = makeEl("span", "pull-scope-summary");
const wsTabs = makeEl("div", "workspace-tabs");
for (const mode of ["screener", "desk", "portfolio", "backtest", "all"]) {
  const b = new FakeNode("button");
  b.className = "workspace-tab";
  b.setAttribute("data-workspace-tab", mode);
  if (mode === "all") b.hidden = true;
  wsTabs.appendChild(b);
}
makeEl("div", "alert-banner").hidden = true;
makeEl("div", "chart-grid");

const chartWalls = makeEl("article", "", "panel-card panel-card--walls");
chartWalls.setAttribute("data-panel-id", "walls");
byId["chart-grid"].appendChild(chartWalls);

const bootstrapScript = new FakeNode("script", "app-bootstrap");
bootstrapScript.textContent = JSON.stringify({
  defaultTicker: "NVDA",
  defaultTheme: "print",
  defaultRangePct: 0.2,
  defaultStrikeStep: null,
  includeShortDteForBacktest: true,
  riskFreeRate: 0.0425,
});

globalThis.window = {
  localStorage: {
    getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem(k, v) { store[k] = String(v); },
    removeItem(k) { delete store[k]; },
  },
  Plotly: { react() {}, purge() {}, Plots: { resize() {} } },
  fetch: async () => ({ ok: true, status: 200, text: async () => "{}" }),
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout() {},
  requestAnimationFrame: (fn) => fn(),
};

globalThis.document = {
  documentElement: htmlEl,
  body: bodyEl,
  activeElement: gearBtn,
  getElementById(id) { return byId[id] || null; },
  querySelector(sel) { return docNode.querySelector(sel); },
  querySelectorAll(sel) { return docNode.querySelectorAll(sel); },
  createElement(tag) { return new FakeNode(tag); },
  addEventListener(type, fn) { docNode.addEventListener(type, fn); },
  removeEventListener(type, fn) { docNode.removeEventListener(type, fn); },
  dispatchEvent(ev) { return docNode.dispatchEvent(ev); },
};
"""


def _run_node(script_body: str) -> dict[str, Any]:
    return run_node_scenario(NODE_PREAMBLE, script_body)


def test_settings_store_defaults_and_legacy_migration() -> None:
    result = _run_node(
        """
        const {
          UI_SETTINGS_KEY,
          UI_THEME_KEY,
          defaultUiSettings,
          loadUiSettings,
        } = await import(modUrl("settings_store.js"));
        const { WORKSPACE_MODE_KEY } = await import(modUrl("state.js"));

        const defs = defaultUiSettings();
        assert.equal(defs.workspaceMode, "screener");
        assert.equal(defs.showKpiStrip, false);
        assert.equal(defs.showAllTab, false);
        assert.equal(defs.aiPromptLanguage, "en");

        // Legacy migration preserves showKpiStrip/showAllTab OFF and clamps legacy "all"
        store[UI_THEME_KEY] = "terminal";
        store[WORKSPACE_MODE_KEY] = "all";
        const migrated = loadUiSettings();
        assert.equal(migrated.theme, "terminal");
        assert.equal(migrated.showKpiStrip, false);
        assert.equal(migrated.showAllTab, false);
        assert.equal(migrated.workspaceMode, "screener");
        assert.ok(store[UI_SETTINGS_KEY]);

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True


def test_settings_drawer_all_five_groups_and_resets() -> None:
    result = _run_node(
        """
        const { state } = await import(modUrl("state.js"));
        const { UI_SETTINGS_KEY, loadUiSettings } = await import(modUrl("settings_store.js"));
        const { initSettingsDrawer, setSettingsDrawerOpen } = await import(
          modUrl("settings_drawer.js")
        );
        const { buildWallsAiPrompt } = await import(modUrl("ai_prompt.js"));

        initSettingsDrawer();

        // Drawer open/close + Escape + inert
        assert.equal(drawer.hidden, true);
        assert.equal(drawer.inert, true);
        setSettingsDrawerOpen(true);
        assert.equal(drawer.hidden, false);
        assert.equal(drawer.inert, false);
        assert.equal(gearBtn.getAttribute("aria-expanded"), "true");
        docNode.dispatchEvent({ type: "keydown", key: "Escape", preventDefault() {} });
        assert.equal(drawer.hidden, true);
        assert.equal(drawer.inert, true);

        // Group 1: Show KPI Strip + Show All Panels Tab
        showKpiCb.checked = true;
        showKpiCb.dispatchEvent({ type: "change" });
        assert.equal(state.showKpiStrip, true);
        assert.equal(htmlEl.getAttribute("data-show-kpi-strip"), "true");

        showAllCb.checked = true;
        showAllCb.dispatchEvent({ type: "change" });
        assert.equal(state.showAllTab, true);
        assert.equal(wsTabs.querySelector('[data-workspace-tab="all"]').hidden, false);

        // Group 2: Appearance
        themeTermBtn.dispatchEvent({ type: "click" });
        assert.equal(htmlEl.getAttribute("data-theme"), "terminal");
        assert.equal(loadUiSettings().theme, "terminal");

        // Group 3: IBKR Pull & View Defaults
        sRange.value = "0.25";
        sRange.dispatchEvent({ type: "change" });
        assert.equal(cRange.value, "0.25");

        // Group 4: Backtest defaults sync
        sBtCap.value = "25000";
        sBtCap.dispatchEvent({ type: "change" });
        assert.equal(btCap.value, "25000");
        assert.equal(loadUiSettings().backtestDefaults.initialCapital, 25000);

        // Group 5: AI Prompt Language (English default vs Polish)
        const sampleChain = {
          meta: {
            underlying: "NVDA",
            underlying_price: 140.0,
            market_date: "2026-12-01",
            snapshot_ts_utc: "2026-12-01T15:00:00Z",
            snapshot_id: "NVDA_20261201_100000",
            market_data_type: 3,
            greeks_source_counts: { BSM: 4 },
          },
          walls: { primary_basis: "OPEN_INTEREST", by_dte: [] },
          anomalies: { anomalies: [] },
          contracts: [],
          profiles: {
            expiries: [
              {
                expiry: "20270115",
                dte: 45,
                atm_iv: 0.42,
                atm_strike: 140,
                strikes: [
                  { strike: 140, call_oi: 500, put_oi: 400, call_volume: 50, put_volume: 40 },
                ],
              },
            ],
          },
        };
        const enPrompt = buildWallsAiPrompt(sampleChain);
        assert.ok(enPrompt.includes("ROLE: You are a practical options market structure analyst"));
        assert.ok(enPrompt.includes("=== SECTION 1: MARKET CONTEXT ==="));

        sAiLang.value = "pl";
        sAiLang.dispatchEvent({ type: "change" });
        assert.equal(state.aiPromptLanguage, "pl");
        const plPrompt = buildWallsAiPrompt(sampleChain);
        assert.ok(plPrompt.includes("ROLA: Jeste"));
        assert.ok(plPrompt.includes("=== SEKCJA 1: KONTEKST OG"));

        // Reset All Defaults restores screener/false/en/print
        resetAllBtn.dispatchEvent({ type: "click" });
        const afterReset = JSON.parse(store[UI_SETTINGS_KEY]);
        assert.equal(afterReset.showKpiStrip, false);
        assert.equal(afterReset.showAllTab, false);
        assert.equal(afterReset.aiPromptLanguage, "en");
        assert.equal(afterReset.workspaceMode, "screener");
        assert.equal(htmlEl.getAttribute("data-theme"), "print");
        assert.equal(htmlEl.getAttribute("data-show-kpi-strip"), "false");

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True
