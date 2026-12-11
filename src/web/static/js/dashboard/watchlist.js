/* IBKR Options Analyzer dashboard — Watchlist panel, per-row freshness markers and selection persistence. */

import {
  WATCHLIST_SELECTION_KEY,
  dom,
  state,
} from "./state.js";
import {
  buildLogoBadge,
  extractApiErrorMessage,
  readJsonPref,
  showBanner,
  syncActiveTickerLogo,
  writeJsonPref,
} from "./helpers.js";
import { apiJson } from "./api_client.js";
import { loadChain } from "./network.js";
import { snapshotEtParts } from "./snapshots.js";
import { createMarqueeController } from "./watchlist_marquee.js";
import {
  batchItem,
  createBatchController,
  isLiveBatch,
  renderProgress,
  retryTickers,
} from "./watchlist_batch.js";

export {
  clampPointToRect,
  computeAutoScrollStep,
  computeMarqueePreview,
  computeMarqueeRect,
  computeRangeSelection,
  rectsIntersect,
} from "./watchlist_marquee.js";

var lastNoticeShown = "";
var rowFilterQuery = "";
var hasExplicitSelection = false;

var SYM_FRESH = "\u25CF";
var SYM_NONE = "\u25CB";
var SYM_PENDING = "\u25D0";
var SYM_FAILED = "\u2715";

// ------------------------------------------------------------------ Selection Helpers
function isChecked(sym) {
  return !state.watchlistUnchecked[sym];
}

function selectedTickers() {
  return state.watchlist.filter(isChecked);
}

function readSelection() {
  var out = {};
  var parsed = readJsonPref(WATCHLIST_SELECTION_KEY, null);
  if (parsed && Array.isArray(parsed.unchecked)) {
    hasExplicitSelection = true;
    for (var i = 0; i < parsed.unchecked.length; i++) {
      if (typeof parsed.unchecked[i] === "string") out[parsed.unchecked[i]] = true;
    }
    return out;
  }
  hasExplicitSelection = false;
  for (var j = 0; j < state.watchlist.length; j++) {
    out[state.watchlist[j]] = true;
  }
  return out;
}

function writeSelection() {
  hasExplicitSelection = true;
  var pruned = {};
  for (var i = 0; i < state.watchlist.length; i++) {
    var sym = state.watchlist[i];
    if (state.watchlistUnchecked[sym]) pruned[sym] = true;
  }
  state.watchlistUnchecked = pruned;
  writeJsonPref(WATCHLIST_SELECTION_KEY, { unchecked: Object.keys(pruned) });
}

function applyCheckedMap(checkedMap) {
  var nextUnchecked = {};
  for (var i = 0; i < state.watchlist.length; i++) {
    var sym = state.watchlist[i];
    if (!checkedMap[sym]) nextUnchecked[sym] = true;
  }
  state.watchlistUnchecked = nextUnchecked;
  writeSelection();
  updateRows();
  syncControls();
}

var marquee = createMarqueeController({
  getWatchlist: function () {
    return state.watchlist;
  },
  isChecked: isChecked,
  applyCheckedMap: applyCheckedMap,
  onSingleCheckToggle: function (sym, checked) {
    if (checked) delete state.watchlistUnchecked[sym];
    else state.watchlistUnchecked[sym] = true;
    writeSelection();
    syncControls();
  },
  updateRows: updateRows,
  syncControls: syncControls,
  getPanel: function () {
    return dom.watchlistPanel;
  },
  getRowsEl: function () {
    return dom.watchlistRows;
  },
});

var batchCtl = createBatchController({
  updateRows: updateRows,
  syncControls: syncControls,
  refreshWatchlist: refreshWatchlist,
});

