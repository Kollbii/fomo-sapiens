/* IBKR Options Analyzer dashboard — DOM renderers for Account Standing KPIs, Risk Radar & Grouped Holdings. */

import { dom, state } from "./state.js";
import {
  escapeHtml,
  fmtNum,
  fmtPct,
  fmtPlainMoney,
  formatStrikeShort,
  signedMoney,
} from "./helpers.js";
import {
  fmtSignedQty,
  formatCompactExpiry,
  formatShortUtc,
  formatStrategyLabel,
} from "./ledger_chart.js";

export var PORTFOLIO_COLUMN_DEFS = [
  { key: "underlying", label: "Underlying", align: "left", sortKey: "underlying", locked: true },
  { key: "spot", label: "Last / Day", align: "num", sortKey: "spot", locked: false },
  { key: "pos", label: "Pos", align: "num", sortKey: null, locked: false },
  { key: "mkt_value", label: "Mkt Value", align: "num", sortKey: "mkt_value", locked: false },
  { key: "day_pnl", label: "Day P&L", align: "num", sortKey: "day_pnl", locked: false },
  { key: "unrl_pnl", label: "Unrl P&L", align: "num", sortKey: "unrl_pnl", locked: false },
  { key: "net_liq_pct", label: "Net Liq %", align: "num", sortKey: "net_liq_pct", locked: false },
  { key: "greeks", label: "Net \u0394 / \u0398", align: "num", sortKey: null, locked: false },
  { key: "actions", label: "Actions", align: "left", sortKey: null, locked: false },
];

export var PORTFOLIO_DISPLAY_PRESETS = {
  ibkr_clean: {
    label: "IBKR Clean",
    columns: {
      spot: true,
      pos: true,
      mkt_value: true,
      day_pnl: true,
      unrl_pnl: true,
      net_liq_pct: false,
      greeks: false,
      actions: true,
    },
    showBadges: true,
    showSources: false,
  },
  full_quant: {
    label: "Full Quant",
    columns: {
      spot: true,
      pos: true,
      mkt_value: true,
      day_pnl: true,
      unrl_pnl: true,
      net_liq_pct: true,
      greeks: true,
      actions: true,
    },
    showBadges: true,
    showSources: true,
  },
};

function fmtSignedDollar(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) {
    return "\u2014";
  }
  var n = Number(val);
  if (Math.abs(n) <= 1e-6) return "$0.00";
  return signedMoney(n);
}

function fmtSignedPct(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) {
    return "\u2014";
  }
  return fmtPct(Number(val), true);
}

function numToneClass(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "";
  var n = Number(val);
  if (n > 1e-6) return "portfolio-num-pos";
  if (n < -1e-6) return "portfolio-num-neg";
  return "";
}

function subToneClass(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "";
  var n = Number(val);
  if (n > 1e-6) return " portfolio-val-pos";
  if (n < -1e-6) return " portfolio-val-neg";
  return "";
}

function visiblePortfolioColumns() {
  var cols = state.portfolioColumns || {};
  return PORTFOLIO_COLUMN_DEFS.filter(function (col) {
    if (col.locked) return true;
    return cols[col.key] !== false;
  });
}

function formatCompactMoney(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "\u2014";
  var n = Number(val);
  var abs = Math.abs(n);
  if (abs >= 1e6) return (n < 0 ? "-$" : "$") + (abs / 1e6).toFixed(2) + "M";
  if (abs >= 1e3) return (n < 0 ? "-$" : "$") + (abs / 1e3).toFixed(1) + "k";
  return fmtPlainMoney(n);
}

function applyElementTickClass(el, dir) {
  if (!el || !el.classList) return;
  el.classList.remove("is-tick-up", "is-tick-down");
  if (dir === "up") el.classList.add("is-tick-up");
  else if (dir === "down") el.classList.add("is-tick-down");
}

function tickCellClass(tickDirections, key) {
  if (!tickDirections || !key) return "";
  var dir = tickDirections[key];
  if (dir === "up") return " is-tick-up";
  if (dir === "down") return " is-tick-down";
  return "";
}

export function renderPortfolioStatusBadge(payload) {
  if (!dom.portfolioStatusBadge) return;
  if (!payload || !payload.report) {
    dom.portfolioStatusBadge.textContent = "ACCOUNT STANDING IDLE \u2022 LOCAL CACHE";
    return;
  }
  var report = payload.report;
  var gwLabel = payload.gateway_sync_enabled ? "GATEWAY ON" : "GATEWAY OPT-OUT";
  var posLabel =
    Number(report.position_count || 0) +
    " POS \u2022 " +
    Number(report.underlying_count || 0) +
    " TICKERS";
  var acctTs = payload.last_account_sync_at || (report.account && report.account.updated_at) || "";
  var syncLabel = acctTs
    ? "ACCT " + formatShortUtc(acctTs)
    : payload.last_positions_sync_at
      ? "POS " + formatShortUtc(payload.last_positions_sync_at)
      : "NO ACCOUNT SYNC";
  dom.portfolioStatusBadge.textContent = [gwLabel, posLabel, syncLabel].join(" \u2022 ");
}

