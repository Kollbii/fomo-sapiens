/* IBKR Options Analyzer dashboard — Best Option screener live SSE stream & Strategy Lab handoff. */

import {
  AUTO_RESUME_REASONS,
  BANNER_META,
  REALLOC_DEBOUNCE_MS,
  RESUME_DELAY_MS,
  S,
  STOP_NOTICES,
  cardVisible,
  effective,
  el,
  liveRowIds,
  liveWanted,
  lockBusy,
  warn,
} from "./screener_state.js";
import {
  renderAll,
  renderBody,
  renderStatusLine,
} from "./screener_render.js";
import { dom, state } from "./state.js";
import {
  extractApiErrorMessage,
  showBanner,
  syncPullScopeSummary,
} from "./helpers.js";
import { apiJson, fetchStatus } from "./api_client.js";
import { normalizeLiveStreamInterval } from "./settings_store.js";
import { openSseConnection } from "./sse_client.js";
import { stopCorridorStream, syncCorridorWithStrategy } from "./corridor.js";
import { ensurePanelVisible } from "./panels.js";
import {
  evaluateStrategyRequest,
  renderStrategyLegsTable,
  setActiveStrategyPresetUI,
} from "./strategy_lab.js";
import { loadChain } from "./network.js";

// ------------------------------------------------------------------ Live stream
export function updateLiveBadge() {
  var badge = el.liveBadge;
  var md = el.mdLabel;
  if (!S.prefs.live) {
    badge.hidden = true;
    md.hidden = true;
    return;
  }
  badge.hidden = false;
  badge.className = "badge badge--muted";
  var info = S.liveInfo;
  var intervalSec = normalizeLiveStreamInterval(state.liveStreamIntervalSec);
  if (!cardVisible()) {
    badge.textContent = "LIVE PAUSED (HIDDEN)";
  } else if (S.es && info && info.linesBudget) {
    badge.className = "badge badge--live";
    badge.textContent =
      "LIVE " +
      info.linesUsed +
      "/" +
      info.linesBudget +
      " lines \u2022 " +
      intervalSec +
      "s (options \u2264 " +
      info.optionBudget +
      ")";
  } else if (S.es) {
    badge.className = "badge badge--amber";
    badge.textContent = "LIVE CONNECTING…";
  } else if (S.resumePending) {
    badge.textContent = "LIVE WAITING (LOCK BUSY)";
  } else {
    badge.textContent = "LIVE STOPPED";
  }
  if (S.es && info && info.mdLabel) {
    md.hidden = false;
    md.className = /DELAYED/i.test(info.mdLabel) ? "badge badge--delayed" : "badge badge--live";
    md.textContent = info.mdLabel;
  } else {
    md.hidden = true;
  }
}

export function closeLive(opts) {
  var o = opts || {};
  if (S.reallocTimer) {
    window.clearTimeout(S.reallocTimer);
    S.reallocTimer = null;
  }
  var had = Boolean(S.es);
  if (S.es) {
    try {
      S.es.close();
    } catch (_err) {
      /* ignore */
    }
    S.es = null;
  }
  if (o.remote && (had || o.force)) {
    try {
      window.fetch("/api/screener/stop", { method: "POST", keepalive: true }).catch(function () {});
    } catch (_err) {
      /* ignore */
    }
  }
  S.streamId = "";
  S.opened = false;
  S.liveInfo = null;
  S.lastSentIds = [];
  if (o.clearOverlay && Object.keys(S.overlay).length) {
    S.overlay = {};
    if (S.initialized && S.result) renderAll();
  }
  if (S.initialized) updateLiveBadge();
}