// ------------------------------------------------------------------ Rendering
function markerFor(sym) {
  var item = batchItem(sym);
  var live = isLiveBatch(state.watchlistBatch);
  if (item) {
    if (item.state === "queued") {
      return { cls: "is-pending", sym: SYM_PENDING, text: "queued\u2026", sr: "queued for batch load" };
    }
    if (item.state === "running") {
      return { cls: "is-pending", sym: SYM_PENDING, text: "loading\u2026", sr: "loading from IBKR" };
    }
    if (item.state === "failed") {
      var why = item.error || "load failed";
      return {
        cls: "is-failed",
        sym: SYM_FAILED,
        text: "failed",
        sr: "failed: " + why + (item.partial ? " (partial snapshot saved)" : ""),
        title: why,
        partial: Boolean(item.partial),
      };
    }
    if (item.state === "not_started") {
      return { cls: "is-none", sym: SYM_NONE, text: "not started", sr: "not started" };
    }
    if (item.state === "cancelled") {
      return {
        cls: "is-none",
        sym: "\u2014",
        text: "cancelled",
        sr: item.partial ? "cancelled, partial snapshot saved" : "cancelled",
        partial: Boolean(item.partial),
      };
    }
    if (item.state === "done" && live) {
      return { cls: "is-fresh", sym: SYM_FRESH, text: "saved", sr: "snapshot saved" };
    }
  }
  var entry = state.watchlistEntries[sym];
  if (entry && entry.is_today_et) {
    var et = snapshotEtParts(entry.latest_snapshot_utc);
    var when = et ? et.time : "today";
    return { cls: "is-fresh", sym: SYM_FRESH, text: when, sr: "latest snapshot today at " + when };
  }
  return { cls: "is-none", sym: SYM_NONE, text: "\u2014", sr: "no snapshot today" };
}

function buildRow(sym) {
  var li = document.createElement("li");
  li.className = "wl-row";
  li.setAttribute("data-wl-row", sym);

  var check = document.createElement("input");
  check.type = "checkbox";
  check.className = "wl-row__check";
  check.setAttribute("data-wl-check", sym);
  check.setAttribute("aria-label", "Select " + sym + " for batch load");

  var symBtn = document.createElement("button");
  symBtn.type = "button";
  symBtn.className = "wl-row__sym";
  symBtn.setAttribute("data-wl-view", sym);
  symBtn.title = "View saved " + sym + " snapshot (no IBKR call)";
  symBtn.appendChild(buildLogoBadge(sym));
  var symText = document.createElement("span");
  symText.className = "wl-row__sym-text";
  symText.textContent = sym;
  symBtn.appendChild(symText);

  var status = document.createElement("span");
  status.className = "wl-row__status";
  var mark = document.createElement("span");
  mark.className = "wl-row__mark";
  mark.setAttribute("aria-hidden", "true");
  var text = document.createElement("span");
  text.className = "wl-row__text";
  text.setAttribute("aria-hidden", "true");
  var part = document.createElement("span");
  part.className = "wl-row__partial";
  part.setAttribute("aria-hidden", "true");
  part.hidden = true;
  part.textContent = "\u25D1 partial";
  var sr = document.createElement("span");
  sr.className = "sr-only";
  status.appendChild(mark);
  status.appendChild(text);
  status.appendChild(part);
  status.appendChild(sr);

  var rm = document.createElement("button");
  rm.type = "button";
  rm.className = "wl-row__remove";
  rm.setAttribute("data-wl-remove", sym);
  rm.setAttribute("aria-label", "Remove " + sym + " from watchlist");
  rm.textContent = "\u00D7";

  li.appendChild(check);
  li.appendChild(symBtn);
  li.appendChild(status);
  li.appendChild(rm);
  return li;
}

function updateRows() {
  if (!dom.watchlistRows) return;
  var rows = dom.watchlistRows.querySelectorAll("[data-wl-row]");
  for (var i = 0; i < rows.length; i++) {
    var li = rows[i];
    var sym = li.getAttribute("data-wl-row");
    var m = markerFor(sym);
    var status = li.querySelector(".wl-row__status");
    status.className = "wl-row__status " + m.cls;
    status.title = m.title || "";
    li.querySelector(".wl-row__mark").textContent = m.sym;
    li.querySelector(".wl-row__text").textContent = m.text;
    var partEl = li.querySelector(".wl-row__partial");
    partEl.hidden = !m.partial;
    partEl.title = m.partial
      ? "Partial snapshot: only finished pages were saved; needs a complete re-fetch."
      : "";
    li.querySelector(".sr-only").textContent = m.sr;
    li.querySelector("[data-wl-check]").checked = marquee.effectiveIsChecked(sym);
    var item = batchItem(sym);
    var inFlight = Boolean(item) && isLiveBatch(state.watchlistBatch) &&
      (item.state === "queued" || item.state === "running");
    li.querySelector("[data-wl-remove]").disabled = !state.watchlistWritable || inFlight;
    li.classList.toggle("is-active", sym === state.ticker);
    li.classList.toggle("is-marquee", marquee.isHighlighted(sym));
    li.hidden = Boolean(rowFilterQuery && sym.toLowerCase().indexOf(rowFilterQuery) < 0);
  }
}

