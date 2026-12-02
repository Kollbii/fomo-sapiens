/* IBKR Options Analyzer dashboard — DTE window parsing, bucket matching, and governing expiry resolution. */

import { bootstrap, dom, state } from "./state.js";

export var DTE_BUCKET_DEFS = [
  { key: "BUCKET:0-29", label: "0\u201329d", min: 0, max: 29 },
  { key: "BUCKET:30-60", label: "30\u201360d", min: 30, max: 60 },
  { key: "BUCKET:61-90", label: "61\u201390d", min: 61, max: 90 },
  { key: "BUCKET:91-120", label: "91\u2013120d", min: 91, max: 120 },
];

export function defaultPrimaryDteMin() {
  if (state.status && state.status.dte_min !== null && state.status.dte_min !== undefined) {
    return Number(state.status.dte_min);
  }
  if (bootstrap.dteMin !== null && bootstrap.dteMin !== undefined) {
    return Number(bootstrap.dteMin);
  }
  return 30;
}

export function defaultPrimaryDteMax() {
  if (state.status && state.status.dte_max !== null && state.status.dte_max !== undefined) {
    return Number(state.status.dte_max);
  }
  if (bootstrap.dteMax !== null && bootstrap.dteMax !== undefined) {
    return Number(bootstrap.dteMax);
  }
  return 120;
}

export function defaultIncludeShortDte() {
  if (state.status && typeof state.status.include_short_dte_for_backtest === "boolean") {
    return state.status.include_short_dte_for_backtest;
  }
  if (typeof bootstrap.includeShortDteForBacktest === "boolean") {
    return bootstrap.includeShortDteForBacktest;
  }
  return true;
}

export function parseDashboardDteWindow(rawVal) {
  var primaryMin = defaultPrimaryDteMin();
  var primaryMax = defaultPrimaryDteMax();
  var str = String(rawVal === null || rawVal === undefined ? "" : rawVal).trim();
  if (!str) {
    return {
      min: primaryMin,
      max: primaryMax,
      label: primaryMin + "\u2013" + primaryMax + "d",
      isShortIncluded: false,
    };
  }
  var rangeMatch = str.match(/^(\d+)\s*[:\-]\s*(\d+)$/);
  if (rangeMatch) {
    var lo = parseInt(rangeMatch[1], 10);
    var hi = parseInt(rangeMatch[2], 10);
    if (!Number.isNaN(lo) && !Number.isNaN(hi)) {
      if (lo > hi) {
        var tmp = lo;
        lo = hi;
        hi = tmp;
      }
      lo = Math.max(0, Math.min(120, lo));
      hi = Math.max(0, Math.min(120, hi));
      return {
        min: lo,
        max: hi,
        label: lo + "\u2013" + hi + "d",
        isShortIncluded: lo < primaryMin,
      };
    }
  }
  var num = parseInt(str, 10);
  if (!Number.isNaN(num)) {
    var clampedHi = Math.max(0, Math.min(120, num));
    var effLo = Math.min(primaryMin, clampedHi);
    return {
      min: effLo,
      max: clampedHi,
      label: effLo + "\u2013" + clampedHi + "d",
      isShortIncluded: effLo < primaryMin,
    };
  }
  return {
    min: primaryMin,
    max: primaryMax,
    label: primaryMin + "\u2013" + primaryMax + "d",
    isShortIncluded: false,
  };
}

export function buildRefreshDtePayload() {
  var primaryMin = defaultPrimaryDteMin();
  var primaryMax = defaultPrimaryDteMax();
  var win = parseDashboardDteWindow(
    dom.dteMaxSelect ? dom.dteMaxSelect.value : String(primaryMax)
  );
  var includeShort = dom.includeShortDteToggle
    ? Boolean(dom.includeShortDteToggle.checked)
    : defaultIncludeShortDte();

  if (win.min >= primaryMin) {
    return {
      dte_min: win.min,
      dte_max: win.max,
      include_short_dte: includeShort,
      display_dte_min: win.min,
      display_dte_max: win.max,
    };
  }
  if (includeShort) {
    return {
      dte_min: primaryMin,
      dte_max: Math.max(primaryMax, win.max),
      include_short_dte: true,
      display_dte_min: win.min,
      display_dte_max: win.max,
    };
  }
  return {
    dte_min: win.min,
    dte_max: win.max,
    include_short_dte: false,
    display_dte_min: win.min,
    display_dte_max: win.max,
  };
}