export function renderPortfolioKpis(report, tickDirections) {
  if (!report) return;
  var acct = report.account || null;
  var health = report.health || {};
  var ticks = tickDirections || {};

  if (dom.portfolioKpiNav) {
    dom.portfolioKpiNav.textContent = acct ? fmtPlainMoney(acct.net_liquidation) : "\u2014";
    applyElementTickClass(dom.portfolioKpiNav, ticks["kpi:nav"]);
  }
  if (dom.portfolioKpiNavDay) {
    var dayPnl = health.total_daily_pnl;
    var dayPct = health.total_daily_pnl_pct;
    var dayTone = numToneClass(dayPnl);
    dom.portfolioKpiNavDay.classList.remove("portfolio-num-pos", "portfolio-num-neg");
    if (dayTone) dom.portfolioKpiNavDay.classList.add(dayTone);
    if (dayPnl !== null && dayPnl !== undefined && !Number.isNaN(Number(dayPnl))) {
      var dayPctTxt =
        dayPct !== null && dayPct !== undefined && !Number.isNaN(Number(dayPct))
          ? " (" + fmtSignedPct(dayPct) + ")"
          : "";
      dom.portfolioKpiNavDay.textContent = "Day: " + fmtSignedDollar(dayPnl) + dayPctTxt;
      dom.portfolioKpiNavDay.title =
        health.daily_pnl_source === "IBKR_PNL"
          ? "Whole-account Daily P&L from IBKR Gateway (includes intraday activity)"
          : "Open-position Daily P&L computed from prior session close";
    } else {
      dom.portfolioKpiNavDay.textContent = "Day: \u2014";
      dom.portfolioKpiNavDay.title = "Sync or refresh marks with prior close to compute Daily P&L";
    }
    applyElementTickClass(dom.portfolioKpiNavDay, ticks["kpi:daily_pnl"]);
  }
  if (dom.portfolioKpiNavSub) {
    dom.portfolioKpiNavSub.textContent = acct
      ? (acct.account_type || "ACCOUNT") +
        " \u2022 " +
        (acct.currency || "USD") +
        " \u2022 " +
        (acct.source || "LOCAL")
      : "Sync account to populate NAV";
  }

  if (dom.portfolioKpiCash) {
    dom.portfolioKpiCash.textContent = acct ? fmtPlainMoney(acct.total_cash_value) : "\u2014";
    applyElementTickClass(dom.portfolioKpiCash, ticks["kpi:cash"]);
  }
  if (dom.portfolioKpiCashSub) {
    var cashPct =
      health.cash_pct_of_nav !== null && health.cash_pct_of_nav !== undefined
        ? fmtNum(health.cash_pct_of_nav, 1) + "% NAV"
        : "\u2014";
    dom.portfolioKpiCashSub.textContent = acct
      ? "Settled: " + fmtPlainMoney(acct.settled_cash) + " \u2022 " + cashPct
      : "\u2014";
  }

  if (dom.portfolioKpiBp) {
    dom.portfolioKpiBp.textContent = acct ? fmtPlainMoney(acct.buying_power) : "\u2014";
    applyElementTickClass(dom.portfolioKpiBp, ticks["kpi:bp"]);
  }
  if (dom.portfolioKpiBpSub) {
    var levTxt =
      acct && acct.leverage !== null && acct.leverage !== undefined
        ? fmtNum(acct.leverage, 2) + "x Lev"
        : "Lev \u2014";
    dom.portfolioKpiBpSub.textContent = acct
      ? "Avail: " + fmtPlainMoney(acct.available_funds) + " \u2022 " + levTxt
      : "Available: \u2014";
  }

  if (dom.portfolioKpiMargin) {
    dom.portfolioKpiMargin.textContent = acct
      ? formatCompactMoney(acct.maint_margin_req) + " / " + formatCompactMoney(acct.init_margin_req)
      : "\u2014";
    applyElementTickClass(dom.portfolioKpiMargin, ticks["kpi:margin"]);
  }
  if (dom.portfolioKpiMarginSub) {
    var mPct =
      health.margin_utilization_pct !== null && health.margin_utilization_pct !== undefined
        ? fmtNum(health.margin_utilization_pct, 1) + "% Maint"
        : "Maint \u2014";
    var iPct =
      health.init_margin_pct !== null && health.init_margin_pct !== undefined
        ? fmtNum(health.init_margin_pct, 1) + "% Init"
        : "Init \u2014";
    dom.portfolioKpiMarginSub.textContent = acct ? mPct + " \u2022 " + iPct + " of NAV" : "\u2014";
  }

  var tier = String(health.cushion_tier || "UNKNOWN").toUpperCase();
  var cushionPct =
    health.cushion_pct !== null && health.cushion_pct !== undefined
      ? Number(health.cushion_pct)
      : null;
  if (dom.portfolioKpiCushion) {
    var exTxt = acct ? fmtPlainMoney(acct.excess_liquidity) : "\u2014";
    var cTxt = cushionPct !== null && !Number.isNaN(cushionPct) ? fmtNum(cushionPct, 1) + "%" : "\u2014";
    dom.portfolioKpiCushion.textContent = acct ? exTxt + " (" + cTxt + ")" : cTxt;
    applyElementTickClass(dom.portfolioKpiCushion, ticks["kpi:cushion"]);
  }
  if (dom.portfolioKpiCushionSub) {
    dom.portfolioKpiCushionSub.textContent =
      "Tier: " + tier + (acct && acct.day_trades_remaining !== null && acct.day_trades_remaining !== undefined
        ? " \u2022 Day Trades: " + acct.day_trades_remaining
        : "");
  }
  var clampedCushion =
    cushionPct !== null && !Number.isNaN(cushionPct)
      ? Math.max(0, Math.min(100, cushionPct))
      : 0;
  if (dom.portfolioCushionBar) {
    dom.portfolioCushionBar.setAttribute("aria-valuenow", String(Math.round(clampedCushion)));
  }
  if (dom.portfolioCushionFill) {
    dom.portfolioCushionFill.style.width = clampedCushion.toFixed(1) + "%";
    dom.portfolioCushionFill.classList.remove("is-healthy", "is-watch", "is-critical");
    if (tier === "HEALTHY") dom.portfolioCushionFill.classList.add("is-healthy");
    else if (tier === "WATCH") dom.portfolioCushionFill.classList.add("is-watch");
    else if (tier === "CRITICAL") dom.portfolioCushionFill.classList.add("is-critical");
  }
  if (dom.portfolioKpiCushionCard) {
    dom.portfolioKpiCushionCard.classList.remove(
      "portfolio-kpi-card--healthy",
      "portfolio-kpi-card--watch",
      "portfolio-kpi-card--critical"
    );
    if (tier === "HEALTHY") dom.portfolioKpiCushionCard.classList.add("portfolio-kpi-card--healthy");
    else if (tier === "WATCH") dom.portfolioKpiCushionCard.classList.add("portfolio-kpi-card--watch");
    else if (tier === "CRITICAL") dom.portfolioKpiCushionCard.classList.add("portfolio-kpi-card--critical");
  }

  var grossMv =
    Number(health.total_stock_mv || 0) + Math.abs(Number(health.total_option_mv || 0));
  if (dom.portfolioKpiExposure) {
    dom.portfolioKpiExposure.textContent =
      report.position_count > 0 || acct ? fmtPlainMoney(grossMv) : "\u2014";
    applyElementTickClass(dom.portfolioKpiExposure, ticks["kpi:unrealized_pnl"]);
  }
  if (dom.portfolioKpiExposureSub) {
    var dStr =
      health.portfolio_net_delta_dollars !== null &&
      health.portfolio_net_delta_dollars !== undefined
        ? formatCompactMoney(health.portfolio_net_delta_dollars)
        : "\u2014";
    var tStr =
      health.portfolio_net_theta_daily !== null &&
      health.portfolio_net_theta_daily !== undefined
        ? fmtSignedDollar(health.portfolio_net_theta_daily)
        : "\u2014";
    dom.portfolioKpiExposureSub.textContent =
      "Net \u0394$: " + dStr + " \u2022 \u0398/d: " + tStr;
  }
}

