"""Entry strategy candidate construction, scope caching, and leg pricing."""

from __future__ import annotations

from collections.abc import Sequence

import polars as pl

from src.analytics.backtest._quote_ops import (
    EntryScopeTuple,
    build_entry_scope_uncached,
    filter_df_for_dte_window,
    resolve_row_prices,
)
from src.analytics.backtest.context import BarContext, extract_bar_context, is_leg_settled
from src.analytics.backtest.fast_cache import FastBarCache
from src.analytics.backtest.models import (
    FLAG_MISSING_PRICE,
    FLAG_NO_LAST_PRINT,
    BacktestConfig,
    BacktestStrategyKind,
    EntryBuildResult,
    WheelPhase,
    deduplicate_flags,
)
from src.analytics.backtest.pricing import evaluate_trade_step_on_bar, lookup_legs_on_bar
from src.analytics.strategies.builders import StrategyFilterError
from src.analytics.strategies.chain import PreparedRow
from src.analytics.strategies.engine import evaluate_strategy
from src.analytics.strategies.models import (
    EvaluatedLeg,
    StrategyEvaluationResponse,
    StrategyKind,
    StrategyLegInput,
)
from src.analytics.walls import compute_walls
from src.core.exceptions import BacktestValidationError
from src.storage.backtest_store import DailyChainBar
from src.storage.schema import OPTION_CHAIN_POLARS_SCHEMA, OptionRight


def _to_strategy_kind(kind: BacktestStrategyKind) -> StrategyKind:
    if kind == "COVERED_CALL" or kind == "WHEEL":
        return "CUSTOM"
    return kind


def _adjust_risk_bounds(
    ev: StrategyEvaluationResponse, entry_cash_mid_r: float
) -> tuple[float, float | None, bool]:
    delta_cash = entry_cash_mid_r - ev.pricing.mid_cash_total
    max_profit_dollars = round(max(0.0, ev.risk.max_profit + delta_cash), 2)
    if ev.risk.max_loss_unbounded:
        return max_profit_dollars, None, True
    return max_profit_dollars, round(max(0.0, ev.risk.max_loss - delta_cash), 2), False


def _fail_or_skip(
    msg: str, *, raise_on_error: bool, skip_reason: str
) -> tuple[None, list[str], str]:
    if raise_on_error:
        raise BacktestValidationError(msg)
    return None, [msg], skip_reason


def _empty_scope_failure(
    bar: DailyChainBar,
    config: BacktestConfig,
    *,
    skip_reason: str | None,
    raise_on_error: bool,
) -> tuple[None, list[str], str]:
    if skip_reason == "EMPTY_CHAIN":
        return _fail_or_skip(
            f"Skipped entry on {bar.market_date}: empty option chain.",
            raise_on_error=raise_on_error,
            skip_reason="EMPTY_CHAIN",
        )
    if skip_reason == "NO_EXPIRY_IN_DTE_WINDOW":
        return _fail_or_skip(
            f"Skipped entry on {bar.market_date}: no contracts in "
            f"[{config.target_dte_min}, {config.target_dte_max}] DTE.",
            raise_on_error=raise_on_error,
            skip_reason="NO_EXPIRY_IN_DTE_WINDOW",
        )
    return _fail_or_skip(
        f"Skipped entry on {bar.market_date}: selected expiry already reached settlement cutoff.",
        raise_on_error=raise_on_error,
        skip_reason="ALREADY_SETTLED",
    )


def _resolve_empty_scope_outcome(
    bar: DailyChainBar,
    config: BacktestConfig,
    *,
    raise_on_error: bool,
) -> tuple[None, list[str], str]:
    front_df = filter_df_for_dte_window(bar.df, config.target_dte_min, config.target_dte_max)
    reason = "NO_EXPIRY_IN_DTE_WINDOW" if front_df.height == 0 else "ALREADY_SETTLED"
    return _empty_scope_failure(bar, config, skip_reason=reason, raise_on_error=raise_on_error)


