/* IBKR Options Analyzer dashboard — Hybrid Options Trade Ledger, Roll Chains & Open MTM orchestration. */

import {
  LEDGER_PREFS_KEY,
  dom,
  state,
} from "./state.js";
import {
  escapeHtml,
  extractApiErrorMessage,
  fmtMoney,
  fmtNum,
  readJsonPref,
  showBanner,
  themeVars,
  writeJsonPref,
} from "./helpers.js";
import {
  isPanelVisible,
  registerPanelLifecycle,
} from "./panels.js";
import {
  apiJson,
  fetchStatus,
} from "./api_client.js";
import { loadUiSettings, updateUiSettings } from "./settings_store.js";
import { loadPaperTrades } from "./backtest_paper.js";
import {
  fmtSignedMoney,
  formatShortUtc,
  kpiToneClass,
  renderLedgerChart,
} from "./ledger_chart.js";
import { renderLedgerTable } from "./ledger_tables.js";

var VALID_WINDOWS = ["1W", "1M", "3M", "YTD", "1Y", "ALL"];
var VALID_VIEWS = ["realized", "open_mtm"];
var VALID_GROUPS = ["campaigns", "strategy", "ticker", "executions"];
var VALID_SYNC_MODES = ["auto", "monthly", "full"];

export function restoreLedgerPreferences() {
  var parsed = loadUiSettings().ledgerPrefs || readJsonPref(LEDGER_PREFS_KEY, null);
  if (parsed && typeof parsed === "object") {
    if (VALID_WINDOWS.indexOf(parsed.window) !== -1) state.ledgerWindow = parsed.window;
    if (VALID_VIEWS.indexOf(parsed.view) !== -1) state.ledgerView = parsed.view;
    if (VALID_GROUPS.indexOf(parsed.groupBy) !== -1) state.ledgerGroupBy = parsed.groupBy;
    if (typeof parsed.ticker === "string" && parsed.ticker.trim()) {
      state.ledgerTicker = parsed.ticker.trim().toUpperCase();
    }
    if (typeof parsed.includeStockGain === "boolean") {
      state.ledgerIncludeStockGain = parsed.includeStockGain;
    }
    if (VALID_SYNC_MODES.indexOf(parsed.syncMode) !== -1) {
      state.ledgerSyncMode = parsed.syncMode;
    }
  }
  syncLedgerControlStates(null);
}

export function saveLedgerPreferences() {
  var payload = {
    window: state.ledgerWindow,
    view: state.ledgerView,
    groupBy: state.ledgerGroupBy,
    ticker: state.ledgerTicker,
    includeStockGain: state.ledgerIncludeStockGain,
    syncMode: state.ledgerSyncMode,
  };
  writeJsonPref(LEDGER_PREFS_KEY, payload);
  updateUiSettings({ ledgerPrefs: payload });
}

