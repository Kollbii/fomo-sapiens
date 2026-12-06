/* IBKR Options Analyzer dashboard — Best Option screener card: controls, filter/sort wiring & initialization. */

import {
  DESK_PRESETS,
  RANK_TO_COLUMN,
} from "./screener_presets.js";
import {
  BANNER_META,
  COLUMN_BY_KEY,
  NUM_FILTER_KEYS,
  PANEL_ID,
  S,
  VALID_BIAS,
  cardVisible,
  computeOrder,
  el,
  liveWanted,
  readPrefs,
  setEl,
  warn,
  writePrefs,
} from "./screener_state.js";
import {
  buildColumnsMenu,
  populateExpiryFilter,
  renderAll,
  renderBody,
  renderHead,
  setColumnsMenuOpen,
  updateSortUI,
} from "./screener_render.js";
import {
  closeLive,
  openInStrategyLab,
  openLive,
  scheduleReallocate,
  tryResume,
  updateLiveBadge,
} from "./screener_live.js";
import { state } from "./state.js";
import {
  extractApiErrorMessage,
  parseDashboardDteWindow,
  showBanner,
} from "./helpers.js";
import { apiJson } from "./api_client.js";

// ------------------------------------------------------------------ Controls <-> prefs
function syncQuickbarUI() {
  var p = S.prefs;
  var presetBtns = document.querySelectorAll(".screener-preset-btn[data-screener-preset]");
  for (var i = 0; i < presetBtns.length; i++) {
    var pb = presetBtns[i];
    var activeP = pb.getAttribute("data-screener-preset") === p.preset;
    pb.classList.toggle("active", activeP);
    pb.setAttribute("aria-pressed", activeP ? "true" : "false");
  }
  var biasBtns = document.querySelectorAll(".screener-bias-btn[data-screener-bias]");
  for (var j = 0; j < biasBtns.length; j++) {
    var bb = biasBtns[j];
    var activeB = bb.getAttribute("data-screener-bias") === p.bias;
    bb.classList.toggle("active", activeB);
    bb.setAttribute("aria-pressed", activeB ? "true" : "false");
  }
}

function countActiveServerFilters() {
  var p = S.prefs;
  var cnt = 0;
  NUM_FILTER_KEYS.forEach(function (k) {
    if (p[k] && Number(p[k]) > 0) cnt += 1;
  });
  if (p.posNatural) cnt += 1;
  if (p.outside1Sigma) cnt += 1;
  return cnt;
}

function updateFilterBadge() {
  var cnt = countActiveServerFilters();
  if (el.filtersBadge) {
    el.filtersBadge.hidden = cnt === 0;
    el.filtersBadge.textContent = String(cnt);
  }
  if (el.filtersToggle) {
    el.filtersToggle.classList.toggle("is-active", cnt > 0 || S.prefs.filtersOpen);
  }
}

function applyTrayState() {
  var open = Boolean(S.prefs.filtersOpen);
  if (el.advancedFilters) el.advancedFilters.hidden = !open;
  if (el.filtersToggle) el.filtersToggle.setAttribute("aria-expanded", open ? "true" : "false");
  updateFilterBadge();
}

function applyPrefsToControls() {
  var p = S.prefs;
  el.mode.value = p.mode;
  el.strategy.value = p.strategy;
  if (el.strategy.value !== p.strategy) el.strategy.value = "BULL_PUT_SPREAD";
  el.dte.value = p.dte;
  if (el.dte.value !== p.dte) el.dte.value = "120";
  if (el.rankBy) {
    el.rankBy.value = p.rankBy;
    if (el.rankBy.value !== p.rankBy) el.rankBy.value = "desk_score";
  }
  el.minCredit.value = p.minCredit;
  el.minRor.value = p.minRor;
  el.minPop.value = p.minPop;
  if (el.maxWidth) el.maxWidth.value = p.maxWidth;
  if (el.maxRisk) el.maxRisk.value = p.maxRisk;
  if (el.deltaMin) el.deltaMin.value = p.deltaMin;
  if (el.deltaMax) el.deltaMax.value = p.deltaMax;
  if (el.minCrWidth) el.minCrWidth.value = p.minCrWidth;
  if (el.minAnnRor) el.minAnnRor.value = p.minAnnRor;
  if (el.maxSlippage) el.maxSlippage.value = p.maxSlippage;
  if (el.minOi) el.minOi.value = p.minOi;
  if (el.minVol) el.minVol.value = p.minVol;
  if (el.posNatural) el.posNatural.checked = Boolean(p.posNatural);
  if (el.outside1Sigma) el.outside1Sigma.checked = Boolean(p.outside1Sigma);
  el.live.checked = p.live;
  el.showStatus.checked = p.showStatus;
  el.strategy.disabled = p.mode !== "selected";
  applyTrayState();
  syncQuickbarUI();
}

