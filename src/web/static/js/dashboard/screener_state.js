/* IBKR Options Analyzer dashboard — Best Option screener state, columns, preferences, overlay & filter/sort helpers. */

import {
  buildScreenerColumns,
  matchesBiasFilter,
} from "./screener_presets.js";
import { SCREENER_PREFS_KEY, state } from "./state.js";
import {
  PRESET_STRATEGY_LABELS,
  fmtNum,
  readJsonPref,
  showBanner,
  signedMoney,
  writeJsonPref,
} from "./helpers.js";
import { isPanelVisible } from "./panels.js";

// ------------------------------------------------------------------ Constants
export var PANEL_ID = "best_option";
export var DASH = "—";
export var LIVE_MAX_ROWS = 120;
export var REALLOC_DEBOUNCE_MS = 300;
export var RESUME_DELAY_MS = 600;
export var BANNER_META = { ticker: "SCREENER", phase: "SCREENER" };

export var STATUS_LABELS = {
  filtered: "FILTERED",
  not_buildable: "NOT BUILDABLE",
  no_data: "NO DATA",
};

// Server-side stop reasons after which the UI resumes live mode once the lock holder finished.
export var AUTO_RESUME_REASONS = {
  refresh_chain: "IBKR refresh",
  batch_refresh: "batch load",
  ledger: "Trade Ledger operation",
  ledger_sync: "Trade Ledger sync",
  ledger_mtm: "Trade Ledger MTM refresh",
  portfolio_sync: "Portfolio standing sync",
  corridor_snapshot: "Wall Corridor snapshot",
};

export var STOP_NOTICES = {
  superseded: "Live screener stopped: a newer screener stream replaced it.",
  corridor_stream: "Live screener stopped: Wall Corridor stream started.",
  portfolio_stream: "Live screener stopped: Portfolio Live stream started.",
  shutdown: "Live screener stopped: server shutting down.",
};

var OVERLAY_FIELDS = [
  "underlying_price",
  "legs",
  "legs_label",
  "pricing",
  "risk",
  "net_greeks",
  "desk_score",
  "min_leg_open_interest",
  "min_leg_volume",
];

// ------------------------------------------------------------------ Module state
export var S = {
  prefs: null,
  result: null,
  rows: [],
  rowById: {},
  order: [],
  expanded: {},
  overlay: {},
  lastRunBody: null,
  runSeq: 0,
  running: false,
  stale: false,
  runNotices: [],
  liveNotices: [],
  es: null,
  streamId: "",
  opened: false,
  lastSentIds: [],
  reallocTimer: null,
  resumePending: false,
  resumeTimer: null,
  liveInfo: null,
  rowCache: {},
  colsKey: "",
  initialized: false,
};

export var el = {};

export function setEl(nextEl) {
  el = nextEl;
}

// ------------------------------------------------------------------ Columns
export function numOrNull(v) {
  if (v === null || v === undefined) return null;
  var n = Number(v);
  return Number.isNaN(n) ? null : n;
}

export function pctText(val, digits) {
  var n = numOrNull(val);
  return n === null ? DASH : fmtNum(n, digits === undefined ? 1 : digits) + "%";
}

export function creditValue(r) {
  if (!r.pricing) return null;
  var cash = numOrNull(r.pricing.mid_cash_total);
  if (cash === null) return null;
  return r.pricing.is_credit ? Math.abs(cash) : -Math.abs(cash);
}

function firstBreakeven(r) {
  if (!r.risk || !r.risk.breakevens || !r.risk.breakevens.length) return null;
  return numOrNull(r.risk.breakevens[0]);
}

var VALID_RANK_BY = {
  desk_score: true,
  annualized_ror: true,
  ev_risk: true,
  ror: true,
  pop: true,
  theta_risk: true,
};

export var VALID_BIAS = {
  all: true,
  credit: true,
  debit: true,
  bullish: true,
  bearish: true,
  neutral: true,
};

export var NUM_FILTER_KEYS = [
  "minCredit",
  "minRor",
  "minPop",
  "maxWidth",
  "maxRisk",
  "deltaMin",
  "deltaMax",
  "minCrWidth",
  "minAnnRor",
  "maxSlippage",
  "minOi",
  "minVol",
];

