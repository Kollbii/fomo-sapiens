/* IBKR Options Analyzer dashboard — Backtest Robustness Suite controls, API, tabs & verdict orchestration. */

import {
  dom,
  state,
} from "./state.js";
import {
  escapeHtml,
  extractApiErrorMessage,
  themeVars,
} from "./helpers.js";
import { apiJson } from "./api_client.js";
import { registerPanelLifecycle } from "./panels.js";
import { setBacktestNotice } from "./backtest_paper.js";
import {
  applySensitivityCellToSystematic,
  buildSharedBacktestConfig,
  registerBacktestRobustnessBridge,
} from "./backtest_config.js";
import {
  isWheelOrCcStrategy,
  optionalInt,
  optionalFloat,
} from "./backtest_rob_helpers.js";
import { renderCohortsSection } from "./backtest_rob_cohorts.js";
import {
  renderSensitivitySection,
  syncSensitivityAxisOptions,
} from "./backtest_rob_sensitivity.js";
import { renderWalkForwardSection } from "./backtest_rob_wfo.js";
import { renderMonteCarloSection } from "./backtest_rob_mc.js";

var ROBUSTNESS_SECTIONS = ["COHORTS", "SENSITIVITY", "WALK_FORWARD", "MONTE_CARLO"];

var SECTION_TITLES = {
  COHORTS: "All-Days & Weekday",
  SENSITIVITY: "Sensitivity Surface",
  WALK_FORWARD: "Walk-Forward",
  MONTE_CARLO: "Monte Carlo & Slippage",
};

function setRobustnessBusy(isBusy) {
  state.backtestRobustnessBusy = Boolean(isBusy);
  var btns = [
    dom.backtestRunBtn,
    dom.btRobRerunCohortsBtn,
    dom.btRobRerunSensBtn,
    dom.btRobRerunWfoBtn,
    dom.btRobRerunMcBtn,
  ];
  for (var i = 0; i < btns.length; i++) {
    if (btns[i]) btns[i].disabled = Boolean(isBusy);
  }
}

function resizeVisibleRobustnessCharts() {
  if (
    state.backtestMode !== "ROBUSTNESS" ||
    typeof window.Plotly === "undefined" ||
    !window.Plotly.Plots
  ) {
    return;
  }
  var chartMap = {
    COHORTS: [dom.btRobCohortsChart],
    SENSITIVITY: [dom.btRobSensChart],
    WALK_FORWARD: [dom.btRobWfoChart],
    MONTE_CARLO: [dom.btRobMcFanChart, dom.btRobMcDdChart],
  };
  var list = chartMap[state.backtestRobustnessTab] || [];
  window.requestAnimationFrame(function () {
    for (var i = 0; i < list.length; i++) {
      if (list[i] && list[i].data) {
        window.Plotly.Plots.resize(list[i]);
      }
    }
  });
}

export function setActiveRobustnessTab(tabKey) {
  var nextTab = ROBUSTNESS_SECTIONS.indexOf(tabKey) >= 0 ? tabKey : "COHORTS";
  state.backtestRobustnessTab = nextTab;

  if (dom.btRobTabs) {
    var btns = dom.btRobTabs.querySelectorAll("[data-rob-tab]");
    for (var i = 0; i < btns.length; i++) {
      var btn = btns[i];
      var active = btn.getAttribute("data-rob-tab") === nextTab;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    }
  }

  var panes = {
    COHORTS: dom.btRobPaneCohorts,
    SENSITIVITY: dom.btRobPaneSensitivity,
    WALK_FORWARD: dom.btRobPaneWalkforward,
    MONTE_CARLO: dom.btRobPaneMontecarlo,
  };
  Object.keys(panes).forEach(function (key) {
    if (panes[key]) panes[key].hidden = key !== nextTab;
  });

  resizeVisibleRobustnessCharts();
}