def _prepare_entry_scope(
    bar: DailyChainBar,
    config: BacktestConfig,
    *,
    is_diagonal: bool,
    raise_on_error: bool,
    fast_cache: FastBarCache | None,
    bar_idx: int | None,
) -> tuple[EntryScopeTuple | None, list[str], str | None]:
    if fast_cache is not None and bar_idx is not None:
        scope = fast_cache.get_entry_scope(
            bar_idx,
            dte_min=config.target_dte_min,
            dte_max=config.target_dte_max,
            risk_free_rate=config.risk_free_rate,
            walls_top_n=config.walls_top_n,
            is_diagonal=is_diagonal,
        )
        if scope is None:
            _, notes, skip_reason = _resolve_empty_scope_outcome(
                bar, config, raise_on_error=raise_on_error
            )
            return None, notes, skip_reason
        return scope, [], None

    scope_val, scope_skip = build_entry_scope_uncached(
        bar,
        dte_min=config.target_dte_min,
        dte_max=config.target_dte_max,
        risk_free_rate=config.risk_free_rate,
        walls_top_n=config.walls_top_n,
        is_diagonal=is_diagonal,
    )
    if scope_val is None:
        _, notes, resolved_reason = _empty_scope_failure(
            bar, config, skip_reason=scope_skip, raise_on_error=raise_on_error
        )
        return None, notes, resolved_reason
    return scope_val, [], None


def build_entry_candidate(
    bar: DailyChainBar,
    config: BacktestConfig,
    *,
    legs: Sequence[StrategyLegInput] | None = None,
    raise_on_error: bool = False,
    ctx: BarContext | None = None,
) -> tuple[EntryBuildResult | None, list[str]]:
    """Construct and validate a new trade candidate on `bar` using contract-filtered BSM."""
    entry, notes, _ = build_entry_candidate_outcome(
        bar, config, legs=legs, raise_on_error=raise_on_error, ctx=ctx
    )
    return entry, notes


def build_entry_candidate_outcome(
    bar: DailyChainBar,
    config: BacktestConfig,
    *,
    legs: Sequence[StrategyLegInput] | None = None,
    raise_on_error: bool = False,
    ctx: BarContext | None = None,
    wheel_phase: WheelPhase | None = None,
    stock_cost_basis: float | None = None,
    cycle_credits_per_share: float = 0.0,
    fast_cache: FastBarCache | None = None,
    bar_idx: int | None = None,
) -> tuple[EntryBuildResult | None, list[str], str | None]:
    """Construct and validate a new trade candidate, returning `(entry, notes, skip_reason)`."""
    if ctx is not None:
        bar_ctx = ctx
    elif fast_cache is not None and bar_idx is not None:
        bar_ctx = fast_cache.entries[bar_idx].ctx
    else:
        bar_ctx = extract_bar_context(bar)
    if bar_ctx.spot is None or bar_ctx.spot <= 0.0:
        return _fail_or_skip(
            f"Skipped entry on {bar.market_date}: invalid underlying spot price.",
            raise_on_error=raise_on_error,
            skip_reason="INVALID_SPOT",
        )

    is_wheel_or_cc = config.strategy_kind in ("COVERED_CALL", "WHEEL")
    right_is_call = is_wheel_or_cc and (
        config.strategy_kind == "COVERED_CALL" or wheel_phase == "CC"
    )
    eff_basis = (
        (stock_cost_basis if stock_cost_basis is not None else float(bar_ctx.spot))
        if right_is_call
        else None
    )
    if fast_cache is not None and bar_idx is not None and legs is None and not raise_on_error:
        cache_key = _entry_candidate_cache_key(
            bar.snapshot_id,
            config,
            is_wheel_or_cc=is_wheel_or_cc,
            right_is_call=right_is_call,
            eff_basis=eff_basis,
            cycle_credits_per_share=cycle_credits_per_share,
        )
        cached = fast_cache.entry_candidate_cache.get(cache_key)
        if cached is not None:
            cached_entry, cached_skip = cached
            if cached_entry is not None:
                return cached_entry, [], None
            return (
                None,
                [f"Skipped entry on {bar.market_date}: {cached_skip or 'ENTRY_SKIPPED'}."],
                cached_skip,
            )
        entry_res, entry_notes, skip_reason = _build_entry_candidate_uncached(
            bar,
            bar_ctx,
            config,
            legs=legs,
            raise_on_error=raise_on_error,
            is_wheel_or_cc=is_wheel_or_cc,
            right_is_call=right_is_call,
            eff_basis=eff_basis,
            cycle_credits_per_share=cycle_credits_per_share,
            fast_cache=fast_cache,
            bar_idx=bar_idx,
        )
        fast_cache.entry_candidate_cache[cache_key] = (entry_res, skip_reason)
        return entry_res, entry_notes, skip_reason

    return _build_entry_candidate_uncached(
        bar,
        bar_ctx,
        config,
        legs=legs,
        raise_on_error=raise_on_error,
        is_wheel_or_cc=is_wheel_or_cc,
        right_is_call=right_is_call,
        eff_basis=eff_basis,
        cycle_credits_per_share=cycle_credits_per_share,
        fast_cache=fast_cache,
        bar_idx=bar_idx,
    )


