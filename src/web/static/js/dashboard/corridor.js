/* IBKR Options Analyzer dashboard — Wall Strike Corridor: preview, one-shot quotes, SSE streaming & strategy sync. */

import {
  dom,
  state,
} from "./state.js";
import {
  configuredDefaultMdType,
  extractApiErrorMessage,
  fmtMoney,
  formatCorridorAutoFollowLabel,
  formatExpiryIso,
  gatewayAddressLabel,
  resolveCorridorTargetExpiry,
  showBanner,
  snapDteValueToExpiries,
  sortedChainExpiries,
  syncAutoFollowOptionLabels,
  themeVars,
} from "./helpers.js";
import {
  isPanelVisible,
  registerPanelLifecycle,
} from "./panels.js";
import { renderTable } from "./chain_table.js";
import {
  apiJson,
  fetchStatus,
} from "./api_client.js";
import { loadUiSettings, normalizeLiveStreamInterval } from "./settings_store.js";
import { openSseConnection } from "./sse_client.js";
import {
  buildCorridorLegLookup,
  corridorKey,
  getDefaultMaxContracts,
  getDefaultWindowStrikes,
  getHardMaxContracts,
  normalizeCorridorLeg,
  renderCorridorChart,
  renderCorridorKpis,
  renderCorridorTable,
  updateCorridorStatusUI,
  updateCorridorSubsBadge,
} from "./corridor_render.js";

var corridorStrategyHooks = {
  refreshLegs: null,
  evaluateStrategy: null,
};

export function registerCorridorStrategyHooks(hooks) {
  if (!hooks || typeof hooks !== "object") return;
  if (typeof hooks.refreshLegs === "function") {
    corridorStrategyHooks.refreshLegs = hooks.refreshLegs;
  }
  if (typeof hooks.evaluateStrategy === "function") {
    corridorStrategyHooks.evaluateStrategy = hooks.evaluateStrategy;
  }
}

export function restoreCorridorPreferences() {
  var prefs = loadUiSettings();
  if (
    prefs &&
    prefs.corridorWindow !== null &&
    prefs.corridorWindow !== undefined &&
    Number.isFinite(Number(prefs.corridorWindow)) &&
    Number(prefs.corridorWindow) >= 1
  ) {
    var win = Math.round(Number(prefs.corridorWindow));
    state.corridorWindow = win;
    state.corridorWindowUserSet = true;
    if (dom.corridorWindowSelect) {
      dom.corridorWindowSelect.value = String(win);
    }
  }
  if (dom.corridorAutoReprice && typeof prefs.corridorAutoReprice === "boolean") {
    dom.corridorAutoReprice.checked = prefs.corridorAutoReprice;
  }
}

function syncCorridorGatewayState() {
  var offline = Boolean(state.status && state.status.connected === false);
  if (dom.corridorRefreshBtn && !state.corridorBusy) {
    dom.corridorRefreshBtn.disabled = offline;
    dom.corridorRefreshBtn.title = offline
      ? "IBKR Gateway offline \u2014 Cached corridor preview remains active"
      : "Fetch one-shot IBKR quotes for Wall Corridor contracts (\u2264 90 subs)";
  }
  if (dom.corridorStreamToggle) {
    var disableStream = offline && !state.corridorStreaming;
    dom.corridorStreamToggle.disabled = disableStream;
    var wrap = dom.corridorStreamToggle.closest
      ? dom.corridorStreamToggle.closest(".corridor-stream-switch")
      : null;
    if (wrap) {
      wrap.title = offline
        ? "IBKR Gateway offline \u2014 Connect Gateway to enable Live Streaming"
        : "Opt-in Live Constant Streaming via IBKR Network (\u2264 90 subscriptions; auto-cancels on toggle off or navigation)";
    }
  }
}

function syncCorridorDefaultsFromStatus() {
  var defWin = getDefaultWindowStrikes();
  if (!state.corridorWindowUserSet) {
    state.corridorWindow = defWin;
    if (dom.corridorWindowSelect) {
      for (var i = 0; i < dom.corridorWindowSelect.options.length; i++) {
        if (dom.corridorWindowSelect.options[i].value === String(defWin)) {
          dom.corridorWindowSelect.value = String(defWin);
          break;
        }
      }
    }
    if (
      state.chainData &&
      !state.corridorStreaming &&
      (!state.corridorFrame || state.corridorFrame.mode === "PREVIEW") &&
      (!state.corridorFrame || state.corridorFrame.window_strikes !== defWin)
    ) {
      applyCorridorFrame(buildLocalCorridorPreview(state.chainData), { mergeIntoChain: false });
      return;
    }
  }
  updateCorridorSubsBadge(state.corridorFrame);
}