function syncRobustnessControlState() {
  var strat = dom.backtestStrategySelect ? dom.backtestStrategySelect.value : "BULL_PUT_SPREAD";
  var nowWheel = isWheelOrCcStrategy(strat);
  var prevWheel = isWheelOrCcStrategy(state.backtestRobustnessLastStrategy);

  if (strat !== state.backtestRobustnessLastStrategy) {
    if (nowWheel && !prevWheel) {
      if (dom.btRobSensX) dom.btRobSensX.value = "target_delta";
      if (dom.btRobSensY) dom.btRobSensY.value = "profit_target_pct";
    } else if (!nowWheel && prevWheel) {
      if (dom.btRobSensX) dom.btRobSensX.value = "profit_target_pct";
      if (dom.btRobSensY) dom.btRobSensY.value = "stop_loss_pct";
    }
    state.backtestRobustnessLastStrategy = strat;
  }

  syncSensitivityAxisOptions(strat, null);

  var rollingWrap = document.querySelector("[data-rob-rolling-wrap]");
  if (rollingWrap) {
    rollingWrap.hidden = !nowWheel;
  }

  var wfoMode = dom.btRobWfoMode ? dom.btRobWfoMode.value : "PURGED_WFO";
  var isFixed = wfoMode === "FIXED_WINDOWS";
  var purgedEls = document.querySelectorAll("[data-rob-wfo-purged]");
  for (var i = 0; i < purgedEls.length; i++) {
    purgedEls[i].hidden = isFixed;
  }
  var fixedEls = document.querySelectorAll("[data-rob-wfo-fixed]");
  for (var j = 0; j < fixedEls.length; j++) {
    fixedEls[j].hidden = !isFixed;
  }

  setActiveRobustnessTab(state.backtestRobustnessTab);
}

function buildRobustnessConfig() {
  var strat = dom.backtestStrategySelect ? dom.backtestStrategySelect.value : "BULL_PUT_SPREAD";
  var rollingHorizon = isWheelOrCcStrategy(strat) ? optionalInt(dom.btRobRollingHorizon) : null;
  var sensX = dom.btRobSensX ? dom.btRobSensX.value : "profit_target_pct";
  var sensY = dom.btRobSensY ? dom.btRobSensY.value : "stop_loss_pct";
  var sensObj = dom.btRobSensObj ? dom.btRobSensObj.value : "expectancy_dollars";
  var sensDensity = dom.btRobSensDensity ? parseInt(dom.btRobSensDensity.value, 10) : 5;
  var wfoMode = dom.btRobWfoMode ? dom.btRobWfoMode.value : "PURGED_WFO";
  var wfoWindowType = dom.btRobWfoWindowType ? dom.btRobWfoWindowType.value : "ROLLING";
  var wfoIsBars = optionalInt(dom.btRobWfoIsBars) || 120;
  var wfoOosBars = optionalInt(dom.btRobWfoOosBars) || 40;
  var wfoEmbargo = optionalInt(dom.btRobWfoEmbargo);
  var wfoFixedBars = optionalInt(dom.btRobWfoFixedBars) || 40;
  var wfoObj = dom.btRobWfoObj ? dom.btRobWfoObj.value : "expectancy_dollars";
  var mcPaths = optionalInt(dom.btRobMcPaths) || 2000;
  var mcBlock = optionalInt(dom.btRobMcBlock) || 5;
  var mcHorizon = optionalInt(dom.btRobMcHorizon);
  var mcRuin = optionalFloat(dom.btRobMcRuin);
  var mcSeed = optionalInt(dom.btRobMcSeed);

  return {
    cohorts: {
      rolling_horizon_bars: rollingHorizon,
    },
    sensitivity: {
      x_param: sensX || null,
      y_param: sensY || null,
      grid_density: sensDensity === 7 ? 7 : 5,
      objective: sensObj || "expectancy_dollars",
    },
    walk_forward: {
      mode: wfoMode || "PURGED_WFO",
      window_type: wfoWindowType || "ROLLING",
      fixed_window_bars: wfoFixedBars,
      is_bars: wfoIsBars,
      oos_bars: wfoOosBars,
      embargo_bars: wfoEmbargo !== null ? wfoEmbargo : 0,
      objective: wfoObj || "expectancy_dollars",
    },
    monte_carlo: {
      num_paths: mcPaths,
      block_size: mcBlock,
      horizon_bars: mcHorizon,
      ruin_drawdown_pct: mcRuin !== null ? mcRuin : 25.0,
      seed: mcSeed,
      include_trade_bootstrap: dom.btRobMcTradeBoot ? Boolean(dom.btRobMcTradeBoot.checked) : true,
      include_slippage_stress: dom.btRobMcSlippage ? Boolean(dom.btRobMcSlippage.checked) : true,
    },
  };
}

