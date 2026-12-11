/* IBKR Options Analyzer dashboard — DOM renderers for Account Standing KPIs, Risk Radar & Grouped Holdings. */

import { dom, state } from "./state.js";
import {
  escapeHtml,
  fmtNum,
  fmtPct,
  fmtPlainMoney,
  formatStrikeShort,
} from "./helpers.js";
import {
  fmtSignedMoney,
  fmtSignedQty,
  formatCompactExpiry,
  formatShortUtc,
  formatStrategyLabel,
} from "./ledger_chart.js";

function numToneClass(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "";
  var n = Number(val);
  if (n > 1e-6) return "portfolio-num-pos";
  if (n < -1e-6) return "portfolio-num-neg";
  return "";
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
        ? fmtSignedMoney(health.portfolio_net_theta_daily)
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

function renderLegRowHtml(leg, tickDirections, isOverflow) {
  var isOpt = leg.asset_class === "OPT";
  var isFocused = state.portfolioFocusLegKey && state.portfolioFocusLegKey === leg.position_key;
  var legTickCls = tickCellClass(tickDirections, "leg:" + leg.position_key);
  var dteText =
    isOpt && leg.dte !== null && leg.dte !== undefined ? String(leg.dte) + "d" : "\u2014";
  var dteCls =
    isOpt && leg.dte !== null && leg.dte !== undefined
      ? leg.dte <= 7
        ? "portfolio-dte-urgent"
        : leg.dte <= 14
          ? "portfolio-dte-soon"
          : ""
      : "";

  var monPill = "";
  if (isOpt && leg.moneyness) {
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
      fmtSignedMoney(leg.position_theta_daily)
    : "\u0394 " + fmtSignedQty(leg.quantity);

  return (
    '<tr class="portfolio-leg-row' +
    (isFocused ? " is-focused" : "") +
    '">' +
    '<td class="text-left portfolio-leg-indent">' +
    "<strong>" +
    escapeHtml(leg.symbol) +
    "</strong> " +
    monPill +
    (isOverflow ? ' <span class="portfolio-pill">CACHED</span>' : "") +
    '<span class="portfolio-subnote">' +
    escapeHtml(descLine + " \u2022 " + valBreakdown) +
    "</span>" +
    "</td>" +
    '<td class="num' +
    legTickCls +
    '">' +
    escapeHtml(
      leg.mark_price !== null && leg.mark_price !== undefined
        ? fmtPlainMoney(leg.mark_price)
        : "\u2014"
    ) +
    '<span class="portfolio-subnote">' +
    escapeHtml(leg.mark_source || "NONE") +
    "</span>" +
    "</td>" +
    '<td class="num ' +
    numToneClass(leg.quantity) +
    '">' +
    escapeHtml(fmtSignedQty(leg.quantity)) +
    "</td>" +
    '<td class="num ' +
    dteCls +
    '">' +
    escapeHtml(dteText) +
    "</td>" +
    '<td class="num">' +
    escapeHtml(
      leg.market_value !== null && leg.market_value !== undefined
        ? fmtPlainMoney(leg.market_value)
        : "\u2014"
    ) +
    "</td>" +
    '<td class="num">' +
    escapeHtml(
      leg.net_liq_pct !== null && leg.net_liq_pct !== undefined
        ? fmtNum(leg.net_liq_pct, 1) + "%"
        : "\u2014"
    ) +
    "</td>" +
    '<td class="num ' +
    numToneClass(leg.unrealized_pnl_ex_fee) +
    legTickCls +
    '">' +
    escapeHtml(fmtSignedMoney(leg.unrealized_pnl_ex_fee)) +
    "</td>" +
    '<td class="num">' +
    escapeHtml(greekTxt) +
    '<span class="portfolio-subnote">' +
    escapeHtml(leg.greeks_source || "NONE") +
    "</span>" +
    "</td>" +
    '<td class="text-left">' +
    '<div class="portfolio-row-actions">' +
    '<button type="button" class="btn btn-xs" data-portfolio-ask-underlying="' +
    escapeHtml(leg.underlying) +
    '" data-portfolio-ask-leg="' +
    escapeHtml(leg.position_key) +
    '">Ask AI</button>' +
    "</div>" +
    "</td>" +
    "</tr>"
  );
}

export function renderPortfolioHoldingsTable(report, gatewayEnabled, options) {
  if (!dom.portfolioHoldingsBody) return;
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
      ? "No open positions found. Click <strong>Sync Account & Positions</strong> or import a Flex XML/CSV in Trade Ledger."
      : "No open positions cached. Import a Flex XML/CSV in Trade Ledger or enable <code>ENABLE_GATEWAY_LEDGER_SYNC=true</code> to sync live standing.";
    dom.portfolioHoldingsBody.innerHTML =
      '<tr><td colspan="9" class="portfolio-table-empty">' + hint + "</td></tr>";
    return;
  }

  var visible = filterPortfolioGroups(report.groups);
  if (!visible.length) {
    dom.portfolioHoldingsBody.innerHTML =
      '<tr><td colspan="9" class="portfolio-table-empty">No open holdings match the active search or filter.</td></tr>';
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
    if (g.has_itm_short_option) {
      tagsHtml += '<span class="portfolio-pill portfolio-pill--itm">ITM Short</span>';
    }
    if (g.has_near_dte_option) {
      tagsHtml += '<span class="portfolio-pill portfolio-pill--warn">\u226414d</span>';
    }
    if (g.has_cached_chain) {
      tagsHtml += '<span class="portfolio-pill portfolio-pill--chain">Chain</span>';
    }

    var deltaTxt =
      g.net_delta_shares !== null && g.net_delta_shares !== undefined
        ? "\u0394 " + fmtSignedQty(g.net_delta_shares)
        : "\u0394 \u2014";
    var thetaTxt =
      g.net_theta_daily !== null && g.net_theta_daily !== undefined
        ? "\u0398 " + fmtSignedMoney(g.net_theta_daily)
        : "\u0398 \u2014";

    html +=
      '<tr class="portfolio-group-row' +
      (expanded ? " is-expanded" : "") +
      (isFocusedGroup ? " is-focused" : "") +
      '" data-portfolio-group-row="' +
      escapeHtml(g.underlying) +
      '">' +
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
      '<div class="portfolio-tag-row">' +
      tagsHtml +
      "</div>" +
      "</div>" +
      '<span class="portfolio-subnote">' +
      escapeHtml(
        (g.legs ? g.legs.length : 0) +
          " leg(s)" +
          (g.nearest_dte !== null && g.nearest_dte !== undefined
            ? " \u2022 Nearest " + g.nearest_dte + "d"
            : "")
      ) +
      "</span>" +
      "</td>" +
      '<td class="num' +
      tickCellClass(tickDirections, "spot:" + g.underlying) +
      '">' +
      escapeHtml(
        g.spot_price !== null && g.spot_price !== undefined
          ? fmtPlainMoney(g.spot_price)
          : "\u2014"
      ) +
      '<span class="portfolio-subnote">' +
      escapeHtml(g.spot_source || "NONE") +
      "</span>" +
      "</td>" +
      '<td class="num ' +
      numToneClass(g.stock_shares) +
      '">' +
      escapeHtml(
        Math.abs(Number(g.stock_shares || 0)) > 1e-6 ? fmtSignedQty(g.stock_shares) : "\u2014"
      ) +
      "</td>" +
      '<td class="num ' +
      numToneClass(g.option_contracts_net) +
      '">' +
      escapeHtml(
        Math.abs(Number(g.option_contracts_net || 0)) > 1e-6
          ? fmtSignedQty(g.option_contracts_net)
          : "\u2014"
      ) +
      "</td>" +
      '<td class="num' +
      tickCellClass(tickDirections, "spot:" + g.underlying) +
      '">' +
      escapeHtml(
        g.total_market_value !== null && g.total_market_value !== undefined
          ? fmtPlainMoney(g.total_market_value)
          : "\u2014"
      ) +
      "</td>" +
      '<td class="num' +
      tickCellClass(tickDirections, "spot:" + g.underlying) +
      '">' +
      escapeHtml(
        g.net_liq_pct !== null && g.net_liq_pct !== undefined
          ? fmtNum(g.net_liq_pct, 1) + "%"
          : "\u2014"
      ) +
      "</td>" +
      '<td class="num ' +
      numToneClass(g.total_unrealized_pnl) +
      '">' +
      escapeHtml(fmtSignedMoney(g.total_unrealized_pnl)) +
      "</td>" +
      '<td class="num' +
      tickCellClass(tickDirections, "spot:" + g.underlying) +
      '">' +
      escapeHtml(deltaTxt) +
      '<span class="portfolio-subnote">' +
      escapeHtml(thetaTxt) +
      "</span>" +
      "</td>" +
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
      "</td>" +
      "</tr>";

    if (expanded && Array.isArray(g.legs)) {
      for (var j = 0; j < g.legs.length; j++) {
        var legItem = g.legs[j];
        html += renderLegRowHtml(legItem, tickDirections, Boolean(overflowSet[legItem.position_key]));
      }
    }
  }

  dom.portfolioHoldingsBody.innerHTML = html;
  if (wrapEl) {
    wrapEl.scrollTop = prevScrollTop;
    wrapEl.scrollLeft = prevScrollLeft;
  }
}
