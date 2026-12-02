/* IBKR Options Analyzer dashboard — Shared control-bar, pull-scope, and capability helpers + utility barrel. */

import {
  PULL_PREFS_KEY,
  STRATEGY_AUTO_POPULATE_KEY,
  bootstrap,
  dom,
  state,
} from "./state.js";
import {
  readJsonPref,
  readPref,
  removePref,
  writeJsonPref,
  writePref,
} from "./settings_store.js";
import {
  PRESET_STRATEGY_LABELS,
  escapeHtml,
  extractApiErrorMessage,
  fmtInt,
  fmtMoney,
  fmtNum,
  fmtPct,
  fmtPlainMoney,
  formatExpiryIso,
  formatRangeShort,
  formatStepShort,
  formatStrategyShortLabel,
  formatStrikeShort,
  partialReasonLabel,
  signedMoney,
} from "./format.js";
import { currentTheme, themeVars, updateThemeToggleLabel } from "./plotly_helpers.js";
import {
  DTE_BUCKET_DEFS,
  buildRefreshDtePayload,
  computeResolvedCorridorExpiry,
  defaultIncludeShortDte,
  defaultPrimaryDteMax,
  defaultPrimaryDteMin,
  formatAutoFollowLabel,
  formatCorridorAutoFollowLabel,
  matchesDteFilterValue,
  parseDashboardDteWindow,
  resolveCorridorExpiryInfo,
  resolveCorridorTargetExpiry,
  resolveGoverningExpiry,
  resolveGoverningExpiryInfo,
  resolveStrategyTargetExpiry,
  snapDteValueToExpiries,
  sortedChainExpiries,
  syncAutoFollowOptionLabels,
} from "./expiry.js";
import { clearAlertBanner, showBanner } from "./banners.js";
import {
  buildLogoBadge,
  logoMonogramColor,
  populateLogoBadge,
  syncActiveTickerLogo,
} from "./logos.js";

export {
  DTE_BUCKET_DEFS,
  PRESET_STRATEGY_LABELS,
  buildLogoBadge,
  buildRefreshDtePayload,
  clearAlertBanner,
  computeResolvedCorridorExpiry,
  currentTheme,
  defaultIncludeShortDte,
  defaultPrimaryDteMax,
  defaultPrimaryDteMin,
  escapeHtml,
  extractApiErrorMessage,
  fmtInt,
  fmtMoney,
  fmtNum,
  fmtPct,
  fmtPlainMoney,
  formatAutoFollowLabel,
  formatCorridorAutoFollowLabel,
  formatExpiryIso,
  formatRangeShort,
  formatStepShort,
  formatStrategyShortLabel,
  formatStrikeShort,
  logoMonogramColor,
  matchesDteFilterValue,
  parseDashboardDteWindow,
  partialReasonLabel,
  populateLogoBadge,
  readJsonPref,
  readPref,
  removePref,
  resolveCorridorExpiryInfo,
  resolveCorridorTargetExpiry,
  resolveGoverningExpiry,
  resolveGoverningExpiryInfo,
  resolveStrategyTargetExpiry,
  showBanner,
  signedMoney,
  snapDteValueToExpiries,
  sortedChainExpiries,
  syncActiveTickerLogo,
  syncAutoFollowOptionLabels,
  themeVars,
  updateThemeToggleLabel,
  writeJsonPref,
  writePref,
};

export function isStrategyAutoPopulateEnabled() {
  if (dom.strategyAutoPopulate) {
    return Boolean(dom.strategyAutoPopulate.checked);
  }
  return readPref(STRATEGY_AUTO_POPULATE_KEY, "true") !== "false";
}

export function syncStrategyAutoPopulateUI() {
  if (!dom.strategyAutoPopulate) return;
  dom.strategyAutoPopulate.checked = readPref(STRATEGY_AUTO_POPULATE_KEY, "true") !== "false";
}