export function renderPortfolioRiskRadar(report) {
  if (!dom.portfolioRiskRadar) return;
  if (!report) {
    dom.portfolioRiskRadar.innerHTML =
      '<span class="portfolio-risk-label">Risk Radar</span>' +
      '<span class="portfolio-risk-pill">Waiting for local positions or account sync</span>';
    return;
  }
  var h = report.health || {};
  var pills = ['<span class="portfolio-risk-label">Risk Radar</span>'];

  var tier = String(h.cushion_tier || "UNKNOWN").toUpperCase();
  var tierCls =
    tier === "CRITICAL"
      ? "portfolio-risk-pill--critical"
      : tier === "WATCH"
        ? "portfolio-risk-pill--warn"
        : tier === "HEALTHY"
          ? "portfolio-risk-pill--ok"
          : "";
  var cPct =
    h.cushion_pct !== null && h.cushion_pct !== undefined ? fmtNum(h.cushion_pct, 1) + "%" : "n/a";
  pills.push(
    '<span class="portfolio-risk-pill ' +
      tierCls +
      '">Cushion: ' +
      escapeHtml(tier + " (" + cPct + ")") +
      "</span>"
  );

  var itmCnt = Number(h.itm_short_count || 0);
  pills.push(
    '<span class="portfolio-risk-pill ' +
      (itmCnt > 0 ? "portfolio-risk-pill--critical" : "portfolio-risk-pill--ok") +
      '">ITM Shorts: ' +
      itmCnt +
      "</span>"
  );

  var nearCnt = Number(h.near_dte_count || 0);
  pills.push(
    '<span class="portfolio-risk-pill ' +
      (nearCnt > 0 ? "portfolio-risk-pill--warn" : "portfolio-risk-pill--ok") +
      '">Near DTE (\u226414d): ' +
      nearCnt +
      "</span>"
  );

  if (h.top_concentration_ticker) {
    var concPct =
      h.top_concentration_pct !== null && h.top_concentration_pct !== undefined
        ? Number(h.top_concentration_pct)
        : null;
    var concCls = concPct !== null && concPct >= 25 ? "portfolio-risk-pill--warn" : "portfolio-risk-pill--info";
    pills.push(
      '<span class="portfolio-risk-pill ' +
        concCls +
        '">Top Conc: ' +
        escapeHtml(
          h.top_concentration_ticker +
            (concPct !== null ? " (" + fmtNum(concPct, 1) + "%)" : "")
        ) +
        "</span>"
    );
  }

  var warnings = Array.isArray(report.warnings) ? report.warnings : [];
  for (var i = 0; i < warnings.length; i++) {
    pills.push(
      '<span class="portfolio-risk-pill portfolio-risk-pill--warn">' +
        escapeHtml(warnings[i]) +
        "</span>"
    );
  }
  dom.portfolioRiskRadar.innerHTML = pills.join("");
}