function readControlsIntoPrefs() {
  var p = S.prefs;
  p.mode = el.mode.value;
  p.strategy = el.strategy.value;
  p.dte = el.dte.value;
  if (el.rankBy) p.rankBy = el.rankBy.value;
  p.minCredit = el.minCredit.value.trim();
  p.minRor = el.minRor.value.trim();
  p.minPop = el.minPop.value.trim();
  if (el.maxWidth) p.maxWidth = el.maxWidth.value.trim();
  if (el.maxRisk) p.maxRisk = el.maxRisk.value.trim();
  if (el.deltaMin) p.deltaMin = el.deltaMin.value.trim();
  if (el.deltaMax) p.deltaMax = el.deltaMax.value.trim();
  if (el.minCrWidth) p.minCrWidth = el.minCrWidth.value.trim();
  if (el.minAnnRor) p.minAnnRor = el.minAnnRor.value.trim();
  if (el.maxSlippage) p.maxSlippage = el.maxSlippage.value.trim();
  if (el.minOi) p.minOi = el.minOi.value.trim();
  if (el.minVol) p.minVol = el.minVol.value.trim();
  if (el.posNatural) p.posNatural = Boolean(el.posNatural.checked);
  if (el.outside1Sigma) p.outside1Sigma = Boolean(el.outside1Sigma.checked);
  el.strategy.disabled = p.mode !== "selected";
  updateFilterBadge();
  syncQuickbarUI();
  writePrefs();
}

function applyPreset(presetKey) {
  var cfg = DESK_PRESETS[presetKey];
  if (!cfg) return;
  var p = S.prefs;
  p.preset = presetKey;
  p.mode = cfg.mode;
  p.strategy = cfg.strategy;
  p.dte = cfg.dte;
  p.rankBy = cfg.rankBy;
  p.bias = cfg.bias || "all";
  Object.keys(cfg.filters).forEach(function (k) {
    p[k] = cfg.filters[k];
  });
  var sortCol = RANK_TO_COLUMN[p.rankBy] || "score";
  if (COLUMN_BY_KEY[sortCol]) {
    p.sort = { key: sortCol, dir: "desc" };
  }
  applyPrefsToControls();
  updateSortUI();
  writePrefs();
  runScreener();
}

function parseFloor(raw, label, maxVal, isInt) {
  if (raw === undefined || raw === null || raw === "") return { ok: true, value: null };
  var n = Number(raw);
  if (Number.isNaN(n) || n < 0 || (maxVal !== null && n > maxVal)) {
    warn(label + " must be a number between 0 and " + (maxVal === null ? "∞" : maxVal) + ".");
    return { ok: false, value: null };
  }
  if (n <= 0) return { ok: true, value: null };
  return { ok: true, value: isInt ? Math.round(n) : n };
}

function buildRunBody() {
  var p = S.prefs;
  var win = parseDashboardDteWindow(p.dte);
  var body = {
    mode: p.mode,
    dte_min: win.min,
    dte_max: Math.max(1, win.max),
    rank_by: p.rankBy || "desk_score",
  };
  if (p.mode === "selected") body.strategy_kind = String(p.strategy).toUpperCase();

  var specs = [
    ["minCredit", "Min credit $", null, false, "min_net_credit_dollars"],
    ["minRor", "Min RoR %", 1000, false, "min_ror_pct"],
    ["minPop", "Min POP %", 100, false, "min_pop_pct"],
    ["maxWidth", "Max width $", null, false, "max_spread_width_dollars"],
    ["maxRisk", "Max risk $", null, false, "max_risk_dollars"],
    ["deltaMin", "Short |Δ| min", 1, false, "short_delta_min"],
    ["deltaMax", "Short |Δ| max", 1, false, "short_delta_max"],
    ["minCrWidth", "Min Cr/Width %", 100, false, "min_credit_to_width_pct"],
    ["minAnnRor", "Min Ann. RoR %", 10000, false, "min_annualized_ror_pct"],
    ["maxSlippage", "Max slip %", 100, false, "max_slippage_pct"],
    ["minOi", "Min leg OI", 100000000, true, "min_leg_open_interest"],
    ["minVol", "Min leg Vol", 100000000, true, "min_leg_volume"],
  ];
  for (var i = 0; i < specs.length; i++) {
    var sp = specs[i];
    var parsed = parseFloor(p[sp[0]], sp[1], sp[2], sp[3]);
    if (!parsed.ok) return null;
    if (parsed.value !== null) body[sp[4]] = parsed.value;
  }
  if (
    body.short_delta_min !== undefined &&
    body.short_delta_max !== undefined &&
    body.short_delta_min > body.short_delta_max
  ) {
    warn("Short |Δ| min must be less than or equal to Short |Δ| max.");
    return null;
  }
  if (p.posNatural) body.require_positive_natural = true;
  if (p.outside1Sigma) body.require_outside_1sigma = true;
  return body;
}

