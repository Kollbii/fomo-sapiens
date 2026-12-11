/* IBKR Options Analyzer dashboard — Live Portfolio Standing SSE stream, tick flashes & auto-resume. */

import { dom, state } from "./state.js";
import { showBanner } from "./helpers.js";
import { isPanelVisible } from "./panels.js";
import { fetchStatus } from "./api_client.js";
import { openSseConnection } from "./sse_client.js";
import { normalizeLiveStreamInterval } from "./settings_store.js";
import {
  buildPortfolioAiPrompt,
  countPromptWords,
  estimatePromptTokens,
} from "./portfolio_advisor_prompt.js";
import {
  renderPortfolioHoldingsTable,
  renderPortfolioKpis,
  renderPortfolioRiskRadar,
  renderPortfolioStatusBadge,
} from "./portfolio_advisor_render.js";

var RESUME_DELAY_MS = 600;
var TICK_FLASH_MS = 550;
var portfolioResumeTimer = null;
var portfolioOpened = false;

var AUTO_RESUME_REASONS = {
  refresh_chain: "IBKR refresh",
  batch_refresh: "batch load",
  ledger: "Trade Ledger operation",
  ledger_sync: "Trade Ledger sync",
  ledger_mtm: "Trade Ledger MTM refresh",
  portfolio_sync: "Portfolio standing sync",
  corridor_snapshot: "Wall Corridor snapshot",
};

var STOP_NOTICES = {
  superseded: "Portfolio Live stream stopped: a newer portfolio stream started.",
  corridor_stream: "Portfolio Live stream stopped: Wall Corridor stream started.",
  screener_stream: "Portfolio Live stream stopped: Best Option live screener started.",
  shutdown: "Portfolio Live stream stopped: server shutting down.",
};

function lockBusy() {
  return Boolean(state.loading || state.watchlistBatchBusy || state.portfolioBusy || state.ledgerBusy);
}

function portfolioCardVisible() {
  return isPanelVisible("portfolio_advisor") && !state.portfolioCollapsed;
}

function activeIntervalSec() {
  return normalizeLiveStreamInterval(state.liveStreamIntervalSec);
}

function extractReportMetricsMap(report) {
  var out = {};
  if (!report || typeof report !== "object") return out;
  var acct = report.account || null;
  var health = report.health || {};
  if (acct) {
    if (acct.net_liquidation !== null && acct.net_liquidation !== undefined) {
      out["kpi:nav"] = Number(acct.net_liquidation);
    }
    if (acct.total_cash_value !== null && acct.total_cash_value !== undefined) {
      out["kpi:cash"] = Number(acct.total_cash_value);
    }
    if (acct.buying_power !== null && acct.buying_power !== undefined) {
      out["kpi:bp"] = Number(acct.buying_power);
    }
    if (acct.maint_margin_req !== null && acct.maint_margin_req !== undefined) {
      out["kpi:margin"] = Number(acct.maint_margin_req);
    }
  }
  if (health.cushion_pct !== null && health.cushion_pct !== undefined) {
    out["kpi:cushion"] = Number(health.cushion_pct);
  }
  if (health.total_unrealized_pnl !== null && health.total_unrealized_pnl !== undefined) {
    out["kpi:unrealized_pnl"] = Number(health.total_unrealized_pnl);
  }
  if (health.total_daily_pnl !== null && health.total_daily_pnl !== undefined) {
    out["kpi:daily_pnl"] = Number(health.total_daily_pnl);
  }
  var groups = Array.isArray(report.groups) ? report.groups : [];
  for (var i = 0; i < groups.length; i++) {
    var g = groups[i];
    if (!g) continue;
    if (g.spot_price !== null && g.spot_price !== undefined) {
      out["spot:" + g.underlying] = Number(g.spot_price);
    }
    var legs = Array.isArray(g.legs) ? g.legs : [];
    for (var j = 0; j < legs.length; j++) {
      var leg = legs[j];
      if (!leg || !leg.position_key) continue;
      var val =
        leg.mark_price !== null && leg.mark_price !== undefined
          ? Number(leg.mark_price)
          : leg.unrealized_pnl_ex_fee !== null && leg.unrealized_pnl_ex_fee !== undefined
            ? Number(leg.unrealized_pnl_ex_fee)
            : null;
      if (val !== null && Number.isFinite(val)) {
        out["leg:" + leg.position_key] = val;
      }
    }
  }
  return out;
}