// ------------------------------------------------------------------ Controls & Status
export function syncLedgerControlStates(report) {
  if (dom.ledgerWindowGroup) {
    var winBtns = dom.ledgerWindowGroup.querySelectorAll("[data-ledger-window]");
    for (var i = 0; i < winBtns.length; i++) {
      var wb = winBtns[i];
      var wMatch = wb.getAttribute("data-ledger-window") === state.ledgerWindow;
      wb.classList.toggle("active", wMatch);
      wb.setAttribute("aria-pressed", wMatch ? "true" : "false");
    }
  }

  if (dom.ledgerViewGroup) {
    var viewBtns = dom.ledgerViewGroup.querySelectorAll("[data-ledger-view]");
    for (var j = 0; j < viewBtns.length; j++) {
      var vb = viewBtns[j];
      var vMatch = vb.getAttribute("data-ledger-view") === state.ledgerView;
      vb.classList.toggle("active", vMatch);
      vb.setAttribute("aria-pressed", vMatch ? "true" : "false");
    }
  }

  var isOpenMtm = state.ledgerView === "open_mtm";
  if (dom.ledgerGroupGroup) {
    dom.ledgerGroupGroup.classList.toggle("is-disabled", isOpenMtm);
    dom.ledgerGroupGroup.setAttribute("aria-disabled", isOpenMtm ? "true" : "false");
    var grpBtns = dom.ledgerGroupGroup.querySelectorAll("[data-ledger-group]");
    for (var k = 0; k < grpBtns.length; k++) {
      var gb = grpBtns[k];
      var gMatch = gb.getAttribute("data-ledger-group") === state.ledgerGroupBy;
      gb.classList.toggle("active", gMatch);
      gb.setAttribute("aria-pressed", gMatch ? "true" : "false");
      gb.disabled = isOpenMtm;
    }
  }

  if (dom.ledgerStockGainToggle) {
    dom.ledgerStockGainToggle.checked = Boolean(state.ledgerIncludeStockGain);
  }

  if (dom.ledgerSyncMode) {
    dom.ledgerSyncMode.value = state.ledgerSyncMode;
  }

  if (dom.ledgerMtmBtn) {
    dom.ledgerMtmBtn.classList.toggle("btn-primary", isOpenMtm);
  }

  if (dom.ledgerTickerFilter) {
    var seen = { ALL: true };
    var tickers = [];
    var pushSym = function (sym) {
      var clean = String(sym || "").trim().toUpperCase();
      if (!clean || seen[clean]) return;
      seen[clean] = true;
      tickers.push(clean);
    };
    (state.watchlist || []).forEach(pushSym);
    if (report && Array.isArray(report.available_tickers)) {
      report.available_tickers.forEach(pushSym);
    }
    if (state.ledgerTicker && state.ledgerTicker !== "ALL") {
      pushSym(state.ledgerTicker);
    }
    tickers.sort();

    dom.ledgerTickerFilter.innerHTML = "";
    var allOpt = document.createElement("option");
    allOpt.value = "ALL";
    allOpt.textContent = "All Tickers";
    dom.ledgerTickerFilter.appendChild(allOpt);
    for (var t = 0; t < tickers.length; t++) {
      var opt = document.createElement("option");
      opt.value = tickers[t];
      opt.textContent = tickers[t];
      dom.ledgerTickerFilter.appendChild(opt);
    }
    dom.ledgerTickerFilter.value = seen[state.ledgerTicker] ? state.ledgerTicker : "ALL";
  }
}

function renderLedgerStatusBadge(status) {
  if (!dom.ledgerStatusBadge) return;
  if (!status) {
    dom.ledgerStatusBadge.textContent = "LEDGER IDLE \u2022 OFFLINE CACHE READY";
    return;
  }
  var flexLabel = status.flex_configured
    ? status.flex_monthly_configured
      ? "FLEX 365D/MONTHLY"
      : "FLEX 365D"
    : "CSV/XML READY";
  var gwLabel = status.gateway_sync_enabled ? "GATEWAY ON" : "GATEWAY OPT-OUT";
  var countsLabel =
    Number(status.execution_count || 0) +
    " EXECS \u2022 " +
    Number(status.open_position_count || 0) +
    " OPEN";
  var syncLabel = status.last_synced_at
    ? "SYNCED " +
      formatShortUtc(status.last_synced_at) +
      (status.last_sync_mode ? " (" + String(status.last_sync_mode).toUpperCase() + ")" : "")
    : "NO SYNC YET";
  dom.ledgerStatusBadge.textContent = [flexLabel, gwLabel, countsLabel, syncLabel].join(" \u2022 ");
}

function setLedgerBusy(busy, label) {
  state.ledgerBusy = Boolean(busy);
  if (dom.ledgerSyncBtn) {
    dom.ledgerSyncBtn.disabled = state.ledgerBusy;
    dom.ledgerSyncBtn.textContent = busy && label === "sync" ? "SYNCING..." : "Sync Flex / Gateway";
  }
  if (dom.ledgerImportBtn) {
    dom.ledgerImportBtn.disabled = state.ledgerBusy;
    dom.ledgerImportBtn.textContent = busy && label === "import" ? "IMPORTING..." : "Import XML / CSV";
  }
  if (dom.ledgerMtmBtn) {
    dom.ledgerMtmBtn.disabled = state.ledgerBusy;
    dom.ledgerMtmBtn.textContent = busy && label === "mtm" ? "REFRESHING..." : "Refresh Open MTM";
  }
}

// ------------------------------------------------------------------ KPI Strip
function buildKpiCardHtml(label, valueText, subText, cardModifier, valueModifier) {
  return (
    '<div class="ledger-kpi-card' +
    (cardModifier ? " " + cardModifier : "") +
    '">' +
    '<span class="ledger-kpi-label">' +
    escapeHtml(label) +
    "</span>" +
    '<strong class="ledger-kpi-value' +
    (valueModifier ? " " + valueModifier : "") +
    '">' +
    escapeHtml(valueText) +
    "</strong>" +
    '<span class="ledger-kpi-sub">' +
    escapeHtml(subText) +
    "</span>" +
    "</div>"
  );
}