function mergeVerdicts(prevVerdicts, nextVerdicts, requestedSections) {
  var reqSet = {};
  for (var r = 0; r < requestedSections.length; r++) {
    reqSet[requestedSections[r]] = true;
  }
  var bySec = {};
  if (Array.isArray(prevVerdicts)) {
    for (var i = 0; i < prevVerdicts.length; i++) {
      if (prevVerdicts[i] && prevVerdicts[i].section) {
        bySec[prevVerdicts[i].section] = prevVerdicts[i];
      }
    }
  }
  if (Array.isArray(nextVerdicts)) {
    for (var j = 0; j < nextVerdicts.length; j++) {
      var item = nextVerdicts[j];
      if (!item || !item.section) continue;
      if (reqSet[item.section] || !bySec[item.section]) {
        bySec[item.section] = item;
      }
    }
  }
  var merged = [];
  for (var k = 0; k < ROBUSTNESS_SECTIONS.length; k++) {
    var sec = ROBUSTNESS_SECTIONS[k];
    if (bySec[sec]) merged.push(bySec[sec]);
  }
  return merged;
}

function computeBaseConfigSig(ticker, startDate, endDate, sharedCfg) {
  return JSON.stringify({
    ticker: String(ticker || "").trim().toUpperCase(),
    start_date: startDate || null,
    end_date: endDate || null,
    config: sharedCfg || {},
  });
}

function mergeRobustnessResponse(prevResult, apiBody, requestedSections, baseConfigSig) {
  var nextRes = apiBody.result;
  var sigMatches = !baseConfigSig || (prevResult && prevResult.base_config_sig === baseConfigSig);
  var canMerge =
    prevResult &&
    requestedSections &&
    requestedSections.length < ROBUSTNESS_SECTIONS.length &&
    prevResult.ticker === nextRes.ticker &&
    prevResult.strategy_kind === nextRes.strategy_kind &&
    sigMatches;

  if (!canMerge) {
    var reqOnly = {};
    if (Array.isArray(requestedSections)) {
      for (var r = 0; r < requestedSections.length; r++) {
        reqOnly[requestedSections[r]] = true;
      }
    }
    var partialReset =
      Array.isArray(requestedSections) && requestedSections.length < ROBUSTNESS_SECTIONS.length;
    var cleanVerdicts = Array.isArray(nextRes.verdicts) ? nextRes.verdicts.slice() : [];
    if (partialReset) {
      var byV = {};
      for (var vi = 0; vi < cleanVerdicts.length; vi++) {
        if (cleanVerdicts[vi] && cleanVerdicts[vi].section) {
          byV[cleanVerdicts[vi].section] = cleanVerdicts[vi];
        }
      }
      cleanVerdicts = ROBUSTNESS_SECTIONS.map(function (sec) {
        if (reqOnly[sec] && byV[sec]) return byV[sec];
        return {
          section: sec,
          status: "SKIPPED",
          headline: "Stale / not yet re-run",
          detail: "Base parameters changed \u2014 re-run this section or Full Audit.",
        };
      });
    }
    return Object.assign({}, nextRes, {
      cohorts: partialReset && !reqOnly.COHORTS ? null : nextRes.cohorts,
      sensitivity: partialReset && !reqOnly.SENSITIVITY ? null : nextRes.sensitivity,
      walk_forward: partialReset && !reqOnly.WALK_FORWARD ? null : nextRes.walk_forward,
      monte_carlo: partialReset && !reqOnly.MONTE_CARLO ? null : nextRes.monte_carlo,
      verdicts: cleanVerdicts,
      base_config_sig: baseConfigSig || null,
      cache_hit: Boolean(apiBody.cache_hit),
      daily_bar_count: apiBody.daily_bar_count,
      history_snapshot_count: apiBody.history_snapshot_count,
      api_warnings: Array.isArray(apiBody.warnings) ? apiBody.warnings : [],
    });
  }

  var reqSet = {};
  for (var i = 0; i < requestedSections.length; i++) {
    reqSet[requestedSections[i]] = true;
  }
  return Object.assign({}, prevResult, {
    base_config_sig: baseConfigSig || prevResult.base_config_sig || null,
    total_bars: nextRes.total_bars,
    data_sufficiency_tier: nextRes.data_sufficiency_tier,
    compute_ms: nextRes.compute_ms,
    notes: nextRes.notes,
    cohorts: reqSet.COHORTS ? nextRes.cohorts : prevResult.cohorts,
    sensitivity: reqSet.SENSITIVITY ? nextRes.sensitivity : prevResult.sensitivity,
    walk_forward: reqSet.WALK_FORWARD ? nextRes.walk_forward : prevResult.walk_forward,
    monte_carlo: reqSet.MONTE_CARLO ? nextRes.monte_carlo : prevResult.monte_carlo,
    verdicts: mergeVerdicts(prevResult.verdicts, nextRes.verdicts, requestedSections),
    cache_hit: Boolean(apiBody.cache_hit),
    daily_bar_count: apiBody.daily_bar_count,
    history_snapshot_count: apiBody.history_snapshot_count,
    api_warnings: Array.isArray(apiBody.warnings) ? apiBody.warnings : [],
  });
}

