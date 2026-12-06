/* IBKR Options Analyzer dashboard — Watchlist multi-ticker batch lifecycle, polling & progress strip. */

import { dom, state } from "./state.js";
import {
  buildRefreshDtePayload,
  extractApiErrorMessage,
  showBanner,
} from "./helpers.js";
import { apiJson, fetchStatus } from "./api_client.js";
import { loadChain } from "./network.js";
import { stopCorridorStream } from "./corridor.js";

var BATCH_POLL_MS = 1500;
var BATCH_POLL_WARN_AFTER = 3;

export function isLiveBatch(batch) {
  return Boolean(batch) && (batch.state === "running" || batch.state === "cancelling");
}

export function batchItem(sym) {
  var batch = state.watchlistBatch;
  if (!batch || !batch.items) return null;
  for (var i = 0; i < batch.items.length; i++) {
    if (batch.items[i].ticker === sym) return batch.items[i];
  }
  return null;
}

export function retryTickers(batch) {
  if (!batch || !batch.items) return [];
  return batch.items
    .filter(function (it) {
      return it.state !== "done";
    })
    .map(function (it) {
      return it.ticker;
    });
}

export function isAbortedOrFailedBatch(batch) {
  return Boolean(batch) && (batch.state === "aborted" || Number(batch.failed_count) > 0);
}

export function renderProgress() {
  if (!dom.watchlistProgress) return;
  var b = state.watchlistBatch;
  if (!b) {
    dom.watchlistProgress.hidden = true;
    return;
  }
  var live = isLiveBatch(b);
  dom.watchlistProgress.hidden = false;
  if (dom.watchlistProgressRunning) dom.watchlistProgressRunning.hidden = !live;
  if (dom.watchlistSummary) dom.watchlistSummary.hidden = live;
  if (live) {
    var total = Number(b.total) || 0;
    var finished =
      (Number(b.done_count) || 0) + (Number(b.failed_count) || 0) + (Number(b.cancelled_count) || 0);
    var pct = total > 0 ? Math.min(100, Math.round((finished / total) * 100)) : 0;
    if (dom.watchlistProgressFill) dom.watchlistProgressFill.style.width = pct + "%";
    if (dom.watchlistProgressTrack) dom.watchlistProgressTrack.setAttribute("aria-valuenow", String(pct));
    var cur = b.current_ticker || "";
    if (dom.watchlistProgressText) {
      dom.watchlistProgressText.textContent =
        b.state === "cancelling"
          ? "Stopping\u2026"
          : finished + "/" + total + " \u00B7 " + (cur ? cur + "\u2026" : "starting\u2026");
    }
    if (dom.watchlistCancel) dom.watchlistCancel.disabled = b.state === "cancelling";
    return;
  }
  var text = (b.done_count || 0) + " loaded, " + (b.failed_count || 0) + " failed";
  if (b.not_started_count) text += ", " + b.not_started_count + " not started";
  var partialCount = (b.items || []).filter(function (it) {
    return it.partial;
  }).length;
  if (partialCount) text += ", " + partialCount + " partial";
  if (b.cancelled_count) text += ", " + b.cancelled_count + " cancelled";
  if (dom.watchlistSummaryText) dom.watchlistSummaryText.textContent = text;
  var retryN = retryTickers(b).length;
  if (dom.watchlistRetry) {
    dom.watchlistRetry.hidden = retryN === 0;
    dom.watchlistRetry.textContent = "Retry (" + retryN + ")";
  }
}