export function corridorLegSubscriptionSignature(data) {
  var targetExp = data ? resolveCorridorTargetExpiry(data) || "" : "";
  var defWin = getDefaultWindowStrikes();
  var win = dom.corridorWindowSelect
    ? Math.max(1, parseInt(dom.corridorWindowSelect.value, 10) || defWin)
    : Number(state.corridorWindow || defWin);
  var keySet = {};
  var legs = Array.isArray(state.strategyLegs) ? state.strategyLegs : [];
  for (var i = 0; i < legs.length; i++) {
    var norm = normalizeCorridorLeg(legs[i]);
    if (!norm) continue;
    var k = corridorKey(norm.expiry, norm.strike, norm.right);
    keySet[k] = true;
  }
  var sortedKeys = Object.keys(keySet).sort();
  return [targetExp, String(win), sortedKeys.join(",")].join("::");
}

function corridorPriorityLegsList() {
  if (!state.strategyLegs || !state.strategyLegs.length) return [];
  var seen = {};
  var out = [];
  for (var i = 0; i < state.strategyLegs.length; i++) {
    var norm = normalizeCorridorLeg(state.strategyLegs[i]);
    if (!norm) continue;
    var k = corridorKey(norm.expiry, norm.strike, norm.right);
    if (seen[k]) continue;
    seen[k] = true;
    out.push({ expiry: norm.expiry, strike: norm.strike, right: norm.right });
  }
  return out;
}

function corridorPriorityLegsParam() {
  return corridorPriorityLegsList()
    .map(function (l) {
      return l.expiry + "|" + l.strike + "|" + l.right;
    })
    .join(",");
}

function corridorWallsForExpiry(data, targetExp) {
  if (!data || !data.walls) return { putWall: null, callWall: null, basis: "VOLUME" };
  var basis = data.walls.primary_basis || "VOLUME";
  var byDte = data.walls.by_dte || [];
  for (var i = 0; i < byDte.length; i++) {
    if (String(byDte[i].expiry) === String(targetExp)) {
      return {
        putWall: byDte[i].primary_put_wall ? Number(byDte[i].primary_put_wall.strike) : null,
        callWall: byDte[i].primary_call_wall ? Number(byDte[i].primary_call_wall.strike) : null,
        basis: basis,
      };
    }
  }
  return {
    putWall: data.walls.aggregate_primary_put_wall
      ? Number(data.walls.aggregate_primary_put_wall.strike)
      : null,
    callWall: data.walls.aggregate_primary_call_wall
      ? Number(data.walls.aggregate_primary_call_wall.strike)
      : null,
    basis: basis,
  };
}