export var COLUMNS = buildScreenerColumns({
  numOrNull: numOrNull,
  signedMoney: signedMoney,
  pctText: pctText,
  creditValue: creditValue,
  firstBreakeven: firstBreakeven,
});

export var COLUMN_BY_KEY = {};
COLUMNS.forEach(function (c) {
  COLUMN_BY_KEY[c.key] = c;
});

// ------------------------------------------------------------------ Preferences
export function defaultPrefs() {
  var cols = {};
  COLUMNS.forEach(function (c) {
    cols[c.key] = c.def;
  });
  return {
    mode: "best",
    strategy: "BULL_PUT_SPREAD",
    dte: "120",
    rankBy: "desk_score",
    bias: "all",
    preset: "all",
    filtersOpen: false,
    minCredit: "",
    minRor: "",
    minPop: "",
    maxWidth: "",
    maxRisk: "",
    deltaMin: "",
    deltaMax: "",
    minCrWidth: "",
    minAnnRor: "",
    maxSlippage: "",
    minOi: "",
    minVol: "",
    posNatural: false,
    outside1Sigma: false,
    live: false,
    showStatus: true,
    columns: cols,
    sort: { key: "score", dir: "desc" },
    filters: {},
  };
}

export function readPrefs() {
  var prefs = defaultPrefs();
  var p = readJsonPref(SCREENER_PREFS_KEY, null);
  if (!p || typeof p !== "object") return prefs;
  if (p.mode === "best" || p.mode === "selected" || p.mode === "all") prefs.mode = p.mode;
  if (typeof p.strategy === "string" && PRESET_STRATEGY_LABELS[p.strategy]) prefs.strategy = p.strategy;
  if (typeof p.dte === "string" && /^(\d+|\d+:\d+)$/.test(p.dte)) prefs.dte = p.dte;
  if (typeof p.rankBy === "string" && VALID_RANK_BY[p.rankBy]) prefs.rankBy = p.rankBy;
  if (typeof p.bias === "string" && VALID_BIAS[p.bias]) prefs.bias = p.bias;
  if (typeof p.preset === "string") prefs.preset = p.preset;
  if (typeof p.filtersOpen === "boolean") prefs.filtersOpen = p.filtersOpen;
  NUM_FILTER_KEYS.forEach(function (k) {
    if (typeof p[k] === "string" && (p[k] === "" || !Number.isNaN(Number(p[k])))) prefs[k] = p[k];
  });
  if (typeof p.posNatural === "boolean") prefs.posNatural = p.posNatural;
  if (typeof p.outside1Sigma === "boolean") prefs.outside1Sigma = p.outside1Sigma;
  if (typeof p.live === "boolean") prefs.live = p.live;
  if (typeof p.showStatus === "boolean") prefs.showStatus = p.showStatus;
  if (p.columns && typeof p.columns === "object") {
    COLUMNS.forEach(function (c) {
      if (typeof p.columns[c.key] === "boolean") prefs.columns[c.key] = p.columns[c.key];
    });
  }
  if (
    p.sort &&
    COLUMN_BY_KEY[p.sort.key] &&
    (p.sort.dir === "asc" || p.sort.dir === "desc")
  ) {
    prefs.sort = { key: p.sort.key, dir: p.sort.dir };
  }
  if (p.filters && typeof p.filters === "object") {
    COLUMNS.forEach(function (c) {
      var f = p.filters[c.key];
      if (!f || typeof f !== "object") return;
      var clean = {};
      ["q", "min", "max", "v"].forEach(function (k) {
        if (typeof f[k] === "string" && f[k] !== "") clean[k] = f[k];
      });
      if (Object.keys(clean).length) prefs.filters[c.key] = clean;
    });
  }
  return prefs;
}

export function writePrefs() {
  writeJsonPref(SCREENER_PREFS_KEY, S.prefs);
}

export function visibleColumns() {
  return COLUMNS.filter(function (c) {
    return S.prefs.columns[c.key];
  });
}

