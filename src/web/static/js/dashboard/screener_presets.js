/* IBKR Options Analyzer — Best Option Screener presets, bias metadata & column definitions. */

import { fmtInt, fmtMoney, fmtNum, formatStrategyShortLabel } from "./helpers.js";
import { snapshotEtParts } from "./snapshots.js";

var DASH = "—";

export var RANK_TO_COLUMN = {
  desk_score: "score",
  annualized_ror: "ann_ror",
  ev_risk: "evr",
  ror: "ror",
  pop: "pop",
  theta_risk: "theta_risk",
};

export var STRATEGY_META = {
  BULL_PUT_SPREAD: { credit: true, bias: "bullish" },
  BEAR_CALL_SPREAD: { credit: true, bias: "bearish" },
  BULL_CALL_SPREAD: { credit: false, bias: "bullish" },
  BEAR_PUT_SPREAD: { credit: false, bias: "bearish" },
  DIAGONAL_SPREAD: { credit: false, bias: "neutral" },
  IRON_CONDOR: { credit: true, bias: "neutral" },
  SHORT_PUT: { credit: true, bias: "bullish" },
  COVERED_CALL: { credit: true, bias: "bullish" },
};

export function matchesBiasFilter(row, bias) {
  if (!bias || bias === "all" || !row || row.status !== "ok") return true;
  var meta = STRATEGY_META[row.strategy_kind];
  if (!meta) return true;
  if (bias === "credit") return meta.credit === true;
  if (bias === "debit") return meta.credit === false;
  return meta.bias === bias;
}

export var DESK_PRESETS = {
  all: {
    mode: "best",
    strategy: "BULL_PUT_SPREAD",
    dte: "120",
    rankBy: "desk_score",
    bias: "all",
    filters: {
      minCredit: "",
      minRor: "",
      minPop: "",
      maxWidth: "",
      maxRisk: "",
      deltaMin: "",
      deltaMax: "",
      minCrWidth: "",
      minAnnRor: "",
      maxSlippage: "",
      minOi: "",
      minVol: "",
      posNatural: false,
      outside1Sigma: false,
    },
  },
  high_prob_credit: {
    mode: "best",
    strategy: "BULL_PUT_SPREAD",
    dte: "60",
    rankBy: "desk_score",
    bias: "credit",
    filters: {
      minCredit: "",
      minRor: "",
      minPop: "65",
      maxWidth: "",
      maxRisk: "",
      deltaMin: "",
      deltaMax: "0.35",
      minCrWidth: "25",
      minAnnRor: "",
      maxSlippage: "25",
      minOi: "50",
      minVol: "",
      posNatural: true,
      outside1Sigma: false,
    },
  },
  csp: {
    mode: "selected",
    strategy: "SHORT_PUT",
    dte: "60",
    rankBy: "annualized_ror",
    bias: "all",
    filters: {
      minCredit: "",
      minRor: "",
      minPop: "60",
      maxWidth: "",
      maxRisk: "",
      deltaMin: "0.15",
      deltaMax: "0.35",
      minCrWidth: "",
      minAnnRor: "18",
      maxSlippage: "20",
      minOi: "50",
      minVol: "",
      posNatural: true,
      outside1Sigma: false,
    },
  },
  covered_calls: {
    mode: "selected",
    strategy: "COVERED_CALL",
    dte: "60",
    rankBy: "annualized_ror",
    bias: "all",
    filters: {
      minCredit: "",
      minRor: "",
      minPop: "",
      maxWidth: "",
      maxRisk: "",
      deltaMin: "0.20",
      deltaMax: "0.38",
      minCrWidth: "",
      minAnnRor: "",
      maxSlippage: "20",
      minOi: "50",
      minVol: "",
      posNatural: true,
      outside1Sigma: false,
    },
  },
  tight_spreads: {
    mode: "best",
    strategy: "BULL_PUT_SPREAD",
    dte: "90",
    rankBy: "ev_risk",
    bias: "all",
    filters: {
      minCredit: "",
      minRor: "",
      minPop: "",
      maxWidth: "",
      maxRisk: "",
      deltaMin: "",
      deltaMax: "",
      minCrWidth: "",
      minAnnRor: "",
      maxSlippage: "12",
      minOi: "200",
      minVol: "10",
      posNatural: true,
      outside1Sigma: false,
    },
  },
  high_theta: {
    mode: "best",
    strategy: "IRON_CONDOR",
    dte: "60",
    rankBy: "theta_risk",
    bias: "credit",
    filters: {
      minCredit: "",
      minRor: "",
      minPop: "55",
      maxWidth: "",
      maxRisk: "",
      deltaMin: "",
      deltaMax: "",
      minCrWidth: "",
      minAnnRor: "",
      maxSlippage: "20",
      minOi: "50",
      minVol: "",
      posNatural: false,
      outside1Sigma: false,
    },
  },
};

