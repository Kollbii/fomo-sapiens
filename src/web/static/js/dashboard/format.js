/* IBKR Options Analyzer dashboard — Pure formatting, HTML escaping, and error parsing utilities. */

export var PRESET_STRATEGY_LABELS = {
  BULL_PUT_SPREAD: "Bull Put",
  BEAR_CALL_SPREAD: "Bear Call",
  BULL_CALL_SPREAD: "Bull Call",
  BEAR_PUT_SPREAD: "Bear Put",
  DIAGONAL_SPREAD: "Diagonal",
  IRON_CONDOR: "Iron Condor",
  SHORT_PUT: "Short Put",
  COVERED_CALL: "Covered Call",
  WHEEL: "Wheel",
};

export function escapeHtml(raw) {
  return String(raw === null || raw === undefined ? "" : raw)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function extractApiErrorMessage(body, fallback) {
  if (!body) return fallback;
  if (typeof body.detail === "string" && body.detail.trim()) return body.detail;
  if (Array.isArray(body.detail) && body.detail.length) {
    var parts = body.detail
      .map(function (item) {
        if (typeof item === "string") return item;
        if (!item || typeof item !== "object") return "";
        var loc = Array.isArray(item.loc) ? item.loc.join(".") : "";
        var msg = item.msg || "";
        return loc && msg ? loc + ": " + msg : msg || loc;
      })
      .filter(Boolean);
    if (parts.length) return parts.join("; ");
  }
  if (typeof body.message === "string" && body.message.trim()) return body.message;
  return fallback;
}

export function partialReasonLabel(reason) {
  if (reason === "cancelled") return "cancelled";
  if (reason === "timeout") return "Gateway time-out";
  if (reason === "connection_lost") return "Gateway connection lost";
  return reason ? String(reason) : "interrupted";
}

export function formatExpiryIso(rawExpiry) {
  var s = String(rawExpiry || "").trim();
  if (/^\d{8}$/.test(s)) {
    return s.slice(0, 4) + "-" + s.slice(4, 6) + "-" + s.slice(6, 8);
  }
  return s;
}

export function formatStrikeShort(val, emptyFallback) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) {
    return emptyFallback !== undefined ? emptyFallback : "\u2014";
  }
  var n = Number(val);
  if (Math.abs(n - Math.round(n)) < 1e-6) {
    return "$" + Math.round(n).toString();
  }
  return "$" + n.toFixed(2);
}

export function formatStrikeCompact(val, emptyFallback) {
  var fb = emptyFallback !== undefined ? emptyFallback : "\u2014";
  if (val === null || val === undefined || val === "" || Number.isNaN(Number(val))) {
    return fb;
  }
  var n = Number(val);
  if (Math.abs(n - Math.round(n)) < 1e-4) {
    return String(Math.round(n));
  }
  if (Math.abs(n * 10 - Math.round(n * 10)) < 1e-4) {
    return n.toFixed(1);
  }
  return n.toFixed(2);
}

export function formatStrategyShortLabel(kind) {
  if (!kind) return "\u2014";
  if (kind === "CUSTOM") return "Custom";
  return PRESET_STRATEGY_LABELS[kind] || String(kind).replace(/_/g, " ");
}

export function fmtNum(val, decimals) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) {
    return "\u2014";
  }
  return Number(val).toFixed(decimals);
}

export function fmtInt(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) {
    return "\u2014";
  }
  return Math.round(Number(val)).toLocaleString("en-US");
}

export function fmtMoney(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) {
    return "\u2014";
  }
  return "$" + Number(val).toFixed(2);
}

export function fmtPlainMoney(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "\u2014";
  var n = Number(val);
  var abs = Math.abs(n).toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return n < 0 ? "-$" + abs : "$" + abs;
}

export function signedMoney(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "\u2014";
  var n = Number(val);
  var abs = Math.abs(n).toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return (n >= 0 ? "+$" : "-$") + abs;
}

export function fmtPct(val, signed) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "\u2014";
  var n = Number(val);
  return (signed && n > 0 ? "+" : "") + n.toFixed(2) + "%";
}

export function formatStepShort(stepVal) {
  if (stepVal === null || stepVal === undefined || Number.isNaN(Number(stepVal))) {
    return "\u2014";
  }
  var n = Number(stepVal);
  return Math.abs(n - Math.round(n)) < 1e-6 ? "$" + Math.round(n) : "$" + n;
}

export function formatRangeShort(rangeVal) {
  if (rangeVal === null || rangeVal === undefined || Number.isNaN(Number(rangeVal))) {
    return "\u2014";
  }
  return "\u00B1" + Math.round(Number(rangeVal) * 100) + "%";
}
