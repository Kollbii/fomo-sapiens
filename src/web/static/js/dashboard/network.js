/* IBKR Options Analyzer dashboard — Network requests: status, chain loading, refresh and snapshot fetches. */

import {
  dom,
  state,
} from "./state.js";
import {
  applyTickerPullPrefsToControls,
  buildActivePullScopeText,
  buildRefreshDtePayload,
  extractApiErrorMessage,
  gatewayAddressLabel,
  parseDashboardDteWindow,
  partialReasonLabel,
  resetControlCapabilities,
  setActiveTickerUI,
  showBanner,
  syncControlsFromMeta,
  updateExportLink,
  writeTickerPullPrefs,
} from "./helpers.js";
import {
  renderChainBadges,
  renderKpis,
} from "./badges.js";
import {
  populateWallsDteFilter,
  purgeCharts,
} from "./charts.js";
import {
  renderAllCharts,
} from "./panels.js";
import {
  populateDteFilter,
  populateTableHeaderFilters,
  renderTable,
} from "./chain_table.js";
import {
  renderSnapshotSelect,
} from "./snapshots.js";
import {
  maybeAutoPopulateStrategy,
  syncStrategySelectors,
} from "./strategy_lab.js";
import {
  stopCorridorStream,
  syncCorridorFromChain,
} from "./corridor.js";
import {
  backtestOnSnapshotsLoaded,
} from "./backtest.js";
import {
  loadPaperTrades,
} from "./backtest_paper.js";
import {
  apiJson,
  fetchStatus,
} from "./api_client.js";

export { apiJson, fetchStatus };

var chainLoadSeq = 0;

async function fetchSnapshots(ticker) {
  var res = await apiJson("/api/snapshots/" + encodeURIComponent(ticker));
  if (ticker !== state.ticker) return;
  if (res.ok && res.body) {
    renderSnapshotSelect(res.body);
    backtestOnSnapshotsLoaded(ticker);
    return;
  }
  renderSnapshotSelect({ snapshots: [] });
  backtestOnSnapshotsLoaded(ticker);
}

export async function loadChain(ticker, snapshotId) {
  var seq = ++chainLoadSeq;
  if (state.corridorStreaming || state.corridorStreamSource) {
    stopCorridorStream({ silent: true });
  }
  var prevTicker = state.ticker;
  state.ticker = ticker;
  state.snapshotId = snapshotId || "";
  setActiveTickerUI(ticker);
  if (ticker !== prevTicker) {
    applyTickerPullPrefsToControls(ticker);
  }

  await fetchSnapshots(ticker);
  if (seq !== chainLoadSeq) return;
  var dteWin = parseDashboardDteWindow(dom.dteMaxSelect ? dom.dteMaxSelect.value : "120");
  var chainParams = new URLSearchParams();
  if (snapshotId) {
    chainParams.set("snapshot_id", snapshotId);
  }
  chainParams.set("dte_min", String(dteWin.min));
  chainParams.set("dte_max", String(dteWin.max));
  var url = "/api/chain/" + encodeURIComponent(ticker) + "?" + chainParams.toString();

  var res;
  try {
    res = await apiJson(url);
  } catch (err) {
    if (seq !== chainLoadSeq) return;
    showBanner("error", "Unable to load option chain for " + ticker + ".", {
      ticker: ticker,
      phase: "CHAIN_LOAD",
      elapsedMs: err && err.elapsedMs,
      detail: err && err.message ? err.message : String(err || ""),
    });
    return;
  }
  if (seq !== chainLoadSeq) return;

  if (res.ok && res.body) {
    try {
      state.chainData = res.body;
      state.snapshotId = res.body.meta.snapshot_id;
      updateExportLink();
      syncControlsFromMeta(res.body.meta);
      renderChainBadges(res.body.meta);
      renderKpis(res.body);
      populateDteFilter(res.body);
      populateTableHeaderFilters(res.body);
      populateWallsDteFilter(res.body);
      syncStrategySelectors(res.body);
      syncCorridorFromChain(res.body);
      renderAllCharts(res.body);
      renderTable(res.body);
      maybeAutoPopulateStrategy(res.body);

      if (res.body.partial) {
        showBanner(
          "warn",
          "Partial snapshot (" +
            partialReasonLabel(res.body.partial_reason) +
            "): only contracts from finished pages were saved. Not used by the Backtest." +
            (res.body.meta.notices && res.body.meta.notices.length
              ? " " + res.body.meta.notices.join(" ")
              : ""),
          { ticker: ticker, phase: "CHAIN_LOAD", elapsedMs: res.elapsedMs }
        );
      } else if (res.body.meta.notices && res.body.meta.notices.length) {
        showBanner("info", res.body.meta.notices.join(" "), {
          ticker: ticker,
          phase: "CHAIN_LOAD",
          elapsedMs: res.elapsedMs,
        });
      } else {
        showBanner("", "");
      }
    } catch (renderErr) {
      if (window.console && window.console.error) {
        window.console.error(renderErr);
      }
      var renderMsg =
        renderErr && renderErr.message ? renderErr.message : String(renderErr || "Render error");
      showBanner("warn", "Snapshot loaded, UI render warning: " + renderMsg, {
        ticker: ticker,
        phase: "UI_RENDER",
        elapsedMs: res.elapsedMs,
        detail: renderErr && renderErr.stack ? String(renderErr.stack).slice(0, 400) : renderMsg,
      });
    }
    return;
  }

  if (res.status === 404) {
    state.chainData = null;
    state.strategyLoadedTicker = "";
    resetControlCapabilities();
    applyTickerPullPrefsToControls(ticker);
    await fetchStatus(ticker);
    if (seq !== chainLoadSeq) return;
    purgeCharts();
    renderChainBadges(null);
    renderKpis(null);
    populateDteFilter(null);
    populateTableHeaderFilters(null);
    populateWallsDteFilter(null);
    syncStrategySelectors(null);
    syncCorridorFromChain(null);
    renderTable(null);
    var rangeEmptyDetail =
      res.body && typeof res.body.detail === "string"
        ? res.body.detail
        : res.body && typeof res.body.message === "string"
          ? res.body.message
          : "";
    var isRangeEmpty = rangeEmptyDetail.indexOf("requested DTE range") !== -1;
    var notFoundMsg = isRangeEmpty
      ? "No contracts found in the " +
        dteWin.label +
        " window for " +
        ticker +
        ". Switch DTE window or click REFRESH FROM IBKR" +
        (dteWin.isShortIncluded ? " with 0\u201329d Backtest enabled." : ".")
      : "No cached snapshot exists for " +
        ticker +
        ". Click REFRESH FROM IBKR to pull and archive live/delayed chain data.";
    showBanner("info", notFoundMsg, {
      ticker: ticker,
      phase: "CHAIN_LOAD",
      status: 404,
      elapsedMs: res.elapsedMs,
    });
    return;
  }

  var errMsg = extractApiErrorMessage(
    res.body,
    res.textSnippet || "Unable to load option chain for " + ticker + "."
  );
  showBanner("error", errMsg, {
    ticker: ticker,
    phase: "CHAIN_LOAD",
    status: res.status,
    errorCode: res.body && res.body.error_code,
    elapsedMs: res.elapsedMs,
    detail: res.body && res.body.detail ? String(res.body.detail) : "",
    rawBody: res.textSnippet,
  });
}

