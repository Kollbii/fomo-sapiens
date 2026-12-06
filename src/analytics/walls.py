"""Put Wall and Call Wall identification across Open Interest and Volume bases."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import polars as pl
from pydantic import BaseModel, ConfigDict

from src.storage.schema import OptionRight, WallBasis


class WallLevel(BaseModel):
    """Single strike concentration level (Call or Put wall candidate)."""

    model_config = ConfigDict(extra="forbid")

    strike: float
    right: OptionRight
    open_interest: int
    volume: int
    metric_value: int
    distance_from_spot_pct: float
    concentration_ratio: float


class DTEWallSummary(BaseModel):
    """Call and Put wall summary for a single expiration date."""

    model_config = ConfigDict(extra="forbid")

    expiry: str
    dte: int
    primary_call_wall: WallLevel | None
    primary_put_wall: WallLevel | None
    top_call_walls: list[WallLevel]
    top_put_walls: list[WallLevel]


class ChainWallsReport(BaseModel):
    """Aggregate and per-DTE Put/Call walls report with automatic OI -> Volume fallback."""

    model_config = ConfigDict(extra="forbid")

    underlying: str
    underlying_price: float
    primary_basis: WallBasis
    total_call_oi: int
    total_put_oi: int
    total_call_volume: int
    total_put_volume: int
    aggregate_primary_call_wall: WallLevel | None
    aggregate_primary_put_wall: WallLevel | None
    aggregate_top_call_walls: list[WallLevel]
    aggregate_top_put_walls: list[WallLevel]
    by_dte: list[DTEWallSummary]


def _rank_walls_df(
    totals_df: pl.DataFrame,
    *,
    group_cols: list[str],
    spot: float,
    basis: WallBasis,
    top_n: int,
) -> pl.DataFrame:
    """Rank strikes per `group_cols` by `(-metric, -tie, +strike)` and keep top `top_n`."""
    if totals_df.height == 0:
        return totals_df.head(0)

    metric_col = "oi" if basis == "OPEN_INTEREST" else "vol"
    tie_col = "vol" if basis == "OPEN_INTEREST" else "oi"
    dist_expr = (
        ((pl.col("strike") - spot) / spot) * 100.0 if spot > 0.0 else pl.lit(0.0, dtype=pl.Float64)
    )
    sort_cols = [*group_cols, metric_col, tie_col, "strike"]
    sort_desc = [*([False] * len(group_cols)), True, True, False]

    return (
        totals_df.with_columns(
            pl.col(metric_col)
            .sum()
            .over(group_cols)
            .clip(lower_bound=1)
            .cast(pl.Float64)
            .alias("_denom")
        )
        .filter(pl.col(metric_col) > 0)
        .sort(sort_cols, descending=sort_desc)
        .with_columns(pl.int_range(pl.len()).over(group_cols).alias("_rank"))
        .filter(pl.col("_rank") < top_n)
        .with_columns(
            pl.col(metric_col).alias("metric_value"),
            dist_expr.alias("distance_from_spot_pct"),
            (pl.col(metric_col).cast(pl.Float64) / pl.col("_denom")).alias("concentration_ratio"),
        )
    )


def _wall_from_row(row: Mapping[str, Any]) -> WallLevel:
    right_val: OptionRight = "C" if str(row["right"]) == "C" else "P"
    return WallLevel(
        strike=float(row["strike"]),
        right=right_val,
        open_interest=int(row["oi"]),
        volume=int(row["vol"]),
        metric_value=int(row["metric_value"]),
        distance_from_spot_pct=float(row["distance_from_spot_pct"]),
        concentration_ratio=float(row["concentration_ratio"]),
    )


def compute_walls(df: pl.DataFrame, top_n: int = 3) -> ChainWallsReport:
    """Compute aggregate and per-DTE Put/Call walls with automatic Volume fallback."""
    if top_n < 1:
        raise ValueError("top_n must be >= 1")

    if df.height == 0:
        return ChainWallsReport(
            underlying="",
            underlying_price=0.0,
            primary_basis="VOLUME",
            total_call_oi=0,
            total_put_oi=0,
            total_call_volume=0,
            total_put_volume=0,
            aggregate_primary_call_wall=None,
            aggregate_primary_put_wall=None,
            aggregate_top_call_walls=[],
            aggregate_top_put_walls=[],
            by_dte=[],
        )

    underlying = str(df["underlying"][0])
    spot = float(df["underlying_price"][0])

    projected = df.select(
        pl.col("dte").cast(pl.Int64),
        pl.col("expiry").cast(pl.Utf8),
        pl.col("right").cast(pl.Utf8),
        pl.col("strike").cast(pl.Float64),
        pl.col("open_interest").fill_null(0).cast(pl.Int64),
        pl.col("volume").fill_null(0).cast(pl.Int64),
    )

    dte_keys = [
        (int(dte_raw), str(exp_raw))
        for dte_raw, exp_raw in (
            projected.select(["dte", "expiry"]).unique().sort(["dte", "expiry"]).iter_rows()
        )
    ]

    per_dte_cp = (
        projected.filter(pl.col("right").is_in(["C", "P"]))
        .group_by(["dte", "expiry", "right", "strike"])
        .agg(
            pl.col("open_interest").sum().alias("oi"),
            pl.col("volume").sum().alias("vol"),
        )
    )

    total_call_oi = 0
    total_put_oi = 0
    total_call_volume = 0
    total_put_volume = 0
    for right_raw, oi_raw, vol_raw in (
        per_dte_cp.group_by("right")
        .agg(pl.col("oi").sum().alias("oi"), pl.col("vol").sum().alias("vol"))
        .iter_rows()
    ):
        if right_raw == "C":
            total_call_oi = int(oi_raw)
            total_call_volume = int(vol_raw)
        elif right_raw == "P":
            total_put_oi = int(oi_raw)
            total_put_volume = int(vol_raw)

    primary_basis: WallBasis = "OPEN_INTEREST" if (total_call_oi + total_put_oi) > 0 else "VOLUME"

    agg_totals = per_dte_cp.group_by(["right", "strike"]).agg(
        pl.col("oi").sum().alias("oi"),
        pl.col("vol").sum().alias("vol"),
    )
    agg_ranked = _rank_walls_df(
        agg_totals, group_cols=["right"], spot=spot, basis=primary_basis, top_n=top_n
    )
    agg_call_walls: list[WallLevel] = []
    agg_put_walls: list[WallLevel] = []
    for row in agg_ranked.iter_rows(named=True):
        wall = _wall_from_row(row)
        if wall.right == "C":
            agg_call_walls.append(wall)
        else:
            agg_put_walls.append(wall)

    dte_ranked = _rank_walls_df(
        per_dte_cp,
        group_cols=["dte", "expiry", "right"],
        spot=spot,
        basis=primary_basis,
        top_n=top_n,
    )
    dte_walls_map: dict[tuple[int, str], tuple[list[WallLevel], list[WallLevel]]] = {}
    for row in dte_ranked.iter_rows(named=True):
        key = (int(row["dte"]), str(row["expiry"]))
        pair = dte_walls_map.get(key)
        if pair is None:
            pair = ([], [])
            dte_walls_map[key] = pair
        wall = _wall_from_row(row)
        if wall.right == "C":
            pair[0].append(wall)
        else:
            pair[1].append(wall)

    by_dte: list[DTEWallSummary] = []
    for dte_int, expiry_str in dte_keys:
        dte_call_walls, dte_put_walls = dte_walls_map.get((dte_int, expiry_str), ([], []))
        by_dte.append(
            DTEWallSummary(
                expiry=expiry_str,
                dte=dte_int,
                primary_call_wall=dte_call_walls[0] if dte_call_walls else None,
                primary_put_wall=dte_put_walls[0] if dte_put_walls else None,
                top_call_walls=dte_call_walls,
                top_put_walls=dte_put_walls,
            )
        )

    return ChainWallsReport(
        underlying=underlying,
        underlying_price=spot,
        primary_basis=primary_basis,
        total_call_oi=total_call_oi,
        total_put_oi=total_put_oi,
        total_call_volume=total_call_volume,
        total_put_volume=total_put_volume,
        aggregate_primary_call_wall=agg_call_walls[0] if agg_call_walls else None,
        aggregate_primary_put_wall=agg_put_walls[0] if agg_put_walls else None,
        aggregate_top_call_walls=agg_call_walls,
        aggregate_top_put_walls=agg_put_walls,
        by_dte=by_dte,
    )


class WallsAnalyzer:
    """Facade for computing Put/Call walls across an option chain DataFrame."""

    def __init__(self, top_n: int = 3) -> None:
        self.top_n = top_n

    @staticmethod
    def compute_walls(df: pl.DataFrame, top_n: int = 3) -> ChainWallsReport:
        return compute_walls(df, top_n=top_n)

    def analyze(self, df: pl.DataFrame) -> ChainWallsReport:
        return compute_walls(df, top_n=self.top_n)