export function openLive() {
  closeLive({ remote: false, clearOverlay: false });
  if (!liveWanted() || !S.result || !S.lastRunBody) {
    updateLiveBadge();
    return;
  }
  if (S.running) return; // the run completion re-opens the stream
  if (lockBusy()) {
    S.resumePending = true;
    updateLiveBadge();
    return;
  }
  var ids = liveRowIds();
  if (!ids.length) {
    S.liveNotices = ["Live screener idle: no calculated rows to stream."];
    renderStatusLine();
    updateLiveBadge();
    return;
  }
  if (typeof document !== "undefined" && typeof document.dispatchEvent === "function") {
    document.dispatchEvent(
      new CustomEvent("ibkr:live-feed-starting", { detail: { source: "screener" } })
    );
  }
  if (state.corridorStreaming || state.corridorStreamSource) {
    stopCorridorStream({ silent: true, skipRemoteStop: true });
    showBanner("info", "Wall Corridor stream stopped: Best Option live screener started.", BANNER_META);
  }
  var req = Object.assign({}, S.lastRunBody, { row_ids: ids });
  var intervalSec = normalizeLiveStreamInterval(state.liveStreamIntervalSec);
  var url =
    "/api/screener/stream?q=" +
    encodeURIComponent(JSON.stringify(req)) +
    "&interval_sec=" +
    encodeURIComponent(String(intervalSec));
  S.resumePending = false;
  S.lastSentIds = ids;
  S.liveNotices = [];
  var conn = openSseConnection(url, {
    open: function (ev) {
      // The native `open` event carries no data; the server's named `open` event does.
      if (S.es !== conn || !ev || !ev.data) return;
      try {
        var d = JSON.parse(ev.data);
        S.streamId = String(d.stream_id || "");
        S.opened = true;
        S.liveInfo = {
          linesUsed: 0,
          linesBudget: Number(d.lines_budget) || 0,
          optionBudget: Number(d.option_lines_budget) || 0,
          mdLabel: "",
        };
        updateLiveBadge();
        if (!state.status || !state.status.connected) {
          fetchStatus();
        }
      } catch (_err) {
        /* ignore malformed open */
      }
    },
    frame: function (ev) {
      if (S.es !== conn) {
        conn.close();
        return;
      }
      var d = null;
      try {
        d = JSON.parse(ev.data);
      } catch (_err) {
        return;
      }
      if (S.streamId && d.stream_id && d.stream_id !== S.streamId) return;
      applyFrame(d);
    },
    stopped: function (ev) {
      if (S.es !== conn) {
        conn.close();
        return;
      }
      var d = null;
      try {
        d = JSON.parse(ev.data);
      } catch (_err) {
        d = null;
      }
      closeLive({ remote: false, clearOverlay: true });
      handleStopped(d && d.stop_reason ? String(d.stop_reason) : "");
    },
    error: function (ev) {
      var current = S.es === conn;
      conn.close();
      if (!current) return;
      var wasOpen = S.opened;
      if (ev && ev.data) {
        var code = "";
        var msg = "IBKR Gateway error during the live screener stream.";
        try {
          var errObj = JSON.parse(ev.data);
          if (errObj && errObj.message) msg = String(errObj.message);
          if (errObj && errObj.error_code) code = String(errObj.error_code);
        } catch (_err) {
          /* ignore */
        }
        closeLive({ remote: false, clearOverlay: true });
        if (code === "REFRESH_BUSY") S.resumePending = true;
        updateLiveBadge();
        fetchStatus();
        warn(msg, { errorCode: code || undefined });
        return;
      }
      closeLive({ remote: wasOpen, clearOverlay: true });
      updateLiveBadge();
      fetchStatus();
      warn(
        wasOpen
          ? "Live screener stream interrupted; IBKR subscriptions cancelled."
          : "Live screener stream could not be opened (refresh or batch in progress, invalid inputs, or Gateway unreachable)."
      );
    },
  });
  S.es = conn;
  updateLiveBadge();
}

export function handleStopped(reason) {
  if (reason === "manual_stop") {
    updateLiveBadge();
    return;
  }
  if (AUTO_RESUME_REASONS[reason]) {
    S.resumePending = true;
    S.liveNotices = [
      "Live screener paused: " + AUTO_RESUME_REASONS[reason] + " in progress; it resumes automatically afterwards.",
    ];
    renderStatusLine();
    updateLiveBadge();
    tryResume();
    return;
  }
  S.resumePending = false;
  var note = STOP_NOTICES[reason] || "Live screener stopped" + (reason ? " (" + reason + ")." : ".");
  S.liveNotices = [note];
  renderStatusLine();
  updateLiveBadge();
  showBanner("info", note, BANNER_META);
}

export function tryResume() {
  if (!S.resumePending) return;
  if (!liveWanted() || S.es || S.running) return;
  if (lockBusy()) return;
  if (S.resumeTimer) window.clearTimeout(S.resumeTimer);
  S.resumeTimer = window.setTimeout(function () {
    S.resumeTimer = null;
    if (S.resumePending && liveWanted() && !S.es && !S.running && !lockBusy()) openLive();
  }, RESUME_DELAY_MS);
}

