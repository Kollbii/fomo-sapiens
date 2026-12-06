/* IBKR Options Analyzer dashboard — Best Option screener table, detail expansion & column menu rendering. */

import {
  COLUMNS,
  DASH,
  S,
  STATUS_LABELS,
  computeOrder,
  creditValue,
  effective,
  el,
  h,
  liveTags,
  numOrNull,
  pctText,
  visibleColumns,
} from "./screener_state.js";
import {
  fmtInt,
  fmtMoney,
  fmtNum,
  formatStrategyShortLabel,
  signedMoney,
} from "./helpers.js";
import { snapshotEtParts } from "./snapshots.js";

function asOfParts(r) {
  return r.snapshot_ts_utc ? snapshotEtParts(r.snapshot_ts_utc) : null;
}

// ------------------------------------------------------------------ Rendering: header & filters
function sortIndicator(key) {
  if (S.prefs.sort.key !== key) return "⇅";
  return S.prefs.sort.dir === "asc" ? "▲" : "▼";
}

export function renderHead() {
  var cols = visibleColumns();
  S.colsKey = cols
    .map(function (c) {
      return c.key;
    })
    .join(",");
  S.rowCache = {};
  el.headRow.textContent = "";
  el.filterRow.textContent = "";
  cols.forEach(function (c) {
    var th = h("th", c.left ? "text-left" : "");
    th.dataset.col = c.key;
    th.setAttribute(
      "aria-sort",
      S.prefs.sort.key === c.key
        ? S.prefs.sort.dir === "asc"
          ? "ascending"
          : "descending"
        : "none"
    );
    var btn = h("button", "th-sort-btn");
    btn.type = "button";
    btn.dataset.sortCol = c.key;
    btn.appendChild(h("span", "", c.label));
    btn.appendChild(h("span", "th-sort-ind", sortIndicator(c.key)));
    th.appendChild(btn);
    el.headRow.appendChild(th);

    var fth = h("th", c.left ? "text-left" : "");
    var f = S.prefs.filters[c.key] || {};
    if (c.type === "text") {
      var inp = h("input", "th-filter-input");
      inp.type = "text";
      inp.placeholder = "filter";
      inp.value = f.q || "";
      inp.dataset.filterCol = c.key;
      inp.dataset.filterKind = "q";
      inp.setAttribute("aria-label", "Filter " + c.label);
      inp.classList.toggle("is-filtered", Boolean(f.q));
      fth.appendChild(inp);
    } else if (c.type === "num") {
      var wrap = h("div", "screener-range");
      ["min", "max"].forEach(function (k) {
        var n = h("input", "th-filter-input");
        n.type = "number";
        n.step = "any";
        n.placeholder = k;
        n.value = f[k] || "";
        n.dataset.filterCol = c.key;
        n.dataset.filterKind = k;
        n.setAttribute("aria-label", k + " " + c.label);
        n.classList.toggle("is-filtered", Boolean(f[k]));
        wrap.appendChild(n);
      });
      fth.appendChild(wrap);
    } else if (c.type === "expiry") {
      var sel = h("select", "th-filter-select");
      sel.dataset.filterCol = c.key;
      sel.dataset.filterKind = "v";
      sel.setAttribute("aria-label", "Filter " + c.label);
      fth.appendChild(sel);
    }
    el.filterRow.appendChild(fth);
  });
  populateExpiryFilter();
}

export function populateExpiryFilter() {
  var sel = el.filterRow.querySelector('select[data-filter-col="expiry"]');
  if (!sel) return;
  var seen = {};
  S.rows.forEach(function (r) {
    if (r.short_expiry && !seen[r.short_expiry]) seen[r.short_expiry] = r.short_dte;
  });
  var current = (S.prefs.filters.expiry && S.prefs.filters.expiry.v) || "";
  sel.textContent = "";
  var all = h("option", "", "All");
  all.value = "";
  sel.appendChild(all);
  Object.keys(seen)
    .sort()
    .forEach(function (exp) {
      var o = h("option", "", exp + " (" + seen[exp] + "d)");
      o.value = exp;
      sel.appendChild(o);
    });
  if (current && !seen[current]) {
    var keep = h("option", "", current);
    keep.value = current;
    sel.appendChild(keep);
  }
  sel.value = current;
  sel.classList.toggle("is-filtered", Boolean(current));
}