function readPullPrefsMap() {
  var parsed = readJsonPref(PULL_PREFS_KEY, null);
  return parsed && typeof parsed === "object" ? parsed : {};
}

export function readTickerPullPrefs(ticker) {
  var key = String(ticker || "").trim().toUpperCase();
  if (!key) return null;
  var map = readPullPrefsMap();
  return map[key] && typeof map[key] === "object" ? map[key] : null;
}

export function writeTickerPullPrefs(ticker) {
  var key = String(ticker || "").trim().toUpperCase();
  if (!key) return;
  var map = readPullPrefsMap();
  map[key] = {
    range_pct: dom.rangeSelect ? String(dom.rangeSelect.value || "0.20") : "0.20",
    strike_step: dom.stepSelect ? String(dom.stepSelect.value || "auto") : "auto",
    dte_max: dom.dteMaxSelect ? String(dom.dteMaxSelect.value || "120") : "120",
    include_short_dte: dom.includeShortDteToggle
      ? Boolean(dom.includeShortDteToggle.checked)
      : defaultIncludeShortDte(),
  };
  writeJsonPref(PULL_PREFS_KEY, map);
}

function selectHasEnabledOption(selectEl, targetVal) {
  if (!selectEl || !targetVal) return false;
  for (var i = 0; i < selectEl.options.length; i++) {
    var opt = selectEl.options[i];
    if (opt.value === String(targetVal) && !opt.disabled) {
      return true;
    }
  }
  return false;
}

export function applyTickerPullPrefsToControls(ticker) {
  var prefs = readTickerPullPrefs(ticker);
  if (!prefs) {
    if (dom.includeShortDteToggle) {
      dom.includeShortDteToggle.checked = defaultIncludeShortDte();
    }
    return false;
  }
  var applied = false;
  if (dom.rangeSelect && prefs.range_pct && selectHasEnabledOption(dom.rangeSelect, prefs.range_pct)) {
    dom.rangeSelect.value = String(prefs.range_pct);
    applied = true;
  }
  if (dom.stepSelect && prefs.strike_step && selectHasEnabledOption(dom.stepSelect, prefs.strike_step)) {
    dom.stepSelect.value = String(prefs.strike_step);
    applied = true;
  }
  if (dom.dteMaxSelect && prefs.dte_max && selectHasEnabledOption(dom.dteMaxSelect, prefs.dte_max)) {
    dom.dteMaxSelect.value = String(prefs.dte_max);
    applied = true;
  }
  if (dom.includeShortDteToggle) {
    if (typeof prefs.include_short_dte === "boolean") {
      dom.includeShortDteToggle.checked = prefs.include_short_dte;
      applied = true;
    } else {
      dom.includeShortDteToggle.checked = defaultIncludeShortDte();
    }
  }
  syncPullScopeSummary();
  return applied;
}

export function buildActivePullScopeText() {
  var stepTxt =
    dom.stepSelect && dom.stepSelect.value === "auto"
      ? "Auto"
      : dom.stepSelect
        ? formatStepShort(Number(dom.stepSelect.value))
        : "Auto";
  var rangeTxt = dom.rangeSelect ? formatRangeShort(Number(dom.rangeSelect.value || 0.2)) : "\u00B120%";
  var dteWin = parseDashboardDteWindow(dom.dteMaxSelect ? dom.dteMaxSelect.value : "120");
  var shortSuffix =
    !dteWin.isShortIncluded && dom.includeShortDteToggle && dom.includeShortDteToggle.checked
      ? " (+0\u201329d)"
      : "";
  return "Step " + stepTxt + " | " + rangeTxt + " | " + dteWin.label + shortSuffix;
}