export function applyFrame(d) {
  var overlay = {};
  (d.rows || []).forEach(function (r) {
    overlay[r.row_id] = r;
  });
  S.overlay = overlay;
  S.liveInfo = {
    linesUsed: Number(d.lines_used) || 0,
    linesBudget: Number(d.lines_budget) || (S.liveInfo ? S.liveInfo.linesBudget : 0),
    optionBudget: Number(d.option_lines_budget) || (S.liveInfo ? S.liveInfo.optionBudget : 0),
    mdLabel: d.market_data_type_label ? String(d.market_data_type_label) : "",
  };
  S.liveNotices = d.notices && d.notices.length ? d.notices.slice() : [];
  // Frozen order: frames update cell contents only; sort/filter re-evaluate on user action.
  renderBody();
  renderStatusLine();
  updateLiveBadge();
}

export function scheduleReallocate() {
  if (!S.es || !S.streamId) return;
  if (S.reallocTimer) window.clearTimeout(S.reallocTimer);
  S.reallocTimer = window.setTimeout(doReallocate, REALLOC_DEBOUNCE_MS);
}

export async function doReallocate() {
  S.reallocTimer = null;
  if (!S.es || !S.streamId) return;
  var ids = liveRowIds();
  var same =
    ids.length === S.lastSentIds.length &&
    ids.every(function (id, i) {
      return id === S.lastSentIds[i];
    });
  if (same) return;
  var sid = S.streamId;
  var res = null;
  try {
    res = await apiJson("/api/screener/stream/reallocate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ stream_id: sid, row_ids: ids }),
    });
  } catch (err) {
    warn("Live screener re-allocation failed: " + (err && err.message ? err.message : "network error"));
    return;
  }
  if (sid !== S.streamId) return;
  if (res.status === 404) {
    openLive();
    return;
  }
  if (!res.ok) {
    warn(extractApiErrorMessage(res.body, "Live screener re-allocation failed."), {
      status: res.status,
      errorCode: res.body && res.body.error_code,
    });
    return;
  }
  S.lastSentIds = ids;
  if (res.body && res.body.notices && res.body.notices.length) {
    S.liveNotices = res.body.notices.slice();
    renderStatusLine();
  }
}

// ------------------------------------------------------------------ Open in Strategy Lab
export function waitForStrategyIdle(timeoutMs) {
  return new Promise(function (resolve) {
    var started = Date.now();
    (function poll() {
      if (!state.strategyBusy || Date.now() - started > timeoutMs) {
        resolve();
        return;
      }
      window.setTimeout(poll, 100);
    })();
  });
}

export async function openInStrategyLab(rowId) {
  var base = S.rowById[rowId];
  if (!base || base.status !== "ok") return;
  var eff = effective(base);
  if (!eff.legs || !eff.legs.length) return;
  if (dom.dteMaxSelect && S.prefs.dte && dom.dteMaxSelect.value !== S.prefs.dte) {
    var opt = dom.dteMaxSelect.querySelector('option[value="' + S.prefs.dte + '"]');
    if (opt) {
      dom.dteMaxSelect.value = S.prefs.dte;
      syncPullScopeSummary();
    }
  }
  var loadedSnap =
    state.chainData && state.chainData.meta ? state.chainData.meta.snapshot_id : "";
  if (state.ticker !== base.ticker || (base.snapshot_id && loadedSnap !== base.snapshot_id)) {
    await loadChain(base.ticker, base.snapshot_id || "");
  }
  if (!state.chainData) return;
  ensurePanelVisible("strategy");
  await waitForStrategyIdle(8000);
  if (dom.strategyQtyInput) dom.strategyQtyInput.value = "1";
  if (dom.strategyDaysSlider) dom.strategyDaysSlider.value = "0";
  if (dom.strategyIvSlider) dom.strategyIvSlider.value = "0";
  state.strategyLegs = eff.legs.map(function (l) {
    return { side: l.side, right: l.right, expiry: l.expiry, strike: l.strike, qty: l.qty };
  });
  state.strategyStockShares = Number(
    eff.stock_shares || (base.strategy_kind === "COVERED_CALL" ? 100 : 0)
  );
  setActiveStrategyPresetUI(base.strategy_kind);
  renderStrategyLegsTable();
  syncCorridorWithStrategy();
  await evaluateStrategyRequest({ silent: false });
  var card = document.querySelector('.chart-grid .panel-card[data-panel-id="strategy"]');
  if (card && card.scrollIntoView) card.scrollIntoView({ behavior: "smooth", block: "start" });
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("ibkr:live-feed-starting", function (ev) {
    var detail = ev && ev.detail;
    if (!detail || detail.source === "screener") return;
    if (S.es) {
      S.resumePending = false;
      closeLive({ remote: false, clearOverlay: true });
    }
  });
  document.addEventListener("ibkr:live-interval-changed", function () {
    if (S.es) {
      openLive();
    } else {
      updateLiveBadge();
    }
  });
}