def _entry_candidate_cache_key(
    snapshot_id: str,
    config: BacktestConfig,
    *,
    is_wheel_or_cc: bool,
    right_is_call: bool,
    eff_basis: float | None,
    cycle_credits_per_share: float,
) -> tuple[object, ...]:
    eff_phase: WheelPhase | None = ("CC" if right_is_call else "CSP") if is_wheel_or_cc else None
    return (
        snapshot_id,
        config.strategy_kind,
        config.target_dte_min,
        config.target_dte_max,
        config.qty,
        config.price_basis,
        config.close_price_mode,
        config.risk_free_rate,
        config.walls_top_n,
        config.min_entry_credit_dollars,
        config.min_entry_ror_pct,
        config.strike_selection_mode,
        config.target_delta,
        config.cc_strike_floor,
        eff_phase,
        float(eff_basis) if (right_is_call and eff_basis is not None) else None,
        round(float(cycle_credits_per_share), 4) if right_is_call else None,
    )


def _evaluate_explicit_legs_for_entry(
    bar: DailyChainBar,
    bar_ctx: BarContext,
    config: BacktestConfig,
    legs: Sequence[StrategyLegInput],
    *,
    raise_on_error: bool,
    fast_cache: FastBarCache | None,
    bar_idx: int | None,
) -> tuple[StrategyEvaluationResponse | None, list[str], str | None]:
    if not legs:
        raise BacktestValidationError("At least one option leg is required.")
    if any(is_leg_settled(leg.expiry, bar.ts_utc) for leg in legs):
        _, notes, skip_code = _fail_or_skip(
            f"Cannot enter trade on {bar.market_date}: one or more legs are already expired.",
            raise_on_error=raise_on_error,
            skip_reason="ALREADY_SETTLED",
        )
        return None, notes, skip_code
    if fast_cache is not None and bar_idx is not None:
        matched_raw, _ = fast_cache.lookup_legs_fast(
            bar_idx,
            legs,
            price_basis=config.price_basis,
            close_price_mode=config.close_price_mode,
            risk_free_rate=config.risk_free_rate,
        )
    else:
        matched_raw, _ = lookup_legs_on_bar(
            bar,
            legs,
            price_basis=config.price_basis,
            close_price_mode=config.close_price_mode,
            risk_free_rate=config.risk_free_rate,
        )
    if len(matched_raw) < len(legs):
        missing_desc = ", ".join(
            f"{leg.expiry} {leg.strike:g}{leg.right}"
            for i, leg in enumerate(legs)
            if i not in matched_raw
        )
        _, notes, skip_code = _fail_or_skip(
            f"Contract(s) not found on {bar.market_date}: {missing_desc}",
            raise_on_error=raise_on_error,
            skip_reason="MISSING_CONTRACT",
        )
        return None, notes, skip_code
    leg_rows = [dict(matched_raw[i][0]) for i in range(len(legs))]
    for row in leg_rows:
        row["underlying_price"] = bar_ctx.spot
    leg_df = pl.DataFrame(leg_rows, schema=OPTION_CHAIN_POLARS_SCHEMA)
    walls = compute_walls(bar.df, top_n=config.walls_top_n) if bar.df.height > 0 else None
    ev_strategy_kind = _to_strategy_kind(config.strategy_kind)
    try:
        ev = evaluate_strategy(
            leg_df,
            strategy_kind=ev_strategy_kind,
            legs=list(legs),
            qty_multiplier=config.qty,
            risk_free_rate=config.risk_free_rate,
            walls_report=walls,
            include_curves=False,
            include_pop=False,
        )
    except ValueError as exc:
        _, notes, skip_code = _fail_or_skip(
            f"Strategy evaluation failed on {bar.market_date}: {exc}",
            raise_on_error=raise_on_error,
            skip_reason="STRATEGY_BUILD_ERROR",
        )
        return None, notes, skip_code
    return ev, [], None