export function syncPullScopeSummary() {
  if (!dom.pullScopeSummary) return;
  var stepTxt =
    dom.stepSelect && dom.stepSelect.value === "auto"
      ? "Auto"
      : dom.stepSelect
        ? formatStepShort(Number(dom.stepSelect.value))
        : "Auto";
  var rangeTxt = dom.rangeSelect ? formatRangeShort(Number(dom.rangeSelect.value || 0.2)) : "\u00B120%";
  var dteWin = parseDashboardDteWindow(dom.dteMaxSelect ? dom.dteMaxSelect.value : "120");
  var shortSuffix =
    !dteWin.isShortIncluded && dom.includeShortDteToggle && dom.includeShortDteToggle.checked
      ? " (+0\u201329d)"
      : "";
  dom.pullScopeSummary.textContent =
    stepTxt + " \u2022 " + rangeTxt + " \u2022 " + dteWin.label + shortSuffix;
}

export function formatPullScopeSummary(meta) {
  if (!meta) return "Range \u2014 \u2022 Step \u2014";
  var rangeTxt =
    meta.range_pct !== null && meta.range_pct !== undefined
      ? formatRangeShort(meta.range_pct)
      : "\u2014";
  var stepTxt =
    meta.strike_step !== null && meta.strike_step !== undefined
      ? formatStepShort(meta.strike_step) + " step"
      : "\u2014 step";
  if (
    meta.requested_strike_step !== null &&
    meta.requested_strike_step !== undefined &&
    meta.strike_step !== null &&
    meta.strike_step !== undefined &&
    Math.abs(Number(meta.requested_strike_step) - Number(meta.strike_step)) > 1e-4
  ) {
    stepTxt += " (req " + formatStepShort(meta.requested_strike_step) + ")";
  }
  return rangeTxt + " \u2022 " + stepTxt;
}

function resetSelectCapabilities(selectEl) {
  if (!selectEl) return;
  var stale = selectEl.querySelectorAll(
    'option[data-pulled-temp="true"], option[data-exchange-native="true"]'
  );
  for (var s = 0; s < stale.length; s++) {
    stale[s].parentNode.removeChild(stale[s]);
  }
  for (var i = 0; i < selectEl.options.length; i++) {
    var opt = selectEl.options[i];
    if (!opt.dataset.baseLabel) {
      opt.dataset.baseLabel = opt.textContent.trim();
    }
    opt.disabled = false;
    opt.textContent = opt.dataset.baseLabel;
  }
}

function applySelectCapabilityList(selectEl, availableVals, labelFn) {
  if (!selectEl) return;
  var prevVal = selectEl.value;
  resetSelectCapabilities(selectEl);
  if (!Array.isArray(availableVals) || !availableVals.length) {
    if (prevVal && selectEl.querySelector('option[value="' + prevVal + '"]')) {
      selectEl.value = prevVal;
    }
    return;
  }

  var supported = [];
  for (var a = 0; a < availableVals.length; a++) {
    var num = Number(availableVals[a]);
    if (!Number.isNaN(num) && num > 0) {
      supported.push(num);
    }
  }
  if (!supported.length) return;

  for (var k = 0; k < supported.length; k++) {
    var val = supported[k];
    var found = false;
    for (var j = 0; j < selectEl.options.length; j++) {
      var existing = selectEl.options[j];
      if (existing.value === "auto") continue;
      if (Math.abs(Number(existing.value) - val) < 1e-4) {
        found = true;
        break;
      }
    }
    if (!found) {
      var nativeOpt = document.createElement("option");
      nativeOpt.value = String(val);
      var nativeLabel = labelFn(val);
      nativeOpt.textContent = nativeLabel;
      nativeOpt.dataset.baseLabel = nativeLabel;
      nativeOpt.setAttribute("data-exchange-native", "true");
      selectEl.appendChild(nativeOpt);
    }
  }

  var firstEnabledVal = null;
  var hasAuto = false;
  for (var i = 0; i < selectEl.options.length; i++) {
    var opt = selectEl.options[i];
    if (opt.value === "auto") {
      hasAuto = true;
      continue;
    }
    var optNum = Number(opt.value);
    var isSupported = false;
    for (var m = 0; m < supported.length; m++) {
      if (Math.abs(supported[m] - optNum) < 1e-4) {
        isSupported = true;
        break;
      }
    }
    opt.disabled = !isSupported;
    opt.textContent = isSupported
      ? opt.dataset.baseLabel
      : opt.dataset.baseLabel + " (N/A)";
    if (isSupported && firstEnabledVal === null) {
      firstEnabledVal = opt.value;
    }
  }

  if (prevVal) {
    selectEl.value = prevVal;
  }
  var activeOpt = selectEl.options[selectEl.selectedIndex];
  if (!activeOpt || activeOpt.disabled) {
    selectEl.value = hasAuto ? "auto" : firstEnabledVal || "";
  }
}