function markDirty(on) {
  el.recalcBtn.classList.toggle("is-dirty", on);
  el.recalcBtn.title = on ? "Inputs changed: click to recalculate" : "";
}

// ------------------------------------------------------------------ Run
async function runScreener() {
  if (!S.initialized) return;
  readControlsIntoPrefs();
  var body = buildRunBody();
  if (!body) return;
  if (!cardVisible()) {
    S.stale = true;
    return;
  }
  S.runSeq += 1;
  var seq = S.runSeq;
  S.running = true;
  S.stale = false;
  el.recalcBtn.disabled = true;
  // New inputs -> the stream's row ids are stale; it is re-opened after the run (local close only,
  // the new stream supersedes the old one server-side).
  closeLive({ remote: false, clearOverlay: true });
  var res = null;
  var failure = "";
  try {
    res = await apiJson("/api/screener/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      timeoutMs: 60000,
      body: JSON.stringify(body),
    });
  } catch (err) {
    failure = "Best Option calculation failed: " + (err && err.message ? err.message : "network error");
  }
  if (seq !== S.runSeq) return;
  S.running = false;
  el.recalcBtn.disabled = false;
  if (failure || !res || !res.ok || !res.body) {
    var msg = failure || extractApiErrorMessage(res && res.body, (res && res.textSnippet) || "Best Option calculation failed.");
    showBanner("error", msg, Object.assign({}, BANNER_META, {
      status: res ? res.status : undefined,
      errorCode: res && res.body ? res.body.error_code : undefined,
    }));
    renderAll();
    return;
  }
  S.result = res.body;
  S.rows = res.body.rows || [];
  S.rowById = {};
  S.rows.forEach(function (r) {
    S.rowById[r.row_id] = r;
  });
  Object.keys(S.expanded).forEach(function (id) {
    if (!S.rowById[id]) delete S.expanded[id];
  });
  S.lastRunBody = body;
  S.runNotices = res.body.notices || [];
  S.liveNotices = [];
  S.overlay = {};
  markDirty(false);
  populateExpiryFilter();
  renderAll();
  if (liveWanted()) openLive();
}

// ------------------------------------------------------------------ Event wiring
function onViewChanged() {
  writePrefs();
  computeOrder();
  renderBody();
  scheduleReallocate();
}

function onFilterInput(target) {
  var key = target.dataset.filterCol;
  var kind = target.dataset.filterKind;
  if (!key || !kind) return;
  var f = Object.assign({}, S.prefs.filters[key] || {});
  var val = target.value;
  if (val === "") delete f[kind];
  else f[kind] = val;
  if (Object.keys(f).length) S.prefs.filters[key] = f;
  else delete S.prefs.filters[key];
  target.classList.toggle("is-filtered", val !== "");
  onViewChanged();
}

