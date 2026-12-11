/* IBKR Options Analyzer dashboard — Workspace modes (`screener`|`desk`|`portfolio`|`backtest`|`all`), panel visibility, and persistence. */

import {
  DEFAULT_PANEL_VISIBILITY,
  DEFAULT_WORKSPACE_MODE,
  PANEL_VISIBILITY_KEY,
  WORKSPACE_MODE_KEY,
  WORKSPACE_PANEL_SETS,
  cloneDefaultPanelVisibility,
  dom,
  state,
} from "./state.js";
import {
  themeVars,
  writeJsonPref,
  writePref,
} from "./helpers.js";
import {
  loadUiSettings,
  removePref,
  updateUiSettings,
} from "./settings_store.js";
import {
  purgeCharts,
  renderAnomaliesChart,
  renderGreeksChart,
  renderIvSmileChart,
  renderWallsChart,
} from "./charts.js";

var panelLifecycles = {};

export function registerPanelLifecycle(panelId, hooks) {
  if (!panelId || !hooks || typeof hooks !== "object") return;
  if (!panelLifecycles[panelId]) panelLifecycles[panelId] = [];
  panelLifecycles[panelId].push(hooks);
}

function invokePanelHooks(panelId, method, arg1, arg2) {
  var list = panelLifecycles[panelId];
  if (!list || !list.length) return;
  for (var i = 0; i < list.length; i++) {
    var fn = list[i] && list[i][method];
    if (typeof fn === "function") {
      fn(arg1, arg2);
    }
  }
}

// ------------------------------------------------------------------ Panel Visibility
export function readPanelVisibility() {
  var next = cloneDefaultPanelVisibility();
  var parsed = loadUiSettings().panelVisibility;
  if (!parsed || typeof parsed !== "object") return next;
  Object.keys(DEFAULT_PANEL_VISIBILITY).forEach(function (panelId) {
    if (typeof parsed[panelId] === "boolean") {
      next[panelId] = parsed[panelId];
    }
  });
  return next;
}

function writePanelVisibility(vis) {
  updateUiSettings({ panelVisibility: vis });
  writeJsonPref(PANEL_VISIBILITY_KEY, vis);
}

function clearPanelVisibilityOverrides() {
  updateUiSettings({ panelVisibility: cloneDefaultPanelVisibility() });
  removePref(PANEL_VISIBILITY_KEY);
}

var VALID_WORKSPACE_MODES = ["screener", "desk", "portfolio", "backtest", "all"];

export function normalizeWorkspaceMode(rawMode) {
  var val = String(rawMode || "").trim().toLowerCase();
  return VALID_WORKSPACE_MODES.indexOf(val) >= 0 ? val : DEFAULT_WORKSPACE_MODE;
}

export function isPanelInWorkspace(panelId, mode) {
  var m = normalizeWorkspaceMode(mode);
  var allowed = WORKSPACE_PANEL_SETS[m] || WORKSPACE_PANEL_SETS[DEFAULT_WORKSPACE_MODE];
  return allowed.indexOf(panelId) >= 0;
}

export function workspaceForPanel(panelId) {
  if (panelId === "best_option") return "screener";
  if (panelId === "trade_ledger" || panelId === "portfolio_advisor") return "portfolio";
  if (panelId === "backtest") return "backtest";
  return "desk";
}

export function readWorkspaceMode() {
  var mode = normalizeWorkspaceMode(loadUiSettings().workspaceMode);
  if (mode === "all" && !state.showAllTab) {
    return DEFAULT_WORKSPACE_MODE;
  }
  return mode;
}

function writeWorkspaceMode(mode) {
  var norm = normalizeWorkspaceMode(mode);
  updateUiSettings({ workspaceMode: norm });
  writePref(WORKSPACE_MODE_KEY, norm);
}

