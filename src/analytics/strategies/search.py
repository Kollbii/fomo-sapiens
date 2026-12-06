"""Constraint-aware multi-expiry strategy search for the Best Option screener."""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

import polars as pl

from src.analytics.bsm_fallback import DEFAULT_RISK_FREE_RATE
from src.analytics.strategies.builders import find_wall_for_expiry
from src.analytics.strategies.chain import (
    PreparedRow,
    chain_reference_iv,
    liquidity_score,
    prepare_rows,
)
from src.analytics.strategies.engine import (
    LegState,
    PopGrid,
    compute_chain_vol_context,
    compute_desk_score,
    effective_leg_iv,
    evaluated_legs,
    lognormal_pop_grid,
    net_position_greeks,
    rank_score_for_objective,
    resolve_row_greeks,
    solve_row_ivs,
    strategy_pricing,
    strategy_risk_metrics,
)
from src.analytics.strategies.models import (
    ChainVolContext,
    DeskScoreBreakdown,
    EvaluatedLeg,
    PositionGreeks,
    PresetStrategyKind,
    ScreenerRankBy,
    StrategyCandidateFilters,
    StrategyEvaluationResponse,
    StrategyLegInput,
    StrategyPricing,
    StrategyRiskMetrics,
)
from src.analytics.strategies.repick import failed_filter_reasons
from src.analytics.walls import ChainWallsReport, compute_walls

_MAX_SHORTS_PER_EXPIRY = 5
_MAX_WINGS_PER_SHORT = 4
_MAX_IC_SIDE_PAIRS = 5
_MAX_DIAG_PAIRS = 10


@dataclass(frozen=True)
class ScreenerSearchResult:
    """Result of screening a single preset across all expiries in the scoped chain."""

    evaluation: StrategyEvaluationResponse | None = None
    desk_score: DeskScoreBreakdown | None = None
    vol_context: ChainVolContext | None = None
    failed_filters: tuple[str, ...] = ()
    skip_reason: str | None = None
    reason: str | None = None


def _passes_leg_pre_filters(row: PreparedRow, filters: StrategyCandidateFilters) -> bool:
    if row.mid <= 0.0:
        return False
    if (
        filters.min_leg_open_interest is not None
        and filters.min_leg_open_interest > 0
        and (row.open_interest is None or row.open_interest < filters.min_leg_open_interest)
    ):
        return False
    return not (
        filters.min_leg_volume is not None
        and filters.min_leg_volume > 0
        and (row.volume is None or row.volume < filters.min_leg_volume)
    )


def _short_delta_ok(row: PreparedRow, filters: StrategyCandidateFilters) -> bool:
    if (
        filters.short_delta_min is not None
        and filters.short_delta_min > 0.0
        and (row.delta is None or abs(row.delta) < filters.short_delta_min - 1e-9)
    ):
        return False
    return not (
        filters.short_delta_max is not None
        and filters.short_delta_max < 1.0
        and (row.delta is None or abs(row.delta) > filters.short_delta_max + 1e-9)
    )


def _width_ok(k1: float, k2: float, max_width: float | None) -> bool:
    return max_width is None or abs(k1 - k2) <= max_width + 1e-6