function syncQuickTickerSelect() {
  var sel = dom.quickTickerSelect;
  if (!sel) return;
  var syms = state.watchlist.slice();
  if (state.ticker && syms.indexOf(state.ticker) < 0) {
    syms.push(state.ticker);
  }
  sel.innerHTML = "";
  for (var i = 0; i < syms.length; i++) {
    var opt = document.createElement("option");
    opt.value = syms[i];
    opt.textContent = syms[i];
    sel.appendChild(opt);
  }
  if (state.ticker) {
    sel.value = state.ticker;
  }
}

function renderRows() {
  if (dom.watchlistRows) {
    var overlayEl = marquee.getOverlayEl();
    dom.watchlistRows.innerHTML = "";
    for (var i = 0; i < state.watchlist.length; i++) {
      var sym = state.watchlist[i];
      marquee.syncPreDragCheckedForSymbol(sym);
      dom.watchlistRows.appendChild(buildRow(sym));
    }
    if (overlayEl) {
      dom.watchlistRows.appendChild(overlayEl);
    }
    if (dom.watchlistEmpty) dom.watchlistEmpty.hidden = state.watchlist.length > 0;
    if (dom.watchlistCount) dom.watchlistCount.textContent = String(state.watchlist.length);
    updateRows();
    if (marquee.isDragging()) {
      marquee.updateMarqueeFrame();
    } else {
      syncControls();
    }
  }
  syncQuickTickerSelect();
}

function syncControls() {
  var busy = Boolean(state.watchlistBatchBusy);
  var n = marquee.effectiveSelectedCount(selectedTickers().length);
  if (dom.watchlistSelectedCount) dom.watchlistSelectedCount.textContent = String(n);
  var loadDisabled = busy || n === 0 || Boolean(state.loading);
  if (dom.watchlistLoadSelected) dom.watchlistLoadSelected.disabled = loadDisabled;
  if (dom.refreshBtn) {
    dom.refreshBtn.disabled = busy || Boolean(state.loading);
    dom.refreshBtn.title = busy ? "Disabled while a watchlist batch load is running" : "";
  }
  if (dom.stickyRefreshBtn) {
    dom.stickyRefreshBtn.disabled = busy || Boolean(state.loading);
    dom.stickyRefreshBtn.title = busy ? "Disabled while a watchlist batch load is running" : "";
  }
  if (dom.watchlistNotice) {
    dom.watchlistNotice.hidden = !state.watchlistNotice;
    dom.watchlistNotice.textContent = state.watchlistNotice || "";
  }
}

// ------------------------------------------------------------------ Watchlist data
function applyWatchlist(body) {
  if (!body || !Array.isArray(body.tickers)) return;
  state.watchlist = body.tickers.slice();
  var entries = {};
  (body.entries || []).forEach(function (e) {
    if (e && e.ticker) entries[e.ticker] = e;
  });
  state.watchlistEntries = entries;
  if (body.max_size) state.watchlistMaxSize = Number(body.max_size);
  if (typeof body.allow_custom === "boolean") state.watchlistAllowCustom = body.allow_custom;
  state.watchlistWritable = body.writable !== false;
  state.watchlistNotice = body.notice || "";
  if (hasExplicitSelection) {
    writeSelection();
  } else {
    var nextUnchecked = {};
    for (var i = 0; i < state.watchlist.length; i++) {
      nextUnchecked[state.watchlist[i]] = true;
    }
    state.watchlistUnchecked = nextUnchecked;
  }
  renderRows();
  if (state.watchlistNotice && state.watchlistNotice !== lastNoticeShown) {
    lastNoticeShown = state.watchlistNotice;
    showBanner("warn", state.watchlistNotice, { phase: "WATCHLIST" });
  }
}

export async function refreshWatchlist() {
  try {
    var res = await apiJson("/api/watchlist");
    if (res.ok && res.body) {
      applyWatchlist(res.body);
      return true;
    }
  } catch (_err) {
    /* markers stay as they are */
  }
  return false;
}