export function isPanelVisible(panelId) {
  var mode = normalizeWorkspaceMode(state.workspaceMode);
  if (!isPanelInWorkspace(panelId, mode)) {
    return false;
  }
  if (mode === "screener" || mode === "portfolio" || mode === "backtest") {
    return true;
  }
  if (!state.panelVisibility || typeof state.panelVisibility[panelId] !== "boolean") {
    return Boolean(DEFAULT_PANEL_VISIBILITY[panelId]);
  }
  return state.panelVisibility[panelId];
}

export function syncWorkspaceTabsUI(mode) {
  var activeMode = mode || normalizeWorkspaceMode(state.workspaceMode);
  if (typeof document !== "undefined" && document.documentElement) {
    document.documentElement.setAttribute("data-workspace-mode", activeMode);
    document.documentElement.setAttribute(
      "data-show-kpi-strip",
      state.showKpiStrip ? "true" : "false"
    );
  }
  var buttons = document.querySelectorAll("[data-workspace-tab]");
  for (var i = 0; i < buttons.length; i++) {
    var btn = buttons[i];
    var tabMode = btn.getAttribute("data-workspace-tab");
    if (tabMode === "all") {
      btn.hidden = !state.showAllTab;
    }
    var active = tabMode === activeMode;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  }
}

function syncPanelVisibilityUI(vis) {
  var mode = normalizeWorkspaceMode(state.workspaceMode);
  syncWorkspaceTabsUI(mode);
  var settingChecks = document.querySelectorAll("[data-setting-panel]");
  for (var i = 0; i < settingChecks.length; i++) {
    var cb = settingChecks[i];
    var target = cb.getAttribute("data-setting-panel");
    if (!target) continue;
    cb.checked = Boolean(vis[target]);
  }
  var cards = document.querySelectorAll(".chart-grid .panel-card[data-panel-id]");
  for (var j = 0; j < cards.length; j++) {
    var card = cards[j];
    var pid = card.getAttribute("data-panel-id");
    if (!pid) continue;
    card.classList.toggle("is-hidden", !isPanelVisible(pid));
  }
}

function renderPanelChartById(panelId, data, t) {
  if (!data || !isPanelVisible(panelId)) return;
  var theme = t || themeVars();
  if (panelId === "walls") renderWallsChart(data, theme);
  else if (panelId === "iv_smile") renderIvSmileChart(data, theme);
  else if (panelId === "anomalies") renderAnomaliesChart(data, theme);
  else if (panelId === "greeks") renderGreeksChart(data, theme);
  else invokePanelHooks(panelId, "onShow", theme, data);
}

export function applyPanelVisibility(nextVis, options) {
  var opts = options || {};
  var normalized = cloneDefaultPanelVisibility();
  Object.keys(DEFAULT_PANEL_VISIBILITY).forEach(function (pid) {
    normalized[pid] =
      typeof nextVis[pid] === "boolean"
        ? nextVis[pid]
        : DEFAULT_PANEL_VISIBILITY[pid];
  });

  if (!normalized.corridor) {
    invokePanelHooks("corridor", "onHide");
  }
  if (!normalized.portfolio_advisor) {
    invokePanelHooks("portfolio_advisor", "onHide");
  }

  var revealed = [];
  Object.keys(DEFAULT_PANEL_VISIBILITY).forEach(function (pid) {
    if (!normalized[pid]) return;
    var card = document.querySelector(
      '.chart-grid .panel-card[data-panel-id="' + pid + '"]'
    );
    var wasHidden = card
      ? card.classList.contains("is-hidden")
      : !isPanelVisible(pid);
    if (wasHidden) {
      revealed.push(pid);
    }
  });

  var wasBestOption = isPanelVisible("best_option");
  state.panelVisibility = normalized;
  var nowBestOption = isPanelVisible("best_option");
  syncPanelVisibilityUI(normalized);
  if (wasBestOption !== nowBestOption) {
    document.dispatchEvent(
      new CustomEvent("ibkr:panel-visibility", {
        detail: { panelId: "best_option", visible: nowBestOption },
      })
    );
  }

  if (opts.clearOverrides) {
    clearPanelVisibilityOverrides();
  } else if (opts.persist) {
    writePanelVisibility(normalized);
  }

  if (revealed.length && !opts.skipRender) {
    scheduleRevealedPanelRenders(revealed);
  }
}