function resolveOpenMarkSourceSummary(positions) {
  if (!positions || !positions.length) return "NONE";
  var hasLive = false;
  var hasFlex = false;
  for (var i = 0; i < positions.length; i++) {
    if (positions[i].mark_source === "LIVE_GATEWAY") hasLive = true;
    else if (positions[i].mark_source === "FLEX_MARK") hasFlex = true;
  }
  if (hasLive && hasFlex) return "LIVE_GATEWAY + FLEX_MARK";
  if (hasLive) return "LIVE_GATEWAY";
  if (hasFlex) return "FLEX_MARK";
  return "NONE";
}

function renderLedgerKpis(report) {
  if (!dom.ledgerKpiStrip || !report || !report.kpis) return;
  var kpis = report.kpis;

  if (report.view === "open_mtm") {
    var positions = report.open_positions || [];
    var optCount = 0;
    var stkCount = 0;
    var costBasis = 0;
    var openFees = 0;
    for (var i = 0; i < positions.length; i++) {
      var p = positions[i];
      if (p.asset_class === "STK") stkCount += 1;
      else optCount += 1;
      costBasis += Number(p.cost_basis_ex_fee || 0);
      openFees += Number(p.fees || 0);
    }
    var markSrc = resolveOpenMarkSourceSummary(positions);
    var mtmVal = kpis.unrealized_mtm_ex_fee;
    var mtmCardMod =
      mtmVal !== null && mtmVal !== undefined
        ? mtmVal > 1e-6
          ? "ledger-kpi-card--positive"
          : mtmVal < -1e-6
            ? "ledger-kpi-card--negative"
            : ""
        : "";
    var mtmSub =
      mtmVal !== null && mtmVal !== undefined
        ? "Ex-fee MTM \u2022 After Fees: " + fmtSignedMoney(mtmVal - openFees)
        : positions.length
          ? "Click Refresh Open MTM for live marks"
          : "No open positions";

    dom.ledgerKpiStrip.innerHTML =
      buildKpiCardHtml(
        "Total Unrealized MTM",
        fmtSignedMoney(mtmVal),
        mtmSub,
        mtmCardMod,
        kpiToneClass(mtmVal)
      ) +
      buildKpiCardHtml(
        "Open Positions",
        String(positions.length),
        optCount + " OPT / " + stkCount + " STK \u2022 " + kpis.open_count + " open groups",
        "",
        ""
      ) +
      buildKpiCardHtml(
        "Open Cost Basis",
        positions.length ? fmtSignedMoney(costBasis) : "\u2014",
        "Net cost basis (short credit < $0)",
        "",
        ""
      ) +
      buildKpiCardHtml(
        "Open Fees Paid",
        fmtMoney(openFees),
        "Mark Source: " + markSrc,
        "ledger-kpi-card--fees",
        ""
      );
    return;
  }

  var headlinePnl = Number(kpis.total_pnl_ex_fee || 0);
  var afterFees = headlinePnl - Number(kpis.fees || 0);
  var pnlSub = "After Fees: " + fmtSignedMoney(afterFees);
  if (report.include_stock_gain) {
    pnlSub +=
      " \u2022 Opt " +
      fmtSignedMoney(kpis.realized_pnl_ex_fee) +
      " / Stk " +
      fmtSignedMoney(kpis.stock_pnl_ex_fee);
  }
  var pnlCardMod =
    headlinePnl > 1e-6
      ? "ledger-kpi-card--positive"
      : headlinePnl < -1e-6
        ? "ledger-kpi-card--negative"
        : "";

  var premVal = Number(kpis.net_premium_ex_fee || 0);
  var premCardMod =
    premVal > 1e-6
      ? "ledger-kpi-card--positive"
      : premVal < -1e-6
        ? "ledger-kpi-card--negative"
        : "";

  var winRateText =
    kpis.win_rate_pct !== null && kpis.win_rate_pct !== undefined
      ? fmtNum(kpis.win_rate_pct, 1) + "%"
      : "\u2014";
  var activitySub =
    Number(kpis.closed_count || 0) +
    " closed \u2022 " +
    Number(kpis.open_count || 0) +
    " open \u2022 " +
    Number(kpis.roll_count || 0) +
    " rolls";

  dom.ledgerKpiStrip.innerHTML =
    buildKpiCardHtml(
      "Realized P&L (Ex-Fees)",
      fmtSignedMoney(headlinePnl),
      pnlSub,
      pnlCardMod,
      kpiToneClass(headlinePnl)
    ) +
    buildKpiCardHtml(
      "Total Fees Paid",
      fmtMoney(kpis.fees),
      "Sidecar fees (excluded from P&L above)",
      "ledger-kpi-card--fees",
      ""
    ) +
    buildKpiCardHtml(
      "Net Option Premium",
      fmtSignedMoney(premVal),
      "Credits minus closing/roll debits (" + report.window + ")",
      premCardMod,
      kpiToneClass(premVal)
    ) +
    buildKpiCardHtml(
      "Win Rate & Activity",
      winRateText,
      activitySub,
      "",
      ""
    );
}