function verdictPillClass(status) {
  if (status === "PASS") return "bt-rob-verdict--pass";
  if (status === "WARN") return "bt-rob-verdict--warn";
  if (status === "FAIL") return "bt-rob-verdict--fail";
  return "bt-rob-verdict--skipped";
}

var SECTION_TAB_META = {
  COHORTS: { id: "bt-rob-tab-cohorts", pane: "bt-rob-pane-cohorts", prefix: "1. " },
  SENSITIVITY: { id: "bt-rob-tab-sensitivity", pane: "bt-rob-pane-sensitivity", prefix: "2. " },
  WALK_FORWARD: { id: "bt-rob-tab-walkforward", pane: "bt-rob-pane-walkforward", prefix: "3. " },
  MONTE_CARLO: { id: "bt-rob-tab-montecarlo", pane: "bt-rob-pane-montecarlo", prefix: "4. " },
};

function renderVerdictStrip(result) {
  if (!dom.btRobTabs) return;
  var bySec = {};
  var verdicts = result && Array.isArray(result.verdicts) ? result.verdicts : [];
  for (var i = 0; i < verdicts.length; i++) {
    if (verdicts[i] && verdicts[i].section) {
      bySec[verdicts[i].section] = verdicts[i];
    }
  }
  var html = "";
  for (var j = 0; j < ROBUSTNESS_SECTIONS.length; j++) {
    var sec = ROBUSTNESS_SECTIONS[j];
    var tabMeta = SECTION_TAB_META[sec] || {};
    var v = bySec[sec] || {
      section: sec,
      status: "SKIPPED",
      headline: "Not yet evaluated",
      detail: "Run audit to evaluate this section.",
    };
    var isActive = state.backtestRobustnessTab === sec;
    html +=
      '<button type="button" id="' +
      escapeHtml(tabMeta.id || "") +
      '" class="bt-rob-verdict-card' +
      (isActive ? " is-active" : "") +
      '" role="tab" data-rob-tab="' +
      sec +
      '" aria-selected="' +
      (isActive ? "true" : "false") +
      '" aria-controls="' +
      escapeHtml(tabMeta.pane || "") +
      '">' +
      '<span class="bt-rob-verdict-head">' +
      '<span class="bt-rob-verdict-name">' +
      escapeHtml((tabMeta.prefix || "") + (SECTION_TITLES[sec] || sec)) +
      "</span>" +
      '<span class="bt-rob-verdict-pill ' +
      verdictPillClass(v.status) +
      '">' +
      escapeHtml(v.status) +
      "</span>" +
      "</span>" +
      '<span class="bt-rob-verdict-headline" title="' +
      escapeHtml(v.headline) +
      '">' +
      escapeHtml(v.headline) +
      "</span>" +
      '<span class="bt-rob-verdict-detail">' +
      escapeHtml(v.detail) +
      "</span>" +
      "</button>";
  }
  dom.btRobTabs.innerHTML = html;
}

