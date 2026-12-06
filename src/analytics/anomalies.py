"""Unusual option activity scanner (`Volume > OI` and intra-expiration Volume Z-score)."""

from __future__ import annotations

import polars as pl
from pydantic import BaseModel, ConfigDict

from src.storage.schema import OptionRight

DEFAULT_ZSCORE_THRESHOLD: float = 2.0
_STD_EPSILON: float = 1e-9


class ContractAnomaly(BaseModel):
    """Single option contract flagged for unusual volume activity."""

    model_config = ConfigDict(extra="forbid")

    option_conid: int
    expiry: str
    dte: int
    strike: float
    right: OptionRight
    moneyness_pct: float
    mark_price: float | None
    volume: int
    open_interest: int | None
    vol_oi_ratio: float | None
    volume_zscore: float
    is_vol_gt_oi: bool
    is_high_vol_zscore: bool


class AnomaliesReport(BaseModel):
    """Summary and ranked list of unusual activity anomalies across the option chain."""

    model_config = ConfigDict(extra="forbid")

    underlying: str
    total_flagged: int
    vol_gt_oi_count: int
    high_zscore_count: int
    anomalies: list[ContractAnomaly]


def scan_anomalies(
    df: pl.DataFrame,
    zscore_threshold: float = DEFAULT_ZSCORE_THRESHOLD,
) -> AnomaliesReport:
    """Detect `Volume > Open Interest` and cross-strike Volume Z-score outliers."""
    if zscore_threshold <= 0.0:
        raise ValueError("zscore_threshold must be > 0")

    if df.height == 0:
        return AnomaliesReport(
            underlying="",
            total_flagged=0,
            vol_gt_oi_count=0,
            high_zscore_count=0,
            anomalies=[],
        )

    underlying = str(df["underlying"][0])

    active = df.filter(pl.col("volume").is_not_null() & (pl.col("volume") > 0))
    if active.height == 0:
        return AnomaliesReport(
            underlying=underlying,
            total_flagged=0,
            vol_gt_oi_count=0,
            high_zscore_count=0,
            anomalies=[],
        )

    vol_f = pl.col("volume").cast(pl.Float64)
    oi_col = pl.col("open_interest")
    oi_ok = oi_col.is_not_null() & (oi_col > 0)
    mean_expr = vol_f.mean().over(["expiry", "right"])
    std_expr = vol_f.std(ddof=0).over(["expiry", "right"])
    std_ok = (
        mean_expr.is_not_null()
        & std_expr.is_not_null()
        & mean_expr.is_finite()
        & std_expr.is_finite()
        & (std_expr >= _STD_EPSILON)
    )

    flagged_df = (
        active.with_columns(
            pl.when(oi_ok)
            .then(vol_f / oi_col.cast(pl.Float64))
            .otherwise(pl.lit(None, dtype=pl.Float64))
            .alias("vol_oi_ratio"),
            pl.when(oi_ok)
            .then(pl.col("volume") > oi_col)
            .otherwise(pl.lit(False))
            .alias("is_vol_gt_oi"),
            pl.when(std_ok)
            .then((vol_f - mean_expr) / std_expr)
            .otherwise(pl.lit(0.0, dtype=pl.Float64))
            .alias("volume_zscore"),
        )
        .with_columns(
            (pl.col("volume_zscore") >= zscore_threshold).alias("is_high_vol_zscore"),
        )
        .filter(pl.col("is_vol_gt_oi") | pl.col("is_high_vol_zscore"))
        .sort(
            ["is_vol_gt_oi", "vol_oi_ratio", "volume_zscore"],
            descending=[True, True, True],
            nulls_last=True,
        )
    )

    if flagged_df.height == 0:
        return AnomaliesReport(
            underlying=underlying,
            total_flagged=0,
            vol_gt_oi_count=0,
            high_zscore_count=0,
            anomalies=[],
        )

    vol_gt_oi_count = flagged_df.filter(pl.col("is_vol_gt_oi")).height
    high_zscore_count = flagged_df.filter(pl.col("is_high_vol_zscore")).height

    flagged: list[ContractAnomaly] = []
    for row in flagged_df.select(
        [
            "option_conid",
            "expiry",
            "dte",
            "strike",
            "right",
            "moneyness_pct",
            "mark_price",
            "volume",
            "open_interest",
            "vol_oi_ratio",
            "volume_zscore",
            "is_vol_gt_oi",
            "is_high_vol_zscore",
        ]
    ).iter_rows(named=True):
        raw_mark = row["mark_price"]
        raw_oi = row["open_interest"]
        right_str: OptionRight = "C" if str(row["right"]) == "C" else "P"
        flagged.append(
            ContractAnomaly(
                option_conid=int(row["option_conid"]),
                expiry=str(row["expiry"]),
                dte=int(row["dte"]),
                strike=float(row["strike"]),
                right=right_str,
                moneyness_pct=float(row["moneyness_pct"]),
                mark_price=float(raw_mark) if raw_mark is not None else None,
                volume=int(row["volume"]),
                open_interest=int(raw_oi) if raw_oi is not None else None,
                vol_oi_ratio=row["vol_oi_ratio"],
                volume_zscore=float(row["volume_zscore"]),
                is_vol_gt_oi=bool(row["is_vol_gt_oi"]),
                is_high_vol_zscore=bool(row["is_high_vol_zscore"]),
            )
        )

    return AnomaliesReport(
        underlying=underlying,
        total_flagged=len(flagged),
        vol_gt_oi_count=vol_gt_oi_count,
        high_zscore_count=high_zscore_count,
        anomalies=flagged,
    )


class AnomalyScanner:
    """Facade for scanning option chain DataFrames for unusual volume/OI activity."""

    def __init__(self, zscore_threshold: float = DEFAULT_ZSCORE_THRESHOLD) -> None:
        self.zscore_threshold = zscore_threshold

    @staticmethod
    def scan_anomalies(
        df: pl.DataFrame,
        zscore_threshold: float = DEFAULT_ZSCORE_THRESHOLD,
    ) -> AnomaliesReport:
        return scan_anomalies(df, zscore_threshold=zscore_threshold)

    def scan(self, df: pl.DataFrame) -> AnomaliesReport:
        return scan_anomalies(df, zscore_threshold=self.zscore_threshold)
