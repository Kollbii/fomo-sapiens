"""Pure chain-filtering, NaN-aware BSM enrichment, quote pricing, and entry-scope helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final

import polars as pl

from src.analytics.backtest.context import clean_positive_price, is_leg_settled
from src.analytics.backtest.models import (
    ClosePriceMode,
    LegPriceSource,
    PriceBasis,
    ResolvedLegQuote,
)
from src.analytics.bsm_fallback import BSMFallbackEngine
from src.analytics.strategies.chain import PreparedRow, prepare_rows
from src.analytics.strategies.models import EvaluatedLeg, LegSide, StrategyLegInput
from src.analytics.walls import ChainWallsReport, compute_walls
from src.storage.backtest_store import DailyChainBar
from src.storage.schema import COLUMNS, OPTION_CHAIN_POLARS_SCHEMA

STRIKE_TOL: Final = 1e-4
TARGET_DTE_CENTER: Final = 38

EntryScopeTuple = tuple[str, pl.DataFrame, ChainWallsReport, str, float, list[PreparedRow]]


def filter_df_for_dte_window(df: pl.DataFrame, dte_min: int, dte_max: int) -> pl.DataFrame:
    """Filter chain DataFrame to `[dte_min, dte_max]` inclusive before any BSM or wall work."""
    return df if df.height == 0 else df.filter(pl.col("dte").is_between(dte_min, dte_max))


def filter_df_for_legs(
    df: pl.DataFrame, legs: Sequence[StrategyLegInput | EvaluatedLeg]
) -> pl.DataFrame:
    """Filter chain/tracked DataFrame strictly down to target `(expiry, strike, right)` legs."""
    if df.height == 0 or not legs:
        return df.head(0)
    expr: pl.Expr | None = None
    for leg in legs:
        cond = (
            (pl.col("expiry") == leg.expiry)
            & (pl.col("right") == leg.right)
            & ((pl.col("strike") - float(leg.strike)).abs() < STRIKE_TOL)
        )
        expr = cond if expr is None else (expr | cond)
    if expr is None:
        return df.head(0)
    return df.filter(expr)


def enrich_filtered_greeks(df: pl.DataFrame, *, risk_free_rate: float) -> pl.DataFrame:
    """Run BSM fallback ONLY on filtered rows whose IV or Greeks are missing or NaN."""
    if df.height == 0:
        return df
    valid_mask = (
        pl.col("greeks_source").is_not_null()
        & (pl.col("greeks_source") != "NONE")
        & pl.all_horizontal(
            *(
                pl.col(col).is_not_null() & pl.col(col).is_not_nan()
                for col in ("iv", "delta", "gamma", "theta", "vega")
            )
        )
    )
    need_df = df.filter(~valid_mask)
    if need_df.height == 0:
        return df
    mid_expr = (pl.col("bid") + pl.col("ask")) / 2.0
    derived_mark = (
        pl.when(
            pl.col("bid").is_not_null()
            & pl.col("ask").is_not_null()
            & (pl.col("bid") > 0.0)
            & (pl.col("ask") >= pl.col("bid"))
        )
        .then(mid_expr)
        .when(pl.col("last").is_not_null() & (pl.col("last") > 0.0))
        .then(pl.col("last"))
        .when(pl.col("close").is_not_null() & (pl.col("close") > 0.0))
        .then(pl.col("close"))
        .otherwise(pl.lit(None, dtype=pl.Float64))
    )
    prepared = need_df.with_columns(
        pl.coalesce([pl.col("mark_price"), derived_mark]).alias("mark_price")
    )
    enriched = BSMFallbackEngine.enrich_missing_greeks(prepared, risk_free_rate=risk_free_rate)
    ok_df = df.filter(valid_mask)
    if ok_df.height == 0:
        return enriched
    return pl.concat(
        [ok_df.select(COLUMNS).cast(OPTION_CHAIN_POLARS_SCHEMA), enriched], how="vertical"
    )


def resolve_row_prices(
    raw: Mapping[str, object],
    *,
    side: LegSide,
    price_basis: PriceBasis,
    close_price_mode: ClosePriceMode,
) -> ResolvedLegQuote:
    """Resolve leg mark price, natural close/open fills, and fallback status under `price_basis`."""
    bid, ask = clean_positive_price(raw.get("bid")), clean_positive_price(raw.get("ask"))
    last, close = clean_positive_price(raw.get("last")), clean_positive_price(raw.get("close"))

    price_used: float | None = None
    price_source: LegPriceSource = "NO_PRICE"
    used_fallback, no_last_print = False, False

    if price_basis == "AUTO_MID_LAST_CLOSE":
        if bid is not None and ask is not None and ask >= bid:
            price_used, price_source = (bid + ask) / 2.0, "MID"
        elif last is not None:
            price_used, price_source, used_fallback = last, "LAST", True
        elif close is not None:
            price_used, price_source, used_fallback = close, "CLOSE", True
    elif last is not None:
        price_used, price_source = last, "LAST"
    elif close is not None:
        price_used, price_source, used_fallback = close, "CLOSE", True
    else:
        no_last_print = True

    nat_close_px = ask if side == "SELL" else bid
    nat_open_px = bid if side == "SELL" else ask
    natural_close = nat_close_px if nat_close_px is not None else price_used
    nat_fb = (
        nat_close_px is None and close_price_mode == "NATURAL_SPREAD" and price_used is not None
    )
    natural_open = nat_open_px if nat_open_px is not None else price_used
    return ResolvedLegQuote(
        price_used, natural_close, natural_open, price_source, used_fallback, nat_fb, no_last_print
    )


def row_usable(res: ResolvedLegQuote, close_price_mode: ClosePriceMode) -> bool:
    """Return True when a resolved leg quote has an active price and is not missing last-print."""
    active = res.price_used if close_price_mode == "MID" else res.natural_close_price
    return active is not None and not res.no_last_print


def pick_front_expiry(df: pl.DataFrame, *, target_dte_min: int, target_dte_max: int) -> str:
    """Pick the front expiration closest to `TARGET_DTE_CENTER` (or window midpoint)."""
    target_center = (
        float(TARGET_DTE_CENTER)
        if target_dte_min <= TARGET_DTE_CENTER <= target_dte_max
        else 0.5 * float(target_dte_min + target_dte_max)
    )
    exp_rows = df.select(["expiry", "dte"]).unique(subset=["expiry"]).iter_rows(named=True)
    best = min(
        exp_rows,
        key=lambda r: (abs(float(r["dte"]) - target_center), int(r["dte"]), str(r["expiry"])),
    )
    return str(best["expiry"])


def build_entry_scope_uncached(
    bar: DailyChainBar,
    *,
    dte_min: int,
    dte_max: int,
    risk_free_rate: float,
    walls_top_n: int,
    is_diagonal: bool,
) -> tuple[EntryScopeTuple | None, str | None]:
    """Filter `bar.df`, enrich Greeks, compute walls, and prepare rows for entry selection."""
    if bar.df.height == 0:
        return None, "EMPTY_CHAIN"

    front_df = filter_df_for_dte_window(bar.df, dte_min, dte_max)
    if front_df.height == 0:
        return None, "NO_EXPIRY_IN_DTE_WINDOW"

    unsettled_front = [
        str(exp)
        for exp in front_df["expiry"].unique().to_list()
        if not is_leg_settled(str(exp), bar.ts_utc)
    ]
    if not unsettled_front:
        return None, "ALREADY_SETTLED"

    front_df = front_df.filter(pl.col("expiry").is_in(unsettled_front))
    front_expiry = pick_front_expiry(
        front_df,
        target_dte_min=dte_min,
        target_dte_max=dte_max,
    )
    if is_diagonal:
        raw_scope = filter_df_for_dte_window(bar.df, dte_min, max(dte_max, 120))
        unsettled_scope = [
            str(exp)
            for exp in raw_scope["expiry"].unique().to_list()
            if not is_leg_settled(str(exp), bar.ts_utc)
        ]
        scope_df = raw_scope.filter(pl.col("expiry").is_in(unsettled_scope))
    else:
        scope_df = front_df

    enriched_df = enrich_filtered_greeks(scope_df, risk_free_rate=risk_free_rate)
    walls = compute_walls(enriched_df, top_n=walls_top_n)
    try:
        underlying, spot, prepared = prepare_rows(enriched_df)
    except ValueError:
        underlying, spot, prepared = "", 0.0, []
    return (front_expiry, enriched_df, walls, underlying, spot, prepared), None