function scheduleRevealedPanelRenders(revealed) {
  if (!revealed || !revealed.length) return;
  window.requestAnimationFrame(function () {
    var t = themeVars();
    for (var i = 0; i < revealed.length; i++) {
      var pid = revealed[i];
      if (!isPanelVisible(pid)) continue;
      var card = document.querySelector(
        '.chart-grid .panel-card[data-panel-id="' + pid + '"]'
      );
      if (card && card.classList.contains("is-hidden")) continue;
      if (pid === "walls" || pid === "iv_smile" || pid === "anomalies" || pid === "greeks") {
        if (state.chainData) {
          renderPanelChartById(pid, state.chainData, t);
        }
      } else {
        invokePanelHooks(pid, "onShow", t, state.chainData);
      }
      var canvasEls = card ? card.querySelectorAll(".chart-canvas") : [];
      if (window.Plotly && window.Plotly.Plots) {
        for (var c = 0; c < canvasEls.length; c++) {
          if (canvasEls[c] && canvasEls[c].data && !canvasEls[c].hidden) {
            window.Plotly.Plots.resize(canvasEls[c]);
          }
        }
      }
    }
  });
}

export function applyWorkspaceMode(nextMode, options) {
  var opts = options || {};
  var mode = normalizeWorkspaceMode(nextMode);
  if (mode === "all" && !state.showAllTab) {
    mode = DEFAULT_WORKSPACE_MODE;
  }
  var wasVisible = {};
  Object.keys(DEFAULT_PANEL_VISIBILITY).forEach(function (pid) {
    wasVisible[pid] = isPanelVisible(pid);
  });

  state.workspaceMode = mode;
  if (opts.persist !== false) {
    writeWorkspaceMode(mode);
  }

  var corridorNowVisible = isPanelVisible("corridor");
  if (wasVisible.corridor && !corridorNowVisible) {
    invokePanelHooks("corridor", "onHide");
  }
  var portfolioNowVisible = isPanelVisible("portfolio_advisor");
  if (wasVisible.portfolio_advisor && !portfolioNowVisible) {
    invokePanelHooks("portfolio_advisor", "onHide");
  }

  syncPanelVisibilityUI(state.panelVisibility);

  var bestNowVisible = isPanelVisible("best_option");
  if (wasVisible.best_option !== bestNowVisible) {
    document.dispatchEvent(
      new CustomEvent("ibkr:panel-visibility", {
        detail: { panelId: "best_option", visible: bestNowVisible },
      })
    );
  }

  if (!opts.skipRender) {
    var revealed = Object.keys(DEFAULT_PANEL_VISIBILITY).filter(function (pid) {
      return !wasVisible[pid] && isPanelVisible(pid);
    });
    scheduleRevealedPanelRenders(revealed);
  }
}

export function ensurePanelVisible(panelId) {
  if (!isPanelInWorkspace(panelId, state.workspaceMode)) {
    applyWorkspaceMode(workspaceForPanel(panelId), { persist: true });
  }
  if (!isPanelVisible(panelId)) {
    var nextVis = Object.assign({}, state.panelVisibility);
    nextVis[panelId] = true;
    applyPanelVisibility(nextVis, { persist: true });
  }
}

export function renderAllCharts(data) {
  if (!data) {
    purgeCharts();
    return;
  }
  var t = themeVars();
  if (isPanelVisible("walls")) renderWallsChart(data, t);
  if (isPanelVisible("iv_smile")) renderIvSmileChart(data, t);
  if (isPanelVisible("anomalies")) renderAnomaliesChart(data, t);
  if (isPanelVisible("greeks")) renderGreeksChart(data, t);
  if (isPanelVisible("corridor")) {
    invokePanelHooks("corridor", "onRender", t, data);
  }
  if (isPanelVisible("strategy")) {
    invokePanelHooks("strategy", "onRender", t, data);
  }
}
