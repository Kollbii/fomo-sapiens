"""Multi-DTE option chain structure alignment across weekly `[30, 120]` expirations."""

from __future__ import annotations

import polars as pl
from pydantic import BaseModel, ConfigDict


class StrikeProfilePoint(BaseModel):
    """Call/Put aligned quote, Greek, OI, and Volume profile at a single strike."""

    model_config = ConfigDict(extra="forbid")

    strike: float
    moneyness_pct: float
    call_mark: float | None = None
    put_mark: float | None = None
    call_iv: float | None = None
    put_iv: float | None = None
    call_delta: float | None = None
    put_delta: float | None = None
    call_gamma: float | None = None
    put_gamma: float | None = None
    call_theta: float | None = None
    put_theta: float | None = None
    call_vega: float | None = None
    put_vega: float | None = None
    call_oi: int | None = None
    put_oi: int | None = None
    call_volume: int | None = None
    put_volume: int | None = None


class DTEProfile(BaseModel):
    """Aligned strike profile and ATM summary for one expiration date."""

    model_config = ConfigDict(extra="forbid")

    expiry: str
    dte: int
    atm_strike: float
    atm_iv: float | None
    strikes: list[StrikeProfilePoint]


class MultiDTEProfilesReport(BaseModel):
    """Complete multi-DTE term and strike structure payload for UI / Plotly rendering."""

    model_config = ConfigDict(extra="forbid")

    underlying: str
    underlying_price: float
    snapshot_id: str
    market_data_type: int
    greeks_source_counts: dict[str, int]
    expiries: list[DTEProfile]


_PROFILE_FLOAT_FIELDS: tuple[tuple[str, str], ...] = (
    ("mark_price", "mark"),
    ("iv", "iv"),
    ("delta", "delta"),
    ("gamma", "gamma"),
    ("theta", "theta"),
    ("vega", "vega"),
)
_PROFILE_INT_FIELDS: tuple[tuple[str, str], ...] = (
    ("open_interest", "oi"),
    ("volume", "volume"),
)


def _finite_float_expr(col_name: str) -> pl.Expr:
    col = pl.col(col_name).cast(pl.Float64)
    return (
        pl.when(col.is_not_null() & col.is_finite())
        .then(col)
        .otherwise(pl.lit(None, dtype=pl.Float64))
        .alias(col_name)
    )


def _side_table(deduped: pl.DataFrame, *, is_call: bool) -> pl.DataFrame:
    prefix = "call" if is_call else "put"
    side_df = (
        deduped.filter(pl.col("right") == "C")
        if is_call
        else deduped.filter(pl.col("right") != "C")
    )
    return side_df.select(
        pl.col("dte"),
        pl.col("expiry"),
        pl.col("strike"),
        *(pl.col(src).alias(f"{prefix}_{dst}") for src, dst in _PROFILE_FLOAT_FIELDS),
        *(pl.col(src).alias(f"{prefix}_{dst}") for src, dst in _PROFILE_INT_FIELDS),
    )


def _build_dte_profile(
    expiry_str: str,
    dte_int: int,
    strike_points: list[StrikeProfilePoint],
    spot: float,
) -> DTEProfile:
    atm_point = min(strike_points, key=lambda p: (abs(p.strike - spot), p.strike))
    atm_ivs = [v for v in (atm_point.call_iv, atm_point.put_iv) if v is not None]
    atm_iv: float | None = (sum(atm_ivs) / len(atm_ivs)) if atm_ivs else None
    return DTEProfile(
        expiry=expiry_str,
        dte=dte_int,
        atm_strike=atm_point.strike,
        atm_iv=atm_iv,
        strikes=strike_points,
    )