def _pairs_for_vertical(
    exp_rows: list[PreparedRow],
    *,
    kind: PresetStrategyKind,
    spot: float,
    wall: float | None,
    filters: StrategyCandidateFilters,
) -> list[tuple[list[tuple[StrategyLegInput, PreparedRow]], list[str]]]:
    is_credit = kind in ("BULL_PUT_SPREAD", "BEAR_CALL_SPREAD")
    is_put = kind in ("BULL_PUT_SPREAD", "BEAR_PUT_SPREAD")
    wing_below = is_put
    max_width = (
        filters.max_spread_width_dollars
        if (filters.max_spread_width_dollars is not None and filters.max_spread_width_dollars > 0.0)
        else None
    )
    pool = [r for r in exp_rows if _passes_leg_pre_filters(r, filters)]
    if len(pool) < 2:
        return []
    label = "Put" if is_put else "Call"
    wall_note = f"{label} Wall ${wall:g}" if wall is not None else "OTM target"

    if is_credit:
        otm_shorts = [
            r
            for r in pool
            if (r.strike <= spot * 1.005 if is_put else r.strike >= spot * 0.995)
            and _short_delta_ok(r, filters)
        ]
        anchor = (
            wall
            if (
                wall is not None
                and ((is_put and wall <= spot * 1.02) or (not is_put and wall >= spot * 0.98))
            )
            else (spot * 0.95 if is_put else spot * 1.05)
        )
        ranked_shorts = sorted(
            otm_shorts,
            key=lambda r: (
                liquidity_score(r)
                + (22.0 if (wall is not None and abs(r.strike - wall) < 1e-4) else 0.0)
                - abs(abs(r.delta if r.delta is not None else 0.28) - 0.28) * 30.0
                - (abs(r.strike - anchor) / max(spot, 1.0)) * 80.0
            ),
            reverse=True,
        )[:_MAX_SHORTS_PER_EXPIRY]
        out: list[tuple[list[tuple[StrategyLegInput, PreparedRow]], list[str]]] = []
        for s_row in ranked_shorts:
            wings = sorted(
                [
                    w
                    for w in pool
                    if (
                        w.strike < s_row.strike - 1e-6
                        if wing_below
                        else w.strike > s_row.strike + 1e-6
                    )
                    and _width_ok(s_row.strike, w.strike, max_width)
                ],
                key=lambda w: abs(abs(w.strike - s_row.strike) - max(spot * 0.025, 1.0)),
            )[:_MAX_WINGS_PER_SHORT]
            for l_row in wings:
                legs = [
                    (
                        StrategyLegInput(
                            side="SELL",
                            right=s_row.right,
                            expiry=s_row.expiry,
                            strike=s_row.strike,
                            qty=1,
                            selection_reason=f"Short {label} near {wall_note}",
                        ),
                        s_row,
                    ),
                    (
                        StrategyLegInput(
                            side="BUY",
                            right=l_row.right,
                            expiry=l_row.expiry,
                            strike=l_row.strike,
                            qty=1,
                            selection_reason=f"Protective {label} wing",
                        ),
                        l_row,
                    ),
                ]
                notes = [
                    f"Short {label} ${s_row.strike:g} / Long {label} ${l_row.strike:g} "
                    f"(width ${abs(s_row.strike - l_row.strike):g}) anchored to {wall_note}."
                ]
                out.append((legs, notes))
        return out

    # Debit verticals: long near ATM (~0.55 delta), short further OTM respecting delta & max width
    ranked_longs = sorted(
        pool,
        key=lambda r: (
            liquidity_score(r)
            - abs(abs(r.delta if r.delta is not None else 0.55) - 0.55) * 35.0
            - (abs(r.strike - spot) / max(spot, 1.0)) * 120.0
        ),
        reverse=True,
    )[:_MAX_SHORTS_PER_EXPIRY]
    out = []
    for l_row in ranked_longs:
        shorts = sorted(
            [
                s
                for s in pool
                if (
                    s.strike > l_row.strike + 1e-6 if not is_put else s.strike < l_row.strike - 1e-6
                )
                and _width_ok(l_row.strike, s.strike, max_width)
                and _short_delta_ok(s, filters)
            ],
            key=lambda s: (
                liquidity_score(s)
                - abs(abs(s.delta if s.delta is not None else 0.28) - 0.28) * 25.0
            ),
            reverse=True,
        )[:_MAX_WINGS_PER_SHORT]
        for s_row in shorts:
            legs = [
                (
                    StrategyLegInput(
                        side="BUY",
                        right=l_row.right,
                        expiry=l_row.expiry,
                        strike=l_row.strike,
                        qty=1,
                        selection_reason=f"Near-ATM Long {label}",
                    ),
                    l_row,
                ),
                (
                    StrategyLegInput(
                        side="SELL",
                        right=s_row.right,
                        expiry=s_row.expiry,
                        strike=s_row.strike,
                        qty=1,
                        selection_reason=f"Short {label} cap at {wall_note}",
                    ),
                    s_row,
                ),
            ]
            notes = [
                f"Long {label} ${l_row.strike:g} / Short {label} ${s_row.strike:g} "
                f"toward {wall_note}."
            ]
            out.append((legs, notes))
    return out