export function resetControlCapabilities() {
  resetSelectCapabilities(dom.rangeSelect);
  resetSelectCapabilities(dom.stepSelect);
  if (dom.stepSelect && !dom.stepSelect.value) {
    dom.stepSelect.value = "auto";
  }
  syncPullScopeSummary();
}

export function syncControlCapabilities(caps) {
  if (!caps) {
    resetControlCapabilities();
    return;
  }
  applySelectCapabilityList(dom.rangeSelect, caps.available_range_pcts, formatRangeShort);
  applySelectCapabilityList(dom.stepSelect, caps.available_strike_steps, formatStepShort);
  syncPullScopeSummary();
}

function syncSelectToNumeric(selectEl, targetVal, labelFn) {
  if (!selectEl) return;
  var stale = selectEl.querySelectorAll('option[data-pulled-temp="true"]');
  for (var s = 0; s < stale.length; s++) {
    stale[s].parentNode.removeChild(stale[s]);
  }
  if (targetVal === null || targetVal === undefined || Number.isNaN(Number(targetVal))) {
    return;
  }
  var numTarget = Number(targetVal);
  for (var i = 0; i < selectEl.options.length; i++) {
    var opt = selectEl.options[i];
    if (opt.value === "auto") continue;
    if (Math.abs(Number(opt.value) - numTarget) < 1e-4) {
      if (opt.disabled) {
        opt.disabled = false;
        opt.textContent = opt.dataset.baseLabel || opt.textContent;
      }
      selectEl.value = opt.value;
      return;
    }
  }
  var customOpt = document.createElement("option");
  customOpt.value = String(numTarget);
  customOpt.textContent = labelFn(numTarget) + " (pulled)";
  customOpt.setAttribute("data-pulled-temp", "true");
  customOpt.selected = true;
  selectEl.appendChild(customOpt);
}

export function syncControlsFromMeta(meta, options) {
  var opts = options || {};
  if (!meta) {
    resetControlCapabilities();
    return;
  }
  syncControlCapabilities(meta);
  var tickerKey = meta.underlying || state.ticker;
  var savedPrefs = readTickerPullPrefs(tickerKey);
  if (opts.fromRefresh || !savedPrefs || !savedPrefs.range_pct) {
    syncSelectToNumeric(dom.rangeSelect, meta.range_pct, formatRangeShort);
  } else {
    applyTickerPullPrefsToControls(tickerKey);
  }
  syncPullScopeSummary();
}

export function setActiveTickerUI(ticker) {
  if (dom.watchlistActive) {
    dom.watchlistActive.textContent = ticker;
  }
  if (dom.stickyTicker) {
    dom.stickyTicker.textContent = ticker;
  }
  syncActiveTickerLogo(ticker);
  if (dom.watchlistRows) {
    var rows = dom.watchlistRows.querySelectorAll("[data-wl-row]");
    for (var i = 0; i < rows.length; i++) {
      rows[i].classList.toggle("is-active", rows[i].getAttribute("data-wl-row") === ticker);
    }
  }
  updateExportLink();
}

export function updateExportLink() {
  if (!dom.exportCsvBtn) return;
  var url = "/api/csv/" + encodeURIComponent(state.ticker);
  if (state.snapshotId) {
    url += "?snapshot_id=" + encodeURIComponent(state.snapshotId);
  }
  dom.exportCsvBtn.setAttribute("href", url);
}

