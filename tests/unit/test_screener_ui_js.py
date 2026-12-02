"""Node.js ES-module tests for Best Option Screener UI, presets, SSE & Lab handoff."""

from __future__ import annotations

from typing import Any

from tests.unit._js_dom_harness import run_node_scenario

NODE_PREAMBLE = """
function camelToDataAttr(prop) {
  return "data-" + String(prop).replace(/[A-Z]/g, (m) => "-" + m.toLowerCase());
}

const origSetAttr = FakeNode.prototype.setAttribute;
FakeNode.prototype.setAttribute = function (name, val) {
  origSetAttr.call(this, name, val);
  if (String(name).startsWith("data-")) {
    const camel = String(name)
      .slice(5)
      .replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
    if (!this._rawDataset) this._rawDataset = {};
    this._rawDataset[camel] = String(val);
  }
};

Object.defineProperty(FakeNode.prototype, "dataset", {
  get() {
    if (!this._datasetProxy) {
      if (!this._rawDataset) this._rawDataset = {};
      const node = this;
      this._datasetProxy = new Proxy(node._rawDataset, {
        set(target, prop, value) {
          target[prop] = String(value);
          node.attributes[camelToDataAttr(prop)] = String(value);
          return true;
        },
        get(target, prop) {
          if (Object.prototype.hasOwnProperty.call(target, prop)) return target[prop];
          const attr = camelToDataAttr(prop);
          return Object.prototype.hasOwnProperty.call(node.attributes, attr)
            ? node.attributes[attr]
            : undefined;
        },
      });
    }
    return this._datasetProxy;
  },
  set(v) {
    this._rawDataset = v && typeof v === "object" ? { ...v } : {};
    this._datasetProxy = null;
  },
  configurable: true,
});

Object.defineProperty(FakeNode.prototype, "textContent", {
  get() {
    if (this._textContent !== undefined && this._textContent !== "") return this._textContent;
    if (this.children && this.children.length) {
      return this.children.map((c) => c.textContent || "").join("");
    }
    return this._textContent || "";
  },
  set(val) {
    this._textContent = String(val ?? "");
    if (this._textContent === "") {
      for (const ch of this.children) ch.parentNode = null;
      this.children = [];
      this.options = [];
    }
  },
  configurable: true,
});

FakeNode.prototype.replaceChildren = function (...nodes) {
  for (const ch of this.children) ch.parentNode = null;
  this.children = [];
  for (const n of nodes) this.appendChild(n);
};

FakeNode.prototype.replaceWith = function (...nodes) {
  if (!this.parentNode) return;
  const parent = this.parentNode;
  const idx = parent.children.indexOf(this);
  if (idx === -1) return;
  this.parentNode = null;
  const clean = nodes.filter(Boolean);
  for (const n of clean) n.parentNode = parent;
  parent.children.splice(idx, 1, ...clean);
};

FakeNode.prototype.after = function (...nodes) {
  if (!this.parentNode) return;
  const parent = this.parentNode;
  const idx = parent.children.indexOf(this);
  if (idx === -1) return;
  const clean = nodes.filter(Boolean);
  for (const n of clean) n.parentNode = parent;
  parent.children.splice(idx + 1, 0, ...clean);
};

FakeNode.prototype.matches = function (sel) {
  return this.closest(sel) === this;
};

const eventSources = [];
class FakeEventSource {
  constructor(url) {
    this.url = String(url);
    this.closed = false;
    this.handlers = {};
    this.onerror = null;
    eventSources.push(this);
  }
  addEventListener(type, fn) {
    if (!this.handlers[type]) this.handlers[type] = [];
    this.handlers[type].push(fn);
  }
  emit(type, payload) {
    const ev = typeof payload === "string" ? { data: payload } : payload || {};
    for (const fn of this.handlers[type] || []) {
      fn.call(this, ev);
    }
  }
  close() {
    this.closed = true;
  }
}

const docNode = new FakeNode("#document");
const htmlEl = new FakeNode("html");
htmlEl.setAttribute("data-theme", "print");
htmlEl.setAttribute("data-workspace-mode", "screener");
const bodyEl = new FakeNode("body");
docNode.appendChild(htmlEl);
docNode.appendChild(bodyEl);

const byId = {};
function makeEl(tag, id, cls = "", parent = bodyEl) {
  const el = new FakeNode(tag, id);
  if (cls) el.className = cls;
  if (id) byId[id] = el;
  parent.appendChild(el);
  return el;
}

const scrollCalls = [];
globalThis.__scrollIntoViewCalls = scrollCalls;

const chartGrid = makeEl("section", "", "chart-grid");
const card = makeEl("article", "best-option-card", "panel-card panel-card--span-12", chartGrid);
card.setAttribute("data-panel-id", "best_option");

const stratCard = makeEl("article", "strategy-lab-card", "panel-card", chartGrid);
stratCard.setAttribute("data-panel-id", "strategy");

const extraPanels = [
  "walls",
  "iv_smile",
  "anomalies",
  "greeks",
  "corridor",
  "trade_ledger",
  "backtest",
];
for (const pid of extraPanels) {
  const c = makeEl("article", "", "panel-card", chartGrid);
  c.setAttribute("data-panel-id", pid);
}

const presetKeys = [
  "all",
  "high_prob_credit",
  "csp",
  "covered_calls",
  "tight_spreads",
  "high_theta",
];
for (const preset of presetKeys) {
  const b = makeEl("button", "", "pill-btn screener-preset-btn", card);
  b.setAttribute("data-screener-preset", preset);
}
for (const bias of ["all", "credit", "debit", "bullish", "bearish", "neutral"]) {
  const b = makeEl("button", "", "pill-btn screener-bias-btn", card);
  b.setAttribute("data-screener-bias", bias);
}

const form = makeEl("form", "screener-form", "", card);
function makeSelect(id, opts, def) {
  const sel = makeEl("select", id, "select-control", form);
  for (const val of opts) {
    const o = new FakeNode("option");
    o.value = val;
    o.textContent = val;
    if (val === def) o.selected = true;
    sel.appendChild(o);
  }
  sel.value = def;
  return sel;
}
makeSelect("screener-mode", ["best", "selected", "all"], "best");
makeSelect("screener-strategy", [
  "BULL_PUT_SPREAD",
  "BEAR_CALL_SPREAD",
  "BULL_CALL_SPREAD",
  "BEAR_PUT_SPREAD",
  "DIAGONAL_SPREAD",
  "IRON_CONDOR",
  "SHORT_PUT",
  "COVERED_CALL",
], "BULL_PUT_SPREAD");
makeSelect("screener-dte", ["60", "90", "120", "0:29", "0:120"], "120");
makeSelect(
  "screener-rank-by",
  ["desk_score", "annualized_ror", "ev_risk", "ror", "pop", "theta_risk"],
  "desk_score",
);

makeEl("button", "screener-filters-toggle", "btn btn-xs", form);
makeEl("span", "screener-filters-badge", "screener-filter-badge", form).hidden = true;
makeEl("div", "screener-advanced-filters", "screener-pro-tray", form).hidden = true;

for (const numId of [
  "screener-min-credit",
  "screener-min-ror",
  "screener-min-pop",
  "screener-max-width",
  "screener-max-risk",
  "screener-delta-min",
  "screener-delta-max",
  "screener-min-cr-width",
  "screener-min-ann-ror",
  "screener-max-slippage",
  "screener-min-oi",
  "screener-min-vol",
]) {
  makeEl("input", numId, "input-control", form).value = "";
}
makeEl("input", "screener-pos-natural", "", form).checked = false;
makeEl("input", "screener-outside-1sigma", "", form).checked = false;
makeEl("button", "screener-recalc-btn", "btn btn-primary", form);
makeEl("input", "screener-live", "", form).checked = false;
const showStatus = makeEl("input", "screener-show-status", "", form);
showStatus.checked = true;
makeEl("button", "screener-reset-filters", "btn btn-xs", form);
makeEl("button", "screener-columns-btn", "btn btn-xs", form);
makeEl("div", "screener-columns-menu", "screener-columns-menu", form).hidden = true;
makeEl("div", "screener-status", "screener-status", card);
makeEl("ul", "screener-notices", "screener-notices", card).hidden = true;
makeEl("tr", "screener-head-row", "", card);
makeEl("tr", "screener-filter-row", "", card);
makeEl("tbody", "screener-body", "", card);
makeEl("div", "screener-empty", "screener-empty", card).hidden = true;
makeEl("span", "screener-live-badge", "badge badge--muted", card).hidden = true;
makeEl("span", "screener-md-label", "badge badge--delayed", card).hidden = true;

// Shared dashboard elements needed by loadChain / Strategy Lab / Corridor handoff
makeEl("div", "alert-banner").hidden = true;
makeSelect("dte-max-select", ["60", "90", "120", "0:29", "0:120"], "120");
makeSelect("range-pct-select", ["0.1", "0.2"], "0.2");
makeSelect("strike-step-select", ["auto", "5"], "auto");
makeEl("select", "snapshot-select");
makeEl("select", "walls-dte-select");
makeEl("select", "strategy-expiry-select");
makeEl("select", "corridor-expiry-select");
makeEl("select", "corridor-window-select").value = "10";
makeEl("tbody", "corridor-tbody");
makeEl("div", "chart-corridor-ladder");
makeEl("tbody", "strategy-legs-tbody");
makeEl("div", "strategy-preset-pills");
makeEl("input", "strategy-qty-input").value = "1";
makeEl("input", "strategy-days-slider").value = "0";
makeEl("span", "strategy-days-readout");
makeEl("input", "strategy-iv-slider").value = "0";
makeEl("span", "strategy-iv-readout");
makeEl("input", "strategy-auto-populate").checked = false;
makeEl("div", "chart-strategy-payoff");
makeEl("div", "strategy-basis-badge");
makeEl("div", "strategy-kpi-price");
makeEl("div", "strategy-kpi-price-sub");
makeEl("div", "strategy-kpi-slip");
makeEl("div", "strategy-kpi-slip-sub");
makeEl("div", "strategy-kpi-risk");
makeEl("div", "strategy-kpi-risk-sub");
makeEl("div", "strategy-kpi-pop");
makeEl("div", "strategy-kpi-pop-sub");
makeEl("div", "strategy-kpi-greeks");
makeEl("div", "strategy-kpi-greeks-sub");
makeEl("div", "strategy-rationale");
makeEl("button", "strategy-autobuild-btn");
makeEl("button", "strategy-evaluate-btn");
makeEl("button", "strategy-add-leg-btn");
makeEl("tbody", "chain-table-body");
makeEl("span", "table-row-count");

const customEvents = [];

globalThis.window = {
  document: docNode,
  location: { reload() {} },
  localStorage: {
    getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: (k) => { delete store[k]; },
  },
  getComputedStyle: () => ({ getPropertyValue: () => "#111111" }),
  fetch: (url, init) => nextFetchImpl(url, init),
  EventSource: FakeEventSource,
  Plotly: { react() {}, purge() {}, Plots: { resize() {} } },
  addEventListener: (t, fn) => docNode.addEventListener(t, fn),
  requestAnimationFrame: (cb) => { cb(16); return 1; },
  cancelAnimationFrame: () => {},
  setTimeout,
  clearTimeout,
};

globalThis.document = {
  documentElement: htmlEl,
  body: bodyEl,
  getElementById: (id) => byId[id] || null,
  querySelector: (sel) => docNode.querySelector(sel),
  querySelectorAll: (sel) => docNode.querySelectorAll(sel),
  createElement: (tag) => new FakeNode(tag),
  createTextNode: (txt) => {
    const t = new FakeNode("#text");
    t.textContent = String(txt ?? "");
    return t;
  },
  addEventListener: (t, fn) => docNode.addEventListener(t, fn),
  removeEventListener: (t, fn) => docNode.removeEventListener(t, fn),
  dispatchEvent: (ev) => {
    customEvents.push(ev);
    return docNode.dispatchEvent(ev);
  },
};
"""