// ------------------------------------------------------------------ Rendering Bundle
function renderLedgerDashboard(payload) {
  if (!payload || !payload.report) return;
  state.ledgerData = payload;
  var report = payload.report;
  renderLedgerStatusBadge(payload.status);
  syncLedgerControlStates(report);
  renderLedgerKpis(report);
  renderLedgerTable(payload);
  if (isPanelVisible("trade_ledger")) {
    renderLedgerChart(report, themeVars());
  }
}

// ------------------------------------------------------------------ Network Actions
export async function loadLedger() {
  var params = [
    "window=" + encodeURIComponent(state.ledgerWindow || "1M"),
    "ticker=" + encodeURIComponent(state.ledgerTicker || "ALL"),
    "group_by=" + encodeURIComponent(state.ledgerGroupBy || "campaigns"),
    "view=" + encodeURIComponent(state.ledgerView || "realized"),
    "include_stock_gain=" + (state.ledgerIncludeStockGain ? "true" : "false"),
  ];
  var url = "/api/ledger?" + params.join("&");
  try {
    var res = await apiJson(url);
    if (res.ok && res.body) {
      renderLedgerDashboard(res.body);
      return res.body;
    }
    var msg = extractApiErrorMessage(res.body, res.textSnippet || "Unable to load Trade Ledger.");
    showBanner("error", msg, {
      phase: "LEDGER_LOAD",
      status: res.status,
      errorCode: res.body && res.body.error_code,
      elapsedMs: res.elapsedMs,
      rawBody: res.textSnippet,
    });
  } catch (err) {
    showBanner("warn", "Unable to fetch Trade Ledger analytics.", {
      phase: "LEDGER_LOAD",
      detail: err && err.message ? err.message : String(err || ""),
    });
  }
  return null;
}

export async function syncLedgerFromUI() {
  if (state.ledgerBusy) return;
  setLedgerBusy(true, "sync");
  try {
    var res = await apiJson("/api/ledger/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      timeoutMs: 90000,
      body: JSON.stringify({
        mode: state.ledgerSyncMode || "auto",
        include_gateway: null,
      }),
    });
    if (res.ok && res.body) {
      var b = res.body;
      var msg =
        "Ledger synced (" +
        b.mode_used +
        "): " +
        b.executions_inserted +
        " inserted, " +
        b.executions_updated +
        " updated, " +
        b.open_positions_count +
        " open positions.";
      if (b.notices && b.notices.length) {
        msg += " " + b.notices.join(" ");
      }
      showBanner("info", msg, {
        phase: "LEDGER_SYNC",
        elapsedMs: res.elapsedMs,
      });
      await loadLedger();
      await fetchStatus();
      await loadPaperTrades();
      return;
    }
    var errTone = res.status === 503 || res.status === 422 ? "warn" : "error";
    if (res.status === 503) {
      await fetchStatus();
    }
    var errMsg = extractApiErrorMessage(res.body, res.textSnippet || "Trade ledger sync failed.");
    showBanner(errTone, errMsg, {
      phase: "LEDGER_SYNC",
      status: res.status,
      errorCode: res.body && res.body.error_code,
      elapsedMs: res.elapsedMs,
      detail: res.body && res.body.detail ? String(res.body.detail) : "",
      rawBody: res.textSnippet,
    });
  } catch (err) {
    await fetchStatus();
    showBanner("error", "Trade ledger sync failed: " + (err && err.message ? err.message : String(err || "")), {
      phase: "LEDGER_SYNC",
      elapsedMs: err && err.elapsedMs,
    });
  } finally {
    setLedgerBusy(false, "");
    document.dispatchEvent(new Event("ibkr:lock-released"));
  }
}