export function buildLocalCorridorPreview(data) {
  if (!data || !data.contracts || !data.contracts.length) return null;
  var exps = sortedChainExpiries(data);
  if (!exps.length) return null;
  var defWin = getDefaultWindowStrikes();
  var win = dom.corridorWindowSelect
    ? Math.max(1, parseInt(dom.corridorWindowSelect.value, 10) || defWin)
    : defWin;
  state.corridorWindow = win;
  var maxCap = getDefaultMaxContracts();
  var hardMax = getHardMaxContracts();
  var chosenExp = resolveCorridorTargetExpiry(data) || exps[0].expiry;
  var chosenDte = exps[0].dte;
  var foundExp = false;
  for (var i = 0; i < exps.length; i++) {
    if (exps[i].expiry === chosenExp) {
      chosenDte = exps[i].dte;
      foundExp = true;
      break;
    }
  }
  if (!foundExp) {
    chosenExp = exps[0].expiry;
    chosenDte = exps[0].dte;
  }
  state.corridorExpiry = chosenExp;

  var spot = Number(data.meta.underlying_price || 0);
  var wInfo = corridorWallsForExpiry(data, chosenExp);
  var expRows = data.contracts.filter(function (c) {
    return String(c.expiry) === String(chosenExp);
  });
  if (!expRows.length) return null;

  var strikeMap = {};
  for (var r = 0; r < expRows.length; r++) {
    strikeMap[Number(expRows[r].strike)] = true;
  }
  var strikes = Object.keys(strikeMap)
    .map(function (s) {
      return Number(s);
    })
    .sort(function (a, b) {
      return a - b;
    });
  if (!strikes.length) return null;

  function nearestIdx(targetVal) {
    var bestI = 0;
    var bestD = Math.abs(strikes[0] - targetVal);
    for (var k = 1; k < strikes.length; k++) {
      var d = Math.abs(strikes[k] - targetVal);
      if (d < bestD) {
        bestI = k;
        bestD = d;
      }
    }
    return bestI;
  }

  var pwIdx = nearestIdx(wInfo.putWall !== null ? wInfo.putWall : spot);
  var cwIdx = nearestIdx(wInfo.callWall !== null ? wInfo.callWall : spot);
  var atmIdx = nearestIdx(spot);
  var idxLookup = {};
  for (var si = 0; si < strikes.length; si++) {
    idxLookup[strikes[si].toFixed(6)] = si;
  }

  var legKeys = {};
  var legs = corridorPriorityLegsList();
  for (var l = 0; l < legs.length; l++) {
    legKeys[corridorKey(legs[l].expiry, legs[l].strike, legs[l].right)] = true;
  }

  function inBand(idx, anchorIdx) {
    return idx >= anchorIdx - win && idx <= anchorIdx + win;
  }

  var candidates = [];
  var seen = {};
  for (var a = 0; a < data.contracts.length; a++) {
    var row = data.contracts[a];
    var rk = corridorKey(row.expiry, row.strike, row.right);
    var isExpMatch = String(row.expiry) === String(chosenExp);
    var sIdx = isExpMatch ? idxLookup[Number(row.strike).toFixed(6)] : undefined;
    var inPw = sIdx !== undefined && inBand(sIdx, pwIdx);
    var inCw = sIdx !== undefined && inBand(sIdx, cwIdx);
    var inAtm = sIdx !== undefined && inBand(sIdx, atmIdx);
    var isLeg = Boolean(legKeys[rk]);
    if (!isLeg && !(inPw || inCw || inAtm)) continue;
    if (seen[rk]) continue;
    seen[rk] = true;

    var tier = 3;
    var dist = sIdx !== undefined ? Math.abs(sIdx - atmIdx) : 0;
    if (isLeg) {
      tier = 0;
      dist = 0;
    } else if ((inPw && row.right === "P") || (inCw && row.right === "C")) {
      tier = 1;
      dist = inPw && row.right === "P" ? Math.abs(sIdx - pwIdx) : Math.abs(sIdx - cwIdx);
    } else if (inPw || inCw) {
      tier = 2;
      dist = Math.min(
        inPw ? Math.abs(sIdx - pwIdx) : 999,
        inCw ? Math.abs(sIdx - cwIdx) : 999
      );
    }

    var zone = "ATM";
    if (sIdx === undefined) zone = "STRATEGY_LEG";
    else if (inPw && inCw) zone = "BOTH_WALLS";
    else if (inPw) zone = "PUT_WALL";
    else if (inCw) zone = "CALL_WALL";
    else if (isLeg) zone = "STRATEGY_LEG";

    var bid = row.bid !== null && row.bid !== undefined ? Number(row.bid) : null;
    var ask = row.ask !== null && row.ask !== undefined ? Number(row.ask) : null;
    var mid =
      bid !== null && ask !== null && bid > 0 && ask >= bid
        ? (bid + ask) / 2.0
        : row.mid !== null && row.mid !== undefined
          ? Number(row.mid)
          : row.last !== null && row.last !== undefined
            ? Number(row.last)
            : row.close !== null && row.close !== undefined
              ? Number(row.close)
              : null;
    var spreadPct =
      bid !== null && ask !== null && mid && bid > 0 && ask >= bid
        ? ((ask - bid) / mid) * 100.0
        : null;

    candidates.push({
      sortRank: [tier, dist, Math.abs(Number(row.strike) - spot), Number(row.strike)],
      quote: {
        option_conid: row.option_conid || 0,
        expiry: String(row.expiry),
        dte: Number(row.dte),
        strike: Number(row.strike),
        right: String(row.right),
        zone: zone,
        is_put_wall:
          isExpMatch &&
          wInfo.putWall !== null &&
          Math.abs(Number(row.strike) - wInfo.putWall) < 1e-4 &&
          row.right === "P",
        is_call_wall:
          isExpMatch &&
          wInfo.callWall !== null &&
          Math.abs(Number(row.strike) - wInfo.callWall) < 1e-4 &&
          row.right === "C",
        is_strategy_leg: isLeg,
        bid: bid,
        ask: ask,
        mid: mid,
        last: row.last !== null && row.last !== undefined ? Number(row.last) : null,
        close: row.close !== null && row.close !== undefined ? Number(row.close) : null,
        spread_pct: spreadPct,
        volume: row.volume,
        open_interest: row.open_interest,
        iv: row.iv,
        delta: row.delta,
        gamma: row.gamma,
        theta: row.theta,
        vega: row.vega,
        greeks_source: row.greeks_source || "NONE",
        updated_ts_utc: data.meta.snapshot_ts_utc || "",
      },
    });
  }

  candidates.sort(function (a, b) {
    for (var tIdx = 0; tIdx < a.sortRank.length; tIdx++) {
      if (a.sortRank[tIdx] !== b.sortRank[tIdx]) return a.sortRank[tIdx] - b.sortRank[tIdx];
    }
    return 0;
  });
  var selected = candidates.slice(0, maxCap).map(function (x) {
    return x.quote;
  });
  selected.sort(function (a, b) {
    if (a.dte !== b.dte) return a.dte - b.dte;
    if (a.strike !== b.strike) return a.strike - b.strike;
    return a.right < b.right ? -1 : a.right > b.right ? 1 : 0;
  });

  return {
    ticker: data.meta.underlying,
    snapshot_id: data.meta.snapshot_id,
    target_expiry: chosenExp,
    target_dte: chosenDte,
    window_strikes: win,
    max_contracts: maxCap,
    subscribed_count: 0,
    subscription_cap: hardMax,
    underlying_price: spot,
    market_data_type: data.meta.market_data_type || configuredDefaultMdType(),
    primary_call_wall: wInfo.callWall,
    primary_put_wall: wInfo.putWall,
    wall_basis: wInfo.basis,
    updated_ts_utc: data.meta.snapshot_ts_utc || "",
    sequence: 0,
    mode: "PREVIEW",
    elapsed_ms: null,
    changed_keys: [],
    quotes: selected,
    notices: [],
  };
}