export function filterPortfolioGroups(groups) {
  var list = Array.isArray(groups) ? groups : [];
  var filter = String(state.portfolioFilter || "ALL").toUpperCase();
  var q = String(state.portfolioSearchQuery || "").trim().toLowerCase();

  return list.filter(function (g) {
    var legs = Array.isArray(g.legs) ? g.legs : [];
    if (filter === "STK") {
      if (
        Math.abs(Number(g.stock_shares || 0)) < 1e-6 &&
        !legs.some(function (l) {
          return l.asset_class === "STK";
        })
      ) {
        return false;
      }
    } else if (filter === "OPT") {
      if (
        !legs.some(function (l) {
          return l.asset_class === "OPT";
        })
      ) {
        return false;
      }
    } else if (filter === "ITM_RISK") {
      if (!g.has_itm_short_option) return false;
    } else if (filter === "NEAR_DTE") {
      if (!g.has_near_dte_option) return false;
    }

    if (!q) return true;
    var hay = [g.underlying]
      .concat(g.strategy_tags || [])
      .concat(
        legs.map(function (l) {
          return [l.symbol, l.strategy_type, l.expiry, l.strike, l.right, l.moneyness]
            .filter(Boolean)
            .join(" ");
        })
      )
      .join(" ")
      .toLowerCase();
    return hay.indexOf(q) !== -1;
  });
}

function sortValForGroup(g, colKey) {
  if (colKey === "underlying") return String(g.underlying || "");
  if (colKey === "spot") {
    return g.spot_change_pct !== null && g.spot_change_pct !== undefined
      ? Number(g.spot_change_pct)
      : g.spot_price !== null && g.spot_price !== undefined
        ? Number(g.spot_price)
        : null;
  }
  if (colKey === "mkt_value") {
    return g.total_market_value !== null && g.total_market_value !== undefined
      ? Number(g.total_market_value)
      : null;
  }
  if (colKey === "day_pnl") {
    return g.total_daily_pnl !== null && g.total_daily_pnl !== undefined
      ? Number(g.total_daily_pnl)
      : null;
  }
  if (colKey === "unrl_pnl") {
    return g.total_unrealized_pnl !== null && g.total_unrealized_pnl !== undefined
      ? Number(g.total_unrealized_pnl)
      : null;
  }
  if (colKey === "net_liq_pct") {
    return g.net_liq_pct !== null && g.net_liq_pct !== undefined ? Number(g.net_liq_pct) : null;
  }
  return null;
}