function renderHeaderMeta(result) {
  if (dom.btRobDepthBadge) {
    if (!result) {
      dom.btRobDepthBadge.className = "badge badge--muted";
      dom.btRobDepthBadge.textContent = "READY";
    } else {
      var tier = result.data_sufficiency_tier || "LIMITED";
      var tierCls =
        tier === "HIGH" ? "badge--online" : tier === "MODERATE" ? "badge--info" : "badge--warn";
      dom.btRobDepthBadge.className = "badge " + tierCls;
      dom.btRobDepthBadge.textContent =
        tier + " DEPTH \u2022 " + String(result.total_bars || 0) + " BARS";
    }
  }
  if (dom.btRobTiming) {
    if (!result) {
      dom.btRobTiming.textContent = "Zero-IBKR cached daily-bar audit";
    } else {
      var cacheTag = result.cache_hit ? "Cache Hit" : "Fresh Archive Load";
      dom.btRobTiming.textContent =
        result.ticker +
        " \u2022 " +
        Math.round(Number(result.compute_ms || 0)) +
        " ms \u2022 " +
        cacheTag;
    }
  }
}

export function renderRobustnessResult(result, theme) {
  var t = theme || themeVars();
  renderHeaderMeta(result);
  renderVerdictStrip(result);
  renderCohortsSection(result ? result.cohorts : null, t);
  renderSensitivitySection(result ? result.sensitivity : null, t);
  renderWalkForwardSection(result ? result.walk_forward : null, t);
  renderMonteCarloSection(result ? result.monte_carlo : null, t);
  resizeVisibleRobustnessCharts();
}

export function rerenderRobustnessChartsOnTheme() {
  if (state.backtestMode === "ROBUSTNESS" && state.backtestRobustnessResult) {
    renderRobustnessResult(state.backtestRobustnessResult, themeVars());
  }
}

export function markRobustnessStaleForTicker(ticker) {
  var sym = String(ticker || state.ticker || "").trim().toUpperCase();
  if (!state.backtestRobustnessResult || state.backtestRobustnessResult.ticker === sym) {
    return false;
  }
  var prevTicker = state.backtestRobustnessResult.ticker || "";
  state.backtestRobustnessResult = null;
  state.backtestRobustnessSelectedCell = null;
  renderRobustnessResult(null, themeVars());
  if (dom.btRobDepthBadge) {
    dom.btRobDepthBadge.className = "badge badge--warn";
    dom.btRobDepthBadge.textContent = "STALE";
  }
  if (dom.btRobTiming) {
    dom.btRobTiming.textContent =
      "Ticker changed (" + prevTicker + " \u2192 " + sym + ") \u2014 run audit";
  }
  return true;
}

export async function runRobustnessAudit(sections) {
  if (state.backtestRobustnessBusy || state.backtestBusy) return;
  var strat = dom.backtestStrategySelect ? dom.backtestStrategySelect.value : "BULL_PUT_SPREAD";
  if (strat === "CUSTOM") {
    setBacktestNotice(
      "warn",
      "Robustness Suite requires a preset strategy (Bull Put, Bull Call, Diagonal, Iron Condor, Covered Call, or Wheel) \u2014 Custom Legs is not supported."
    );
    return;
  }

  var robCfg = buildRobustnessConfig();
  var reqSections = Array.isArray(sections) && sections.length ? sections : ROBUSTNESS_SECTIONS.slice();
  if (
    reqSections.indexOf("SENSITIVITY") >= 0 &&
    robCfg.sensitivity.x_param &&
    robCfg.sensitivity.y_param &&
    robCfg.sensitivity.x_param === robCfg.sensitivity.y_param
  ) {
    setBacktestNotice("warn", "Sensitivity X Axis and Y Axis parameters must differ.");
    return;
  }

  setRobustnessBusy(true);
  setBacktestNotice("", "");
  if (dom.backtestStatusBadge) {
    dom.backtestStatusBadge.className = "badge badge--amber";
    dom.backtestStatusBadge.textContent = "RUNNING...";
  }

  try {
    var startDate =
      dom.backtestStartDate && dom.backtestStartDate.value ? dom.backtestStartDate.value : null;
    var endDate = dom.backtestEndDate && dom.backtestEndDate.value ? dom.backtestEndDate.value : null;
    var sharedCfg = buildSharedBacktestConfig();
    var baseConfigSig = computeBaseConfigSig(state.ticker, startDate, endDate, sharedCfg);
    var payload = {
      ticker: state.ticker,
      start_date: startDate,
      end_date: endDate,
      config: sharedCfg,
      sections: reqSections,
      robustness_config: robCfg,
    };
    var res = await apiJson("/api/backtest/robustness", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok || !res.body || !res.body.result) {
      var errMsg = extractApiErrorMessage(res.body, "Robustness audit failed.");
      setBacktestNotice("error", errMsg);
      if (dom.backtestStatusBadge) {
        dom.backtestStatusBadge.className = "badge badge--warn";
        dom.backtestStatusBadge.textContent = "ERROR";
      }
      return;
    }

    state.backtestRobustnessResult = mergeRobustnessResponse(
      state.backtestRobustnessResult,
      res.body,
      reqSections,
      baseConfigSig
    );

    var combinedWarnings = [];
    if (Array.isArray(res.body.warnings)) {
      combinedWarnings = combinedWarnings.concat(res.body.warnings);
    }
    if (Array.isArray(state.backtestRobustnessResult.notes)) {
      combinedWarnings = combinedWarnings.concat(state.backtestRobustnessResult.notes);
    }
    if (combinedWarnings.length) {
      setBacktestNotice("warn", combinedWarnings.join(" \u2022 "));
    }

    if (dom.backtestStatusBadge) {
      dom.backtestStatusBadge.className = "badge badge--online";
      dom.backtestStatusBadge.textContent = "AUDIT READY";
    }
    renderRobustnessResult(state.backtestRobustnessResult, themeVars());
  } catch (err) {
    setBacktestNotice(
      "error",
      "Robustness audit failed: " + (err && err.message ? err.message : "network error")
    );
    if (dom.backtestStatusBadge) {
      dom.backtestStatusBadge.className = "badge badge--warn";
      dom.backtestStatusBadge.textContent = "ERROR";
    }
  } finally {
    setRobustnessBusy(false);
  }
}