export function matchesDteFilterValue(dteVal, expiryStr, filterVal) {
  if (!filterVal || filterVal === "ALL") return true;
  for (var b = 0; b < DTE_BUCKET_DEFS.length; b++) {
    if (DTE_BUCKET_DEFS[b].key === filterVal) {
      var nDte = Number(dteVal);
      return !isNaN(nDte) && nDte >= DTE_BUCKET_DEFS[b].min && nDte <= DTE_BUCKET_DEFS[b].max;
    }
  }
  return String(expiryStr) === String(filterVal);
}

function parseExpiryDayMs(rawExpiry) {
  var s = String(rawExpiry || "").trim();
  if (!/^\d{8}$/.test(s)) return null;
  var y = parseInt(s.slice(0, 4), 10);
  var m = parseInt(s.slice(4, 6), 10) - 1;
  var d = parseInt(s.slice(6, 8), 10);
  return Date.UTC(y, m, d);
}

export function snapDteValueToExpiries(previousVal, expiries, options) {
  var opts = options || {};
  var emptyValue = Object.prototype.hasOwnProperty.call(opts, "emptyValue")
    ? opts.emptyValue
    : "ALL";
  var prev = String(previousVal || "");
  if (!expiries || !expiries.length) return emptyValue;
  if (!prev || prev === "ALL") return emptyValue;

  if (opts.allowBuckets && prev.indexOf("BUCKET:") === 0) {
    for (var b = 0; b < expiries.length; b++) {
      if (matchesDteFilterValue(expiries[b].dte, expiries[b].expiry, prev)) {
        return prev;
      }
    }
    return emptyValue;
  }

  for (var i = 0; i < expiries.length; i++) {
    if (String(expiries[i].expiry) === prev) {
      return prev;
    }
  }

  var targetMs = parseExpiryDayMs(prev);
  if (targetMs === null) {
    return emptyValue;
  }
  var bestExpiry = expiries[0].expiry;
  var bestDiff = Infinity;
  for (var j = 0; j < expiries.length; j++) {
    var candMs = parseExpiryDayMs(expiries[j].expiry);
    if (candMs === null) continue;
    var diff = Math.abs(candMs - targetMs);
    if (diff < bestDiff) {
      bestDiff = diff;
      bestExpiry = expiries[j].expiry;
    }
  }
  return bestExpiry || emptyValue;
}

export function sortedChainExpiries(data) {
  var seen = {};
  var out = [];
  if (data && data.contracts && data.contracts.length) {
    for (var i = 0; i < data.contracts.length; i++) {
      var c = data.contracts[i];
      if (!seen[c.expiry]) {
        seen[c.expiry] = true;
        out.push({ expiry: String(c.expiry), dte: Number(c.dte) });
      }
    }
  } else if (data && data.profiles && data.profiles.expiries && data.profiles.expiries.length) {
    for (var j = 0; j < data.profiles.expiries.length; j++) {
      var p = data.profiles.expiries[j];
      if (!seen[p.expiry]) {
        seen[p.expiry] = true;
        out.push({ expiry: String(p.expiry), dte: Number(p.dte) });
      }
    }
  }
  out.sort(function (a, b) {
    return a.dte - b.dte || String(a.expiry).localeCompare(String(b.expiry));
  });
  return out;
}

function bucketAnchorDte(bucketKey, pool) {
  for (var b = 0; b < DTE_BUCKET_DEFS.length; b++) {
    var def = DTE_BUCKET_DEFS[b];
    if (def.key === bucketKey) {
      return def.key === "BUCKET:30-60" ? 38 : (def.min + def.max) / 2;
    }
  }
  var m = /^BUCKET:(\d+)-(\d+)$/.exec(String(bucketKey || ""));
  if (m) {
    return (Number(m[1]) + Number(m[2])) / 2;
  }
  return pool && pool.length ? pool[0].dte : 38;
}