def _pairs_for_iron_condor(
    exp_puts: list[PreparedRow],
    exp_calls: list[PreparedRow],
    *,
    spot: float,
    put_wall: float | None,
    call_wall: float | None,
    filters: StrategyCandidateFilters,
) -> list[tuple[list[tuple[StrategyLegInput, PreparedRow]], list[str]]]:
    max_width = (
        filters.max_spread_width_dollars
        if (filters.max_spread_width_dollars is not None and filters.max_spread_width_dollars > 0.0)
        else None
    )
    puts = [r for r in exp_puts if _passes_leg_pre_filters(r, filters)]
    calls = [r for r in exp_calls if _passes_leg_pre_filters(r, filters)]
    short_puts = sorted(
        [r for r in puts if r.strike < spot - 1e-6 and _short_delta_ok(r, filters)],
        key=lambda r: (
            liquidity_score(r)
            + (22.0 if (put_wall is not None and abs(r.strike - put_wall) < 1e-4) else 0.0)
            - abs(abs(r.delta if r.delta is not None else 0.20) - 0.20) * 35.0
        ),
        reverse=True,
    )[:4]
    short_calls = sorted(
        [r for r in calls if r.strike > spot + 1e-6 and _short_delta_ok(r, filters)],
        key=lambda r: (
            liquidity_score(r)
            + (22.0 if (call_wall is not None and abs(r.strike - call_wall) < 1e-4) else 0.0)
            - abs(abs(r.delta if r.delta is not None else 0.20) - 0.20) * 35.0
        ),
        reverse=True,
    )[:4]
    put_wings: list[tuple[PreparedRow, PreparedRow]] = []
    for sp in short_puts:
        for lp in sorted(
            [
                w
                for w in puts
                if w.strike < sp.strike - 1e-6 and _width_ok(sp.strike, w.strike, max_width)
            ],
            key=lambda w: abs(sp.strike - w.strike),
        )[:3]:
            put_wings.append((lp, sp))
    call_wings: list[tuple[PreparedRow, PreparedRow]] = []
    for sc in short_calls:
        for lc in sorted(
            [
                w
                for w in calls
                if w.strike > sc.strike + 1e-6 and _width_ok(sc.strike, w.strike, max_width)
            ],
            key=lambda w: abs(w.strike - sc.strike),
        )[:3]:
            call_wings.append((sc, lc))
    put_wings = put_wings[:_MAX_IC_SIDE_PAIRS]
    call_wings = call_wings[:_MAX_IC_SIDE_PAIRS]
    out: list[tuple[list[tuple[StrategyLegInput, PreparedRow]], list[str]]] = []
    for (lp, sp), (sc, lc) in itertools.product(put_wings, call_wings):
        legs = [
            (
                StrategyLegInput(
                    side="BUY",
                    right="P",
                    expiry=lp.expiry,
                    strike=lp.strike,
                    qty=1,
                    selection_reason="Put protective wing",
                ),
                lp,
            ),
            (
                StrategyLegInput(
                    side="SELL",
                    right="P",
                    expiry=sp.expiry,
                    strike=sp.strike,
                    qty=1,
                    selection_reason="Short Put near Put Wall",
                ),
                sp,
            ),
            (
                StrategyLegInput(
                    side="SELL",
                    right="C",
                    expiry=sc.expiry,
                    strike=sc.strike,
                    qty=1,
                    selection_reason="Short Call near Call Wall",
                ),
                sc,
            ),
            (
                StrategyLegInput(
                    side="BUY",
                    right="C",
                    expiry=lc.expiry,
                    strike=lc.strike,
                    qty=1,
                    selection_reason="Call protective wing",
                ),
                lc,
            ),
        ]
        notes = [
            f"Iron Condor ${lp.strike:g}/${sp.strike:g}P \u2013 ${sc.strike:g}/${lc.strike:g}C "
            f"anchored between Walls."
        ]
        out.append((legs, notes))
    return out