function bindEvents() {
  el.form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    runScreener();
  });
  if (el.filtersToggle) {
    el.filtersToggle.addEventListener("click", function () {
      S.prefs.filtersOpen = !S.prefs.filtersOpen;
      applyTrayState();
      writePrefs();
    });
  }
  var presetBtns = document.querySelectorAll(".screener-preset-btn[data-screener-preset]");
  for (var pi = 0; pi < presetBtns.length; pi++) {
    presetBtns[pi].addEventListener("click", function (ev) {
      var btn = ev.currentTarget;
      if (btn && btn.dataset && btn.dataset.screenerPreset) {
        applyPreset(btn.dataset.screenerPreset);
      }
    });
  }
  var biasBtns = document.querySelectorAll(".screener-bias-btn[data-screener-bias]");
  for (var bi = 0; bi < biasBtns.length; bi++) {
    biasBtns[bi].addEventListener("click", function (ev) {
      var btn = ev.currentTarget;
      var bias = btn && btn.dataset ? btn.dataset.screenerBias : "all";
      if (!bias || !VALID_BIAS[bias]) return;
      S.prefs.bias = bias;
      syncQuickbarUI();
      onViewChanged();
    });
  }
  if (el.rankBy) {
    el.rankBy.addEventListener("change", function () {
      S.prefs.preset = "";
      readControlsIntoPrefs();
      var colKey = RANK_TO_COLUMN[S.prefs.rankBy];
      if (colKey && COLUMN_BY_KEY[colKey]) {
        S.prefs.sort = { key: colKey, dir: "desc" };
        updateSortUI();
        writePrefs();
      }
      markDirty(true);
    });
  }
  [el.mode, el.strategy, el.dte, el.posNatural, el.outside1Sigma].forEach(function (ctl) {
    if (!ctl) return;
    ctl.addEventListener("change", function () {
      S.prefs.preset = "";
      readControlsIntoPrefs();
      markDirty(true);
    });
  });
  [
    el.minCredit,
    el.minRor,
    el.minPop,
    el.maxWidth,
    el.maxRisk,
    el.deltaMin,
    el.deltaMax,
    el.minCrWidth,
    el.minAnnRor,
    el.maxSlippage,
    el.minOi,
    el.minVol,
  ].forEach(function (inp) {
    if (!inp) return;
    inp.addEventListener("change", function () {
      S.prefs.preset = "";
      readControlsIntoPrefs();
      markDirty(true);
    });
    inp.addEventListener("input", function () {
      S.prefs.preset = "";
      updateFilterBadge();
      markDirty(true);
    });
  });
  el.showStatus.addEventListener("change", function () {
    S.prefs.showStatus = el.showStatus.checked;
    onViewChanged();
  });
  el.live.addEventListener("change", function () {
    S.prefs.live = el.live.checked;
    writePrefs();
    if (S.prefs.live) {
      S.resumePending = false;
      if (cardVisible()) {
        if (S.result && !S.running) openLive();
        else if (!S.running) runScreener();
      }
    } else {
      S.resumePending = false;
      closeLive({ remote: true, clearOverlay: true });
    }
    updateLiveBadge();
  });
  el.resetFilters.addEventListener("click", function () {
    S.prefs.filters = {};
    S.prefs.bias = "all";
    syncQuickbarUI();
    renderHead();
    onViewChanged();
  });

  el.headRow.addEventListener("click", function (ev) {
    var btn = ev.target.closest ? ev.target.closest("[data-sort-col]") : null;
    if (!btn) return;
    var key = btn.dataset.sortCol;
    var col = COLUMN_BY_KEY[key];
    if (!col) return;
    if (S.prefs.sort.key === key) {
      S.prefs.sort.dir = S.prefs.sort.dir === "asc" ? "desc" : "asc";
    } else {
      S.prefs.sort = { key: key, dir: col.type === "text" || col.type === "expiry" ? "asc" : "desc" };
    }
    updateSortUI();
    onViewChanged();
  });

  function filterHandler(ev) {
    var t = ev.target;
    if (t && t.dataset && t.dataset.filterCol) onFilterInput(t);
  }
  el.filterRow.addEventListener("input", filterHandler);
  el.filterRow.addEventListener("change", filterHandler);

  el.body.addEventListener("click", function (ev) {
    var target = ev.target;
    var actionBtn = target.closest ? target.closest('[data-action="open-lab"]') : null;
    if (actionBtn) {
      openInStrategyLab(actionBtn.dataset.rowId);
      return;
    }
    if (target.closest && target.closest(".screener-detail-row")) return;
    var tr = target.closest ? target.closest("tr[data-row-id]") : null;
    if (!tr || tr.classList.contains("screener-row--status")) return;
    var id = tr.dataset.rowId;
    if (S.expanded[id]) delete S.expanded[id];
    else S.expanded[id] = true;
    renderBody();
  });
  el.body.addEventListener("keydown", function (ev) {
    if (ev.key !== "Enter" && ev.key !== " ") return;
    var tr = ev.target && ev.target.matches && ev.target.matches("tr.screener-row[data-row-id]") ? ev.target : null;
    if (!tr || tr.classList.contains("screener-row--status")) return;
    ev.preventDefault();
    var id = tr.dataset.rowId;
    if (S.expanded[id]) delete S.expanded[id];
    else S.expanded[id] = true;
    renderBody();
  });

  el.columnsBtn.addEventListener("click", function (ev) {
    ev.stopPropagation();
    setColumnsMenuOpen(el.columnsMenu.hidden);
  });
  el.columnsMenu.addEventListener("click", function (ev) {
    ev.stopPropagation();
  });
  el.columnsMenu.addEventListener("change", function (ev) {
    var cb = ev.target;
    if (!cb || !cb.dataset || !cb.dataset.colKey) return;
    S.prefs.columns[cb.dataset.colKey] = cb.checked;
    writePrefs();
    renderHead();
    computeOrder();
    renderBody();
    scheduleReallocate();
  });
  document.addEventListener("click", function () {
    if (!el.columnsMenu.hidden) setColumnsMenuOpen(false);
  });
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && !el.columnsMenu.hidden) {
      setColumnsMenuOpen(false);
      el.columnsBtn.focus();
    }
  });

  // Recalculate from fresh cached CSVs after a single refresh or a batch load.
  document.addEventListener("ibkr:snapshot-saved", onDataChanged);
  document.addEventListener("ibkr:batch-finished", onDataChanged);
  // Auto-resume after any short refresh_lock holder triggered by the UI finished.
  document.addEventListener("ibkr:lock-released", tryResume);
  document.addEventListener("ibkr:status-updated", syncScreenerGatewayState);

  document.addEventListener("ibkr:panel-visibility", function (ev) {
    var d = ev && ev.detail;
    if (!d || d.panelId !== PANEL_ID) return;
    if (d.visible) {
      // Shown again: recalculate; the run re-opens live mode when Live is still ticked.
      runScreener();
    } else {
      // Hidden: free every IBKR line but keep the Live checkbox state.
      S.resumePending = false;
      closeLive({ remote: true, clearOverlay: true });
    }
    updateLiveBadge();
  });

  window.addEventListener("pagehide", function () {
    closeLive({ remote: true, clearOverlay: false });
  });
}