def _run_node(script_body: str) -> dict[str, Any]:
    return run_node_scenario(NODE_PREAMBLE, script_body, skip_if_missing_node=False)


def test_screener_presets_normalization_and_filter_serialization() -> None:
    result = _run_node(
        """
        const { SCREENER_PREFS_KEY } = await import(modUrl("state.js"));
        const presets = await import(modUrl("screener_presets.js"));
        const panels = await import(modUrl("panels.js"));
        const screener = await import(modUrl("screener.js"));

        // 1. Corrupt/out-of-range stored prefs normalize to safe defaults
        store[SCREENER_PREFS_KEY] = JSON.stringify({
          mode: "INVALID_MODE",
          strategy: "BOGUS_STRAT",
          dte: "abc",
          rankBy: "not_a_rank",
          bias: "weird",
          minCredit: "not_num",
          minPop: "65",
          sort: { key: "missing_col", dir: "sideways" },
          filters: { ticker: { q: "nvda" }, score: { min: "50", bogus: "1" } },
        });

        const runPayloads = [];
        nextFetchImpl = async (url, init) => {
          const u = String(url);
          fetchCalls.push({ url: u, init: init || {} });
          if (u === "/api/screener/run") {
            const body = JSON.parse(String(init.body || "{}"));
            runPayloads.push(body);
            return {
              ok: true,
              status: 200,
              text: async () => JSON.stringify({
                generated_at_utc: "2026-12-02T16:00:00Z",
                tickers: ["NVDA"],
                counts: { ok: 1, filtered: 0, not_buildable: 0, no_data: 0 },
                notices: [],
                rows: [
                  {
                    row_id: "NVDA:BULL_PUT_SPREAD:2027-01-15",
                    ticker: "NVDA",
                    status: "ok",
                    strategy_kind: "BULL_PUT_SPREAD",
                    short_expiry: "2027-01-15",
                    short_dte: 44,
                    legs_label: "-140P/+135P",
                    snapshot_id: "snap-nvda-1",
                    snapshot_ts_utc: "2026-12-02T15:30:00Z",
                    is_today_et: true,
                    underlying_price: 150,
                    min_leg_open_interest: 1200,
                    min_leg_volume: 200,
                    desk_score: {
                      total: 82.4,
                      ev_score: 80,
                      yield_score: 78,
                      pop_score: 85,
                      liquidity_score: 90,
                      cushion_score: 79,
                    },
                    pricing: {
                      is_credit: true,
                      mid_cash_total: 125,
                      net_mid_per_share: 1.25,
                      natural_cash_total: 115,
                      net_natural_per_share: 1.15,
                      slippage_dollars: 10,
                      slippage_pct: 8.0,
                    },
                    risk: {
                      max_profit: 125,
                      max_loss: 375,
                      max_loss_unbounded: false,
                      return_on_risk_pct: 33.3,
                      annualized_ror_pct: 276.5,
                      natural_ror_pct: 30.6,
                      prob_of_profit_pct: 72.5,
                      expected_return_on_risk_pct: 9.2,
                      nearest_breakeven_distance_pct: 7.5,
                      theta_to_risk_pct: 0.45,
                      breakevens: [138.75],
                      spread_width_dollars: 5,
                      credit_to_width_pct: 25,
                    },
                    legs: [
                      {
                        side: "SELL", right: "P", strike: 140, expiry: "2027-01-15",
                        dte: 44, qty: 1, bid: 2.1, ask: 2.2, mid: 2.15,
                        iv: 0.4, delta: -0.28, open_interest: 1500,
                      },
                      {
                        side: "BUY", right: "P", strike: 135, expiry: "2027-01-15",
                        dte: 44, qty: 1, bid: 0.85, ask: 0.95, mid: 0.90,
                        iv: 0.41, delta: -0.18, open_interest: 1200,
                      },
                    ],
                  },
                ],
              }),
            };
          }
          return { ok: true, status: 200, text: async () => "{}" };
        };

        panels.applyWorkspaceMode("screener", { persist: false, skipRender: true });
        screener.initScreener();
        await new Promise((r) => setTimeout(r, 20));

        assert.equal(byId["screener-mode"].value, "best");
        assert.equal(byId["screener-strategy"].value, "BULL_PUT_SPREAD");
        assert.equal(byId["screener-dte"].value, "120");
        assert.equal(byId["screener-rank-by"].value, "desk_score");
        assert.equal(byId["screener-min-credit"].value, "");
        assert.equal(byId["screener-min-pop"].value, "65");
        assert.equal(runPayloads.length, 1);
        assert.equal(runPayloads[0].min_pop_pct, 65);
        assert.equal(runPayloads[0].min_net_credit_dollars, undefined);

        // 2. Preset helper assertions + clicking csp preset serializes all fields
        assert.equal(presets.RANK_TO_COLUMN.annualized_ror, "ann_ror");
        assert.equal(
          presets.matchesBiasFilter({ status: "ok", strategy_kind: "BEAR_CALL_SPREAD" }, "credit"),
          true,
        );
        assert.equal(
          presets.matchesBiasFilter(
            { status: "ok", strategy_kind: "BEAR_CALL_SPREAD" },
            "bullish",
          ),
          false,
        );

        const cspBtn = card.querySelector('.screener-preset-btn[data-screener-preset="csp"]');
        cspBtn.dispatchEvent({ type: "click" });
        await new Promise((r) => setTimeout(r, 20));
        assert.equal(runPayloads.length, 2);
        const cspBody = runPayloads[1];
        assert.equal(cspBody.mode, "selected");
        assert.equal(cspBody.strategy_kind, "SHORT_PUT");
        assert.equal(cspBody.dte_min, 30);
        assert.equal(cspBody.dte_max, 60);
        assert.equal(cspBody.rank_by, "annualized_ror");
        assert.equal(cspBody.short_delta_min, 0.15);
        assert.equal(cspBody.short_delta_max, 0.35);
        assert.equal(cspBody.min_annualized_ror_pct, 18);
        assert.equal(cspBody.require_positive_natural, true);

        // 3. Invalid delta range (min > max) blocks POST and shows warn banner
        byId["screener-delta-min"].value = "0.50";
        byId["screener-delta-max"].value = "0.20";
        byId["screener-delta-min"].dispatchEvent({ type: "change" });
        byId["screener-delta-max"].dispatchEvent({ type: "change" });
        byId["screener-form"].dispatchEvent({ type: "submit" });
        await new Promise((r) => setTimeout(r, 20));
        assert.equal(runPayloads.length, 2);
        assert.ok(byId["alert-banner"].innerHTML.includes("Short |Δ| min"));

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True


def test_screener_sse_wrapper_teardown_reallocate_retry_and_lab_handoff() -> None:
    result = _run_node(
        """
        const { SCREENER_PREFS_KEY, state } = await import(modUrl("state.js"));
        const panels = await import(modUrl("panels.js"));
        const screener = await import(modUrl("screener.js"));

        store[SCREENER_PREFS_KEY] = JSON.stringify({ live: false });

        const sampleRow = {
          row_id: "NVDA:BULL_PUT_SPREAD:2027-01-15",
          ticker: "NVDA",
          status: "ok",
          strategy_kind: "BULL_PUT_SPREAD",
          short_expiry: "2027-01-15",
          short_dte: 44,
          legs_label: "-140P/+135P",
          snapshot_id: "snap-nvda-1",
          snapshot_ts_utc: "2026-12-02T15:30:00Z",
          is_today_et: true,
          underlying_price: 150,
          min_leg_open_interest: 1200,
          desk_score: {
            total: 80, ev_score: 80, yield_score: 80,
            pop_score: 80, liquidity_score: 80, cushion_score: 80,
          },
          pricing: {
            is_credit: true, mid_cash_total: 125, net_mid_per_share: 1.25,
            natural_cash_total: 115, net_natural_per_share: 1.15,
            slippage_dollars: 10, slippage_pct: 8.0,
          },
          risk: {
            max_profit: 125, max_loss: 375, max_loss_unbounded: false,
            return_on_risk_pct: 33.3, annualized_ror_pct: 276.5, natural_ror_pct: 30.6,
            prob_of_profit_pct: 72.5, expected_return_on_risk_pct: 9.2,
            nearest_breakeven_distance_pct: 7.5, theta_to_risk_pct: 0.45,
            breakevens: [138.75],
          },
          legs: [
            {
              side: "SELL", right: "P", strike: 140, expiry: "2027-01-15",
              dte: 44, qty: 1, bid: 2.1, ask: 2.2, mid: 2.15,
              iv: 0.4, delta: -0.28, open_interest: 1500,
            },
            {
              side: "BUY", right: "P", strike: 135, expiry: "2027-01-15",
              dte: 44, qty: 1, bid: 0.85, ask: 0.95, mid: 0.90,
              iv: 0.41, delta: -0.18, open_interest: 1200,
            },
          ],
        };
        const secondRow = {
          ...sampleRow,
          row_id: "AVGO:BULL_PUT_SPREAD:2027-01-15",
          ticker: "AVGO",
          desk_score: { ...sampleRow.desk_score, total: 75 },
          risk: { ...sampleRow.risk, return_on_risk_pct: 25.0 },
        };

        let failNextReallocate = true;
        let reallocateCalls = 0;
        let evalCalls = 0;

        const chainPayload = {
          meta: {
            underlying: "NVDA",
            underlying_price: 150,
            snapshot_id: "snap-nvda-1",
            snapshot_ts_utc: "2026-12-02T15:30:00Z",
            market_data_type: 3,
            notices: [],
          },
          walls: {
            primary_basis: "VOLUME",
            aggregate_primary_put_wall: { strike: 140, metric_value: 5000 },
            aggregate_primary_call_wall: { strike: 165, metric_value: 5000 },
            by_dte: [],
          },
          contracts: [
            {
              option_conid: 1, expiry: "2027-01-15", dte: 44, strike: 140, right: "P",
              bid: 2.1, ask: 2.2, mid: 2.15, iv: 0.4, delta: -0.28,
              volume: 200, open_interest: 1500,
            },
            {
              option_conid: 2, expiry: "2027-01-15", dte: 44, strike: 135, right: "P",
              bid: 0.85, ask: 0.95, mid: 0.9, iv: 0.41, delta: -0.18,
              volume: 150, open_interest: 1200,
            },
          ],
        };

        nextFetchImpl = async (url, init) => {
          const u = String(url);
          fetchCalls.push({ url: u, init: init || {} });
          if (u === "/api/screener/run") {
            return {
              ok: true,
              status: 200,
              text: async () => JSON.stringify({
                generated_at_utc: "2026-12-02T16:00:00Z",
                tickers: ["NVDA", "AVGO"],
                counts: { ok: 2, filtered: 0, not_buildable: 0, no_data: 0 },
                notices: [],
                rows: [sampleRow, secondRow],
              }),
            };
          }
          if (u === "/api/screener/stream/reallocate") {
            reallocateCalls += 1;
            if (failNextReallocate) {
              return {
                ok: false,
                status: 500,
                text: async () => JSON.stringify({ detail: "temp error" }),
              };
            }
            return {
              ok: true,
              status: 200,
              text: async () => JSON.stringify({ ok: true, notices: [] }),
            };
          }
          if (u.startsWith("/api/snapshots/NVDA")) {
            return {
              ok: true,
              status: 200,
              text: async () => JSON.stringify({
                snapshots: [{
                  snapshot_id: "snap-nvda-1",
                  market_date: "2026-12-02",
                  ts_utc: "2026-12-02T15:30:00Z",
                  contract_count: 2,
                }],
              }),
            };
          }
          if (u.startsWith("/api/chain/NVDA")) {
            return {
              ok: true,
              status: 200,
              text: async () => JSON.stringify(chainPayload),
            };
          }
          if (u === "/api/strategy/evaluate") {
            evalCalls += 1;
            const body = JSON.parse(String(init.body || "{}"));
            return {
              ok: true,
              status: 200,
              text: async () => JSON.stringify({
                strategy_kind: body.strategy_kind,
                short_dte: 44,
                qty_multiplier: 1,
                stock_shares: 0,
                underlying_price: 150,
                legs: body.legs,
                pricing: {
                  is_credit: true, mid_cash_total: 125, net_mid_per_share: 1.25,
                  natural_cash_total: 115, net_natural_per_share: 1.15,
                  slippage_dollars: 10, slippage_pct: 8.0,
                  limit_ladder: [1.15, 1.20, 1.25],
                },
                risk: {
                  max_profit: 125, max_loss: 375, max_loss_unbounded: false,
                  return_on_risk_pct: 33.3, prob_of_profit_pct: 72.5,
                  breakevens: [138.75], expected_move_1sigma_pct: 8.0,
                  expected_move_1sigma_low: 138, expected_move_1sigma_high: 162,
                },
                net_greeks: {
                  delta_shares: 10, theta_daily_dollars: 2.5,
                  gamma_shares: -0.5, vega_per_1pct_dollars: -4.0,
                },
                price_grid: [130, 150, 170],
                curves: [
                  { label: "At Expiry", days_elapsed: 44, pnl_values: [-375, 125, 125] },
                ],
                rationale: ["Evaluated from screener handoff."],
              }),
            };
          }
          return { ok: true, status: 200, text: async () => "{}" };
        };

        panels.applyWorkspaceMode("screener", { persist: false, skipRender: true });
        screener.initScreener();
        await new Promise((r) => setTimeout(r, 20));

        // 1. Open Live stream -> verify wrapper teardown & reallocate retry
        byId["screener-live"].checked = true;
        byId["screener-live"].dispatchEvent({ type: "change" });
        assert.equal(eventSources.length, 1);
        const es1 = eventSources[0];
        es1.emit(
          "open",
          JSON.stringify({ stream_id: "scr-1", lines_budget: 90, option_lines_budget: 88 }),
        );
        assert.ok(byId["screener-live-badge"].textContent.includes("LIVE 0/90"));

        // Sort flip -> schedules reallocate with [AVGO, NVDA], which fails (HTTP 500)
        const rorSortBtn = byId["screener-head-row"].querySelector('[data-sort-col="ror"]');
        rorSortBtn.dispatchEvent({ type: "click" }); // ror desc -> NVDA > AVGO
        rorSortBtn.dispatchEvent({ type: "click" }); // ror asc -> AVGO < NVDA
        await new Promise((r) => setTimeout(r, 340));
        assert.equal(reallocateCalls, 1);

        // Because the first reallocate failed, S.lastSentIds was NOT updated to [AVGO, NVDA].
        // Triggering the same order again MUST retry reallocate!
        failNextReallocate = false;
        byId["screener-show-status"].checked = false;
        byId["screener-show-status"].dispatchEvent({ type: "change" });
        await new Promise((r) => setTimeout(r, 340));
        assert.equal(reallocateCalls, 2);

        // Now that it succeeded, another no-op view change with identical IDs skips reallocate
        byId["screener-show-status"].checked = true;
        byId["screener-show-status"].dispatchEvent({ type: "change" });
        await new Promise((r) => setTimeout(r, 340));
        assert.equal(reallocateCalls, 2);

        // Hiding panel closes via conn.close(), so late SSE frames are gated by safeClose()
        panels.applyWorkspaceMode("desk", { persist: false, skipRender: true });
        assert.equal(es1.closed, true);
        const statusBeforeLateFrame = byId["screener-status"].textContent;
        es1.emit(
          "frame",
          JSON.stringify({
            stream_id: "scr-1", lines_used: 9, lines_budget: 90,
            option_lines_budget: 88, rows: [],
          }),
        );
        assert.equal(byId["screener-status"].textContent, statusBeforeLateFrame);

        // 2. Expand NVDA row and click "Open in Strategy Lab"
        panels.applyWorkspaceMode("screener", { persist: false, skipRender: true });
        await new Promise((r) => setTimeout(r, 20));
        const nvdaTr = byId["screener-body"].querySelector(
          'tr[data-row-id="NVDA:BULL_PUT_SPREAD:2027-01-15"]',
        );
        assert.ok(nvdaTr);
        nvdaTr.dispatchEvent({ type: "click" });
        const openLabBtn = byId["screener-body"].querySelector('[data-action="open-lab"]');
        assert.ok(openLabBtn);
        openLabBtn.dispatchEvent({ type: "click" });
        await new Promise((r) => setTimeout(r, 40));

        assert.equal(state.ticker, "NVDA");
        assert.equal(state.workspaceMode, "desk");
        assert.equal(state.strategyKind, "BULL_PUT_SPREAD");
        assert.equal(state.strategyLegs.length, 2);
        assert.equal(evalCalls, 1);

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True