async function removeTicker(sym) {
  var res;
  try {
    res = await apiJson("/api/watchlist/tickers/" + encodeURIComponent(sym), { method: "DELETE" });
  } catch (err) {
    showBanner("error", "Unable to remove " + sym + " from the watchlist.", {
      ticker: sym,
      phase: "WATCHLIST",
      detail: err && err.message ? err.message : String(err || ""),
    });
    return;
  }
  if (res.ok && res.body) {
    applyWatchlist(res.body);
    return;
  }
  showBanner("error", extractApiErrorMessage(res.body, "Unable to remove " + sym + "."), {
    ticker: sym,
    phase: "WATCHLIST",
    status: res.status,
    errorCode: res.body && res.body.error_code,
  });
}

// ------------------------------------------------------------------ Add ticker (Enter)
async function addAndLoadTicker(raw) {
  var sym = String(raw || "").trim().toUpperCase();
  if (!sym) return;
  var added = false;
  var notAddedFull = false;
  var res;
  try {
    res = await apiJson("/api/watchlist/tickers", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ticker: sym }),
    });
  } catch (err) {
    showBanner("error", "Unable to add " + sym + " (network error).", {
      ticker: sym,
      phase: "WATCHLIST",
      detail: err && err.message ? err.message : String(err || ""),
    });
    return;
  }
  var code = res.body && res.body.error_code;
  if (res.ok && res.body) {
    applyWatchlist(res.body);
    added = true;
  } else if (res.status === 409 && code === "WATCHLIST_FULL") {
    notAddedFull = true;
  } else if (code === "STORAGE_UNAVAILABLE") {
    showBanner("warn", extractApiErrorMessage(res.body, "Watchlist storage is unavailable."), {
      ticker: sym,
      phase: "WATCHLIST",
      status: res.status,
      errorCode: code,
    });
  } else {
    showBanner("error", extractApiErrorMessage(res.body, "Unable to add " + sym + "."), {
      ticker: sym,
      phase: "WATCHLIST",
      status: res.status,
      errorCode: code,
    });
    return;
  }
  if (dom.watchlistAddInput) dom.watchlistAddInput.value = "";

  if (state.watchlistBatchBusy) {
    var msg = added
      ? "Batch load running. " + sym + " added; load it after the batch."
      : "Batch load running. " + sym + " was not added; try again after the batch.";
    showBanner(added ? "info" : "warn", msg, { ticker: sym, phase: "WATCHLIST" });
    return;
  }
  var max = state.watchlistMaxSize;
  var notice = notAddedFull
    ? "Loaded " + sym + ". Not added: watchlist is full (" + max + "/" + max + ")."
    : "";
  await batchCtl.startBatch([sym], { ticker: sym, notice: notice });
}

// ------------------------------------------------------------------ Panel wiring
function setPanelOpen(open) {
  if (!dom.watchlistPanel || !dom.watchlistToggle) return;
  if (!open) {
    marquee.reset();
  }
  dom.watchlistPanel.hidden = !open;
  dom.watchlistToggle.setAttribute("aria-expanded", open ? "true" : "false");
}