export function computePortfolioTickDirections(prevReport, nextReport, changedKeys) {
  var dirs = {};
  if (!prevReport || !nextReport) return dirs;
  var prevMap = extractReportMetricsMap(prevReport);
  var nextMap = extractReportMetricsMap(nextReport);
  var keys = Array.isArray(changedKeys) && changedKeys.length ? changedKeys : Object.keys(nextMap);
  for (var i = 0; i < keys.length; i++) {
    var k = keys[i];
    var p = prevMap[k];
    var n = nextMap[k];
    if (!Number.isFinite(p) || !Number.isFinite(n)) continue;
    if (n > p + 1e-9) dirs[k] = "up";
    else if (n < p - 1e-9) dirs[k] = "down";
  }
  return dirs;
}

export function syncPortfolioGatewayState() {
  if (!dom.portfolioStreamToggle) return;
  var offline = Boolean(state.status && state.status.connected === false);
  dom.portfolioStreamToggle.disabled = offline && !state.portfolioStreaming;
  var wrap = dom.portfolioStreamToggle.closest
    ? dom.portfolioStreamToggle.closest(".corridor-stream-switch")
    : null;
  if (wrap) {
    wrap.title = offline
      ? "IBKR Gateway offline \u2014 Connect Gateway to enable Portfolio Live Streaming"
      : "Opt-in Live Portfolio Streaming via IBKR Network (\u2264 90 subscriptions; auto-cancels on toggle off or navigation)";
  }
}

export function updatePortfolioLiveBadges() {
  var intervalSec = activeIntervalSec();
  var info = state.portfolioStreamInfo;
  var showBadges = Boolean(
    state.portfolioStreamWanted ||
      state.portfolioStreaming ||
      state.portfolioStreamSource ||
      state.portfolioStreamResumePending
  );

  if (dom.portfolioSubsBadge) {
    if (!showBadges || !info || !info.linesBudget) {
      dom.portfolioSubsBadge.hidden = true;
    } else {
      dom.portfolioSubsBadge.hidden = false;
      dom.portfolioSubsBadge.textContent = info.linesUsed + " / " + info.linesBudget + " SUBS";
      dom.portfolioSubsBadge.className = state.portfolioStreaming
        ? "badge badge--live"
        : "badge badge--info";
    }
  }

  if (dom.portfolioLiveBadge) {
    if (!showBadges) {
      dom.portfolioLiveBadge.hidden = true;
      return;
    }
    dom.portfolioLiveBadge.hidden = false;
    if (!portfolioCardVisible() && state.portfolioStreamWanted) {
      dom.portfolioLiveBadge.className = "badge badge--muted";
      dom.portfolioLiveBadge.textContent = "LIVE PAUSED \u2022 " + intervalSec + "s";
    } else if (state.portfolioStreamSource && !portfolioOpened) {
      dom.portfolioLiveBadge.className = "badge badge--amber";
      dom.portfolioLiveBadge.textContent = "CONNECTING \u2022 " + intervalSec + "s";
    } else if (state.portfolioStreaming) {
      var isDelayed = Boolean(info && info.mdLabel && /DELAYED/i.test(info.mdLabel));
      dom.portfolioLiveBadge.className = isDelayed ? "badge badge--delayed" : "badge badge--live";
      dom.portfolioLiveBadge.textContent = "LIVE \u2022 " + intervalSec + "s";
    } else if (state.portfolioStreamResumePending) {
      dom.portfolioLiveBadge.className = "badge badge--muted";
      dom.portfolioLiveBadge.textContent = "LIVE WAITING \u2022 " + intervalSec + "s";
    } else {
      dom.portfolioLiveBadge.className = "badge badge--muted";
      dom.portfolioLiveBadge.textContent = "LIVE STOPPED \u2022 " + intervalSec + "s";
    }
  }
}

function clearTickFlashTimer() {
  if (state.portfolioTickTimer) {
    window.clearTimeout(state.portfolioTickTimer);
    state.portfolioTickTimer = null;
  }
}

