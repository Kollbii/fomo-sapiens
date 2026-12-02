"""Node.js ES-module tests for the Trade Ledger Chart vs. Detail Table split-pane resizer."""

from __future__ import annotations

from typing import Any

from tests.unit._js_dom_harness import run_node_scenario

NODE_HARNESS_PREAMBLE = """
const plotlyResizes = [];

const docNode = new FakeNode("#document");
const htmlEl = new FakeNode("html");
htmlEl.getAttribute = () => "print";
const bodyEl = new FakeNode("body");
docNode.appendChild(htmlEl);
docNode.appendChild(bodyEl);

const elementsById = {};
function makeEl(tag, id) {
  const el = new FakeNode(tag, id);
  elementsById[id] = el;
  bodyEl.appendChild(el);
  return el;
}

const ledgerCard = makeEl("article", "trade-ledger-card");
ledgerCard.setAttribute("data-panel-id", "trade_ledger");
const ledgerSplit = makeEl("div", "ledger-split");
const ledgerChart = makeEl("div", "chart-ledger");
ledgerCard.appendChild(ledgerChart);
const ledgerSplitter = makeEl("div", "ledger-split-splitter");
makeEl("div", "ledger-kpi-strip");
makeEl("div", "ledger-table-container");
makeEl("thead", "ledger-table-head");
makeEl("tbody", "ledger-table-body");

globalThis.document = {
  documentElement: htmlEl,
  body: bodyEl,
  getElementById(id) {
    return elementsById[id] || null;
  },
  querySelector(sel) {
    return docNode.querySelector(sel);
  },
  querySelectorAll(sel) {
    return docNode.querySelectorAll(sel);
  },
  createElement(tag) {
    return new FakeNode(tag);
  },
  addEventListener(type, fn) {
    docNode.addEventListener(type, fn);
  },
  removeEventListener(type, fn) {
    docNode.removeEventListener(type, fn);
  },
  dispatchEvent(ev) {
    return docNode.dispatchEvent(ev);
  },
};

globalThis.window = {
  location: { reload() {} },
  Plotly: {
    react() {},
    purge() {},
    Plots: {
      resize(el) {
        plotlyResizes.push(el ? el.id : "");
      },
    },
  },
  localStorage: {
    getItem(k) {
      return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null;
    },
    setItem(k, v) {
      store[k] = String(v);
    },
    removeItem(k) {
      delete store[k];
    },
  },
  getComputedStyle() {
    return { getPropertyValue: () => "#111111" };
  },
  fetch: async () => ({
    ok: true,
    status: 200,
    text: async () => JSON.stringify({}),
  }),
  addEventListener() {},
  removeEventListener() {},
  requestAnimationFrame(cb) {
    cb(16);
    return 1;
  },
  cancelAnimationFrame() {},
};
"""


def _run_node_scenario(script_body: str) -> dict[str, Any]:
    return run_node_scenario(NODE_HARNESS_PREAMBLE, script_body)


def test_ledger_splitter_drag_persist_reset_keyboard_and_plotly_resize() -> None:
    result = _run_node_scenario(
        """
        const { state, LEDGER_SPLIT_KEY } = await import(modUrl("state.js"));
        const ledger = await import(modUrl("ledger.js"));

        // 1. Pure clamping & coordinate conversion helpers
        assert.equal(ledger.DEFAULT_LEDGER_SPLIT_PCT, 34);
        assert.equal(ledger.MIN_LEDGER_SPLIT_PCT, 22);
        assert.equal(ledger.MAX_LEDGER_SPLIT_PCT, 62);
        assert.equal(ledger.clampLedgerSplitPct("bad"), 34);
        assert.equal(ledger.clampLedgerSplitPct(5), 22);
        assert.equal(ledger.clampLedgerSplitPct(95), 62);
        assert.equal(ledger.clampLedgerSplitPct(44.26), 44.3);

        assert.equal(ledger.computeLedgerSplitPct(500, { left: 100, width: 1000 }), 40);
        assert.equal(ledger.computeLedgerSplitPct(120, { left: 100, width: 1000 }), 22);
        assert.equal(ledger.computeLedgerSplitPct(980, { left: 100, width: 1000 }), 62);
        assert.equal(ledger.computeLedgerSplitPct(500, { left: 0, width: 0 }), 34);

        // 2. Default init sets 34% / 66% split
        ledgerSplit._rectFn = () => ({
          left: 100, top: 0, right: 1100, bottom: 400, width: 1000, height: 400,
        });
        ledger.initLedgerSplitter();
        assert.equal(state.ledgerSplitPct, 34);
        assert.equal(ledgerSplit.style.getPropertyValue("--ledger-chart-col"), "34%");
        assert.equal(ledgerSplitter.getAttribute("aria-valuenow"), "34");

        // Enable plotted state to verify Plotly.Plots.resize triggers on resize
        ledgerChart.data = [{ x: ["2026-11-01"], y: [100] }];
        plotlyResizes.length = 0;

        // 3. Pointer drag updates CSS variable, aria-valuenow, triggers Plotly resize, and persists
        ledgerSplitter.dispatchEvent({
          type: "pointerdown", button: 0, pointerId: 2, clientX: 440,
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
        state.ledgerSplitPct = 34;
        ledger.initLedgerSplitter();
        assert.equal(state.ledgerSplitPct, 45);
        assert.equal(ledgerSplit.style.getPropertyValue("--ledger-chart-col"), "45%");

        // 5. Double-click resets to 34% and clears preference
        ledgerSplitter.dispatchEvent({ type: "dblclick" });
        assert.equal(state.ledgerSplitPct, 34);
        assert.equal(ledgerSplit.style.getPropertyValue("--ledger-chart-col"), "34%");
        assert.equal(ledgerSplitter.getAttribute("aria-valuenow"), "34");
        assert.equal(store[LEDGER_SPLIT_KEY], undefined);

        // 6. Keyboard support: ArrowRight, ArrowLeft, Home, End, Enter, Space
        ledgerSplitter.dispatchEvent({ type: "keydown", key: "ArrowRight" });
        assert.equal(state.ledgerSplitPct, 36);
        assert.deepEqual(JSON.parse(store[LEDGER_SPLIT_KEY]), { leftPct: 36 });

        ledgerSplitter.dispatchEvent({ type: "keydown", key: "ArrowLeft" });
        assert.equal(state.ledgerSplitPct, 34);

        ledgerSplitter.dispatchEvent({ type: "keydown", key: "Home" });
        assert.equal(state.ledgerSplitPct, 22);

        ledgerSplitter.dispatchEvent({ type: "keydown", key: "End" });
        assert.equal(state.ledgerSplitPct, 62);

        ledgerSplitter.dispatchEvent({ type: "keydown", key: "Enter" });
        assert.equal(state.ledgerSplitPct, 34);
        assert.equal(store[LEDGER_SPLIT_KEY], undefined);

        ledgerSplitter.dispatchEvent({ type: "keydown", key: "ArrowRight" });
        assert.equal(state.ledgerSplitPct, 36);
        ledgerSplitter.dispatchEvent({ type: "keydown", key: " " });
        assert.equal(state.ledgerSplitPct, 34);
        assert.equal(store[LEDGER_SPLIT_KEY], undefined);

        console.log(JSON.stringify({ ok: true }));
        """
    )
    assert result["ok"] is True