function pickAnchorExpiryFromPool(pool, anchorDte) {
  if (!pool || !pool.length) return null;
  var best = pool[0];
  var bestDiff = Math.abs(best.dte - anchorDte);
  for (var i = 1; i < pool.length; i++) {
    var cand = pool[i];
    var diff = Math.abs(cand.dte - anchorDte);
    if (
      diff < bestDiff - 1e-9 ||
      (Math.abs(diff - bestDiff) <= 1e-9 &&
        (cand.dte < best.dte ||
          (cand.dte === best.dte && String(cand.expiry).localeCompare(String(best.expiry)) < 0)))
    ) {
      best = cand;
      bestDiff = diff;
    }
  }
  return { expiry: best.expiry, dte: best.dte };
}

export function resolveGoverningExpiryInfo(data, wallsDteVal) {
  var exps = sortedChainExpiries(data);
  if (!exps.length) return null;
  var raw =
    wallsDteVal !== undefined && wallsDteVal !== null
      ? wallsDteVal
      : dom.wallsDteSelect
        ? dom.wallsDteSelect.value
        : "ALL";
  var val = String(raw || "ALL").trim() || "ALL";

  if (val !== "ALL" && val.indexOf("BUCKET:") !== 0) {
    for (var i = 0; i < exps.length; i++) {
      if (exps[i].expiry === val) {
        return { expiry: exps[i].expiry, dte: exps[i].dte };
      }
    }
    var snapped = snapDteValueToExpiries(val, exps, { allowBuckets: false, emptyValue: "" });
    if (snapped) {
      for (var j = 0; j < exps.length; j++) {
        if (exps[j].expiry === snapped) {
          return { expiry: exps[j].expiry, dte: exps[j].dte };
        }
      }
    }
    return pickAnchorExpiryFromPool(exps, 38);
  }

  if (val.indexOf("BUCKET:") === 0) {
    var pool = exps.filter(function (e) {
      return matchesDteFilterValue(e.dte, e.expiry, val);
    });
    if (!pool.length) pool = exps;
    return pickAnchorExpiryFromPool(pool, bucketAnchorDte(val, pool));
  }

  return pickAnchorExpiryFromPool(exps, 38);
}

export function resolveGoverningExpiry(data, wallsDteVal) {
  var info = resolveGoverningExpiryInfo(data, wallsDteVal);
  return info ? info.expiry : null;
}

function resolveTileTargetExpiry(selectEl, data) {
  var exps = sortedChainExpiries(data);
  if (!exps.length) return null;
  var explicit = selectEl && selectEl.value ? String(selectEl.value).trim() : "";
  if (explicit) {
    for (var i = 0; i < exps.length; i++) {
      if (exps[i].expiry === explicit) return exps[i].expiry;
    }
  }
  return resolveGoverningExpiry(data);
}