function syncPromptOnLiveFrame(report) {
  if (state.portfolioPromptDirty) {
    if (dom.portfolioPromptStaleBadge) {
      dom.portfolioPromptStaleBadge.hidden = false;
    }
    return;
  }
  if (dom.portfolioPromptStaleBadge) {
    dom.portfolioPromptStaleBadge.hidden = true;
  }
  var lang = String(state.aiPromptLanguage || "en").toLowerCase() === "pl" ? "pl" : "en";
  var generated = buildPortfolioAiPrompt(report, {
    question: state.portfolioQuestion,
    scenarioKey: state.portfolioScenarioKey,
    focusUnderlying: state.portfolioFocusUnderlying,
    focusLegKey: state.portfolioFocusLegKey,
    includePositions: state.portfolioCtxPositions,
    includeCampaigns: state.portfolioCtxCampaigns,
    includeCachedChain: state.portfolioCtxChain,
    ledgerReport: state.ledgerData ? state.ledgerData.report : null,
    lang: lang,
  });
  state.portfolioPromptLastGenerated = generated;
  if (dom.portfolioPromptPreview) {
    dom.portfolioPromptPreview.value = generated;
  }
  if (dom.portfolioPromptStats) {
    var words = countPromptWords(generated);
    var tokens = estimatePromptTokens(generated);
    dom.portfolioPromptStats.textContent =
      "~" + words + " words \u2022 ~" + tokens + " tokens \u2022 " + lang.toUpperCase();
  }
}

function applyLivePortfolioFrame(frame) {
  if (!frame || !frame.report) return;
  var prevReport = state.portfolioReport || (state.portfolioData && state.portfolioData.report) || null;
  var dirs = computePortfolioTickDirections(prevReport, frame.report, frame.changed_keys);

  state.portfolioReport = frame.report;
  state.portfolioOverflowKeys = Array.isArray(frame.overflow_position_keys)
    ? frame.overflow_position_keys.slice()
    : [];
  state.portfolioTickDirections = dirs;
  state.portfolioStreamInfo = {
    linesUsed: Number(frame.lines_used || 0),
    linesBudget: Number(
      frame.lines_budget || (state.portfolioStreamInfo ? state.portfolioStreamInfo.linesBudget : 90)
    ),
    optionBudget: Number(
      frame.option_lines_budget ||
        (state.portfolioStreamInfo ? state.portfolioStreamInfo.optionBudget : 88)
    ),
    mdLabel: frame.market_data_label ? String(frame.market_data_label) : "",
    intervalSec: Number(frame.interval_sec || activeIntervalSec()),
  };

  var gwEnabled = Boolean(state.portfolioData && state.portfolioData.gateway_sync_enabled);
  var wrapped = Object.assign({}, state.portfolioData || {}, {
    report: frame.report,
    gateway_sync_enabled: gwEnabled,
  });
  state.portfolioData = wrapped;

  renderPortfolioStatusBadge(wrapped);
  renderPortfolioKpis(frame.report, dirs);
  renderPortfolioRiskRadar(frame.report);
  renderPortfolioHoldingsTable(frame.report, gwEnabled, {
    tickDirections: dirs,
    overflowKeys: state.portfolioOverflowKeys,
  });
  syncPromptOnLiveFrame(frame.report);
  updatePortfolioLiveBadges();

  clearTickFlashTimer();
  if (Object.keys(dirs).length) {
    state.portfolioTickTimer = window.setTimeout(function () {
      state.portfolioTickTimer = null;
      state.portfolioTickDirections = {};
      if (state.portfolioReport) {
        renderPortfolioKpis(state.portfolioReport, {});
        renderPortfolioHoldingsTable(state.portfolioReport, gwEnabled, {
          tickDirections: {},
          overflowKeys: state.portfolioOverflowKeys,
        });
      }
    }, TICK_FLASH_MS);
  }
}

export function stopPortfolioLiveStream(options) {
  var opts = options || {};
  if (portfolioResumeTimer) {
    window.clearTimeout(portfolioResumeTimer);
    portfolioResumeTimer = null;
  }
  var hadStream = Boolean(state.portfolioStreaming || state.portfolioStreamSource);
  if (state.portfolioStreamSource) {
    try {
      state.portfolioStreamSource.close();
    } catch (_err) {
      /* ignore */
    }
    state.portfolioStreamSource = null;
  }
  state.portfolioStreaming = false;
  portfolioOpened = false;
  state.portfolioStreamId = "";
  if (opts.clearWanted !== false) {
    state.portfolioStreamWanted = false;
    state.portfolioStreamResumePending = false;
    if (dom.portfolioStreamToggle) dom.portfolioStreamToggle.checked = false;
  }
  if (opts.remote && hadStream) {
    try {
      window.fetch("/api/portfolio/stop", { method: "POST", keepalive: true }).catch(function () {});
    } catch (_err) {
      /* ignore */
    }
  }
  syncPortfolioGatewayState();
  updatePortfolioLiveBadges();
  if (!opts.silent && hadStream) {
    showBanner("info", "Portfolio Live stream stopped; IBKR subscriptions cancelled.", {
      phase: "PORTFOLIO_LIVE",
    });
  }
}