def _evaluate_preset_for_entry(
    bar: DailyChainBar,
    config: BacktestConfig,
    *,
    eff_min_credit: float | None,
    eff_min_ror: float | None,
    raise_on_error: bool,
    fast_cache: FastBarCache | None,
    bar_idx: int | None,
) -> tuple[StrategyEvaluationResponse | None, list[str], str | None]:
    if config.strategy_kind == "CUSTOM":
        raise BacktestValidationError("CUSTOM strategy requires explicit legs.")
    if bar.df.height == 0:
        _, notes, skip_code = _fail_or_skip(
            f"Skipped entry on {bar.market_date}: empty option chain.",
            raise_on_error=raise_on_error,
            skip_reason="EMPTY_CHAIN",
        )
        return None, notes, skip_code
    is_diagonal = config.strategy_kind == "DIAGONAL_SPREAD"
    scope, scope_notes, scope_skip = _prepare_entry_scope(
        bar,
        config,
        is_diagonal=is_diagonal,
        raise_on_error=raise_on_error,
        fast_cache=fast_cache,
        bar_idx=bar_idx,
    )
    if scope is None:
        return None, scope_notes, scope_skip
    front_expiry, enriched_df, walls, underlying, spot, prepared = scope
    prepared_chain: tuple[str, float, list[PreparedRow]] | None = (
        (underlying, spot, prepared)
        if (fast_cache is not None and bar_idx is not None and spot > 0.0)
        else None
    )
    ev_strategy_kind = _to_strategy_kind(config.strategy_kind)
    try:
        ev = evaluate_strategy(
            enriched_df,
            strategy_kind=ev_strategy_kind,
            target_expiry=front_expiry,
            qty_multiplier=config.qty,
            risk_free_rate=config.risk_free_rate,
            walls_report=walls,
            min_net_credit_dollars=eff_min_credit,
            min_ror_pct=eff_min_ror,
            entry_price_basis=config.price_basis,
            include_curves=False,
            include_pop=False,
            prepared_chain=prepared_chain,
        )
    except StrategyFilterError as exc:
        _, notes, skip_code = _fail_or_skip(
            f"Skipped entry on {bar.market_date}: {exc}",
            raise_on_error=raise_on_error,
            skip_reason=exc.skip_reason,
        )
        return None, notes, skip_code
    except ValueError as exc:
        reason = (
            "INSUFFICIENT_WINGS"
            if "Insufficient wing strikes" in str(exc)
            else "STRATEGY_BUILD_ERROR"
        )
        _, notes, skip_code = _fail_or_skip(
            f"Skipped entry on {bar.market_date}: {exc}",
            raise_on_error=raise_on_error,
            skip_reason=reason,
        )
        return None, notes, skip_code
    return ev, [], None