export function createBatchController(ui) {
  function stopPoll() {
    if (state.watchlistPollTimer) {
      window.clearTimeout(state.watchlistPollTimer);
      state.watchlistPollTimer = null;
    }
  }

  function schedulePoll() {
    if (state.watchlistPollTimer) return;
    state.watchlistPollTimer = window.setTimeout(pollBatch, BATCH_POLL_MS);
  }

  async function onBatchFinished(batch) {
    // Lets the Best Option screener recalculate from the new snapshots and auto-resume live mode.
    document.dispatchEvent(new Event("ibkr:batch-finished"));
    document.dispatchEvent(new Event("ibkr:lock-released"));
    await Promise.all([ui.refreshWatchlist(), fetchStatus()]);
    var follow = state.watchlistFollow;
    state.watchlistFollow = null;
    if (follow) {
      var item = null;
      for (var i = 0; i < batch.items.length; i++) {
        if (batch.items[i].ticker === follow.ticker) item = batch.items[i];
      }
      if (item && item.state === "done") {
        // User-initiated single load: the dashboard view follows it.
        state.watchlistBatch = null;
        renderProgress();
        ui.updateRows();
        await loadChain(follow.ticker, "");
        if (follow.notice) {
          showBanner("info", follow.notice, { ticker: follow.ticker, phase: "WATCHLIST" });
        }
        return;
      }
    }
    if (batch.state === "aborted" && batch.notices && batch.notices.length) {
      showBanner("warn", batch.notices[batch.notices.length - 1], { phase: "BATCH_LOAD" });
      return;
    }
    if (follow) {
      var fItem = null;
      for (var j = 0; j < batch.items.length; j++) {
        if (batch.items[j].ticker === follow.ticker) fItem = batch.items[j];
      }
      if (fItem && fItem.state === "failed") {
        showBanner("error", fItem.error || "Load failed for " + follow.ticker + ".", {
          ticker: follow.ticker,
          phase: "BATCH_LOAD",
          errorCode: fItem.error_code,
        });
        return;
      }
      if (fItem && (fItem.state === "cancelled" || fItem.state === "not_started")) {
        showBanner("info", "Load of " + follow.ticker + " was cancelled.", {
          ticker: follow.ticker,
          phase: "BATCH_LOAD",
        });
        return;
      }
    }
    if (batch.notices && batch.notices.length) {
      showBanner("info", batch.notices.join(" "), { phase: "BATCH_LOAD" });
    }
  }

  function applyBatch(batch, source) {
    state.watchlistBatch = batch;
    var live = isLiveBatch(batch);
    state.watchlistBatchBusy = live;
    renderProgress();
    ui.updateRows();
    ui.syncControls();
    if (live) {
      schedulePoll();
      return;
    }
    stopPoll();
    if (source !== "attach") {
      onBatchFinished(batch);
    } else if (isAbortedOrFailedBatch(batch)) {
      fetchStatus();
    }
  }

  async function pollBatch() {
    state.watchlistPollTimer = null;
    var batch = state.watchlistBatch;
    if (!isLiveBatch(batch)) return;
    var res = null;
    try {
      res = await apiJson("/api/refresh/batch/" + encodeURIComponent(batch.batch_id));
    } catch (_err) {
      res = null;
    }
    if (res && res.ok && res.body) {
      state.watchlistPollFailures = 0;
      applyBatch(res.body, "poll");
      return;
    }
    if (res && res.status === 404) {
      state.watchlistBatch = null;
      state.watchlistBatchBusy = false;
      state.watchlistFollow = null;
      renderProgress();
      ui.updateRows();
      ui.syncControls();
      document.dispatchEvent(new Event("ibkr:lock-released"));
      showBanner("warn", "Batch status was lost (server restarted?). Reloading watchlist markers.", {
        phase: "BATCH_LOAD",
        status: 404,
      });
      ui.refreshWatchlist();
      return;
    }
    state.watchlistPollFailures += 1;
    if (state.watchlistPollFailures === BATCH_POLL_WARN_AFTER) {
      showBanner("warn", "Lost contact with the batch status endpoint; retrying\u2026", {
        phase: "BATCH_LOAD",
      });
    }
    schedulePoll();
  }

  async function attachCurrentBatch() {
    try {
      var res = await apiJson("/api/refresh/batch/current");
      if (res.ok && res.body) {
        if (isLiveBatch(res.body)) {
          state.watchlistPollFailures = 0;
          applyBatch(res.body, "attach");
          return true;
        }
        if (isAbortedOrFailedBatch(res.body)) {
          fetchStatus();
        }
      }
    } catch (_err) {
      /* nothing to attach */
    }
    return false;
  }

  async function startBatch(tickers, follow) {
    if (!tickers.length || state.watchlistBatchBusy) return false;
    if (state.loading) {
      showBanner("warn", "A single IBKR refresh is in progress. Try again when it finishes.", {
        phase: "BATCH_LOAD",
      });
      return false;
    }
    if (state.corridorStreaming || state.corridorStreamSource) {
      stopCorridorStream({ silent: true });
    }
    var dte = buildRefreshDtePayload();
    var body = {
      tickers: tickers,
      range_pct: dom.rangeSelect ? Number(dom.rangeSelect.value) : 0.2,
      dte_min: dte.dte_min,
      dte_max: dte.dte_max,
      include_short_dte: dte.include_short_dte,
    };
    state.watchlistFollow = follow || null;
    state.watchlistBatchBusy = true;
    ui.syncControls();
    var res;
    try {
      res = await apiJson("/api/refresh/batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
    } catch (err) {
      state.watchlistBatchBusy = false;
      state.watchlistFollow = null;
      ui.syncControls();
      showBanner("error", "Unable to start the batch load (network error).", {
        phase: "BATCH_LOAD",
        detail: err && err.message ? err.message : String(err || ""),
      });
      return false;
    }
    if (res.ok && res.body && res.body.batch_id) {
      state.watchlistPollFailures = 0;
      applyBatch(res.body, "start");
      return true;
    }
    state.watchlistBatchBusy = false;
    state.watchlistFollow = null;
    ui.syncControls();
    showBanner(res.status === 409 ? "warn" : "error", extractApiErrorMessage(res.body, "Batch load could not be started."), {
      phase: "BATCH_LOAD",
      status: res.status,
      errorCode: res.body && res.body.error_code,
      detail: res.body && res.body.detail ? String(res.body.detail) : "",
    });
    if (res.status === 409) {
      attachCurrentBatch();
    }
    return false;
  }

  async function cancelBatch() {
    var batch = state.watchlistBatch;
    if (!isLiveBatch(batch)) return;
    if (dom.watchlistCancel) dom.watchlistCancel.disabled = true;
    if (dom.watchlistProgressText) dom.watchlistProgressText.textContent = "Stopping\u2026";
    try {
      var res = await apiJson("/api/refresh/batch/" + encodeURIComponent(batch.batch_id) + "/cancel", {
        method: "POST",
      });
      if (res.ok && res.body) {
        applyBatch(res.body, "poll");
        return;
      }
      showBanner("error", extractApiErrorMessage(res.body, "Unable to cancel the batch."), {
        phase: "BATCH_LOAD",
        status: res.status,
        errorCode: res.body && res.body.error_code,
      });
    } catch (err) {
      showBanner("error", "Unable to cancel the batch (network error).", {
        phase: "BATCH_LOAD",
        detail: err && err.message ? err.message : String(err || ""),
      });
    }
    if (dom.watchlistCancel) dom.watchlistCancel.disabled = false;
  }

  return {
    stopPoll: stopPoll,
    schedulePoll: schedulePoll,
    applyBatch: applyBatch,
    onBatchFinished: onBatchFinished,
    pollBatch: pollBatch,
    attachCurrentBatch: attachCurrentBatch,
    startBatch: startBatch,
    cancelBatch: cancelBatch,
  };
}
