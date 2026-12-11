/* IBKR Options Analyzer dashboard — Unified browser settings store (`ibkr_ui_settings_v1`) with legacy migration. */

import {
  BACKTEST_SPLIT_KEY,
  DEFAULT_PANEL_VISIBILITY,
  DEFAULT_WORKSPACE_MODE,
  LEDGER_PREFS_KEY,
  LEDGER_SPLIT_KEY,
  PANEL_VISIBILITY_KEY,
  PULL_PREFS_KEY,
  SCREENER_PREFS_KEY,
  STRATEGY_AUTO_POPULATE_KEY,
  TABLE_SORT_KEY,
  WATCHLIST_SELECTION_KEY,
  WORKSPACE_MODE_KEY,
  cloneDefaultPanelVisibility,
} from "./state.js";

export var UI_SETTINGS_KEY = "ibkr_ui_settings_v1";
export var UI_THEME_KEY = "ibkr_options_theme";
export var GRID_LAYOUT_KEY = "ibkr_chart_grid_layout_v1";
export var ALLOWED_LIVE_INTERVALS = [1, 3, 5, 10, 60];
export var DEFAULT_LIVE_INTERVAL_SEC = 3;

export function normalizeLiveStreamInterval(raw) {
  var num = Number(raw);
  return ALLOWED_LIVE_INTERVALS.indexOf(num) >= 0 ? num : DEFAULT_LIVE_INTERVAL_SEC;
}
var WALLS_VIEW_KEY = "ibkr_walls_view";
var WALLS_METRIC_KEY = "ibkr_walls_metric";
var WALLS_SPLIT_DTE_KEY = "ibkr_walls_split_dte";
var WALLS_SHOW_ANOMALIES_KEY = "ibkr_walls_show_anomalies";

export var LEGACY_PREF_KEYS = [
  UI_THEME_KEY,
  WORKSPACE_MODE_KEY,
  PANEL_VISIBILITY_KEY,
  GRID_LAYOUT_KEY,
  PULL_PREFS_KEY,
  WALLS_VIEW_KEY,
  WALLS_METRIC_KEY,
  WALLS_SPLIT_DTE_KEY,
  WALLS_SHOW_ANOMALIES_KEY,
  STRATEGY_AUTO_POPULATE_KEY,
  TABLE_SORT_KEY,
  LEDGER_PREFS_KEY,
  LEDGER_SPLIT_KEY,
  BACKTEST_SPLIT_KEY,
  SCREENER_PREFS_KEY,
  WATCHLIST_SELECTION_KEY,
];

export function readPref(key, fallback) {
  try {
    var val = window.localStorage.getItem(key);
    return val !== null ? val : fallback;
  } catch (_err) {
    return fallback;
  }
}

export function writePref(key, value) {
  try {
    window.localStorage.setItem(key, String(value));
  } catch (_err) {
    /* ignore */
  }
}

export function removePref(key) {
  try {
    window.localStorage.removeItem(key);
  } catch (_err) {
    /* ignore */
  }
}

export function readJsonPref(key, fallback) {
  try {
    var raw = window.localStorage.getItem(key);
    if (!raw) return fallback;
    return JSON.parse(raw);
  } catch (_err) {
    return fallback;
  }
}

export function writeJsonPref(key, value) {
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch (_err) {
    /* ignore */
  }
}

export function defaultUiSettings() {
  return {
    version: 1,
    theme: null,
    workspaceMode: DEFAULT_WORKSPACE_MODE,
    showKpiStrip: false,
    showAllTab: false,
    panelVisibility: cloneDefaultPanelVisibility(),
    gridLayout: {},
    pullPrefs: {},
    defaultDteWindow: "120",
    wallsView: "ladder",
    wallsMetric: "auto",
    wallsSplitDte: false,
    wallsShowAnomalies: true,
    strategyAutoPopulate: true,
    corridorAutoReprice: false,
    corridorWindow: null,
    ledgerPrefs: null,
    ledgerSplitPct: null,
    backtestSplitPct: null,
    backtestDefaults: {
      initialCapital: 10000,
      commission: 0.65,
      priceBasis: "AUTO_MID_LAST_CLOSE",
      closeMode: "MID",
    },
    screenerPrefs: null,
    chainTableSort: null,
    watchlistSelection: null,
    aiPromptLanguage: "en",
    liveStreamIntervalSec: DEFAULT_LIVE_INTERVAL_SEC,
  };
}

function normalizeVisibilityMap(raw) {
  var next = cloneDefaultPanelVisibility();
  if (!raw || typeof raw !== "object") return next;
  Object.keys(DEFAULT_PANEL_VISIBILITY).forEach(function (pid) {
    if (typeof raw[pid] === "boolean") next[pid] = raw[pid];
  });
  return next;
}