export async function refreshFromIBKR() {
  if (state.loading || state.watchlistBatchBusy) return;
  if (state.corridorStreaming || state.corridorStreamSource) {
    stopCorridorStream({ silent: true });
  }
  var reqTicker = state.ticker;
  state.loading = true;
  if (dom.refreshBtn) {
    dom.refreshBtn.disabled = true;
    dom.refreshBtn.textContent = "REFRESHING...";
  }
  if (dom.stickyRefreshBtn) {
    dom.stickyRefreshBtn.disabled = true;
    dom.stickyRefreshBtn.textContent = "REFRESHING...";
  }

  var rangeVal = dom.rangeSelect ? Number(dom.rangeSelect.value) : 0.2;
  var stepRaw = dom.stepSelect ? dom.stepSelect.value : "auto";
  var stepVal = stepRaw === "auto" ? null : Number(stepRaw);
  var dtePayload = buildRefreshDtePayload();
  var pullScope = buildActivePullScopeText();
  writeTickerPullPrefs(reqTicker);

  try {
    // Stage 1: HTTP / IBKR Gateway Pull
    var res;
    try {
      res = await apiJson("/api/refresh", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        timeoutMs: 150000,
        body: JSON.stringify({
          ticker: reqTicker,
          range_pct: rangeVal,
          strike_step: stepVal,
          dte_min: dtePayload.dte_min,
          dte_max: dtePayload.dte_max,
          include_short_dte: dtePayload.include_short_dte,
          display_dte_min: dtePayload.display_dte_min,
          display_dte_max: dtePayload.display_dte_max,
        }),
      });
    } catch (httpErr) {
      await fetchStatus();
      var rawErrMsg =
        httpErr && httpErr.message ? httpErr.message : String(httpErr || "Request aborted");
      var isTimeout = Boolean(httpErr && httpErr.timedOut);
      var bannerTitle = isTimeout
        ? "IBKR refresh timed out after 150s. Preserving cached snapshot view."
        : "Network or gateway interruption during refresh (" +
          rawErrMsg +
          "). Preserving cached snapshot view.";
      showBanner("warn", bannerTitle, {
        ticker: reqTicker,
        pullScope: pullScope,
        phase: isTimeout ? "TIMEOUT" : "REFRESH_HTTP",
        elapsedMs: httpErr && httpErr.elapsedMs,
        detail: rawErrMsg,
        hint: isTimeout
          ? "Try narrowing Range %, raising Strike Step ($5/$10), or lowering Max DTE before retrying."
          : "Verify IBKR Gateway (" +
            gatewayAddressLabel() +
            ") and FastAPI server availability; cached snapshot remains active.",
      });
      return;
    }

    if (!res.ok || !res.body) {
      await fetchStatus();
      var fallbackMsg =
        res.status === 503
          ? "IBKR Gateway (" +
            gatewayAddressLabel() +
            ") is offline or unreachable. Preserving cached snapshot view."
          : "Refresh failed (HTTP " + res.status + "). Preserving cached snapshot view.";
      var apiMsg = extractApiErrorMessage(res.body, res.textSnippet || fallbackMsg);
      showBanner(res.status === 503 ? "warn" : "error", apiMsg, {
        ticker: reqTicker,
        pullScope: pullScope,
        phase: res.status === 503 ? "GATEWAY" : "REFRESH_HTTP",
        status: res.status,
        errorCode: res.body && res.body.error_code,
        elapsedMs: res.elapsedMs,
        detail: res.body && res.body.detail ? String(res.body.detail) : "",
        rawBody: res.textSnippet,
        hint:
          res.status === 503
            ? "Check IBKR Gateway connection on " +
              gatewayAddressLabel() +
              "; cached view preserved."
            : "Preserving previous cached snapshot view.",
      });
      return;
    }

    // Tell the watchlist panel a new snapshot exists (decoupled event; no import cycle).
    document.dispatchEvent(new Event("ibkr:snapshot-saved"));

    // Stage 2: Post-Refresh DOM / Plotly Render
    try {
      if (state.ticker !== reqTicker) {
        await fetchStatus();
        showBanner(
          "info",
          "Archived IBKR snapshot " +
            res.body.meta.snapshot_id +
            " for " +
            reqTicker +
            " in the background.",
          {
            ticker: reqTicker,
            pullScope: pullScope,
            phase: "REFRESH_OK",
            elapsedMs: res.elapsedMs,
          }
        );
        return;
      }
      await fetchSnapshots(reqTicker);
      await fetchStatus();
      if (state.ticker !== reqTicker) {
        showBanner(
          "info",
          "Archived IBKR snapshot " +
            res.body.meta.snapshot_id +
            " for " +
            reqTicker +
            " in the background.",
          {
            ticker: reqTicker,
            pullScope: pullScope,
            phase: "REFRESH_OK",
            elapsedMs: res.elapsedMs,
          }
        );
        return;
      }
      state.chainData = res.body;
      state.snapshotId = res.body.meta.snapshot_id;
      updateExportLink();
      loadPaperTrades();
      syncControlsFromMeta(res.body.meta, { fromRefresh: true });
      renderChainBadges(res.body.meta);
      renderKpis(res.body);
      populateDteFilter(res.body);
      populateTableHeaderFilters(res.body);
      populateWallsDteFilter(res.body);
      syncStrategySelectors(res.body);
      syncCorridorFromChain(res.body);
      renderAllCharts(res.body);
      renderTable(res.body);
      maybeAutoPopulateStrategy(res.body);
      var msg =
        res.body.meta.notices && res.body.meta.notices.length
          ? res.body.meta.notices.join(" ")
          : res.body.meta.exchange_native_verified &&
              res.body.meta.exchange_validated_strike_count
            ? "Archived IBKR snapshot " +
              res.body.meta.snapshot_id +
              " (" +
              res.body.meta.exchange_validated_strike_count +
              " exchange-validated strikes)."
            : "Archived new IBKR snapshot " + res.body.meta.snapshot_id + ".";
      showBanner("info", msg, {
        ticker: reqTicker,
        pullScope: pullScope,
        phase: "REFRESH_OK",
        elapsedMs: res.elapsedMs,
      });
    } catch (renderErr) {
      if (window.console && window.console.error) {
        window.console.error(renderErr);
      }
      var renderErrMsg =
        renderErr && renderErr.message ? renderErr.message : String(renderErr || "Render error");
      showBanner("warn", "Snapshot saved, UI render warning: " + renderErrMsg, {
        ticker: reqTicker,
        pullScope: pullScope,
        phase: "UI_RENDER",
        elapsedMs: res.elapsedMs,
        detail:
          renderErr && renderErr.stack ? String(renderErr.stack).slice(0, 400) : renderErrMsg,
        hint: "The CSV snapshot was archived on disk; reload or adjust panel view if charts look stale.",
      });
    }
  } finally {
    state.loading = false;
    if (dom.refreshBtn) {
      dom.refreshBtn.disabled = Boolean(state.watchlistBatchBusy);
      dom.refreshBtn.textContent = "REFRESH FROM IBKR";
    }
    if (dom.stickyRefreshBtn) {
      dom.stickyRefreshBtn.disabled = Boolean(state.watchlistBatchBusy);
      dom.stickyRefreshBtn.textContent = "REFRESH";
    }
    // Lock holder finished: lets the Best Option screener auto-resume its live stream.
    document.dispatchEvent(new Event("ibkr:lock-released"));
  }
}