export function sortPortfolioGroups(groups) {
  var list = Array.isArray(groups) ? groups.slice() : [];
  var sortState = state.portfolioSort || { col: "mkt_value", dir: "desc" };
  var col = sortState.col || "mkt_value";
  var dir = sortState.dir === "asc" ? 1 : -1;
  return list.sort(function (a, b) {
    var va = sortValForGroup(a, col);
    var vb = sortValForGroup(b, col);
    if (typeof va === "string" || typeof vb === "string") {
      return dir * String(va || "").localeCompare(String(vb || ""));
    }
    var aMiss = va === null || va === undefined || Number.isNaN(va);
    var bMiss = vb === null || vb === undefined || Number.isNaN(vb);
    if (aMiss && bMiss) {
      return String(a.underlying || "").localeCompare(String(b.underlying || ""));
    }
    if (aMiss) return 1;
    if (bMiss) return -1;
    if (va === vb) {
      return String(a.underlying || "").localeCompare(String(b.underlying || ""));
    }
    return dir * (va - vb);
  });
}

export function renderPortfolioHoldingsHeader() {
  if (!dom.portfolioHoldingsHead) return;
  var cols = visiblePortfolioColumns();
  var sortState = state.portfolioSort || { col: "mkt_value", dir: "desc" };
  var ths = cols.map(function (col) {
    var cls = col.align === "left" ? "text-left" : "num";
    if (!col.sortKey) {
      return '<th class="' + cls + '" data-col-key="' + escapeHtml(col.key) + '">' + escapeHtml(col.label) + "</th>";
    }
    var isSorted = sortState.col === col.sortKey;
    var ariaSort = isSorted ? (sortState.dir === "asc" ? "ascending" : "descending") : "none";
    var ind = isSorted ? (sortState.dir === "asc" ? "\u25B2" : "\u25BC") : "\u21C5";
    return (
      '<th class="' +
      cls +
      '" data-col-key="' +
      escapeHtml(col.key) +
      '" aria-sort="' +
      ariaSort +
      '">' +
      '<button type="button" class="portfolio-sort-btn" data-portfolio-sort="' +
      escapeHtml(col.sortKey) +
      '">' +
      "<span>" +
      escapeHtml(col.label) +
      "</span>" +
      '<span class="portfolio-sort-ind" aria-hidden="true">' +
      ind +
      "</span>" +
      "</button>" +
      "</th>"
    );
  });
  dom.portfolioHoldingsHead.innerHTML = "<tr>" + ths.join("") + "</tr>";
}

function renderDualMoneyPctCell(dollarVal, pctVal, extraCls) {
  var tone = numToneClass(dollarVal);
  var subTone = subToneClass(pctVal !== null && pctVal !== undefined ? pctVal : dollarVal);
  var primaryStr = fmtSignedDollar(dollarVal);
  var subStr = pctVal !== null && pctVal !== undefined ? fmtSignedPct(pctVal) : "";
  var tdCls = "num" + (tone ? " " + tone : "") + (extraCls || "");
  return (
    '<td class="' +
    tdCls +
    '">' +
    '<div class="portfolio-cell-stack">' +
    '<span class="portfolio-cell-primary">' +
    escapeHtml(primaryStr) +
    "</span>" +
    (subStr
      ? '<span class="portfolio-cell-sub' + subTone + '">' + escapeHtml(subStr) + "</span>"
      : "") +
    "</div>" +
    "</td>"
  );
}

function renderDualSpotCell(price, chg, chgPct, sourceLabel, extraCls) {
  var priceStr =
    price !== null && price !== undefined ? fmtPlainMoney(price) : "\u2014";
  var hasChg = chg !== null && chg !== undefined && !Number.isNaN(Number(chg));
  var hasPct = chgPct !== null && chgPct !== undefined && !Number.isNaN(Number(chgPct));
  var chgStr = "";
  if (hasChg && hasPct) {
    chgStr = fmtSignedDollar(chg) + " (" + fmtSignedPct(chgPct) + ")";
  } else if (hasPct) {
    chgStr = fmtSignedPct(chgPct);
  } else if (hasChg) {
    chgStr = fmtSignedDollar(chg);
  }
  var chgTone = subToneClass(hasChg ? chg : chgPct);
  return (
    '<td class="num' +
    (extraCls || "") +
    '">' +
    '<div class="portfolio-cell-stack">' +
    '<span class="portfolio-cell-primary">' +
    escapeHtml(priceStr) +
    "</span>" +
    (chgStr
      ? '<span class="portfolio-cell-sub' + chgTone + '">' + escapeHtml(chgStr) + "</span>"
      : "") +
    (state.portfolioShowSources && sourceLabel
      ? '<span class="portfolio-cell-sub">' + escapeHtml(sourceLabel) + "</span>"
      : "") +
    "</div>" +
    "</td>"
  );
}