function mergeCorridorQuotesIntoChain(frame, options) {
  if (!state.chainData || !state.chainData.contracts || !frame || !frame.quotes) return false;
  var opts = options || {};
  var bypassThrottle = Boolean(opts.bypassAutoThrottle);
  if (frame.underlying_price && frame.underlying_price > 0) {
    state.chainData.meta.underlying_price = frame.underlying_price;
    if (dom.kpiSpot) {
      var spotValEl = dom.kpiSpot.querySelector(".kpi-value");
      if (spotValEl) spotValEl.textContent = fmtMoney(frame.underlying_price);
    }
  }

  var byKey = {};
  for (var i = 0; i < frame.quotes.length; i++) {
    var q = frame.quotes[i];
    byKey[corridorKey(q.expiry, q.strike, q.right)] = q;
  }

  var touched = false;
  for (var c = 0; c < state.chainData.contracts.length; c++) {
    var row = state.chainData.contracts[c];
    var match = byKey[corridorKey(row.expiry, row.strike, row.right)];
    if (!match) continue;
    touched = true;
    row.bid = match.bid;
    row.ask = match.ask;
    row.mid = match.mid;
    if (match.mid !== null && match.mid !== undefined) row.mark_price = match.mid;
    row.last = match.last;
    row.close = match.close;
    if (match.volume !== null && match.volume !== undefined) row.volume = match.volume;
    if (match.open_interest !== null && match.open_interest !== undefined) {
      row.open_interest = match.open_interest;
    }
    if (match.iv !== null && match.iv !== undefined) row.iv = match.iv;
    if (match.delta !== null && match.delta !== undefined) row.delta = match.delta;
    if (match.gamma !== null && match.gamma !== undefined) row.gamma = match.gamma;
    if (match.theta !== null && match.theta !== undefined) row.theta = match.theta;
    if (match.vega !== null && match.vega !== undefined) row.vega = match.vega;
    if (match.greeks_source && match.greeks_source !== "NONE") {
      row.greeks_source = match.greeks_source;
    }
  }

  if (touched) {
    if (typeof corridorStrategyHooks.refreshLegs === "function") {
      corridorStrategyHooks.refreshLegs();
    }
    renderTable(state.chainData);
  }

  if (
    dom.corridorAutoReprice &&
    dom.corridorAutoReprice.checked &&
    state.strategyLegs.length &&
    (bypassThrottle || (!state.strategyBusy && Date.now() - state.corridorLastRepriceAt >= 2000))
  ) {
    if (typeof corridorStrategyHooks.evaluateStrategy === "function") {
      corridorStrategyHooks.evaluateStrategy({ silent: true });
    }
  }
  return touched;
}