export function updateSortUI() {
  var ths = el.headRow.querySelectorAll("th[data-col]");
  for (var i = 0; i < ths.length; i++) {
    var key = ths[i].dataset.col;
    ths[i].setAttribute(
      "aria-sort",
      S.prefs.sort.key === key
        ? S.prefs.sort.dir === "asc"
          ? "ascending"
          : "descending"
        : "none"
    );
    var ind = ths[i].querySelector(".th-sort-ind");
    if (ind) ind.textContent = sortIndicator(key);
  }
}

// ------------------------------------------------------------------ Rendering: body
export function fillCell(td, col, eff, base) {
  var text = col.text(eff);
  if (col.key === "ticker") {
    td.appendChild(h("span", "screener-ticker", text));
    if (eff.held_shares && eff.held_shares >= 100) {
      var held = h("span", "screener-tag is-held", "HELD ≥100");
      held.title = "Trade Ledger holds " + fmtInt(eff.held_shares) + " shares";
      td.appendChild(held);
    }
    liveTags(base).forEach(function (t) {
      var tag = h("span", "screener-tag " + t.cls, t.text);
      var ov = S.overlay[base.row_id];
      if (t.text === "live" && ov && ov.keep_reason) tag.title = "Kept: " + ov.keep_reason;
      td.appendChild(tag);
    });
    return;
  }
  if (col.key === "score") {
    var ds = eff.desk_score;
    if (!ds) {
      td.textContent = DASH;
      return;
    }
    var cls = ds.total >= 70 ? "is-high" : ds.total >= 45 ? "is-mid" : "is-low";
    var pill = h("span", "screener-score-pill " + cls, fmtNum(ds.total, 1));
    td.title =
      "EV " +
      ds.ev_score +
      " · Yield " +
      ds.yield_score +
      " · POP " +
      ds.pop_score +
      " · Liq " +
      ds.liquidity_score +
      " · Cushion " +
      ds.cushion_score;
    td.appendChild(pill);
    return;
  }
  if (col.key === "asof") {
    if (eff.is_today_et) {
      var dot = h("span", "screener-fresh", "●");
      dot.title = "Snapshot from today (ET)";
      td.appendChild(dot);
    }
    td.appendChild(document.createTextNode(text));
    if (eff.snapshot_id) td.title = eff.snapshot_id;
    return;
  }
  td.textContent = text;
  if (col.key === "credit") {
    var v = creditValue(eff);
    if (v !== null) td.classList.add(v >= 0 ? "is-credit" : "is-debit");
  } else if (
    col.key === "ror" ||
    col.key === "ann_ror" ||
    col.key === "nat_ror" ||
    col.key === "evr" ||
    col.key === "theta_risk"
  ) {
    var n = col.sort(eff);
    if (n !== null) td.classList.add(n >= 0 ? "is-pos" : "is-neg");
  } else if (col.key === "max_loss" && eff.risk && eff.risk.max_loss_unbounded) {
    td.classList.add("is-neg");
  } else if (col.key === "legs") {
    td.classList.add("screener-legs");
  }
}

export function buildStatusRow(base, ncols) {
  var tr = h("tr", "screener-row screener-row--status is-" + base.status.replace(/_/g, "-"));
  tr.dataset.rowId = base.row_id;
  var td = h("td", "text-left screener-status-cell");
  td.colSpan = ncols;
  td.appendChild(h("span", "screener-ticker", base.ticker));
  td.appendChild(h("span", "screener-status-tag", STATUS_LABELS[base.status] || base.status));
  var reason = base.status_reason || "";
  if (base.strategy_kind) reason = formatStrategyShortLabel(base.strategy_kind) + (reason ? ": " + reason : "");
  if (reason) td.appendChild(h("span", "screener-status-reason", reason));
  var p = asOfParts(base);
  if (p && base.status !== "no_data") {
    td.appendChild(h("span", "screener-status-asof", "data " + p.dayShort + " " + p.time));
  }
  tr.appendChild(td);
  return tr;
}

function legCell(tr, text, cls) {
  tr.appendChild(h("td", cls || "", text));
}