def build_multi_dte_profiles(
    df: pl.DataFrame, *, default_market_data_type: int = 3
) -> MultiDTEProfilesReport:
    """Align Call and Put chains by `(expiry, dte)` and `strike`."""
    if df.height == 0:
        return MultiDTEProfilesReport(
            underlying="",
            underlying_price=0.0,
            snapshot_id="",
            market_data_type=default_market_data_type,
            greeks_source_counts={},
            expiries=[],
        )

    first = df.row(0, named=True)
    underlying = str(first["underlying"])
    spot = float(first["underlying_price"])
    snapshot_id = str(first["snapshot_id"])
    market_data_type = int(first["market_data_type"])

    vc = df["greeks_source"].cast(pl.Utf8).value_counts()
    source_counts: dict[str, int] = {str(src): int(cnt) for src, cnt in vc.iter_rows()}

    sorted_df = df.select(
        pl.col("dte").cast(pl.Int64),
        pl.col("expiry").cast(pl.Utf8),
        pl.col("strike").cast(pl.Float64),
        pl.col("right").cast(pl.Utf8),
        pl.col("moneyness_pct").cast(pl.Float64),
        *(_finite_float_expr(col) for col, _ in _PROFILE_FLOAT_FIELDS),
        *(pl.col(col).cast(pl.Int64) for col, _ in _PROFILE_INT_FIELDS),
    ).sort(["dte", "expiry", "strike", "right"], maintain_order=True)

    # Preserve first-row `moneyness_pct` ("C" before "P") and last-row values on duplicate C/P rows.
    moneyness_df = sorted_df.group_by(["dte", "expiry", "strike"], maintain_order=True).agg(
        pl.col("moneyness_pct").first().alias("moneyness_pct")
    )
    deduped = sorted_df.unique(
        subset=["expiry", "dte", "strike", "right"], keep="last", maintain_order=True
    )
    calls_df = _side_table(deduped, is_call=True)
    puts_df = _side_table(deduped, is_call=False)

    aligned = (
        moneyness_df.join(calls_df, on=["dte", "expiry", "strike"], how="left")
        .join(puts_df, on=["dte", "expiry", "strike"], how="left")
        .sort(["dte", "expiry", "strike"])
    )

    expiries: list[DTEProfile] = []
    cur_key: tuple[str, int] | None = None
    cur_points: list[StrikeProfilePoint] = []
    for row in aligned.iter_rows(named=True):
        key = (str(row["expiry"]), int(row["dte"]))
        if cur_key is not None and key != cur_key:
            expiries.append(_build_dte_profile(cur_key[0], cur_key[1], cur_points, spot))
            cur_points = []
        cur_key = key
        cur_points.append(
            StrikeProfilePoint(
                strike=float(row["strike"]),
                moneyness_pct=float(row["moneyness_pct"]),
                call_mark=row["call_mark"],
                put_mark=row["put_mark"],
                call_iv=row["call_iv"],
                put_iv=row["put_iv"],
                call_delta=row["call_delta"],
                put_delta=row["put_delta"],
                call_gamma=row["call_gamma"],
                put_gamma=row["put_gamma"],
                call_theta=row["call_theta"],
                put_theta=row["put_theta"],
                call_vega=row["call_vega"],
                put_vega=row["put_vega"],
                call_oi=row["call_oi"],
                put_oi=row["put_oi"],
                call_volume=row["call_volume"],
                put_volume=row["put_volume"],
            )
        )
    if cur_key is not None:
        expiries.append(_build_dte_profile(cur_key[0], cur_key[1], cur_points, spot))

    return MultiDTEProfilesReport(
        underlying=underlying,
        underlying_price=spot,
        snapshot_id=snapshot_id,
        market_data_type=market_data_type,
        greeks_source_counts=source_counts,
        expiries=expiries,
    )


class MultiDTEStructureAnalyzer:
    """Facade for building multi-DTE strike and Greek profiles from an option chain DataFrame."""

    @staticmethod
    def build_multi_dte_profiles(df: pl.DataFrame) -> MultiDTEProfilesReport:
        return build_multi_dte_profiles(df)

    def analyze(self, df: pl.DataFrame) -> MultiDTEProfilesReport:
        return build_multi_dte_profiles(df)