export function computeResolvedCorridorExpiry(data, options) {
  var exps = sortedChainExpiries(data);
  if (!exps.length) return null;
  var opts = options || {};
  var dteByExp = {};
  for (var i = 0; i < exps.length; i++) {
    dteByExp[exps[i].expiry] = exps[i].dte;
  }

  var wallsInfo = resolveGoverningExpiryInfo(data, opts.wallsDte);
  var wallsExpiry = wallsInfo ? wallsInfo.expiry : exps[0].expiry;
  var wallsDte = wallsInfo ? wallsInfo.dte : exps[0].dte;

  var strategyExplicit = String(opts.strategyExpiry || "").trim();
  var legs = Array.isArray(opts.strategyLegs) ? opts.strategyLegs : [];

  var autoTarget = null;
  if (strategyExplicit && Object.prototype.hasOwnProperty.call(dteByExp, strategyExplicit)) {
    autoTarget = {
      expiry: strategyExplicit,
      dte: dteByExp[strategyExplicit],
      source: "strategy",
    };
  } else {
    var validLegCounts = {};
    var hasValidLeg = false;
    for (var j = 0; j < legs.length; j++) {
      var legExp = legs[j] && legs[j].expiry ? String(legs[j].expiry).trim() : "";
      if (!legExp || !Object.prototype.hasOwnProperty.call(dteByExp, legExp)) continue;
      hasValidLeg = true;
      validLegCounts[legExp] = (validLegCounts[legExp] || 0) + 1;
    }
    if (hasValidLeg) {
      if (wallsExpiry && Object.prototype.hasOwnProperty.call(validLegCounts, wallsExpiry)) {
        autoTarget = {
          expiry: wallsExpiry,
          dte: dteByExp[wallsExpiry],
          source: "walls",
        };
      } else {
        var legExps = Object.keys(validLegCounts);
        legExps.sort(function (a, b) {
          if (validLegCounts[b] !== validLegCounts[a]) {
            return validLegCounts[b] - validLegCounts[a];
          }
          if (dteByExp[a] !== dteByExp[b]) {
            return dteByExp[a] - dteByExp[b];
          }
          return a.localeCompare(b);
        });
        var chosen = legExps[0];
        autoTarget = {
          expiry: chosen,
          dte: dteByExp[chosen],
          source: "strategy",
        };
      }
    } else {
      autoTarget = {
        expiry: wallsExpiry,
        dte: wallsDte,
        source: "walls",
      };
    }
  }

  var corridorExplicit = String(opts.corridorExpiry || "").trim();
  if (corridorExplicit && Object.prototype.hasOwnProperty.call(dteByExp, corridorExplicit)) {
    return {
      expiry: corridorExplicit,
      dte: dteByExp[corridorExplicit],
      source: "manual",
      autoTarget: autoTarget,
    };
  }
  return {
    expiry: autoTarget.expiry,
    dte: autoTarget.dte,
    source: autoTarget.source,
    autoTarget: autoTarget,
  };
}

export function resolveCorridorExpiryInfo(data) {
  return computeResolvedCorridorExpiry(data, {
    corridorExpiry: dom.corridorExpirySelect ? dom.corridorExpirySelect.value : "",
    strategyExpiry: dom.strategyExpirySelect ? dom.strategyExpirySelect.value : "",
    strategyLegs: state.strategyLegs,
    wallsDte: dom.wallsDteSelect ? dom.wallsDteSelect.value : "ALL",
  });
}

export function resolveCorridorTargetExpiry(data) {
  var info = resolveCorridorExpiryInfo(data);
  return info ? info.expiry : null;
}

export function resolveStrategyTargetExpiry(data) {
  return resolveTileTargetExpiry(dom.strategyExpirySelect, data);
}

export function formatAutoFollowLabel(data) {
  var info = resolveGoverningExpiryInfo(data);
  return info ? "Auto (Follow Walls \u2022 " + info.dte + "d)" : "Auto (Follow Walls)";
}

export function formatCorridorAutoFollowLabel(data) {
  var info = resolveCorridorExpiryInfo(data);
  var auto = info && info.autoTarget ? info.autoTarget : info;
  if (!auto) return "Auto (Follow Walls)";
  var targetName = auto.source === "strategy" ? "Follow Strategy" : "Follow Walls";
  return "Auto (" + targetName + " \u2022 " + auto.dte + "d)";
}

export function syncAutoFollowOptionLabels(data) {
  var strategyLabel = formatAutoFollowLabel(data);
  var corridorLabel = formatCorridorAutoFollowLabel(data);
  if (dom.strategyExpirySelect && dom.strategyExpirySelect.options) {
    for (var i = 0; i < dom.strategyExpirySelect.options.length; i++) {
      if (dom.strategyExpirySelect.options[i].value === "") {
        dom.strategyExpirySelect.options[i].textContent = strategyLabel;
        break;
      }
    }
  }
  if (dom.corridorExpirySelect && dom.corridorExpirySelect.options) {
    for (var j = 0; j < dom.corridorExpirySelect.options.length; j++) {
      if (dom.corridorExpirySelect.options[j].value === "") {
        dom.corridorExpirySelect.options[j].textContent = corridorLabel;
        break;
      }
    }
  }
}