export function applyCorridorFrame(frame, options) {
  var opts = options || {};
  state.corridorFrame = frame;
  updateCorridorStatusUI(frame, opts.modeLabel);
  renderCorridorKpis(frame);
  renderCorridorTable(frame);
  if (isPanelVisible("corridor")) {
    renderCorridorChart(frame, themeVars());
  }
  if (opts.mergeIntoChain) {
    mergeCorridorQuotesIntoChain(frame, opts);
  }
}

function copyLiveQuoteOverlay(srcQuote, dstQuote) {
  if (!srcQuote || !dstQuote) return dstQuote;
  var out = Object.assign({}, dstQuote);
  var fields = [
    "option_conid",
    "bid",
    "ask",
    "mid",
    "last",
    "close",
    "spread_pct",
    "volume",
    "open_interest",
    "iv",
    "delta",
    "gamma",
    "theta",
    "vega",
    "greeks_source",
    "updated_ts_utc",
  ];
  for (var i = 0; i < fields.length; i++) {
    var f = fields[i];
    if (srcQuote[f] !== undefined) {
      out[f] = srcQuote[f];
    }
  }
  return out;
}

export function reconcileCorridorFrameWithStrategy(prevFrame, preview, strategyLegs) {
  if (!preview) return prevFrame || null;
  var legLookup = buildCorridorLegLookup(strategyLegs);
  if (!prevFrame || prevFrame.mode === "PREVIEW" || !Array.isArray(prevFrame.quotes)) {
    return preview;
  }

  var prevByKey = {};
  for (var i = 0; i < prevFrame.quotes.length; i++) {
    var pq = prevFrame.quotes[i];
    if (!pq) continue;
    prevByKey[corridorKey(pq.expiry, pq.strike, pq.right)] = pq;
  }

  var sameTargetExpiry = String(prevFrame.target_expiry || "") === String(preview.target_expiry || "");
  var allCovered = sameTargetExpiry && preview.quotes.length > 0;
  if (allCovered) {
    for (var j = 0; j < preview.quotes.length; j++) {
      var q = preview.quotes[j];
      if (!prevByKey[corridorKey(q.expiry, q.strike, q.right)]) {
        allCovered = false;
        break;
      }
    }
  }

  var mergedQuotes = [];
  for (var k = 0; k < preview.quotes.length; k++) {
    var pqNext = preview.quotes[k];
    var pKey = corridorKey(pqNext.expiry, pqNext.strike, pqNext.right);
    var prevQ = prevByKey[pKey];
    var baseQ = prevQ ? copyLiveQuoteOverlay(prevQ, pqNext) : Object.assign({}, pqNext);
    baseQ.is_strategy_leg = Boolean(legLookup[pKey]);
    baseQ.zone = pqNext.zone;
    baseQ.is_put_wall = pqNext.is_put_wall;
    baseQ.is_call_wall = pqNext.is_call_wall;
    mergedQuotes.push(baseQ);
  }

  if (allCovered) {
    return Object.assign({}, prevFrame, {
      window_strikes: preview.window_strikes,
      max_contracts: preview.max_contracts,
      quotes: mergedQuotes,
    });
  }

  return Object.assign({}, preview, { quotes: mergedQuotes });
}