function syncScreenerGatewayState() {
  if (!el || !el.live) return;
  var offline = Boolean(state.status && state.status.connected === false);
  el.live.disabled = offline && !S.prefs.live;
  var wrap = el.live.closest ? el.live.closest(".screener-check") : null;
  if (wrap) {
    wrap.title = offline
      ? "Live quotes require IBKR Gateway connection"
      : "Stream live quotes from IBKR Gateway for the top rows of the current sort (display only)";
  }
}

function onDataChanged() {
  if (!S.initialized) return;
  if (!cardVisible()) {
    S.stale = true;
    return;
  }
  runScreener();
}

// ------------------------------------------------------------------ Init
export function initScreener() {
  var card = document.getElementById("best-option-card");
  if (!card || S.initialized) return;
  setEl({
    form: document.getElementById("screener-form"),
    mode: document.getElementById("screener-mode"),
    strategy: document.getElementById("screener-strategy"),
    dte: document.getElementById("screener-dte"),
    rankBy: document.getElementById("screener-rank-by"),
    filtersToggle: document.getElementById("screener-filters-toggle"),
    filtersBadge: document.getElementById("screener-filters-badge"),
    advancedFilters: document.getElementById("screener-advanced-filters"),
    minCredit: document.getElementById("screener-min-credit"),
    minRor: document.getElementById("screener-min-ror"),
    minPop: document.getElementById("screener-min-pop"),
    maxWidth: document.getElementById("screener-max-width"),
    maxRisk: document.getElementById("screener-max-risk"),
    deltaMin: document.getElementById("screener-delta-min"),
    deltaMax: document.getElementById("screener-delta-max"),
    minCrWidth: document.getElementById("screener-min-cr-width"),
    minAnnRor: document.getElementById("screener-min-ann-ror"),
    maxSlippage: document.getElementById("screener-max-slippage"),
    minOi: document.getElementById("screener-min-oi"),
    minVol: document.getElementById("screener-min-vol"),
    posNatural: document.getElementById("screener-pos-natural"),
    outside1Sigma: document.getElementById("screener-outside-1sigma"),
    recalcBtn: document.getElementById("screener-recalc-btn"),
    live: document.getElementById("screener-live"),
    showStatus: document.getElementById("screener-show-status"),
    resetFilters: document.getElementById("screener-reset-filters"),
    columnsBtn: document.getElementById("screener-columns-btn"),
    columnsMenu: document.getElementById("screener-columns-menu"),
    status: document.getElementById("screener-status"),
    notices: document.getElementById("screener-notices"),
    headRow: document.getElementById("screener-head-row"),
    filterRow: document.getElementById("screener-filter-row"),
    body: document.getElementById("screener-body"),
    empty: document.getElementById("screener-empty"),
    liveBadge: document.getElementById("screener-live-badge"),
    mdLabel: document.getElementById("screener-md-label"),
  });
  S.prefs = readPrefs();
  S.initialized = true;
  applyPrefsToControls();
  buildColumnsMenu();
  renderHead();
  bindEvents();
  renderAll();
  syncScreenerGatewayState();
  updateLiveBadge();
  if (cardVisible()) runScreener();
  else S.stale = true;
}