export async function importLedgerFile(file) {
  if (!file || state.ledgerBusy) return;
  setLedgerBusy(true, "import");
  try {
    var formData = new window.FormData();
    formData.append("file", file);
    var res = await apiJson("/api/ledger/import", {
      method: "POST",
      timeoutMs: 60000,
      body: formData,
    });
    if (res.ok && res.body) {
      var b = res.body;
      var msg =
        "Imported " +
        b.filename +
        " (" +
        b.file_format +
        "): " +
        b.executions_inserted +
        " inserted, " +
        b.executions_updated +
        " updated, " +
        b.open_positions_imported +
        " open positions.";
      if (b.notices && b.notices.length) {
        msg += " " + b.notices.join(" ");
      }
      showBanner("info", msg, {
        phase: "LEDGER_IMPORT",
        elapsedMs: res.elapsedMs,
      });
      await loadLedger();
      await fetchStatus();
      await loadPaperTrades();
      return;
    }
    var errMsg = extractApiErrorMessage(res.body, res.textSnippet || "Ledger file import failed.");
    showBanner("error", errMsg, {
      phase: "LEDGER_IMPORT",
      status: res.status,
      errorCode: res.body && res.body.error_code,
      elapsedMs: res.elapsedMs,
      detail: res.body && res.body.detail ? String(res.body.detail) : "",
      rawBody: res.textSnippet,
    });
  } catch (err) {
    showBanner("error", "Ledger file import error: " + (err && err.message ? err.message : String(err || "")), {
      phase: "LEDGER_IMPORT",
    });
  } finally {
    if (dom.ledgerImportFile) {
      dom.ledgerImportFile.value = "";
    }
    setLedgerBusy(false, "");
    document.dispatchEvent(new Event("ibkr:lock-released"));
  }
}

export async function refreshOpenLedgerMtm() {
  if (state.ledgerBusy) return;
  setLedgerBusy(true, "mtm");
  try {
    var res = await apiJson("/api/ledger/mtm", {
      method: "POST",
      timeoutMs: 45000,
    });
    if (res.ok && res.body) {
      var b = res.body;
      var msg =
        "Refreshed live MTM marks for " +
        b.refreshed_count +
        " open position(s)" +
        (b.skipped_count ? " (" + b.skipped_count + " skipped)" : "") +
        ".";
      if (b.notices && b.notices.length) {
        msg += " " + b.notices.join(" ");
      }
      showBanner("info", msg, {
        phase: "LEDGER_MTM",
        elapsedMs: res.elapsedMs,
      });
      await loadLedger();
      await fetchStatus();
      return;
    }
    var errTone = res.status === 503 ? "warn" : "error";
    if (res.status === 503) {
      await fetchStatus();
    }
    var errMsg = extractApiErrorMessage(res.body, res.textSnippet || "Open MTM refresh failed.");
    showBanner(errTone, errMsg, {
      phase: "LEDGER_MTM",
      status: res.status,
      errorCode: res.body && res.body.error_code,
      elapsedMs: res.elapsedMs,
      detail: res.body && res.body.detail ? String(res.body.detail) : "",
      rawBody: res.textSnippet,
    });
  } catch (err) {
    await fetchStatus();
    showBanner("warn", "Open MTM refresh error: " + (err && err.message ? err.message : String(err || "")), {
      phase: "LEDGER_MTM",
    });
  } finally {
    setLedgerBusy(false, "");
    document.dispatchEvent(new Event("ibkr:lock-released"));
  }
}

registerPanelLifecycle("trade_ledger", {
  onShow: function (theme) {
    if (state.ledgerData && state.ledgerData.report) {
      renderLedgerChart(state.ledgerData.report, theme);
    }
  },
});

export {
  computeLedgerDateAxisSpec,
  renderLedgerChart,
  renderLedgerEmptyPlaceholder,
} from "./ledger_chart.js";
export {
  DEFAULT_LEDGER_SPLIT_PCT,
  MAX_LEDGER_SPLIT_PCT,
  MIN_LEDGER_SPLIT_PCT,
  applyLedgerSplitPct,
  clampLedgerSplitPct,
  clearLedgerSplitPref,
  computeLedgerSplitPct,
  initLedgerSplitter,
  readLedgerSplitPref,
  renderLedgerTable,
  toggleCampaignExpand,
  triggerLedgerReplay,
  writeLedgerSplitPref,
} from "./ledger_tables.js";