export function syncCorridorWithStrategy(options) {
  var opts = options || {};
  if (!state.chainData) return null;
  syncAutoFollowOptionLabels(state.chainData);

  if (state.corridorStreaming) {
    var frame = state.corridorFrame;
    if (frame && Array.isArray(frame.quotes)) {
      var legLookup = buildCorridorLegLookup(state.strategyLegs);
      for (var i = 0; i < frame.quotes.length; i++) {
        var q = frame.quotes[i];
        if (!q) continue;
        q.is_strategy_leg = Boolean(legLookup[corridorKey(q.expiry, q.strike, q.right)]);
      }
      renderCorridorTable(frame);
      if (isPanelVisible("corridor")) {
        renderCorridorChart(frame, themeVars());
      }
    }

    var nextSig = corridorLegSubscriptionSignature(state.chainData);
    if (nextSig === state.corridorStreamSignature) {
      if (state.corridorStreamSyncTimer) {
        clearTimeout(state.corridorStreamSyncTimer);
        state.corridorStreamSyncTimer = null;
      }
      return frame || null;
    }

    if (state.corridorStreamSyncTimer) {
      clearTimeout(state.corridorStreamSyncTimer);
      state.corridorStreamSyncTimer = null;
    }
    state.corridorStreamSyncTimer = setTimeout(function () {
      state.corridorStreamSyncTimer = null;
      if (
        state.corridorStreaming &&
        state.chainData &&
        corridorLegSubscriptionSignature(state.chainData) !== state.corridorStreamSignature
      ) {
        startCorridorStream();
      }
    }, 400);
    return frame || null;
  }

  var preview = buildLocalCorridorPreview(state.chainData);
  var nextFrame =
    !state.corridorFrame || state.corridorFrame.mode === "PREVIEW" || opts.forcePreview
      ? preview
      : reconcileCorridorFrameWithStrategy(state.corridorFrame, preview, state.strategyLegs);
  applyCorridorFrame(nextFrame, { mergeIntoChain: false });
  return nextFrame;
}

export function syncCorridorFromChain(data) {
  if (state.corridorStreaming || state.corridorStreamSource) {
    stopCorridorStream({ silent: true });
  }
  state.corridorPrevMids = {};
  if (dom.corridorStreamToggle) dom.corridorStreamToggle.checked = false;

  if (dom.corridorExpirySelect) {
    var prev = dom.corridorExpirySelect.value;
    dom.corridorExpirySelect.innerHTML = "";
    var autoOpt = document.createElement("option");
    autoOpt.value = "";
    autoOpt.textContent = formatCorridorAutoFollowLabel(data);
    dom.corridorExpirySelect.appendChild(autoOpt);
    var exps = sortedChainExpiries(data);
    var snappedCorridorExp = snapDteValueToExpiries(prev, exps, {
      allowBuckets: false,
      emptyValue: "",
    });
    for (var i = 0; i < exps.length; i++) {
      var opt = document.createElement("option");
      opt.value = exps[i].expiry;
      opt.textContent = formatExpiryIso(exps[i].expiry) + " (" + exps[i].dte + "d)";
      if (snappedCorridorExp && snappedCorridorExp === exps[i].expiry) opt.selected = true;
      dom.corridorExpirySelect.appendChild(opt);
    }
    dom.corridorExpirySelect.value = snappedCorridorExp || "";
  }

  var preview = buildLocalCorridorPreview(data);
  applyCorridorFrame(preview, { mergeIntoChain: false });
}

export async function refreshCorridorQuotesOneShot() {
  if (!state.chainData || state.corridorBusy) {
    if (!state.chainData) {
      showBanner("warn", "Load or refresh an option snapshot before fetching Corridor quotes.");
    }
    return;
  }
  var reqTicker = state.ticker;
  var reqSnap = state.snapshotId || "";
  state.corridorBusy = true;
  if (dom.corridorRefreshBtn) {
    dom.corridorRefreshBtn.disabled = true;
    dom.corridorRefreshBtn.textContent = "FETCHING CORRIDOR...";
  }
  var defWin = getDefaultWindowStrikes();
  var maxContracts = getDefaultMaxContracts();
  var winVal = dom.corridorWindowSelect
    ? Math.max(1, parseInt(dom.corridorWindowSelect.value, 10) || defWin)
    : Number(state.corridorWindow || defWin);
  var expVal = resolveCorridorTargetExpiry(state.chainData);
  try {
    var res = await apiJson("/api/corridor/quotes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ticker: reqTicker,
        snapshot_id: reqSnap || null,
        target_expiry: expVal,
        window_strikes: winVal,
        max_contracts: maxContracts,
        priority_legs: corridorPriorityLegsList(),
      }),
    });
    if (
      state.ticker !== reqTicker ||
      (reqSnap && state.snapshotId && state.snapshotId !== reqSnap)
    ) {
      return;
    }
    if (res.ok && res.body) {
      applyCorridorFrame(res.body, { mergeIntoChain: true, bypassAutoThrottle: true });
      await fetchStatus();
      if (
        state.ticker !== reqTicker ||
        (reqSnap && state.snapshotId && state.snapshotId !== reqSnap)
      ) {
        return;
      }
      if (res.body.notices && res.body.notices.length) {
        showBanner("info", res.body.notices.join(" "));
      }
    } else if (res.status === 503) {
      await fetchStatus();
      showBanner(
        "warn",
        extractApiErrorMessage(
          res.body,
          res.textSnippet || "IBKR Gateway is offline. Preserving cached corridor view."
        ),
        {
          ticker: reqTicker,
          phase: "CORRIDOR",
          status: res.status,
          elapsedMs: res.elapsedMs,
          rawBody: res.textSnippet,
        }
      );
    } else {
      showBanner(
        "warn",
        extractApiErrorMessage(res.body, res.textSnippet || "Corridor quotes pull failed."),
        {
          ticker: reqTicker,
          phase: "CORRIDOR",
          status: res.status,
          elapsedMs: res.elapsedMs,
          rawBody: res.textSnippet,
        }
      );
    }
  } catch (err) {
    if (
      state.ticker !== reqTicker ||
      (reqSnap && state.snapshotId && state.snapshotId !== reqSnap)
    ) {
      return;
    }
    showBanner("error", "Corridor quote request failed.", {
      ticker: reqTicker,
      phase: "CORRIDOR",
      elapsedMs: err && err.elapsedMs,
      detail: err && err.message ? err.message : String(err || ""),
    });
  } finally {
    state.corridorBusy = false;
    if (dom.corridorRefreshBtn) {
      dom.corridorRefreshBtn.textContent = "Refresh Corridor Quotes";
    }
    syncCorridorGatewayState();
    document.dispatchEvent(new Event("ibkr:lock-released"));
  }
}