export function buildScreenerColumns(deps) {
  var numOrNull = deps.numOrNull;
  var signedMoney = deps.signedMoney;
  var pctText = deps.pctText;
  var creditValue = deps.creditValue;
  var firstBreakeven = deps.firstBreakeven;
  var asOfParts = function (r) {
    return r.snapshot_ts_utc ? snapshotEtParts(r.snapshot_ts_utc) : null;
  };

  return [
    {
      key: "ticker",
      label: "Ticker",
      type: "text",
      def: true,
      left: true,
      sort: function (r) {
        return r.ticker;
      },
      text: function (r) {
        return r.ticker;
      },
    },
    {
      key: "strategy",
      label: "Strategy",
      type: "text",
      def: true,
      left: true,
      sort: function (r) {
        return r.strategy_kind ? formatStrategyShortLabel(r.strategy_kind) : null;
      },
      text: function (r) {
        return formatStrategyShortLabel(r.strategy_kind);
      },
    },
    {
      key: "score",
      label: "Score",
      type: "num",
      def: true,
      sort: function (r) {
        return r.desk_score ? numOrNull(r.desk_score.total) : null;
      },
      text: function (r) {
        return r.desk_score ? fmtNum(r.desk_score.total, 1) : DASH;
      },
    },
    {
      key: "expiry",
      label: "Expiry (DTE)",
      type: "expiry",
      def: true,
      left: true,
      sort: function (r) {
        return numOrNull(r.short_dte);
      },
      text: function (r) {
        if (!r.short_expiry) return DASH;
        var t = r.short_expiry + " (" + r.short_dte + "d)";
        if (r.long_expiry && r.long_expiry !== r.short_expiry) {
          t += " / " + r.long_expiry + " (" + r.long_dte + "d)";
        }
        return t;
      },
    },
    {
      key: "legs",
      label: "Legs",
      type: "none",
      def: true,
      left: true,
      sort: function (r) {
        return r.legs_label || null;
      },
      text: function (r) {
        return r.legs_label || DASH;
      },
    },
    {
      key: "credit",
      label: "Credit/Debit",
      type: "num",
      def: true,
      sort: creditValue,
      text: function (r) {
        var v = creditValue(r);
        if (v === null) return DASH;
        return (v >= 0 ? "+" : "-") + fmtMoney(Math.abs(v)) + (v >= 0 ? " CR" : " DB");
      },
    },
    {
      key: "max_loss",
      label: "Max loss",
      type: "num",
      def: true,
      sort: function (r) {
        return r.risk && !r.risk.max_loss_unbounded ? numOrNull(r.risk.max_loss) : null;
      },
      text: function (r) {
        if (!r.risk) return DASH;
        return r.risk.max_loss_unbounded ? "Unlimited" : fmtMoney(r.risk.max_loss);
      },
    },
    {
      key: "ror",
      label: "RoR %",
      type: "num",
      def: true,
      sort: function (r) {
        return r.risk ? numOrNull(r.risk.return_on_risk_pct) : null;
      },
      text: function (r) {
        return r.risk ? pctText(r.risk.return_on_risk_pct) : DASH;
      },
    },
    {
      key: "ann_ror",
      label: "Ann. RoR %",
      type: "num",
      def: true,
      sort: function (r) {
        return r.risk ? numOrNull(r.risk.annualized_ror_pct) : null;
      },
      text: function (r) {
        return r.risk ? pctText(r.risk.annualized_ror_pct) : DASH;
      },
    },
    {
      key: "pop",
      label: "POP %",
      type: "num",
      def: true,
      sort: function (r) {
        return r.risk ? numOrNull(r.risk.prob_of_profit_pct) : null;
      },
      text: function (r) {
        return r.risk ? pctText(r.risk.prob_of_profit_pct) : DASH;
      },
    },
    {
      key: "evr",
      label: "EV/risk %",
      type: "num",
      def: true,
      sort: function (r) {
        return r.risk ? numOrNull(r.risk.expected_return_on_risk_pct) : null;
      },
      text: function (r) {
        return r.risk ? pctText(r.risk.expected_return_on_risk_pct) : DASH;
      },
    },
    {
      key: "dist_be",
      label: "Dist. BE %",
      type: "num",
      def: true,
      sort: function (r) {
        return r.risk ? numOrNull(r.risk.nearest_breakeven_distance_pct) : null;
      },
      text: function (r) {
        return r.risk ? pctText(r.risk.nearest_breakeven_distance_pct) : DASH;
      },
    },
    {
      key: "liquidity",
      label: "Liquidity",
      type: "num",
      def: true,
      sort: function (r) {
        return r.pricing ? numOrNull(r.pricing.slippage_pct) : null;
      },
      text: function (r) {
        if (!r.pricing) return DASH;
        var oi = numOrNull(r.min_leg_open_interest);
        var slip = numOrNull(r.pricing.slippage_pct);
        var slipStr = slip !== null ? fmtNum(slip, 1) + "%" : fmtMoney(r.pricing.slippage_dollars);
        return slipStr + " · OI " + (oi === null ? DASH : fmtInt(oi));
      },
    },
    {
      key: "asof",
      label: "Data as of (ET)",
      type: "none",
      def: true,
      sort: function (r) {
        var t = r.snapshot_ts_utc ? Date.parse(r.snapshot_ts_utc) : NaN;
        return Number.isNaN(t) ? null : t;
      },
      text: function (r) {
        var p = asOfParts(r);
        if (!p) return DASH;
        return r.is_today_et ? p.time : p.dayShort + " " + p.time;
      },
    },
    // ---- Optional columns (toggle via Columns popover; also in row details) ----
    {
      key: "max_profit",
      label: "Max profit",
      type: "num",
      def: false,
      sort: function (r) {
        return r.risk ? numOrNull(r.risk.max_profit) : null;
      },
      text: function (r) {
        return r.risk ? fmtMoney(r.risk.max_profit) : DASH;
      },
    },
    {
      key: "nat_ror",
      label: "Nat. RoR %",
      type: "num",
      def: false,
      sort: function (r) {
        return r.risk ? numOrNull(r.risk.natural_ror_pct) : null;
      },
      text: function (r) {
        return r.risk ? pctText(r.risk.natural_ror_pct) : DASH;
      },
    },
    {
      key: "cr_width",
      label: "Cr/Width %",
      type: "num",
      def: false,
      sort: function (r) {
        return r.risk ? numOrNull(r.risk.credit_to_width_pct) : null;
      },
      text: function (r) {
        return r.risk ? pctText(r.risk.credit_to_width_pct) : DASH;
      },
    },
    {
      key: "width",
      label: "Width $",
      type: "num",
      def: false,
      sort: function (r) {
        return r.risk ? numOrNull(r.risk.spread_width_dollars) : null;
      },
      text: function (r) {
        return r.risk && numOrNull(r.risk.spread_width_dollars) !== null
          ? "$" + fmtNum(r.risk.spread_width_dollars, 2)
          : DASH;
      },
    },
    {
      key: "atm_iv",
      label: "ATM IV %",
      type: "num",
      def: false,
      sort: function (r) {
        return r.vol_context ? numOrNull(r.vol_context.atm_iv_pct) : null;
      },
      text: function (r) {
        return r.vol_context ? pctText(r.vol_context.atm_iv_pct) : DASH;
      },
    },
    {
      key: "skew25",
      label: "25Δ Skew",
      type: "num",
      def: false,
      sort: function (r) {
        return r.vol_context ? numOrNull(r.vol_context.skew_25d_pct) : null;
      },
      text: function (r) {
        return r.vol_context ? pctText(r.vol_context.skew_25d_pct) : DASH;
      },
    },
    {
      key: "theta_risk",
      label: "Θ/Risk %",
      type: "num",
      def: false,
      sort: function (r) {
        return r.risk ? numOrNull(r.risk.theta_to_risk_pct) : null;
      },
      text: function (r) {
        return r.risk ? pctText(r.risk.theta_to_risk_pct, 2) : DASH;
      },
    },
    {
      key: "be",
      label: "Break-even(s)",
      type: "num",
      def: false,
      sort: firstBreakeven,
      text: function (r) {
        if (!r.risk || !r.risk.breakevens || !r.risk.breakevens.length) return DASH;
        return r.risk.breakevens
          .map(function (b) {
            return fmtNum(b, 2);
          })
          .join(" / ");
      },
    },
    {
      key: "spot",
      label: "Spot",
      type: "num",
      def: false,
      sort: function (r) {
        return numOrNull(r.underlying_price);
      },
      text: function (r) {
        return numOrNull(r.underlying_price) === null ? DASH : fmtMoney(r.underlying_price);
      },
    },
    {
      key: "greeks",
      label: "Net Greeks (Δ / Θ / Vega)",
      type: "num",
      def: false,
      sort: function (r) {
        return r.net_greeks ? numOrNull(r.net_greeks.delta_shares) : null;
      },
      text: function (r) {
        var g = r.net_greeks;
        if (!g) return DASH;
        return (
          "Δ " +
          fmtNum(g.delta_shares, 1) +
          " · Θ " +
          signedMoney(g.theta_daily_dollars) +
          "/d · V " +
          signedMoney(g.vega_per_1pct_dollars)
        );
      },
    },
    {
      key: "em",
      label: "Exp. move 1σ",
      type: "num",
      def: false,
      sort: function (r) {
        return r.risk ? numOrNull(r.risk.expected_move_1sigma_pct) : null;
      },
      text: function (r) {
        var k = r.risk;
        if (!k || numOrNull(k.expected_move_1sigma_pct) === null) return DASH;
        var t = "±" + fmtNum(k.expected_move_1sigma_pct, 1) + "%";
        if (
          numOrNull(k.expected_move_1sigma_low) !== null &&
          numOrNull(k.expected_move_1sigma_high) !== null
        ) {
          t +=
            " ($" +
            fmtNum(k.expected_move_1sigma_low, 2) +
            "–$" +
            fmtNum(k.expected_move_1sigma_high, 2) +
            ")";
        }
        return t;
      },
    },
  ];
}
