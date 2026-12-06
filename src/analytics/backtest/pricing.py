"""Contract-filtered BSM enrichment, price basis resolution, tracked fallback, and settlement."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

import polars as pl

from src.analytics.backtest._quote_ops import (
    STRIKE_TOL as STRIKE_TOL,
)
from src.analytics.backtest._quote_ops import (
    enrich_filtered_greeks as enrich_filtered_greeks,
)
from src.analytics.backtest._quote_ops import (
    filter_df_for_dte_window as filter_df_for_dte_window,
)
from src.analytics.backtest._quote_ops import (
    filter_df_for_legs as filter_df_for_legs,
)
from src.analytics.backtest._quote_ops import (
    resolve_row_prices as resolve_row_prices,
)
from src.analytics.backtest._quote_ops import (
    row_usable as row_usable,
)
from src.analytics.backtest.context import (
    BarContext,
    extract_bar_context,
    is_leg_settled,
)
from src.analytics.backtest.fast_cache import FastBarCache
from src.analytics.backtest.models import (
    FLAG_FROZEN_MARKET_DATA,
    FLAG_LATE_EXPIRY_SETTLEMENT,
    FLAG_LEG_FALLBACK_PRICE,
    FLAG_MISSING_CONTRACT,
    FLAG_MISSING_PRICE,
    FLAG_NO_LAST_PRINT,
    FLAG_NO_USABLE_DAILY_SNAPSHOT,
    FLAG_TRACKED_LEG_USED,
    FLAG_UNRESOLVED_EXPIRY_LEG,
    FLAG_UNRESOLVED_EXPIRY_SPOT,
    BacktestConfig,
    BacktestLegMark,
    ClosePriceMode,
    LegMarkStatus,
    LegQuoteSource,
    PriceBasis,
    StepStatus,
    deduplicate_flags,
)
from src.analytics.backtest.models import (
    EvaluatedStepData as EvaluatedStepData,
)
from src.analytics.backtest.models import (
    ResolvedLegQuote as ResolvedLegQuote,
)
from src.analytics.strategies.models import EvaluatedLeg, StrategyLegInput
from src.core.calendar import et_date
from src.core.time_utils import opt_float
from src.storage.backtest_store import DailyChainBar
from src.storage.quality import USABLE_SPOT_SOURCES
from src.storage.schema import OptionRight

_row_usable = row_usable


def _match_row(
    df: pl.DataFrame, expiry: str, strike: float, right: OptionRight
) -> dict[str, object] | None:
    if df.height == 0:
        return None
    sub = df.filter(
        (pl.col("expiry") == expiry)
        & (pl.col("right") == right)
        & ((pl.col("strike") - strike).abs() < STRIKE_TOL)
    )
    if sub.height == 0:
        return None
    if sub.height > 1 and "snapshot_ts_utc" in sub.columns:
        return dict(sub.sort(["snapshot_ts_utc", "snapshot_id"]).row(-1, named=True))
    return dict(sub.row(0, named=True))


def lookup_legs_on_bar(
    bar: DailyChainBar,
    legs: Sequence[StrategyLegInput | EvaluatedLeg],
    *,
    price_basis: PriceBasis,
    close_price_mode: ClosePriceMode,
    risk_free_rate: float,
) -> tuple[dict[int, tuple[dict[str, object], LegQuoteSource]], list[str]]:
    """Lookup target legs in `bar.df` then `bar.tracked_df` with contract-filtered BSM."""
    chain_sub = enrich_filtered_greeks(
        filter_df_for_legs(bar.df, legs), risk_free_rate=risk_free_rate
    )
    found: dict[int, tuple[dict[str, object], LegQuoteSource]] = {}
    missing: list[int] = []
    for idx, leg in enumerate(legs):
        row = _match_row(chain_sub, leg.expiry, float(leg.strike), leg.right)
        if row is None:
            missing.append(idx)
            continue
        found[idx] = (row, "CHAIN")
        res = resolve_row_prices(
            row, side=leg.side, price_basis=price_basis, close_price_mode=close_price_mode
        )
        if not _row_usable(res, close_price_mode):
            missing.append(idx)

    tracked_sids: list[str] = []
    if missing and bar.tracked_df is not None and bar.tracked_df.height > 0:
        tracked_sub = enrich_filtered_greeks(
            filter_df_for_legs(bar.tracked_df, [legs[i] for i in missing]),
            risk_free_rate=risk_free_rate,
        )
        for idx in missing:
            leg = legs[idx]
            t_row = _match_row(tracked_sub, leg.expiry, float(leg.strike), leg.right)
            if t_row is None:
                continue
            t_res = resolve_row_prices(
                t_row, side=leg.side, price_basis=price_basis, close_price_mode=close_price_mode
            )
            if idx not in found or _row_usable(t_res, close_price_mode):
                found[idx] = (t_row, "TRACKED")
                sid = t_row.get("snapshot_id")
                if isinstance(sid, str) and sid:
                    tracked_sids.append(sid)
    return found, deduplicate_flags(tracked_sids)


def _mk_leg(leg: StrategyLegInput | EvaluatedLeg, **kwargs: Any) -> BacktestLegMark:
    return BacktestLegMark(
        side=leg.side, right=leg.right, expiry=leg.expiry, strike=leg.strike, qty=leg.qty, **kwargs
    )


def _settled_leg_mark(
    leg: StrategyLegInput | EvaluatedLeg,
    bar_ctx: BarContext,
    bar_et: date,
    flags: list[str],
    *,
    collect_leg_marks: bool = True,
) -> tuple[BacktestLegMark | None, float | None, bool]:
    if bar_et > date.fromisoformat(leg.expiry):
        flags.append(FLAG_LATE_EXPIRY_SETTLEMENT)
    spot = bar_ctx.spot
    if spot is None or spot <= 0.0 or bar_ctx.spot_source not in USABLE_SPOT_SOURCES:
        flags.append(FLAG_UNRESOLVED_EXPIRY_SPOT)
        mark = (
            _mk_leg(leg, price_source="NO_PRICE", quote_source="SETTLEMENT", status="UNRESOLVED")
            if collect_leg_marks
            else None
        )
        return mark, None, True
    intr = max(0.0, spot - leg.strike) if leg.right == "C" else max(0.0, leg.strike - spot)
    px = round(intr, 6)
    mark = (
        _mk_leg(
            leg,
            price_used=px,
            natural_price=px,
            price_source="INTRINSIC",
            quote_source="SETTLEMENT",
            status="SETTLED",
        )
        if collect_leg_marks
        else None
    )
    return mark, px, False


def _market_leg_mark(
    leg: StrategyLegInput | EvaluatedLeg,
    entry: tuple[dict[str, object], LegQuoteSource] | None,
    config: BacktestConfig,
    any_settled: bool,
    flags: list[str],
    *,
    collect_leg_marks: bool = True,
) -> tuple[BacktestLegMark | None, float | None, float | None, float | None, bool, bool]:
    mark: BacktestLegMark | None = None
    if entry is None:
        flags.append(FLAG_MISSING_CONTRACT)
        if any_settled:
            flags.append(FLAG_UNRESOLVED_EXPIRY_LEG)
        if collect_leg_marks:
            mark = _mk_leg(
                leg, price_source="NO_PRICE", quote_source="NONE", status="MISSING_CONTRACT"
            )
        return mark, None, None, None, any_settled, False

    raw, q_src = entry
    used_tracked = q_src == "TRACKED"
    if used_tracked:
        flags.append(FLAG_TRACKED_LEG_USED)
    res = resolve_row_prices(
        raw, side=leg.side, price_basis=config.price_basis, close_price_mode=config.close_price_mode
    )
    if res.no_last_print:
        flags.append(FLAG_NO_LAST_PRINT)
    if res.used_fallback or res.natural_close_fallback:
        flags.append(FLAG_LEG_FALLBACK_PRICE)

    active_px = res.price_used if config.close_price_mode == "MID" else res.natural_close_price
    blocked = False
    if active_px is None:
        flags.append(FLAG_MISSING_PRICE)
        if any_settled:
            blocked = True
            flags.append(FLAG_UNRESOLVED_EXPIRY_LEG)
        leg_status: LegMarkStatus = "MISSING_PRICE"
    else:
        leg_status = "FALLBACK_PRICE" if (res.used_fallback or res.natural_close_fallback) else "OK"

    if collect_leg_marks:
        nat = round(res.natural_close_price, 4) if res.natural_close_price is not None else None
        mark = _mk_leg(
            leg,
            price_used=round(res.price_used, 4) if res.price_used is not None else None,
            natural_price=nat,
            price_source=res.price_source,
            quote_source=q_src,
            status=leg_status,
            iv=opt_float(raw.get("iv")),
            delta=opt_float(raw.get("delta")),
            gamma=opt_float(raw.get("gamma")),
            theta=opt_float(raw.get("theta")),
            vega=opt_float(raw.get("vega")),
        )
    return mark, res.price_used, res.natural_close_price, active_px, blocked, used_tracked


def _acc(total: float, ok: bool, mult: float, px: float | None) -> tuple[float, bool]:
    return (total + mult * px, ok) if px is not None else (total, False)


def evaluate_trade_step_on_bar(
    bar: DailyChainBar,
    legs: Sequence[StrategyLegInput | EvaluatedLeg],
    config: BacktestConfig,
    *,
    ctx: BarContext | None = None,
    fast_cache: FastBarCache | None = None,
    bar_idx: int | None = None,
    need_greeks: bool = True,
    collect_leg_marks: bool = True,
) -> EvaluatedStepData:
    """Mark every leg of an open trade on `bar` (settling expired legs when cutoff reached)."""
    if fast_cache is not None and bar_idx is not None:
        entry = fast_cache.entries[bar_idx]
        bar_ctx = ctx if ctx is not None else entry.ctx
        bar_et = entry.bar_et
    else:
        bar_ctx = ctx if ctx is not None else extract_bar_context(bar)
        bar_et = et_date(bar.ts_utc)
    settled_flags = [is_leg_settled(leg.expiry, bar.ts_utc) for leg in legs]
    any_settled, all_settled = any(settled_flags), all(settled_flags)

    unsettled = [leg for leg, is_set in zip(legs, settled_flags, strict=True) if not is_set]
    if unsettled:
        if fast_cache is not None and bar_idx is not None:
            matched_map, matched_tracked_sids = fast_cache.lookup_legs_fast(
                bar_idx,
                unsettled,
                price_basis=config.price_basis,
                close_price_mode=config.close_price_mode,
                risk_free_rate=config.risk_free_rate,
                need_greeks=need_greeks,
            )
        else:
            matched_map, matched_tracked_sids = lookup_legs_on_bar(
                bar,
                unsettled,
                price_basis=config.price_basis,
                close_price_mode=config.close_price_mode,
                risk_free_rate=config.risk_free_rate,
            )
    else:
        matched_map, matched_tracked_sids = {}, []
    unsettled_pos = {
        idx: pos for pos, idx in enumerate(i for i, s in enumerate(settled_flags) if not s)
    }

    flags: list[str] = list(bar_ctx.flags)
    leg_marks: list[BacktestLegMark] = []
    mark_val = nat_val = active_val = 0.0
    mark_ok = nat_ok = active_ok = True
    settlement_blocked = used_tracked = False
    unexpired_close_contracts = 0

    for idx, leg in enumerate(legs):
        mult = (1.0 if leg.side == "BUY" else -1.0) * float(leg.qty) * 100.0
        if settled_flags[idx]:
            l_mark, intr, blocked = _settled_leg_mark(
                leg, bar_ctx, bar_et, flags, collect_leg_marks=collect_leg_marks
            )
            if l_mark is not None:
                leg_marks.append(l_mark)
            if blocked or intr is None:
                mark_ok = nat_ok = active_ok = False
                settlement_blocked = True
            else:
                mark_val, nat_val, active_val = (
                    mark_val + mult * intr,
                    nat_val + mult * intr,
                    active_val + mult * intr,
                )
            continue
        unexpired_close_contracts += leg.qty
        l_mark, px_u, px_n, px_a, blk, trk = _market_leg_mark(
            leg,
            matched_map.get(unsettled_pos[idx]),
            config,
            any_settled,
            flags,
            collect_leg_marks=collect_leg_marks,
        )
        if l_mark is not None:
            leg_marks.append(l_mark)
        settlement_blocked, used_tracked = settlement_blocked or blk, used_tracked or trk
        mark_val, mark_ok = _acc(mark_val, mark_ok, mult, px_u)
        nat_val, nat_ok = _acc(nat_val, nat_ok, mult, px_n)
        active_val, active_ok = _acc(active_val, active_ok, mult, px_a)

    deduped = deduplicate_flags(flags)
    dte_min_leg = min(max(0, (date.fromisoformat(leg.expiry) - bar_et).days) for leg in legs)
    tracked_ids = (matched_tracked_sids or list(bar.tracked_snapshot_ids)) if used_tracked else []

    if not active_ok or settlement_blocked:
        step_status: StepStatus = "INCOMPLETE"
    elif all_settled and bar_ctx.spot_source in USABLE_SPOT_SOURCES:
        bad = {FLAG_LATE_EXPIRY_SETTLEMENT, FLAG_FROZEN_MARKET_DATA, FLAG_NO_USABLE_DAILY_SNAPSHOT}
        step_status = "UNRELIABLE" if any(f in bad for f in deduped) else "OK"
    elif (
        not bar_ctx.bar_reliable
        or FLAG_LEG_FALLBACK_PRICE in deduped
        or FLAG_NO_LAST_PRINT in deduped
    ):
        step_status = "UNRELIABLE"
    else:
        step_status = "OK"

    return EvaluatedStepData(
        legs=leg_marks,
        dte_min_leg=dte_min_leg,
        mark_value_dollars=round(mark_val, 2) if mark_ok else None,
        natural_close_value_dollars=round(nat_val, 2) if nat_ok else None,
        active_close_value_dollars=round(active_val, 2) if active_ok else None,
        all_legs_settled=all_settled,
        any_leg_settled=any_settled,
        settlement_blocked=settlement_blocked,
        unexpired_close_contracts=unexpired_close_contracts,
        flags=deduped,
        tracked_snapshot_ids=tracked_ids,
        status=step_status,
    )