def search_best_strategy_candidate(
    df: pl.DataFrame,
    kind: PresetStrategyKind,
    *,
    filters: StrategyCandidateFilters,
    rank_by: ScreenerRankBy,
    walls_report: ChainWallsReport | None = None,
    risk_free_rate: float = DEFAULT_RISK_FREE_RATE,
    prepared_chain: tuple[str, float, list[PreparedRow]] | None = None,
    horizon_cache: dict[str, tuple[float, PopGrid | None]] | None = None,
    vol_ctx_cache: dict[str, ChainVolContext] | None = None,
    row_iv_cache: dict[tuple[str, float, str], float | None] | None = None,
) -> ScreenerSearchResult:
    """Constraint-aware search over all expiries in `df` picking the top candidate by `rank_by`."""
    try:
        underlying, spot, rows = prepared_chain if prepared_chain is not None else prepare_rows(df)
    except ValueError as exc:
        return ScreenerSearchResult(skip_reason="EMPTY_CHAIN", reason=str(exc))

    if not rows:
        return ScreenerSearchResult(
            skip_reason="EMPTY_CHAIN",
            reason="No Put or Call contracts found in snapshot for strategy preset",
        )
    walls = walls_report or compute_walls(df)
    by_exp: dict[str, list[PreparedRow]] = {}
    for row in rows:
        by_exp.setdefault(row.expiry, []).append(row)
    ordered_expiries = sorted(by_exp.items(), key=lambda item: (item[1][0].dte, item[0]))

    eff_horizon_cache = horizon_cache if horizon_cache is not None else {}

    def _horizon(exp: str, dte: int) -> tuple[float, PopGrid | None]:
        cached = eff_horizon_cache.get(exp)
        if cached is None:
            ref_iv = chain_reference_iv(rows, spot, exp)
            cached = (ref_iv, lognormal_pop_grid(spot, dte, ref_iv, risk_free_rate))
            eff_horizon_cache[exp] = cached
        return cached

    if kind in ("BULL_CALL_SPREAD", "BEAR_PUT_SPREAD", "DIAGONAL_SPREAD") and (
        filters.min_net_credit_dollars is not None or filters.min_credit_to_width_pct is not None
    ):
        # Credit floors apply only to credit structures; debit strategies are spared.
        filters = filters.model_copy(
            update={"min_net_credit_dollars": None, "min_credit_to_width_pct": None}
        )
    eff_stock_shares = 100 if kind == "COVERED_CALL" else 0
    candidate_groups: list[
        tuple[
            str, float | None, float | None, list[tuple[StrategyLegInput, PreparedRow]], list[str]
        ]
    ] = []

    if kind == "DIAGONAL_SPREAD":
        calls_all = [r for r in rows if r.right == "C" and _passes_leg_pre_filters(r, filters)]
        call_exps = sorted({(r.expiry, r.dte) for r in calls_all}, key=lambda x: (x[1], x[0]))
        for idx, (short_exp, short_dte) in enumerate(call_exps):
            back_exp, _ = call_exps[-1] if idx + 1 < len(call_exps) else (short_exp, short_dte)
            _, cw, pw = find_wall_for_expiry(walls, short_exp)
            front_c = [
                r
                for r in calls_all
                if r.expiry == short_exp and r.strike >= spot * 0.99 and _short_delta_ok(r, filters)
            ]
            back_c = [r for r in calls_all if r.expiry == back_exp and r.strike <= spot * 0.99]
            front_top = sorted(
                front_c,
                key=lambda r: (
                    liquidity_score(r)
                    - abs((r.delta if r.delta is not None else 0.28) - 0.28) * 30.0
                ),
                reverse=True,
            )[:6]
            back_top = sorted(
                back_c,
                key=lambda r: (
                    liquidity_score(r)
                    - abs((r.delta if r.delta is not None else 0.75) - 0.75) * 45.0
                ),
                reverse=True,
            )[:4]
            for l_row in back_top:
                for s_row in front_top[:4]:
                    if s_row.strike <= l_row.strike + 1e-6:
                        continue
                    legs = [
                        (
                            StrategyLegInput(
                                side="BUY",
                                right="C",
                                expiry=l_row.expiry,
                                strike=l_row.strike,
                                qty=1,
                                selection_reason="Back-month ITM Call",
                            ),
                            l_row,
                        ),
                        (
                            StrategyLegInput(
                                side="SELL",
                                right="C",
                                expiry=s_row.expiry,
                                strike=s_row.strike,
                                qty=1,
                                selection_reason="Front-month Short Call",
                            ),
                            s_row,
                        ),
                    ]
                    notes = [
                        f"Long back-month Call ${l_row.strike:g} ({l_row.dte}d) / "
                        f"Short front Call ${s_row.strike:g} ({s_row.dte}d)."
                    ]
                    candidate_groups.append((short_exp, cw, pw, legs, notes))
    else:
        for exp, exp_rows in ordered_expiries:
            _, cw, pw = find_wall_for_expiry(walls, exp)
            exp_puts = sorted([r for r in exp_rows if r.right == "P"], key=lambda r: r.strike)
            exp_calls = sorted([r for r in exp_rows if r.right == "C"], key=lambda r: r.strike)
            if kind in ("BULL_PUT_SPREAD", "BEAR_PUT_SPREAD"):
                for matched_pair, notes in _pairs_for_vertical(
                    exp_puts, kind=kind, spot=spot, wall=pw, filters=filters
                ):
                    candidate_groups.append((exp, cw, pw, matched_pair, notes))
            elif kind in ("BEAR_CALL_SPREAD", "BULL_CALL_SPREAD"):
                for matched_pair, notes in _pairs_for_vertical(
                    exp_calls, kind=kind, spot=spot, wall=cw, filters=filters
                ):
                    candidate_groups.append((exp, cw, pw, matched_pair, notes))
            elif kind == "IRON_CONDOR":
                for matched_pair, notes in _pairs_for_iron_condor(
                    exp_puts, exp_calls, spot=spot, put_wall=pw, call_wall=cw, filters=filters
                ):
                    candidate_groups.append((exp, cw, pw, matched_pair, notes))
            else:
                # SHORT_PUT / COVERED_CALL
                is_put_s = kind == "SHORT_PUT"
                pool = [
                    r
                    for r in (exp_puts if is_put_s else exp_calls)
                    if _passes_leg_pre_filters(r, filters)
                ]
                otm = [
                    r
                    for r in pool
                    if (r.strike <= spot * 1.005 if is_put_s else r.strike >= spot * 0.995)
                    and _short_delta_ok(r, filters)
                ]
                for row in sorted(otm, key=liquidity_score, reverse=True)[:_MAX_SHORTS_PER_EXPIRY]:
                    label = "Put" if is_put_s else "Call"
                    wall_val = pw if is_put_s else cw
                    wall_note = (
                        f"{label} Wall ${wall_val:g}" if wall_val is not None else "OTM target"
                    )
                    legs = [
                        (
                            StrategyLegInput(
                                side="SELL",
                                right=row.right,
                                expiry=row.expiry,
                                strike=row.strike,
                                qty=1,
                                selection_reason=f"Short {label} near {wall_note}",
                            ),
                            row,
                        )
                    ]
                    notes = (
                        [
                            f"Buy-write: +100 shs @ ${spot:.2f} + Short Call ${row.strike:g} "
                            f"near {wall_note}."
                        ]
                        if kind == "COVERED_CALL"
                        else [f"Cash-Secured Put ${row.strike:g} near {wall_note}."]
                    )
                    candidate_groups.append((exp, cw, pw, legs, notes))

    if not candidate_groups:
        return ScreenerSearchResult(
            skip_reason="NO_CANDIDATES_MATCHING_CONSTRAINTS",
            reason=f"No {kind} legs met structural, delta, width, or liquidity constraints.",
        )

    # Build StrategyEvaluationResponse & ChainVolContext only once after selecting the winner.
    best_winner: (
        tuple[
            tuple[bool, float, float, float],
            str,
            int,
            str,
            int,
            float | None,
            float | None,
            list[EvaluatedLeg],
            StrategyPricing,
            StrategyRiskMetrics,
            PositionGreeks,
            list[str],
            DeskScoreBreakdown,
        ]
        | None
    ) = None
    best_failed_set: list[str] | None = None
    eff_vol_cache = vol_ctx_cache if vol_ctx_cache is not None else {}
    eff_iv_cache = row_iv_cache if row_iv_cache is not None else {}

    missing_keys: dict[tuple[str, float, str], PreparedRow] = {}
    for _, _, _, matched, _ in candidate_groups:
        for _, row in matched:
            row_key: tuple[str, float, str] = (row.expiry, row.strike, row.right)
            if row_key not in eff_iv_cache and row_key not in missing_keys:
                missing_keys[row_key] = row
    if missing_keys:
        missing_rows = list(missing_keys.values())
        solved_ivs = solve_row_ivs(missing_rows, spot, risk_free_rate)
        for solved_key, solved_val in zip(missing_keys, solved_ivs, strict=True):
            eff_iv_cache[solved_key] = solved_val

    for short_exp, cw, pw, matched, notes in candidate_groups:
        short_dte = min(row.dte for _, row in matched)
        long_dte = max(row.dte for _, row in matched)
        long_exp = max(matched, key=lambda pair: pair[1].dte)[1].expiry
        ref_iv, pop_grid = _horizon(short_exp, short_dte)
        states: list[LegState] = []
        for spec, row in matched:
            solved_iv = eff_iv_cache[(row.expiry, row.strike, row.right)]
            base_iv = effective_leg_iv(row, solved_iv, ref_iv)
            d_val, g_val, th_val, v_val = resolve_row_greeks(row, spot, risk_free_rate, base_iv)
            states.append(LegState(spec, row, base_iv, d_val, g_val, th_val, v_val))
        pricing, mid_cash_total = strategy_pricing(states, 1)
        if best_winner is not None and (
            (
                filters.min_net_credit_dollars is not None
                and filters.min_net_credit_dollars > 0.0
                and mid_cash_total < filters.min_net_credit_dollars - 1e-9
            )
            or (
                filters.max_slippage_pct is not None
                and filters.max_slippage_pct > 0.0
                and (
                    pricing.slippage_pct is None
                    or pricing.slippage_pct > filters.max_slippage_pct + 1e-9
                )
            )
            or (
                filters.require_positive_natural
                and pricing.is_credit
                and pricing.natural_cash_total <= 1e-9
            )
        ):
            continue
        eval_legs = evaluated_legs(states, 1)
        greeks: PositionGreeks = net_position_greeks(states, 1, stock_shares=eff_stock_shares)
        risk: StrategyRiskMetrics = strategy_risk_metrics(
            states,
            spot=spot,
            short_dte=short_dte,
            ref_iv=ref_iv,
            mid_cash_total=mid_cash_total,
            qty_multiplier=1,
            risk_free_rate=risk_free_rate,
            pop_grid=pop_grid,
            natural_cash_total=pricing.natural_cash_total,
            theta_daily_dollars=greeks.theta_daily_dollars,
            stock_shares=eff_stock_shares,
        )
        violations = failed_filter_reasons(pricing, risk, filters, legs=eval_legs, qty_multiplier=1)
        if violations:
            if best_failed_set is None or len(violations) < len(best_failed_set):
                best_failed_set = violations
            continue

        score_bd = compute_desk_score(
            pricing, risk, eval_legs, greeks, primary_call_wall=cw, primary_put_wall=pw
        )
        obj = rank_score_for_objective(rank_by, pricing, risk, greeks, score_bd)
        ror_tie = risk.return_on_risk_pct if risk.return_on_risk_pct is not None else -math.inf
        pop_tie = risk.prob_of_profit_pct if risk.prob_of_profit_pct is not None else -math.inf
        rank_tuple = (
            obj is not None,
            obj if obj is not None else -math.inf,
            ror_tie,
            pop_tie,
        )
        if best_winner is None or rank_tuple > best_winner[0]:
            best_winner = (
                rank_tuple,
                short_exp,
                short_dte,
                long_exp,
                long_dte,
                cw,
                pw,
                eval_legs,
                pricing,
                risk,
                greeks,
                notes,
                score_bd,
            )

    if best_winner is not None:
        (
            _,
            short_exp,
            short_dte,
            long_exp,
            long_dte,
            cw,
            pw,
            eval_legs,
            pricing,
            risk,
            greeks,
            notes,
            score_bd,
        ) = best_winner
        vol_ctx = eff_vol_cache.get(short_exp)
        if vol_ctx is None:
            vol_ctx = compute_chain_vol_context(rows, short_exp, spot)
            eff_vol_cache[short_exp] = vol_ctx
        ev = StrategyEvaluationResponse(
            underlying=underlying,
            underlying_price=round(spot, 4),
            strategy_kind=kind,
            short_expiry=short_exp,
            short_dte=short_dte,
            long_expiry=long_exp,
            long_dte=long_dte,
            days_forward=0,
            iv_shift=0.0,
            qty_multiplier=1,
            stock_shares=eff_stock_shares,
            risk_free_rate=risk_free_rate,
            primary_call_wall=cw,
            primary_put_wall=pw,
            legs=eval_legs,
            pricing=pricing,
            risk=risk,
            net_greeks=greeks,
            price_grid=[],
            curves=[],
            rationale=notes,
        )
        return ScreenerSearchResult(
            evaluation=ev,
            desk_score=score_bd,
            vol_context=vol_ctx,
        )

    return ScreenerSearchResult(
        failed_filters=tuple(best_failed_set or ()),
        skip_reason="FILTERED_OUT",
        reason=f"All {len(candidate_groups)} candidate {kind} combinations failed active filters.",
    )