function handleStreamStopped(reason) {
  if (reason === "manual_stop") {
    updatePortfolioLiveBadges();
    return;
  }
  if (AUTO_RESUME_REASONS[reason] && state.portfolioStreamWanted) {
    state.portfolioStreamResumePending = true;
    updatePortfolioLiveBadges();
    showBanner(
      "info",
      "Portfolio Live paused: " +
        AUTO_RESUME_REASONS[reason] +
        " in progress; resumes automatically afterwards.",
      { phase: "PORTFOLIO_LIVE" }
    );
    tryResumePortfolioLive();
    return;
  }
  state.portfolioStreamResumePending = false;
  state.portfolioStreamWanted = false;
  if (dom.portfolioStreamToggle) dom.portfolioStreamToggle.checked = false;
  syncPortfolioGatewayState();
  updatePortfolioLiveBadges();
  var note = STOP_NOTICES[reason] || "Portfolio Live stream stopped" + (reason ? " (" + reason + ")." : ".");
  showBanner("info", note, { phase: "PORTFOLIO_LIVE" });
}

function tryResumePortfolioLive() {
  if (!state.portfolioStreamResumePending || !state.portfolioStreamWanted) return;
  if (state.portfolioStreaming || state.portfolioStreamSource || !portfolioCardVisible()) return;
  if (lockBusy()) return;
  if (portfolioResumeTimer) window.clearTimeout(portfolioResumeTimer);
  portfolioResumeTimer = window.setTimeout(function () {
    portfolioResumeTimer = null;
    if (
      state.portfolioStreamResumePending &&
      state.portfolioStreamWanted &&
      !state.portfolioStreaming &&
      !state.portfolioStreamSource &&
      portfolioCardVisible() &&
      !lockBusy()
    ) {
      startPortfolioLiveStream();
    }
  }, RESUME_DELAY_MS);
}