function migrateLegacySettings() {
  var migrated = defaultUiSettings();
  var foundAny = false;

  var theme = readPref(UI_THEME_KEY, null);
  if (theme === "print" || theme === "terminal") {
    migrated.theme = theme;
    foundAny = true;
  }
  var ws = readPref(WORKSPACE_MODE_KEY, null);
  if (ws) {
    migrated.workspaceMode = ws === "all" && !migrated.showAllTab ? DEFAULT_WORKSPACE_MODE : ws;
    foundAny = true;
  }
  var vis = readJsonPref(PANEL_VISIBILITY_KEY, null);
  if (vis && typeof vis === "object") {
    migrated.panelVisibility = normalizeVisibilityMap(vis);
    foundAny = true;
  }
  var grid = readJsonPref(GRID_LAYOUT_KEY, null);
  if (grid && typeof grid === "object") {
    migrated.gridLayout = grid;
    foundAny = true;
  }
  var pull = readJsonPref(PULL_PREFS_KEY, null);
  if (pull && typeof pull === "object") {
    migrated.pullPrefs = pull;
    foundAny = true;
  }
  var wv = readPref(WALLS_VIEW_KEY, null);
  if (wv === "ladder" || wv === "grouped") {
    migrated.wallsView = wv;
    foundAny = true;
  }
  var wm = readPref(WALLS_METRIC_KEY, null);
  if (wm) {
    migrated.wallsMetric = wm;
    foundAny = true;
  }
  var wSplit = readPref(WALLS_SPLIT_DTE_KEY, null);
  if (wSplit === "true" || wSplit === "false") {
    migrated.wallsSplitDte = wSplit === "true";
    foundAny = true;
  }
  var wAnom = readPref(WALLS_SHOW_ANOMALIES_KEY, null);
  if (wAnom === "true" || wAnom === "false") {
    migrated.wallsShowAnomalies = wAnom === "true";
    foundAny = true;
  }
  var stratAuto = readPref(STRATEGY_AUTO_POPULATE_KEY, null);
  if (stratAuto === "true" || stratAuto === "false") {
    migrated.strategyAutoPopulate = stratAuto === "true";
    foundAny = true;
  }
  var sortPref = readJsonPref(TABLE_SORT_KEY, null);
  if (sortPref && typeof sortPref === "object") {
    migrated.chainTableSort = sortPref;
    foundAny = true;
  }
  var ledgerPrefs = readJsonPref(LEDGER_PREFS_KEY, null);
  if (ledgerPrefs && typeof ledgerPrefs === "object") {
    migrated.ledgerPrefs = ledgerPrefs;
    foundAny = true;
  }
  var lSplit = readPref(LEDGER_SPLIT_KEY, null);
  if (lSplit !== null && !Number.isNaN(Number(lSplit))) {
    migrated.ledgerSplitPct = Number(lSplit);
    foundAny = true;
  }
  var bSplit = readPref(BACKTEST_SPLIT_KEY, null);
  if (bSplit !== null && !Number.isNaN(Number(bSplit))) {
    migrated.backtestSplitPct = Number(bSplit);
    foundAny = true;
  }
  var scPrefs = readJsonPref(SCREENER_PREFS_KEY, null);
  if (scPrefs && typeof scPrefs === "object") {
    migrated.screenerPrefs = scPrefs;
    foundAny = true;
  }
  var wlSel = readJsonPref(WATCHLIST_SELECTION_KEY, null);
  if (wlSel && typeof wlSel === "object") {
    migrated.watchlistSelection = wlSel;
    foundAny = true;
  }

  if (foundAny) {
    writeJsonPref(UI_SETTINGS_KEY, migrated);
  }
  return migrated;
}

export function loadUiSettings() {
  var defaults = defaultUiSettings();
  var stored = readJsonPref(UI_SETTINGS_KEY, null);
  if (stored && typeof stored === "object" && stored.version === 1) {
    return Object.assign({}, defaults, stored, {
      liveStreamIntervalSec: normalizeLiveStreamInterval(stored.liveStreamIntervalSec),
      panelVisibility: normalizeVisibilityMap(stored.panelVisibility),
      backtestDefaults: Object.assign(
        {},
        defaults.backtestDefaults,
        stored.backtestDefaults && typeof stored.backtestDefaults === "object"
          ? stored.backtestDefaults
          : {}
      ),
    });
  }
  return migrateLegacySettings();
}

export function saveUiSettings(nextSettings) {
  var defaults = defaultUiSettings();
  var merged = Object.assign({}, defaults, nextSettings || {}, { version: 1 });
  merged.liveStreamIntervalSec = normalizeLiveStreamInterval(merged.liveStreamIntervalSec);
  writeJsonPref(UI_SETTINGS_KEY, merged);
  return merged;
}

export function updateUiSettings(patch) {
  var current = loadUiSettings();
  var p = patch && typeof patch === "object" ? patch : {};
  var next = Object.assign({}, current, p);
  if (p.backtestDefaults && typeof p.backtestDefaults === "object") {
    next.backtestDefaults = Object.assign({}, current.backtestDefaults, p.backtestDefaults);
  }
  return saveUiSettings(next);
}