def _price_entry_legs(
    bar: DailyChainBar,
    ev: StrategyEvaluationResponse,
    config: BacktestConfig,
    *,
    raise_on_error: bool,
    fast_cache: FastBarCache | None,
    bar_idx: int | None,
) -> tuple[tuple[float, float, list[EvaluatedLeg], list[str]] | None, list[str], str | None]:
    if fast_cache is not None and bar_idx is not None:
        entry_rows, _ = fast_cache.lookup_legs_fast(
            bar_idx,
            ev.legs,
            price_basis=config.price_basis,
            close_price_mode=config.close_price_mode,
            risk_free_rate=config.risk_free_rate,
            need_greeks=False,
        )
    else:
        entry_rows, _ = lookup_legs_on_bar(
            bar,
            ev.legs,
            price_basis=config.price_basis,
            close_price_mode=config.close_price_mode,
            risk_free_rate=config.risk_free_rate,
        )
    entry_cash_mid = 0.0
    entry_cash_nat = 0.0
    updated_legs: list[EvaluatedLeg] = []
    entry_flags: list[str] = []

    for idx, leg in enumerate(ev.legs):
        found_entry = entry_rows.get(idx)
        if found_entry is None:
            _, notes, skip_code = _fail_or_skip(
                f"Skipped entry on {bar.market_date}: missing leg "
                f"{leg.expiry} {leg.strike:g}{leg.right}.",
                raise_on_error=raise_on_error,
                skip_reason="MISSING_CONTRACT",
            )
            return None, notes, skip_code
        raw_row, _ = found_entry
        res = resolve_row_prices(
            raw_row,
            side=leg.side,
            price_basis=config.price_basis,
            close_price_mode=config.close_price_mode,
        )
        if res.price_used is None or res.no_last_print:
            reason_flag = FLAG_NO_LAST_PRINT if res.no_last_print else FLAG_MISSING_PRICE
            _, notes, skip_code = _fail_or_skip(
                f"Skipped entry on {bar.market_date}: unusable price ({reason_flag}) for "
                f"{leg.expiry} {leg.strike:g}{leg.right}.",
                raise_on_error=raise_on_error,
                skip_reason="UNUSABLE_ENTRY_PRICE",
            )
            return None, notes, skip_code
        cash_sign = -1.0 if leg.side == "BUY" else 1.0
        entry_cash_mid += cash_sign * float(leg.qty) * 100.0 * res.price_used
        nat_open = res.natural_open_price if res.natural_open_price is not None else res.price_used
        entry_cash_nat += cash_sign * float(leg.qty) * 100.0 * nat_open
        if res.used_fallback:
            entry_flags.append("LEG_FALLBACK_PRICE")
        updated_legs.append(
            leg.model_copy(
                update={
                    "mid": round(res.price_used, 4),
                    "natural_fill": round(nat_open, 4),
                }
            )
        )
    return (entry_cash_mid, entry_cash_nat, updated_legs, entry_flags), [], None