function postCorridorStop() {
  var prior = state.corridorStopPromise;
  var runStop = function () {
    try {
      return Promise.resolve(
        window.fetch("/api/corridor/stop", { method: "POST", keepalive: true })
      ).catch(function () {});
    } catch (_err) {
      return Promise.resolve();
    }
  };
  var p = (prior ? prior.then(runStop, runStop) : runStop()).finally(function () {
    if (state.corridorStopPromise === p) {
      state.corridorStopPromise = null;
    }
  });
  state.corridorStopPromise = p;
  return p;
}

export function stopCorridorStream(options) {
  var opts = options || {};
  if (state.corridorStreamSyncTimer) {
    clearTimeout(state.corridorStreamSyncTimer);
    state.corridorStreamSyncTimer = null;
  }
  state.corridorStreamEpoch += 1;
  state.corridorStreamSignature = "";
  var wasActive = Boolean(state.corridorStreaming || state.corridorStreamSource);
  state.corridorStreaming = false;
  if (dom.corridorStreamToggle) dom.corridorStreamToggle.checked = false;
  if (state.corridorStreamSource) {
    try {
      state.corridorStreamSource.close();
    } catch (_err) {
      /* ignore */
    }
    state.corridorStreamSource = null;
  }
  if (wasActive && !opts.skipRemoteStop) {
    postCorridorStop().then(function () {
      if (typeof document !== "undefined") {
        document.dispatchEvent(new Event("ibkr:lock-released"));
      }
    });
  }
  updateCorridorStatusUI(state.corridorFrame, opts.modeLabel || null);
  if (wasActive) {
    updateCorridorSubsBadge(null);
  }
  if (!opts.silent && wasActive) {
    showBanner("info", "Live Wall Corridor streaming stopped; IBKR subscriptions cancelled.");
  }
}