export function configuredDefaultMdType() {
  if (
    state.status &&
    state.status.default_market_data_type !== null &&
    state.status.default_market_data_type !== undefined
  ) {
    return Number(state.status.default_market_data_type);
  }
  if (
    bootstrap.defaultMarketDataType !== null &&
    bootstrap.defaultMarketDataType !== undefined
  ) {
    return Number(bootstrap.defaultMarketDataType);
  }
  return 3;
}

export function configuredFallbackMdType() {
  if (
    state.status &&
    state.status.fallback_market_data_type !== null &&
    state.status.fallback_market_data_type !== undefined
  ) {
    return Number(state.status.fallback_market_data_type);
  }
  if (
    bootstrap.fallbackMarketDataType !== null &&
    bootstrap.fallbackMarketDataType !== undefined
  ) {
    return Number(bootstrap.fallbackMarketDataType);
  }
  return configuredDefaultMdType() <= 2 ? 2 : 4;
}

export function configuredMarketDataMode() {
  if (state.status && state.status.market_data_mode) {
    return String(state.status.market_data_mode).toUpperCase();
  }
  if (bootstrap.marketDataMode) {
    return String(bootstrap.marketDataMode).toUpperCase();
  }
  return configuredDefaultMdType() <= 2 ? "LIVE" : "DELAYED";
}

export function activeStatusMdType() {
  if (
    state.status &&
    state.status.active_market_data_type !== null &&
    state.status.active_market_data_type !== undefined
  ) {
    return Number(state.status.active_market_data_type);
  }
  return configuredDefaultMdType();
}

export function configuredFeedBannerSummary() {
  var modeLbl = configuredMarketDataMode() === "LIVE" ? "Live" : "Delayed";
  var defT = configuredDefaultMdType();
  var fbT = configuredFallbackMdType();
  if (defT !== fbT) {
    return modeLbl + " Type " + defT + "/" + fbT + " Feed";
  }
  return modeLbl + " Type " + defT + " Feed";
}

export function configuredDteWindowLabel() {
  var lo =
    state.status && state.status.dte_min !== null && state.status.dte_min !== undefined
      ? Number(state.status.dte_min)
      : bootstrap.dteMin !== null && bootstrap.dteMin !== undefined
        ? Number(bootstrap.dteMin)
        : 30;
  var hi =
    state.status && state.status.dte_max !== null && state.status.dte_max !== undefined
      ? Number(state.status.dte_max)
      : bootstrap.dteMax !== null && bootstrap.dteMax !== undefined
        ? Number(bootstrap.dteMax)
        : 120;
  return lo + "\u2013" + hi;
}

export function gatewayAddressLabel() {
  var host = (state.status && state.status.host) || bootstrap.ibkrHost || "127.0.0.1";
  var port = (state.status && state.status.port) || bootstrap.ibkrPort || 4001;
  return host + ":" + port;
}

function marketDataBadgeInfo(mdType) {
  var code = Number(mdType);
  if (code === 1) {
    return { label: "TYPE 1: LIVE OPRA", cls: "badge badge--live" };
  }
  if (code === 2) {
    return { label: "TYPE 2: FROZEN", cls: "badge badge--amber" };
  }
  if (code === 4) {
    return { label: "TYPE 4: DELAYED-FROZEN", cls: "badge badge--amber" };
  }
  if (code === 3) {
    return { label: "TYPE 3: 15M DELAYED", cls: "badge badge--delayed" };
  }
  var fallbackCode =
    mdType !== null && mdType !== undefined && mdType !== ""
      ? mdType
      : configuredDefaultMdType();
  return { label: "TYPE " + fallbackCode, cls: "badge badge--info" };
}

export function applyMdTypeBadge(mdType) {
  if (!dom.mdTypeBadge) return;
  var info = marketDataBadgeInfo(mdType);
  dom.mdTypeBadge.className = info.cls;
  dom.mdTypeBadge.textContent = info.label;
}