function renderLegRowHtml(leg, cols, tickDirections, isOverflow) {
  var isOpt = leg.asset_class === "OPT";
  var isFocused = state.portfolioFocusLegKey && state.portfolioFocusLegKey === leg.position_key;
  var legTickCls = tickCellClass(tickDirections, "leg:" + leg.position_key);
  var dteText =
    isOpt && leg.dte !== null && leg.dte !== undefined ? String(leg.dte) + "d" : "STK";
  var dteCls =
    isOpt && leg.dte !== null && leg.dte !== undefined
      ? leg.dte <= 7
        ? "portfolio-dte-urgent"
        : leg.dte <= 14
          ? "portfolio-dte-soon"
          : ""
      : "";

  var monPill = "";
  if (state.portfolioShowBadges && isOpt && leg.moneyness) {
    var monMod =
      leg.moneyness === "ITM"
        ? "portfolio-pill--itm"
        : leg.moneyness === "ATM"
          ? "portfolio-pill--atm"
          : "portfolio-pill--otm";
    var monPct =
      leg.itm_otm_pct !== null && leg.itm_otm_pct !== undefined
        ? " " + fmtPct(leg.itm_otm_pct, true)
        : "";
    monPill =
      '<span class="portfolio-pill ' +
      monMod +
      '">' +
      escapeHtml(leg.moneyness + monPct) +
      "</span>";
  }

  var valBreakdown = isOpt
    ? "Intr " +
      (leg.intrinsic_value !== null && leg.intrinsic_value !== undefined
        ? fmtPlainMoney(leg.intrinsic_value)
        : "\u2014") +
      " \u2022 Extr " +
      (leg.extrinsic_value !== null && leg.extrinsic_value !== undefined
        ? fmtPlainMoney(leg.extrinsic_value)
        : "\u2014")
    : "Avg " + fmtPlainMoney(leg.avg_cost_price);

  var descLine = isOpt
    ? formatCompactExpiry(leg.expiry || "") +
      " " +
      formatStrikeShort(leg.strike, "") +
      (leg.right || "") +
      " \u2022 " +
      formatStrategyLabel(leg.strategy_type)
    : "Stock Lot";

  var greekTxt = isOpt
    ? "\u0394 " +
      fmtNum(leg.position_delta_shares, 1) +
      " / \u0398 " +
      fmtSignedDollar(leg.position_theta_daily)
    : "\u0394 " + fmtSignedQty(leg.quantity);

  var cells = [];
  for (var i = 0; i < cols.length; i++) {
    var key = cols[i].key;
    if (key === "underlying") {
      cells.push(
        '<td class="text-left portfolio-leg-indent">' +
          "<strong>" +
          escapeHtml(leg.symbol) +
          "</strong> " +
          monPill +
          (state.portfolioShowSources && isOverflow
            ? ' <span class="portfolio-pill">CACHED</span>'
            : "") +
          '<span class="portfolio-subnote">' +
          escapeHtml(descLine + " \u2022 " + valBreakdown) +
          "</span>" +
          "</td>"
      );
    } else if (key === "spot") {
      cells.push(
        renderDualSpotCell(
          leg.mark_price,
          leg.daily_change,
          leg.daily_change_pct,
          leg.mark_source || "NONE",
          legTickCls
        )
      );
    } else if (key === "pos") {
      cells.push(
        '<td class="num ' +
          numToneClass(leg.quantity) +
          '">' +
          '<div class="portfolio-cell-stack">' +
          '<span class="portfolio-cell-primary">' +
          escapeHtml(fmtSignedQty(leg.quantity)) +
          "</span>" +
          '<span class="portfolio-cell-sub ' +
          dteCls +
          '">' +
          escapeHtml(dteText) +
          "</span>" +
          "</div>" +
          "</td>"
      );
    } else if (key === "mkt_value") {
      cells.push(
        '<td class="num">' +
          escapeHtml(
            leg.market_value !== null && leg.market_value !== undefined
              ? fmtPlainMoney(leg.market_value)
              : "\u2014"
          ) +
          "</td>"
      );
    } else if (key === "day_pnl") {
      cells.push(renderDualMoneyPctCell(leg.daily_pnl, leg.daily_pnl_pct, legTickCls));
    } else if (key === "unrl_pnl") {
      cells.push(
        renderDualMoneyPctCell(leg.unrealized_pnl_ex_fee, leg.unrealized_pnl_pct, legTickCls)
      );
    } else if (key === "net_liq_pct") {
      cells.push(
        '<td class="num">' +
          escapeHtml(
            leg.net_liq_pct !== null && leg.net_liq_pct !== undefined
              ? fmtNum(leg.net_liq_pct, 1) + "%"
              : "\u2014"
          ) +
          "</td>"
      );
    } else if (key === "greeks") {
      cells.push(
        '<td class="num">' +
          escapeHtml(greekTxt) +
          (state.portfolioShowSources
            ? '<span class="portfolio-subnote">' +
              escapeHtml(leg.greeks_source || "NONE") +
              "</span>"
            : "") +
          "</td>"
      );
    } else if (key === "actions") {
      cells.push(
        '<td class="text-left">' +
          '<div class="portfolio-row-actions">' +
          '<button type="button" class="btn btn-xs" data-portfolio-ask-underlying="' +
          escapeHtml(leg.underlying) +
          '" data-portfolio-ask-leg="' +
          escapeHtml(leg.position_key) +
          '">Ask AI</button>' +
          "</div>" +
          "</td>"
      );
    }
  }

  return (
    '<tr class="portfolio-leg-row' + (isFocused ? " is-focused" : "") + '">' + cells.join("") + "</tr>"
  );
}