export function buildLegsTable(legs) {
  var table = h("table", "screener-legs-table");
  var head = h("tr");
  ["Side", "Right", "Strike", "Expiry (DTE)", "Bid", "Ask", "Mid", "IV", "Δ", "OI"].forEach(function (t) {
    head.appendChild(h("th", "", t));
  });
  var thead = h("thead");
  thead.appendChild(head);
  table.appendChild(thead);
  var tbody = h("tbody");
  legs.forEach(function (l) {
    var tr = h("tr");
    legCell(tr, l.side + (l.qty > 1 ? " x" + l.qty : ""), l.side === "SELL" ? "is-neg" : "is-pos");
    legCell(tr, l.right === "C" ? "Call" : "Put");
    legCell(tr, fmtNum(l.strike, 2));
    legCell(tr, l.expiry + " (" + l.dte + "d)");
    legCell(tr, numOrNull(l.bid) === null ? DASH : fmtNum(l.bid, 2));
    legCell(tr, numOrNull(l.ask) === null ? DASH : fmtNum(l.ask, 2));
    legCell(tr, fmtNum(l.mid, 2));
    legCell(tr, numOrNull(l.iv) === null ? DASH : fmtNum(Number(l.iv) * 100, 1) + "%");
    legCell(tr, numOrNull(l.delta) === null ? DASH : fmtNum(l.delta, 2));
    legCell(tr, numOrNull(l.open_interest) === null ? DASH : fmtInt(l.open_interest));
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  return table;
}

export function metricsList(eff) {
  var pr = eff.pricing;
  var rk = eff.risk;
  var gr = eff.net_greeks;
  var items = [];
  function add(label, value) {
    items.push([label, value]);
  }
  if (pr) {
    add(
      "Net " + (pr.is_credit ? "credit" : "debit") + " (mid)",
      fmtMoney(Math.abs(pr.mid_cash_total)) + " (" + fmtMoney(Math.abs(pr.net_mid_per_share)) + "/sh)"
    );
    add(
      "Natural fill",
      fmtMoney(Math.abs(pr.natural_cash_total)) + " (" + fmtMoney(Math.abs(pr.net_natural_per_share)) + "/sh)"
    );
    add(
      "Slippage",
      fmtMoney(pr.slippage_dollars) +
        (numOrNull(pr.slippage_pct) === null ? "" : " (" + fmtNum(pr.slippage_pct, 1) + "%)")
    );
  }
  if (eff.desk_score) {
    var ds = eff.desk_score;
    add(
      "Desk Score",
      fmtNum(ds.total, 1) +
        " (EV " +
        ds.ev_score +
        " · Yld " +
        ds.yield_score +
        " · POP " +
        ds.pop_score +
        " · Liq " +
        ds.liquidity_score +
        " · Cush " +
        ds.cushion_score +
        ")"
    );
  }
  if (rk) {
    add("Max profit", fmtMoney(rk.max_profit));
    add("Max loss", rk.max_loss_unbounded ? "Unlimited" : fmtMoney(rk.max_loss));
    add("RoR / Ann. RoR", pctText(rk.return_on_risk_pct) + " / " + pctText(rk.annualized_ror_pct));
    add("Natural RoR", pctText(rk.natural_ror_pct));
    if (numOrNull(rk.spread_width_dollars) !== null || numOrNull(rk.credit_to_width_pct) !== null) {
      add(
        "Width / Cr/Width",
        (numOrNull(rk.spread_width_dollars) !== null ? "$" + fmtNum(rk.spread_width_dollars, 2) : DASH) +
          " / " +
          pctText(rk.credit_to_width_pct)
      );
    }
    add("POP", pctText(rk.prob_of_profit_pct));
    add("EV/risk", pctText(rk.expected_return_on_risk_pct));
    add("Theta / Risk", pctText(rk.theta_to_risk_pct, 2));
    add(
      "Break-even(s)",
      rk.breakevens && rk.breakevens.length
        ? rk.breakevens
            .map(function (b) {
              return fmtNum(b, 2);
            })
            .join(" / ")
        : DASH
    );
    add("Dist. to nearest BE", pctText(rk.nearest_breakeven_distance_pct));
    add(
      "Expected move 1σ",
      numOrNull(rk.expected_move_1sigma_pct) === null
        ? DASH
        : "±" +
            fmtNum(rk.expected_move_1sigma_pct, 1) +
            "% ($" +
            fmtNum(rk.expected_move_1sigma_low, 2) +
            "–$" +
            fmtNum(rk.expected_move_1sigma_high, 2) +
            ")"
    );
  }
  if (eff.vol_context) {
    add(
      "ATM IV / 25Δ Skew",
      pctText(eff.vol_context.atm_iv_pct) + " / " + pctText(eff.vol_context.skew_25d_pct)
    );
  }
  if (gr) {
    add("Net Δ / Γ (shares)", fmtNum(gr.delta_shares, 1) + " / " + fmtNum(gr.gamma_shares, 2));
    add("Net Θ / day", signedMoney(gr.theta_daily_dollars));
    add("Net Vega / 1% IV", signedMoney(gr.vega_per_1pct_dollars));
  }
  add("Min leg OI / Vol", (numOrNull(eff.min_leg_open_interest) === null ? DASH : fmtInt(eff.min_leg_open_interest)) + " / " + (numOrNull(eff.min_leg_volume) === null ? DASH : fmtInt(eff.min_leg_volume)));
  if ((eff.stock_shares && eff.stock_shares > 0) || (eff.held_shares && eff.held_shares > 0)) {
    add(
      "Stock / Ledger Held",
      (eff.stock_shares ? "+" + fmtInt(eff.stock_shares) + " shs" : DASH) +
        " / " +
        (eff.held_shares ? fmtInt(eff.held_shares) + " held" : "0 held")
    );
  }
  add("Spot", numOrNull(eff.underlying_price) === null ? DASH : fmtMoney(eff.underlying_price));
  if (numOrNull(eff.primary_call_wall) !== null || numOrNull(eff.primary_put_wall) !== null) {
    add(
      "Put / Call wall",
      (numOrNull(eff.primary_put_wall) === null ? DASH : fmtNum(eff.primary_put_wall, 2)) +
        " / " +
        (numOrNull(eff.primary_call_wall) === null ? DASH : fmtNum(eff.primary_call_wall, 2))
    );
  }
  return items;
}

export function buildDetailRow(eff, base, ncols) {
  var tr = h("tr", "screener-detail-row");
  tr.dataset.detailFor = base.row_id;
  var td = h("td", "text-left");
  td.colSpan = ncols;
  var wrap = h("div", "screener-detail");

  var head = h("div", "screener-detail-head");
  var asOf = asOfParts(eff);
  head.appendChild(
    h(
      "span",
      "screener-detail-title",
      eff.ticker +
        " · " +
        formatStrategyShortLabel(eff.strategy_kind) +
        " · snapshot " +
        (eff.snapshot_id || DASH) +
        (asOf ? " (" + asOf.dayShort + " " + asOf.time + ")" : "")
    )
  );
  var btn = h("button", "btn btn-xs", "Open in Strategy Lab");
  btn.type = "button";
  btn.dataset.action = "open-lab";
  btn.dataset.rowId = base.row_id;
  btn.title = "Switch the dashboard to this ticker and snapshot and load these exact legs (no IBKR call)";
  head.appendChild(btn);
  wrap.appendChild(head);

  var legsWrap = h("div", "screener-legs-wrap");
  legsWrap.appendChild(buildLegsTable(eff.legs || []));
  wrap.appendChild(legsWrap);

  var dl = h("dl", "screener-metrics");
  metricsList(eff).forEach(function (pair) {
    var item = h("div", "screener-metric");
    item.appendChild(h("dt", "", pair[0]));
    item.appendChild(h("dd", "", pair[1]));
    dl.appendChild(item);
  });
  wrap.appendChild(dl);

  if (eff.rationale && eff.rationale.length) {
    var ul = h("ul", "screener-rationale");
    eff.rationale.forEach(function (line) {
      ul.appendChild(h("li", "", line));
    });
    wrap.appendChild(ul);
  }
  td.appendChild(wrap);
  tr.appendChild(td);
  return tr;
}

export function buildRowNodes(base) {
  var cols = visibleColumns();
  var eff = effective(base);
  if (base.status !== "ok") {
    var statusTr = buildStatusRow(base, cols.length);
    return { sig: JSON.stringify([S.colsKey, base.status, base.status_reason, base.strategy_kind]), nodes: [statusTr] };
  }
  var expanded = Boolean(S.expanded[base.row_id]);
  var tags = liveTags(base);
  var ov = S.overlay[base.row_id];
  var cells = cols.map(function (c) {
    return c.text(eff);
  });
  var sigParts = [
    S.colsKey,
    cells,
    tags.map(function (t) {
      return t.text;
    }),
    ov ? ov.keep_reason || "" : "",
    ov ? ov.passes_filters : null,
    eff.is_today_et,
    expanded,
  ];
  // sigParts includes every rendered field & filter/badge state so live frames refresh smoothly.
  if (expanded) sigParts.push(JSON.stringify([eff.legs, eff.pricing, eff.risk, eff.net_greeks, eff.desk_score, eff.vol_context, eff.held_shares, eff.rationale]));
  var tr = h("tr", "screener-row");
  tr.dataset.rowId = base.row_id;
  tr.tabIndex = 0;
  tr.setAttribute("aria-expanded", expanded ? "true" : "false");
  if (expanded) tr.classList.add("is-expanded");
  if (ov && ov.passes_filters === false) {
    tr.classList.add("is-below-floor");
    tr.title = "Live quotes put this row below the screener floors";
  }
  if (ov && ov.live_status === "not_live_budget") tr.classList.add("is-not-live");
  cols.forEach(function (c) {
    var td = h("td", c.left ? "text-left" : "");
    if (c.type === "num" || c.key === "asof") td.classList.add("num");
    fillCell(td, c, eff, base);
    tr.appendChild(td);
  });
  var nodes = [tr];
  if (expanded) nodes.push(buildDetailRow(eff, base, cols.length));
  return { sig: JSON.stringify(sigParts), nodes: nodes };
}

export function renderBody() {
  var tbody = el.body;
  var wanted = [];
  var nextCache = {};
  S.order.forEach(function (id) {
    var base = S.rowById[id];
    if (!base) return;
    var cached = S.rowCache[id];
    var built = buildRowNodes(base);
    if (cached && cached.sig === built.sig) {
      nextCache[id] = cached;
      cached.nodes.forEach(function (n) {
        wanted.push(n);
      });
      return;
    }
    if (cached && cached.nodes[0].parentNode === tbody) {
      // Swap in place so scroll position and hover survive a live update.
      cached.nodes[0].replaceWith(built.nodes[0]);
      for (var i = 1; i < cached.nodes.length; i++) {
        if (cached.nodes[i].parentNode === tbody) tbody.removeChild(cached.nodes[i]);
      }
      if (built.nodes.length > 1) built.nodes[0].after(built.nodes[1]);
    }
    nextCache[id] = built;
    built.nodes.forEach(function (n) {
      wanted.push(n);
    });
  });
  S.rowCache = nextCache;

  var current = tbody.children;
  var same = current.length === wanted.length;
  for (var j = 0; same && j < wanted.length; j++) {
    if (current[j] !== wanted[j]) same = false;
  }
  if (!same) tbody.replaceChildren.apply(tbody, wanted);

  var emptyMsg = "";
  if (!S.result) {
    emptyMsg = S.running ? "Calculating…" : "No calculation yet.";
  } else if (!S.rows.length) {
    emptyMsg = "No rows. Add tickers to the watchlist and load their snapshots.";
  } else if (!S.order.length) {
    emptyMsg = "No rows match the current filters.";
  }
  el.empty.hidden = !emptyMsg;
  el.empty.textContent = emptyMsg;
}

export function renderStatusLine() {
  if (!S.result) {
    el.status.textContent = S.running ? "Calculating…" : "Waiting for the first calculation…";
  } else {
    var r = S.result;
    var gen = snapshotEtParts(r.generated_at_utc);
    var c = r.counts || {};
    el.status.textContent =
      "Calculated " +
      (gen ? gen.time : DASH) +
      " · " +
      r.tickers.length +
      " ticker(s) · " +
      (c.ok || 0) +
      " ok · " +
      (c.filtered || 0) +
      " filtered · " +
      (c.not_buildable || 0) +
      " not buildable · " +
      (c.no_data || 0) +
      " no data · cached snapshots only";
  }
  var notes = S.runNotices.concat(S.liveNotices);
  el.notices.textContent = "";
  notes.forEach(function (n) {
    el.notices.appendChild(h("li", "", n));
  });
  el.notices.hidden = !notes.length;
}

export function renderAll() {
  computeOrder();
  renderBody();
  renderStatusLine();
}

// ------------------------------------------------------------------ Columns menu
export function buildColumnsMenu() {
  el.columnsMenu.textContent = "";
  COLUMNS.forEach(function (c) {
    var label = h("label", "screener-columns-item");
    var cb = document.createElement("input");
    cb.type = "checkbox";
    cb.dataset.colKey = c.key;
    cb.checked = Boolean(S.prefs.columns[c.key]);
    label.appendChild(cb);
    label.appendChild(h("span", "", c.label));
    el.columnsMenu.appendChild(label);
  });
}

export function setColumnsMenuOpen(open) {
  el.columnsMenu.hidden = !open;
  el.columnsBtn.setAttribute("aria-expanded", open ? "true" : "false");
}