export function startPortfolioLiveStream() {
  stopPortfolioLiveStream({ remote: false, silent: true, clearWanted: false });
  state.portfolioStreamWanted = true;
  if (dom.portfolioStreamToggle) dom.portfolioStreamToggle.checked = true;

  if (!portfolioCardVisible()) {
    state.portfolioStreamResumePending = false;
    updatePortfolioLiveBadges();
    return;
  }
  if (lockBusy()) {
    state.portfolioStreamResumePending = true;
    updatePortfolioLiveBadges();
    return;
  }

  if (typeof document !== "undefined" && typeof document.dispatchEvent === "function") {
    document.dispatchEvent(
      new CustomEvent("ibkr:live-feed-starting", { detail: { source: "portfolio" } })
    );
  }

  var intervalSec = activeIntervalSec();
  var url = "/api/portfolio/stream?interval_sec=" + encodeURIComponent(String(intervalSec));
  state.portfolioStreamResumePending = false;
  state.portfolioStreaming = true;
  portfolioOpened = false;

  var conn = openSseConnection(url, {
    open: function (ev) {
      if (state.portfolioStreamSource !== conn || !ev || !ev.data) return;
      try {
        var d = JSON.parse(ev.data);
        state.portfolioStreamId = String(d.stream_id || "");
        portfolioOpened = true;
        state.portfolioStreamInfo = {
          linesUsed: 0,
          linesBudget: Number(d.lines_budget || 90),
          optionBudget: Number(d.option_lines_budget || 88),
          mdLabel: "",
          intervalSec: Number(d.interval_sec || intervalSec),
        };
        updatePortfolioLiveBadges();
        if (!state.status || !state.status.connected) {
          fetchStatus();
        }
      } catch (_err) {
        /* ignore malformed open */
      }
    },
    frame: function (ev) {
      if (state.portfolioStreamSource !== conn) {
        conn.close();
        return;
      }
      var frame = null;
      try {
        frame = JSON.parse(ev.data);
      } catch (_err) {
        return;
      }
      if (state.portfolioStreamId && frame.stream_id && frame.stream_id !== state.portfolioStreamId) {
        return;
      }
      applyLivePortfolioFrame(frame);
    },
    stopped: function (ev) {
      if (state.portfolioStreamSource !== conn) {
        conn.close();
        return;
      }
      var d = null;
      try {
        d = JSON.parse(ev.data);
      } catch (_err) {
        d = null;
      }
      stopPortfolioLiveStream({ remote: false, silent: true, clearWanted: false });
      handleStreamStopped(d && d.stop_reason ? String(d.stop_reason) : "");
    },
    error: function (ev) {
      var current = state.portfolioStreamSource === conn;
      if (!current) {
        conn.close();
        return;
      }
      var wasOpen = portfolioOpened;
      if (ev && ev.data) {
        var code = "";
        var msg = "IBKR Gateway error during Portfolio Live stream.";
        try {
          var errObj = JSON.parse(ev.data);
          if (errObj && errObj.message) msg = String(errObj.message);
          if (errObj && errObj.error_code) code = String(errObj.error_code);
        } catch (_err) {
          /* ignore */
        }
        var keepForBusy = code === "REFRESH_BUSY";
        stopPortfolioLiveStream({ remote: false, silent: true, clearWanted: keepForBusy });
        if (keepForBusy) {
          state.portfolioStreamResumePending = true;
        }
        updatePortfolioLiveBadges();
        fetchStatus();
        showBanner("warn", msg, { phase: "PORTFOLIO_LIVE", errorCode: code || undefined });
        return;
      }
      stopPortfolioLiveStream({ remote: wasOpen, silent: true, clearWanted: false });
      updatePortfolioLiveBadges();
      fetchStatus();
      showBanner(
        "warn",
        wasOpen
          ? "Portfolio Live stream interrupted; IBKR subscriptions cancelled."
          : "Portfolio Live stream could not be opened (refresh in progress or Gateway unreachable).",
        { phase: "PORTFOLIO_LIVE" }
      );
    },
  });

  state.portfolioStreamSource = conn;
  syncPortfolioGatewayState();
  updatePortfolioLiveBadges();
}

export function pausePortfolioLiveStream() {
  if (!state.portfolioStreaming && !state.portfolioStreamSource) {
    updatePortfolioLiveBadges();
    return;
  }
  stopPortfolioLiveStream({ remote: true, silent: true, clearWanted: false });
}

export function resumePortfolioLiveStreamIfWanted() {
  if (state.portfolioStreamWanted && portfolioCardVisible() && !state.portfolioStreaming) {
    startPortfolioLiveStream();
  } else {
    updatePortfolioLiveBadges();
  }
}

export function initPortfolioLiveStream() {
  if (dom.portfolioStreamToggle) {
    dom.portfolioStreamToggle.addEventListener("change", function () {
      if (dom.portfolioStreamToggle.checked) {
        startPortfolioLiveStream();
      } else {
        stopPortfolioLiveStream({ remote: true, silent: false, clearWanted: true });
      }
    });
  }

  if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
    document.addEventListener("ibkr:status-updated", syncPortfolioGatewayState);
    document.addEventListener("ibkr:lock-released", tryResumePortfolioLive);
    document.addEventListener("ibkr:live-feed-starting", function (ev) {
      var detail = ev && ev.detail;
      if (!detail || detail.source === "portfolio") return;
      if (state.portfolioStreaming || state.portfolioStreamSource || state.portfolioStreamWanted) {
        stopPortfolioLiveStream({ remote: false, silent: true, clearWanted: true });
      }
    });
    document.addEventListener("ibkr:live-interval-changed", function () {
      if (state.portfolioStreaming || state.portfolioStreamSource) {
        startPortfolioLiveStream();
      } else {
        updatePortfolioLiveBadges();
      }
    });
  }

  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("pagehide", function () {
      stopPortfolioLiveStream({ remote: true, silent: true, clearWanted: false });
    });
  }

  syncPortfolioGatewayState();
  updatePortfolioLiveBadges();
}

export function clearPortfolioPromptStaleBadge() {
  if (dom.portfolioPromptStaleBadge) {
    dom.portfolioPromptStaleBadge.hidden = true;
  }
}