export function renderPortfolioHoldingsTable(report, gatewayEnabled, options) {
  if (dom.portfolioHoldingsTable) {
    dom.portfolioHoldingsTable.setAttribute("data-density", state.portfolioDensity || "standard");
  }
  renderPortfolioHoldingsHeader();
  if (!dom.portfolioHoldingsBody) return;

  var cols = visiblePortfolioColumns();
  var colSpan = Math.max(1, cols.length);
  var opts = options || {};
  var tickDirections = opts.tickDirections || state.portfolioTickDirections || {};
  var overflowList = opts.overflowKeys || state.portfolioOverflowKeys || [];
  var overflowSet = {};
  for (var oi = 0; oi < overflowList.length; oi++) {
    overflowSet[overflowList[oi]] = true;
  }
  var wrapEl = dom.portfolioHoldingsBody.closest
    ? dom.portfolioHoldingsBody.closest(".portfolio-table-wrap")
    : null;
  var prevScrollTop = wrapEl ? wrapEl.scrollTop : 0;
  var prevScrollLeft = wrapEl ? wrapEl.scrollLeft : 0;

  if (!report || !Array.isArray(report.groups) || !report.groups.length) {
    var hint = gatewayEnabled
      ? "No open positions found. Click <strong>Sync Account &amp; Positions</strong> or import a Flex XML/CSV in Trade Ledger."
      : "No open positions cached. Import a Flex XML/CSV in Trade Ledger or enable <code>ENABLE_GATEWAY_LEDGER_SYNC=true</code> to sync live standing.";
    dom.portfolioHoldingsBody.innerHTML =
      '<tr><td colspan="' +
      colSpan +
      '" class="portfolio-table-empty">' +
      hint +
      "</td></tr>";
    return;
  }

  var visible = sortPortfolioGroups(filterPortfolioGroups(report.groups));
  if (!visible.length) {
    dom.portfolioHoldingsBody.innerHTML =
      '<tr><td colspan="' +
      colSpan +
      '" class="portfolio-table-empty">No open holdings match the active search or filter.</td></tr>';
    return;
  }

  var html = "";
  for (var i = 0; i < visible.length; i++) {
    var g = visible[i];
    var expanded = Boolean(state.portfolioExpandedGroups[g.underlying]);
    var isFocusedGroup =
      state.portfolioFocusUnderlying &&
      state.portfolioFocusUnderlying === String(g.underlying || "").toUpperCase();

    var tagsHtml = "";
    if (state.portfolioShowBadges) {
      if (g.has_itm_short_option) {
        tagsHtml += '<span class="portfolio-pill portfolio-pill--itm">ITM</span>';
      }
      if (g.has_near_dte_option) {
        tagsHtml += '<span class="portfolio-pill portfolio-pill--warn">\u226414d</span>';
      }
    }
    if (state.portfolioShowSources && g.has_cached_chain) {
      tagsHtml += '<span class="portfolio-pill portfolio-pill--chain">Chain</span>';
    }

    var deltaTxt =
      g.net_delta_shares !== null && g.net_delta_shares !== undefined
        ? "\u0394 " + fmtSignedQty(g.net_delta_shares)
        : "\u0394 \u2014";
    var thetaTxt =
      g.net_theta_daily !== null && g.net_theta_daily !== undefined
        ? "\u0398 " + fmtSignedDollar(g.net_theta_daily)
        : "\u0398 \u2014";

    var hasShs = Math.abs(Number(g.stock_shares || 0)) > 1e-6;
    var hasOpt = Math.abs(Number(g.option_contracts_net || 0)) > 1e-6;
    var spotTick = tickCellClass(tickDirections, "spot:" + g.underlying);

    var rowCells = [];
    for (var c = 0; c < cols.length; c++) {
      var colKey = cols[c].key;
      if (colKey === "underlying") {
        rowCells.push(
          '<td class="text-left">' +
            '<div class="portfolio-ticker-cell">' +
            '<button type="button" class="portfolio-expand-btn" data-portfolio-group-toggle="' +
            escapeHtml(g.underlying) +
            '" aria-expanded="' +
            (expanded ? "true" : "false") +
            '" aria-label="Toggle ' +
            escapeHtml(g.underlying) +
            ' legs">' +
            (expanded ? "\u25BE" : "\u25B8") +
            "</button>" +
            "<strong>" +
            escapeHtml(g.underlying) +
            "</strong>" +
            (tagsHtml ? '<div class="portfolio-tag-row">' + tagsHtml + "</div>" : "") +
            "</div>" +
            '<span class="portfolio-subnote">' +
            escapeHtml(
              (g.legs ? g.legs.length : 0) +
                " leg(s)" +
                (g.nearest_dte !== null && g.nearest_dte !== undefined
                  ? " \u2022 " + g.nearest_dte + "d"
                  : "")
            ) +
            "</span>" +
            "</td>"
        );
      } else if (colKey === "spot") {
        rowCells.push(
          renderDualSpotCell(
            g.spot_price,
            g.spot_change,
            g.spot_change_pct,
            g.spot_source || "NONE",
            spotTick
          )
        );
      } else if (colKey === "pos") {
        var posPrimary = hasShs
          ? fmtSignedQty(g.stock_shares) + " shs"
          : hasOpt
            ? fmtSignedQty(g.option_contracts_net) + " opt"
            : "\u2014";
        var posSub = hasShs && hasOpt ? fmtSignedQty(g.option_contracts_net) + " opt" : "";
        var posTone = numToneClass(hasShs ? g.stock_shares : g.option_contracts_net);
        rowCells.push(
          '<td class="num ' +
            posTone +
            '">' +
            '<div class="portfolio-cell-stack">' +
            '<span class="portfolio-cell-primary">' +
            escapeHtml(posPrimary) +
            "</span>" +
            (posSub
              ? '<span class="portfolio-cell-sub' +
                subToneClass(g.option_contracts_net) +
                '">' +
                escapeHtml(posSub) +
                "</span>"
              : "") +
            "</div>" +
            "</td>"
        );
      } else if (colKey === "mkt_value") {
        rowCells.push(
          '<td class="num' +
            spotTick +
            '">' +
            escapeHtml(
              g.total_market_value !== null && g.total_market_value !== undefined
                ? fmtPlainMoney(g.total_market_value)
                : "\u2014"
            ) +
            "</td>"
        );
      } else if (colKey === "day_pnl") {
        rowCells.push(renderDualMoneyPctCell(g.total_daily_pnl, g.total_daily_pnl_pct, spotTick));
      } else if (colKey === "unrl_pnl") {
        rowCells.push(
          renderDualMoneyPctCell(g.total_unrealized_pnl, g.total_unrealized_pnl_pct, spotTick)
        );
      } else if (colKey === "net_liq_pct") {
        rowCells.push(
          '<td class="num' +
            spotTick +
            '">' +
            escapeHtml(
              g.net_liq_pct !== null && g.net_liq_pct !== undefined
                ? fmtNum(g.net_liq_pct, 1) + "%"
                : "\u2014"
            ) +
            "</td>"
        );
      } else if (colKey === "greeks") {
        rowCells.push(
          '<td class="num' +
            spotTick +
            '">' +
            '<div class="portfolio-cell-stack">' +
            '<span class="portfolio-cell-primary">' +
            escapeHtml(deltaTxt) +
            "</span>" +
            '<span class="portfolio-cell-sub">' +
            escapeHtml(thetaTxt) +
            "</span>" +
            "</div>" +
            "</td>"
        );
      } else if (colKey === "actions") {
        rowCells.push(
          '<td class="text-left">' +
            '<div class="portfolio-row-actions">' +
            '<button type="button" class="btn btn-xs" data-portfolio-ask-underlying="' +
            escapeHtml(g.underlying) +
            '">Ask AI</button>' +
            '<button type="button" class="btn btn-xs" data-portfolio-desk-ticker="' +
            escapeHtml(g.underlying) +
            '" title="Open ' +
            escapeHtml(g.underlying) +
            ' in Ticker Desk">Desk</button>' +
            "</div>" +
            "</td>"
        );
      }
    }

    html +=
      '<tr class="portfolio-group-row' +
      (expanded ? " is-expanded" : "") +
      (isFocusedGroup ? " is-focused" : "") +
      '" data-portfolio-group-row="' +
      escapeHtml(g.underlying) +
      '">' +
      rowCells.join("") +
      "</tr>";

    if (expanded && Array.isArray(g.legs)) {
      for (var j = 0; j < g.legs.length; j++) {
        var legItem = g.legs[j];
        html += renderLegRowHtml(
          legItem,
          cols,
          tickDirections,
          Boolean(overflowSet[legItem.position_key])
        );
      }
    }
  }

  dom.portfolioHoldingsBody.innerHTML = html;
  if (wrapEl) {
    wrapEl.scrollTop = prevScrollTop;
    wrapEl.scrollLeft = prevScrollLeft;
  }
}