// ------------------------------------------------------------------ DOM helpers
export function h(tag, cls, text) {
  var node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

export function cardVisible() {
  return isPanelVisible(PANEL_ID);
}

export function liveWanted() {
  return Boolean(S.prefs && S.prefs.live && cardVisible());
}

export function lockBusy() {
  return Boolean(
    state.loading || state.watchlistBatchBusy || state.ledgerBusy || state.corridorBusy
  );
}

export function warn(msg, extra) {
  showBanner("warn", msg, Object.assign({}, BANNER_META, extra || {}));
}

// ------------------------------------------------------------------ Effective rows (live overlay)
export function effective(row) {
  var ov = S.overlay[row.row_id];
  if (!ov || row.status !== "ok" || ov.live_status === "not_live_budget") return row;
  var merged = Object.assign({}, row);
  OVERLAY_FIELDS.forEach(function (k) {
    var v = ov[k];
    if (v === null || v === undefined) return;
    if (Array.isArray(v) && !v.length) return;
    merged[k] = v;
  });
  return merged;
}

export function liveTags(row) {
  var ov = S.overlay[row.row_id];
  if (!ov || row.status !== "ok") return [];
  if (ov.live_status === "not_live_budget") return [{ cls: "is-budget", text: "not live (budget)" }];
  var tags = [];
  if (ov.live_status === "live") tags.push({ cls: "is-live", text: "live" });
  else tags.push({ cls: "is-noquotes", text: "no quotes" });
  if (ov.adjusted) tags.push({ cls: "is-adjusted", text: "adjusted" });
  return tags;
}

// ------------------------------------------------------------------ Filter / sort
export function filterNum(str) {
  if (str === undefined || str === null || str === "") return null;
  var n = Number(str);
  return Number.isNaN(n) ? null : n;
}

export function passesFilters(eff) {
  if (!matchesBiasFilter(eff, S.prefs.bias)) return false;
  var cols = visibleColumns();
  for (var i = 0; i < cols.length; i++) {
    var c = cols[i];
    var f = S.prefs.filters[c.key];
    if (!f) continue;
    if (c.type === "text") {
      if (f.q && String(c.text(eff)).toLowerCase().indexOf(f.q.toLowerCase()) === -1) return false;
    } else if (c.type === "expiry") {
      if (f.v && eff.short_expiry !== f.v) return false;
    } else if (c.type === "num") {
      var min = filterNum(f.min);
      var max = filterNum(f.max);
      if (min === null && max === null) continue;
      var v = c.sort(eff);
      if (v === null) return false;
      if (min !== null && v < min) return false;
      if (max !== null && v > max) return false;
    }
  }
  return true;
}

export function compareRows(a, b) {
  var col = COLUMN_BY_KEY[S.prefs.sort.key] || COLUMN_BY_KEY.ror;
  var dir = S.prefs.sort.dir === "asc" ? 1 : -1;
  var va = col.sort(a);
  var vb = col.sort(b);
  var aNull = va === null || va === undefined;
  var bNull = vb === null || vb === undefined;
  if (aNull && bNull) return a.row_id < b.row_id ? -1 : 1;
  if (aNull) return 1;
  if (bNull) return -1;
  var cmp;
  if (typeof va === "string" || typeof vb === "string") {
    cmp = String(va).localeCompare(String(vb));
  } else {
    cmp = va - vb;
  }
  if (cmp === 0) return a.row_id < b.row_id ? -1 : 1;
  return cmp * dir;
}

export function computeOrder() {
  var rows = [];
  S.rows.forEach(function (base) {
    if (base.status !== "ok" && !S.prefs.showStatus) return;
    var eff = effective(base);
    if (!passesFilters(eff)) return;
    rows.push(eff);
  });
  rows.sort(compareRows);
  S.order = rows.map(function (r) {
    return r.row_id;
  });
}

export function liveRowIds() {
  var ids = [];
  for (var i = 0; i < S.order.length && ids.length < LIVE_MAX_ROWS; i++) {
    var base = S.rowById[S.order[i]];
    if (base && base.status === "ok") ids.push(base.row_id);
  }
  return ids;
}