export async function startCorridorStream() {
  if (!state.chainData) {
    if (dom.corridorStreamToggle) dom.corridorStreamToggle.checked = false;
    showBanner("warn", "Load or refresh an option snapshot before enabling Live Streaming.");
    return;
  }
  if (typeof document !== "undefined" && typeof document.dispatchEvent === "function") {
    document.dispatchEvent(
      new CustomEvent("ibkr:live-feed-starting", { detail: { source: "corridor" } })
    );
  }
  if (state.corridorStreamSyncTimer) {
    clearTimeout(state.corridorStreamSyncTimer);
    state.corridorStreamSyncTimer = null;
  }

  var myEpoch = ++state.corridorStreamEpoch;
  var wasActive = Boolean(state.corridorStreaming || state.corridorStreamSource);
  if (state.corridorStreamSource) {
    try {
      state.corridorStreamSource.close();
    } catch (_err) {
      /* ignore */
    }
    state.corridorStreamSource = null;
  }

  state.corridorStreaming = true;
  state.corridorStreamSignature = corridorLegSubscriptionSignature(state.chainData);
  if (dom.corridorStreamToggle) dom.corridorStreamToggle.checked = true;
  updateCorridorStatusUI(state.corridorFrame, "CONNECTING STREAM...");

  if (wasActive) {
    postCorridorStop();
  }
  while (state.corridorStopPromise) {
    await state.corridorStopPromise;
    if (!state.corridorStreaming || state.corridorStreamEpoch !== myEpoch || !state.chainData) {
      return;
    }
  }

  state.corridorStreamSignature = corridorLegSubscriptionSignature(state.chainData);
  var defWin = getDefaultWindowStrikes();
  var maxContracts = getDefaultMaxContracts();
  var winVal = dom.corridorWindowSelect
    ? Math.max(1, parseInt(dom.corridorWindowSelect.value, 10) || defWin)
    : Number(state.corridorWindow || defWin);
  var expVal = resolveCorridorTargetExpiry(state.chainData) || "";
  var params = new URLSearchParams();
  if (state.snapshotId) params.set("snapshot_id", state.snapshotId);
  if (expVal) params.set("target_expiry", expVal);
  params.set("window_strikes", String(winVal));
  params.set("max_contracts", String(maxContracts));
  var legParam = corridorPriorityLegsParam();
  if (legParam) params.set("priority_legs", legParam);
  params.set("interval_sec", String(normalizeLiveStreamInterval(state.liveStreamIntervalSec)));

  var url = "/api/corridor/stream/" + encodeURIComponent(state.ticker) + "?" + params.toString();
  var conn = openSseConnection(url, {
    frame: function (ev) {
      if (
        !state.corridorStreaming ||
        state.corridorStreamSource !== conn ||
        state.corridorStreamEpoch !== myEpoch
      ) {
        return;
      }
      if (!state.status || !state.status.connected) {
        fetchStatus();
      }
      try {
        var frame = JSON.parse(ev.data);
        applyCorridorFrame(frame, { mergeIntoChain: true });
      } catch (_err) {
        /* ignore malformed tick */
      }
    },
    error: function (ev) {
      if (state.corridorStreamSource !== conn || state.corridorStreamEpoch !== myEpoch) {
        return;
      }
      if (ev && ev.data) {
        var msg = "IBKR Gateway error during live corridor stream.";
        try {
          var errObj = JSON.parse(ev.data);
          if (errObj && errObj.message) msg = errObj.message;
        } catch (_err) {
          /* ignore */
        }
        stopCorridorStream({ silent: true, skipRemoteStop: true, modeLabel: "STREAM OFFLINE" });
        fetchStatus();
        showBanner("warn", msg);
      }
    },
    onError: function () {
      if (
        !state.corridorStreaming ||
        state.corridorStreamSource !== conn ||
        state.corridorStreamEpoch !== myEpoch
      ) {
        return;
      }
      stopCorridorStream({ silent: true, modeLabel: "STREAM DISCONNECTED" });
      fetchStatus();
      showBanner(
        "warn",
        "Live corridor stream interrupted or IBKR Gateway unreachable (" +
          gatewayAddressLabel() +
          "). Subscriptions cancelled."
      );
    },
  });
  state.corridorStreamSource = conn;
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("ibkr:status-updated", function () {
    syncCorridorDefaultsFromStatus();
    syncCorridorGatewayState();
  });
  document.addEventListener("ibkr:live-feed-starting", function (ev) {
    var detail = ev && ev.detail;
    if (!detail || detail.source === "corridor") return;
    if (state.corridorStreaming || state.corridorStreamSource) {
      stopCorridorStream({ silent: true, skipRemoteStop: true });
    }
  });
  document.addEventListener("ibkr:live-interval-changed", function () {
    if (state.corridorStreaming) {
      startCorridorStream();
    }
  });
}

registerPanelLifecycle("corridor", {
  onShow: function (theme, data) {
    if (!data) return;
    var preview = state.corridorFrame || buildLocalCorridorPreview(data);
    if (preview) renderCorridorChart(preview, theme);
  },
  onRender: function (theme, data) {
    if (!data) return;
    var cFrame = state.corridorFrame || buildLocalCorridorPreview(data);
    if (cFrame) renderCorridorChart(cFrame, theme);
  },
  onHide: function () {
    if (state.corridorStreaming) {
      stopCorridorStream({ silent: true });
    }
  },
});

export {
  buildCorridorLegLookup,
  renderCorridorChart,
} from "./corridor_render.js";