export function bindRobustnessEvents() {
  if (dom.btRobRerunCohortsBtn) {
    dom.btRobRerunCohortsBtn.addEventListener("click", function () {
      runRobustnessAudit(["COHORTS"]);
    });
  }
  if (dom.btRobRerunSensBtn) {
    dom.btRobRerunSensBtn.addEventListener("click", function () {
      runRobustnessAudit(["SENSITIVITY"]);
    });
  }
  if (dom.btRobRerunWfoBtn) {
    dom.btRobRerunWfoBtn.addEventListener("click", function () {
      runRobustnessAudit(["WALK_FORWARD"]);
    });
  }
  if (dom.btRobRerunMcBtn) {
    dom.btRobRerunMcBtn.addEventListener("click", function () {
      runRobustnessAudit(["MONTE_CARLO"]);
    });
  }
  if (dom.btRobTabs) {
    dom.btRobTabs.addEventListener("click", function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest("[data-rob-tab]") : null;
      if (!btn) return;
      setActiveRobustnessTab(btn.getAttribute("data-rob-tab") || "COHORTS");
    });
  }
  if (dom.btRobSensX) {
    dom.btRobSensX.addEventListener("change", function () {
      var curStrat = dom.backtestStrategySelect ? dom.backtestStrategySelect.value : "BULL_PUT_SPREAD";
      syncSensitivityAxisOptions(curStrat, "X");
    });
  }
  if (dom.btRobSensY) {
    dom.btRobSensY.addEventListener("change", function () {
      var curStrat = dom.backtestStrategySelect ? dom.backtestStrategySelect.value : "BULL_PUT_SPREAD";
      syncSensitivityAxisOptions(curStrat, "Y");
    });
  }
  if (dom.btRobWfoMode) {
    dom.btRobWfoMode.addEventListener("change", syncRobustnessControlState);
  }
  if (dom.btRobApplyCellBtn) {
    dom.btRobApplyCellBtn.addEventListener("click", function () {
      if (state.backtestRobustnessSelectedCell) {
        applySensitivityCellToSystematic(state.backtestRobustnessSelectedCell);
      }
    });
  }
  syncRobustnessControlState();
}

registerBacktestRobustnessBridge({
  syncControls: syncRobustnessControlState,
  resizeCharts: resizeVisibleRobustnessCharts,
});

registerPanelLifecycle("backtest", {
  onShow: function () {
    if (state.backtestMode === "ROBUSTNESS" && state.backtestRobustnessResult) {
      rerenderRobustnessChartsOnTheme();
    }
  },
});

export {
  isAxisSupportedForStrategy,
  pickHeatmapTextColor,
  syncSensitivityAxisOptions,
} from "./backtest_rob_sensitivity.js";