def _build_entry_candidate_uncached(
    bar: DailyChainBar,
    bar_ctx: BarContext,
    config: BacktestConfig,
    *,
    legs: Sequence[StrategyLegInput] | None,
    raise_on_error: bool,
    is_wheel_or_cc: bool,
    right_is_call: bool,
    eff_basis: float | None,
    cycle_credits_per_share: float,
    fast_cache: FastBarCache | None,
    bar_idx: int | None,
) -> tuple[EntryBuildResult | None, list[str], str | None]:
    if legs is None and is_wheel_or_cc:
        from src.analytics.backtest.short_selection import (
            resolve_min_call_strike,
            select_short_option_candidate,
        )

        right: OptionRight = "C" if right_is_call else "P"
        if right_is_call and eff_basis is None:
            raise BacktestValidationError("Covered Call / Wheel CC leg requires stock_cost_basis.")
        min_call_strike = (
            resolve_min_call_strike(config, eff_basis, cycle_credits_per_share)
            if (right == "C" and eff_basis is not None)
            else None
        )
        cc_min_credit = (
            config.min_entry_credit_dollars
            if (
                config.min_entry_credit_dollars is not None
                and config.min_entry_credit_dollars > 0.0
            )
            else None
        )
        return select_short_option_candidate(
            bar,
            bar_ctx,
            config,
            right=right,
            stock_cost_basis=eff_basis if right == "C" else None,
            min_call_strike=min_call_strike,
            eff_min_credit=cc_min_credit,
            raise_on_error=raise_on_error,
            fast_cache=fast_cache,
            bar_idx=bar_idx,
        )

    apply_bps_filters = legs is None and config.strategy_kind == "BULL_PUT_SPREAD"
    eff_min_credit = (
        config.min_entry_credit_dollars
        if (
            apply_bps_filters
            and config.min_entry_credit_dollars is not None
            and config.min_entry_credit_dollars > 0.0
        )
        else None
    )
    eff_min_ror = (
        config.min_entry_ror_pct
        if (
            apply_bps_filters
            and config.min_entry_ror_pct is not None
            and config.min_entry_ror_pct > 0.0
        )
        else None
    )

    if legs is not None:
        ev, ev_notes, ev_skip = _evaluate_explicit_legs_for_entry(
            bar,
            bar_ctx,
            config,
            legs,
            raise_on_error=raise_on_error,
            fast_cache=fast_cache,
            bar_idx=bar_idx,
        )
    else:
        ev, ev_notes, ev_skip = _evaluate_preset_for_entry(
            bar,
            config,
            eff_min_credit=eff_min_credit,
            eff_min_ror=eff_min_ror,
            raise_on_error=raise_on_error,
            fast_cache=fast_cache,
            bar_idx=bar_idx,
        )
    if ev is None:
        return None, ev_notes, ev_skip

    if any(is_leg_settled(leg.expiry, bar.ts_utc) for leg in ev.legs):
        return _fail_or_skip(
            f"Skipped entry on {bar.market_date}: "
            "selected expiry already reached settlement cutoff.",
            raise_on_error=raise_on_error,
            skip_reason="ALREADY_SETTLED",
        )

    priced, price_notes, price_skip = _price_entry_legs(
        bar,
        ev,
        config,
        raise_on_error=raise_on_error,
        fast_cache=fast_cache,
        bar_idx=bar_idx,
    )
    if priced is None:
        return None, price_notes, price_skip
    entry_cash_mid, entry_cash_nat, updated_legs, entry_flags = priced

    entry_cash_mid_r = round(entry_cash_mid, 2)
    entry_cash_nat_r = round(entry_cash_nat, 2)
    entry_basis = round(abs(entry_cash_mid_r), 2)
    max_profit_dollars, max_loss_dollars, _ = _adjust_risk_bounds(ev, entry_cash_mid_r)

    if apply_bps_filters and (eff_min_credit is not None or eff_min_ror is not None):
        per_spread_credit = round(entry_cash_mid_r / float(config.qty), 2)
        if per_spread_credit <= 0.0:
            return _fail_or_skip(
                f"Skipped entry on {bar.market_date}: non-positive spread credit "
                f"${per_spread_credit:.2f}.",
                raise_on_error=raise_on_error,
                skip_reason="NON_POSITIVE_CREDIT",
            )
        per_spread_loss = (
            round(max_loss_dollars / float(config.qty), 2) if max_loss_dollars is not None else None
        )
        if per_spread_loss is None or per_spread_loss <= 0.0:
            return _fail_or_skip(
                f"Skipped entry on {bar.market_date}: non-positive spread max loss.",
                raise_on_error=raise_on_error,
                skip_reason="NON_POSITIVE_MAX_LOSS",
            )
        ror_pct = (per_spread_credit / per_spread_loss) * 100.0
        bad_credit = eff_min_credit is not None and per_spread_credit < eff_min_credit - 1e-9
        bad_ror = eff_min_ror is not None and ror_pct < eff_min_ror - 1e-9
        if bad_credit or bad_ror:
            skip_code = (
                "BELOW_MIN_CREDIT_AND_ROR"
                if (bad_credit and bad_ror)
                else ("BELOW_MIN_CREDIT" if bad_credit else "BELOW_MIN_ROR")
            )
            return _fail_or_skip(
                f"Skipped entry on {bar.market_date}: credit=${per_spread_credit:.2f}, "
                f"RoR={ror_pct:.1f}% below entry filter thresholds.",
                raise_on_error=raise_on_error,
                skip_reason=skip_code,
            )

    initial_step = evaluate_trade_step_on_bar(
        bar,
        updated_legs,
        config,
        ctx=bar_ctx,
        fast_cache=fast_cache,
        bar_idx=bar_idx,
    )
    all_flags = deduplicate_flags([*entry_flags, *initial_step.flags])
    return (
        EntryBuildResult(
            legs=updated_legs,
            entry_cash_mid_dollars=entry_cash_mid_r,
            entry_cash_natural_dollars=entry_cash_nat_r,
            entry_basis_dollars=entry_basis,
            max_profit_dollars=max_profit_dollars,
            max_loss_dollars=max_loss_dollars,
            max_loss_unbounded=ev.risk.max_loss_unbounded,
            initial_step=initial_step,
            selection_notes=deduplicate_flags(ev.rationale),
            flags=all_flags,
        ),
        [],
        None,
    )