export function wireWatchlist() {
  var picker = dom.watchlistPicker;
  var panel = dom.watchlistPanel;
  var toggle = dom.watchlistToggle;
  if (!picker || !panel || !toggle) return;

  marquee.reset();

  toggle.addEventListener("click", function () {
    setPanelOpen(panel.hidden);
  });

  document.addEventListener("click", function (ev) {
    if (panel.hidden) return;
    if (ev.target instanceof Node && picker.contains(ev.target)) return;
    if (marquee.consumePostDragClick(false)) return;
    if (ev.target instanceof Node) {
      setPanelOpen(false);
    }
  });

  picker.addEventListener("click", function (ev) {
    var t = ev.target instanceof Element ? ev.target : null;
    var isCheck = Boolean(t && t.closest("[data-wl-check]"));
    if (marquee.consumePostDragClick(isCheck)) {
      if (typeof ev.preventDefault === "function") ev.preventDefault();
      if (typeof ev.stopPropagation === "function") ev.stopPropagation();
    }
  }, true);

  picker.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && !panel.hidden) {
      ev.preventDefault();
      if (marquee.cancelActiveDrag({ keepUntilMouseUp: true })) {
        return;
      }
      setPanelOpen(false);
      toggle.focus();
    }
  });

  if (dom.watchlistRows) {
    dom.watchlistRows.addEventListener("mousedown", marquee.onRowsMouseDown);
    dom.watchlistRows.addEventListener("change", marquee.onRowsChange);
    dom.watchlistRows.addEventListener("click", function (ev) {
      var t = ev.target instanceof Element ? ev.target : null;
      if (!t) return;
      var checkInput = t.closest("[data-wl-check]");
      if (marquee.consumePostDragClick(Boolean(checkInput))) {
        if (typeof ev.preventDefault === "function") ev.preventDefault();
        if (typeof ev.stopPropagation === "function") ev.stopPropagation();
        return;
      }
      if (checkInput) {
        marquee.handleRowsCheckClick(ev, checkInput);
        return;
      }
      var viewBtn = t.closest("[data-wl-view]");
      if (viewBtn) {
        setPanelOpen(false);
        toggle.focus();
        loadChain(viewBtn.getAttribute("data-wl-view"), "");
        return;
      }
      var rmBtn = t.closest("[data-wl-remove]");
      if (rmBtn && !rmBtn.disabled) {
        var rmSym = rmBtn.getAttribute("data-wl-remove");
        var li = rmBtn.closest("[data-wl-row]");
        var next = li && (li.nextElementSibling || li.previousElementSibling);
        removeTicker(rmSym).then(function () {
          var target = next ? next.querySelector("[data-wl-view]") : null;
          (target || toggle).focus();
        });
      }
    });
  }

  function selectAll(pred) {
    var next = {};
    state.watchlist.forEach(function (sym) {
      if (!pred(sym)) next[sym] = true;
    });
    state.watchlistUnchecked = next;
    writeSelection();
    updateRows();
    syncControls();
  }
  if (dom.watchlistSelectAll) {
    dom.watchlistSelectAll.addEventListener("click", function () {
      selectAll(function () {
        return true;
      });
    });
  }
  if (dom.watchlistSelectNone) {
    dom.watchlistSelectNone.addEventListener("click", function () {
      selectAll(function () {
        return false;
      });
    });
  }
  if (dom.watchlistSelectStale) {
    dom.watchlistSelectStale.addEventListener("click", function () {
      selectAll(function (sym) {
        var e = state.watchlistEntries[sym];
        return !(e && e.is_today_et);
      });
    });
  }
  if (dom.watchlistLoadSelected) {
    dom.watchlistLoadSelected.addEventListener("click", function () {
      batchCtl.startBatch(selectedTickers(), null);
    });
  }
  if (dom.watchlistFilterInput) {
    dom.watchlistFilterInput.addEventListener("input", function () {
      rowFilterQuery = String(dom.watchlistFilterInput.value || "").trim().toLowerCase();
      updateRows();
    });
  }
  if (dom.watchlistCancel) {
    dom.watchlistCancel.addEventListener("click", batchCtl.cancelBatch);
  }
  if (dom.watchlistRetry) {
    dom.watchlistRetry.addEventListener("click", function () {
      batchCtl.startBatch(retryTickers(state.watchlistBatch), null);
    });
  }
  if (dom.watchlistSummaryDismiss) {
    dom.watchlistSummaryDismiss.addEventListener("click", function () {
      if (isLiveBatch(state.watchlistBatch)) return;
      state.watchlistBatch = null;
      renderProgress();
      updateRows();
    });
  }
  if (dom.quickTickerSelect) {
    dom.quickTickerSelect.addEventListener("change", function () {
      var chosen = String(dom.quickTickerSelect.value || "").trim().toUpperCase();
      if (chosen && chosen !== state.ticker) {
        loadChain(chosen, "");
      }
    });
  }
  if (dom.watchlistAddForm) {
    dom.watchlistAddForm.addEventListener("submit", function (ev) {
      ev.preventDefault();
      addAndLoadTicker(dom.watchlistAddInput ? dom.watchlistAddInput.value : "");
    });
  }
  if (dom.watchlistAddInput && !state.watchlistAllowCustom) {
    dom.watchlistAddInput.title =
      "Custom tickers are disabled: only configured tickers can be added.";
  }
  document.addEventListener("ibkr:snapshot-saved", function () {
    refreshWatchlist();
  });
}

export async function initWatchlist() {
  state.watchlistUnchecked = readSelection();
  syncActiveTickerLogo(state.ticker);
  renderRows();
  await refreshWatchlist();
  await batchCtl.attachCurrentBatch();
}
