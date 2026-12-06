/* IBKR Options Analyzer dashboard — Fetch JSON helper and gateway status fetcher. */

import { bootstrap, state } from "./state.js";
import {
  configuredDefaultMdType,
  configuredFallbackMdType,
  configuredMarketDataMode,
} from "./helpers.js";
import { renderStatusBadges } from "./badges.js";

export async function apiJson(url, options) {
  var opts = options ? Object.assign({}, options) : {};
  var timeoutMs = Number(opts.timeoutMs || 0);
  delete opts.timeoutMs;

  var timerId = null;
  var timedOut = false;
  var controller = null;
  if (timeoutMs > 0 && typeof AbortController !== "undefined" && !opts.signal) {
    controller = new AbortController();
    opts.signal = controller.signal;
    timerId = window.setTimeout(function () {
      timedOut = true;
      try {
        controller.abort();
      } catch (_abortErr) {
        /* ignore */
      }
    }, timeoutMs);
  }

  var startedAt = Date.now();
  try {
    var resp = await window.fetch(url, opts);
    var elapsedMs = Date.now() - startedAt;
    var rawText = "";
    var body = null;
    if (typeof resp.text === "function") {
      try {
        rawText = await resp.text();
        if (rawText && rawText.trim()) {
          body = JSON.parse(rawText);
        }
      } catch (_parseErr) {
        body = null;
      }
    } else if (typeof resp.json === "function") {
      try {
        body = await resp.json();
      } catch (_jsonErr) {
        body = null;
      }
    }
    var snippet = rawText && body === null ? rawText.trim().slice(0, 280) : "";
    return {
      ok: resp.ok,
      status: resp.status,
      body: body,
      textSnippet: snippet,
      elapsedMs: elapsedMs,
      timedOut: timedOut,
    };
  } catch (err) {
    if (err && typeof err === "object") {
      err.elapsedMs = Date.now() - startedAt;
      err.timedOut = timedOut || err.name === "AbortError";
    }
    throw err;
  } finally {
    if (timerId !== null) {
      window.clearTimeout(timerId);
    }
  }
}

export async function fetchStatus(tickerOverride) {
  var targetTicker = tickerOverride || state.ticker;
  var url = "/api/status";
  if (targetTicker) {
    url += "?ticker=" + encodeURIComponent(targetTicker);
  }
  try {
    var res = await apiJson(url);
    if (res.ok && res.body) {
      renderStatusBadges(res.body);
      if (typeof CustomEvent === "function" && typeof document.dispatchEvent === "function") {
        document.dispatchEvent(new CustomEvent("ibkr:status-updated", { detail: res.body }));
      }
    }
  } catch (_err) {
    renderStatusBadges({
      connected: false,
      connection_state: "offline",
      connection_notice: null,
      host: bootstrap.ibkrHost || "127.0.0.1",
      port: bootstrap.ibkrPort || 4001,
      market_data_mode: configuredMarketDataMode(),
      default_market_data_type: configuredDefaultMdType(),
      fallback_market_data_type: configuredFallbackMdType(),
      active_market_data_type: configuredDefaultMdType(),
    });
  }
}
