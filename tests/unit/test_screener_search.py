"""Unit tests for Pro Screener search, Desk Score, liquidity/delta gates, and CSP/Covered Call."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import polars as pl
import pytest
from pydantic import ValidationError

from src.analytics.bsm_fallback import DAYS_PER_YEAR, DEFAULT_RISK_FREE_RATE, bsm_greeks, bsm_price
from src.analytics.strategies import (
    DeskScoreBreakdown,
    ScreenerRankBy,
    StrategyCandidateFilters,
    StrategyLegInput,
    candidate_passes_filters,
    compute_chain_vol_context,
    compute_desk_score,
    evaluate_strategy,
    failed_filter_reasons,
    rank_score_for_objective,
    search_best_strategy_candidate,
)
from src.analytics.strategies.chain import PreparedRow, prepare_rows
from src.analytics.strategies.search import _pairs_for_vertical
from src.analytics.walls import compute_walls
from src.core.config import Settings, WatchlistSettings
from src.services.analyzer import AnalyzerService
from src.services.schemas import ScreenerRunRequest
from src.services.screener import ScreenerService
from src.services.watchlist import WatchlistService
from src.storage.csv_repository import CSVRepository
from src.storage.schema import OPTION_CHAIN_POLARS_SCHEMA, OptionContractRow
from src.storage.watchlist_store import WatchlistStore, resolve_watchlist_path
from tests.support.aio import noop_sleep, run_coro
from tests.support.factories import inline_to_thread as _inline


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def utc_now(self) -> datetime:
        return self.now


def _chain(
    *,
    spot: float = 100.0,
    strikes: list[float] | None = None,
    expiries: list[tuple[str, int]] | None = None,
    put_wall: float = 90.0,
    call_wall: float = 110.0,
    iv_by_expiry: dict[str, float] | None = None,
    oi_by_expiry: dict[str, int] | None = None,
    vol_by_expiry: dict[str, int] | None = None,
    spread_mult_by_expiry: dict[str, float] | None = None,
) -> pl.DataFrame:
    strike_list = strikes or [80.0, 85.0, 90.0, 95.0, 100.0, 105.0, 110.0, 115.0, 120.0]
    exp_list = expiries or [("2026-12-19", 38), ("2027-01-16", 66)]
    rows: list[dict[str, Any]] = []
    conid = 700_000
    for expiry, dte in exp_list:
        t_years = max(float(dte), 0.5) / DAYS_PER_YEAR
        base_iv = (iv_by_expiry or {}).get(expiry, 0.35)
        spread_mult = (spread_mult_by_expiry or {}).get(expiry, 1.0)
        for strike in strike_list:
            for right in ("C", "P"):
                conid += 1
                is_call = right == "C"
                # Slight put skew so 25-delta skew is non-zero & measurable.
                row_iv = base_iv + (0.04 if right == "P" and strike < spot else 0.0)
                s_arr = np.array([spot], dtype=np.float64)
                k_arr = np.array([strike], dtype=np.float64)
                t_arr = np.array([t_years], dtype=np.float64)
                iv_arr = np.array([row_iv], dtype=np.float64)
                c_arr = np.array([is_call], dtype=np.bool_)

                theo = float(
                    bsm_price(s_arr, k_arr, t_arr, DEFAULT_RISK_FREE_RATE, iv_arr, c_arr)[0]
                )
                d_arr, g_arr, th_arr, v_arr = bsm_greeks(
                    s_arr, k_arr, t_arr, DEFAULT_RISK_FREE_RATE, iv_arr, c_arr
                )
                spread_half = max(0.05, round(theo * 0.03 * spread_mult, 2))
                bid = round(max(0.05, theo - spread_half), 2)
                ask = round(max(0.10, theo + spread_half), 2)
                mid = round((bid + ask) / 2.0, 2)

                default_oi = (oi_by_expiry or {}).get(expiry, 400)
                default_vol = (vol_by_expiry or {}).get(expiry, 120)
                oi = default_oi
                vol = default_vol
                if oi_by_expiry is None:
                    if right == "P" and math.isclose(strike, put_wall):
                        oi = 12_000
                        vol = 3_400
                    elif right == "C" and math.isclose(strike, call_wall):
                        oi = 14_000
                        vol = 4_100
                    elif abs(strike - spot) <= 5.0:
                        oi = 2_800
                        vol = 950

                rows.append(
                    OptionContractRow(
                        snapshot_id="NVDA_20261111_153000",
                        snapshot_ts_utc="2026-11-11T15:30:00Z",
                        market_date="2026-11-11",
                        market_data_type=3,
                        underlying="NVDA",
                        underlying_conid=4815,
                        underlying_price=spot,
                        option_conid=conid,
                        expiry=expiry,
                        dte=dte,
                        strike=strike,
                        moneyness_pct=((strike - spot) / spot) * 100.0,
                        right=right,
                        bid=bid,
                        ask=ask,
                        mid=mid,
                        last=mid,
                        close=mid,
                        mark_price=mid,
                        volume=vol,
                        open_interest=oi,
                        iv=row_iv,
                        delta=float(d_arr[0]),
                        gamma=float(g_arr[0]),
                        theta=float(th_arr[0]),
                        vega=float(v_arr[0]),
                        greeks_source="BSM_FALLBACK",
                    ).model_dump()
                )
    return pl.DataFrame(rows, schema=OPTION_CHAIN_POLARS_SCHEMA)


def test_short_put_and_covered_call_evaluations() -> None:
    df = _chain(spot=100.0, put_wall=90.0, call_wall=110.0)
    walls = compute_walls(df)

    csp = evaluate_strategy(
        df, strategy_kind="SHORT_PUT", target_expiry="2026-12-19", walls_report=walls
    )
    assert csp.strategy_kind == "SHORT_PUT"
    assert csp.stock_shares == 0
    assert len(csp.legs) == 1
    assert csp.legs[0].side == "SELL" and csp.legs[0].right == "P"
    assert csp.pricing.is_credit is True
    assert csp.risk.max_loss_unbounded is False
    expected_csp_loss = round(csp.legs[0].strike * 100.0 - csp.pricing.mid_cash_total, 2)
    assert csp.risk.max_loss == pytest.approx(expected_csp_loss, abs=1.5)
    assert csp.risk.breakevens == [
        pytest.approx(round(csp.legs[0].strike - csp.pricing.net_mid_per_share, 2), abs=0.02)
    ]
    assert csp.net_greeks.delta_shares > 0  # short put has positive share-equivalent delta

    bw = evaluate_strategy(
        df, strategy_kind="COVERED_CALL", target_expiry="2026-12-19", walls_report=walls
    )
    assert bw.strategy_kind == "COVERED_CALL"
    assert bw.stock_shares == 100
    assert len(bw.legs) == 1
    assert bw.legs[0].side == "SELL" and bw.legs[0].right == "C"
    assert bw.pricing.is_credit is True
    assert bw.risk.max_loss_unbounded is False
    call_delta = bw.legs[0].delta or 0.0
    assert bw.net_greeks.delta_shares == pytest.approx(round(100.0 - call_delta * 100.0, 2))
    expected_bw_profit = round((bw.legs[0].strike - 100.0) * 100.0 + bw.pricing.mid_cash_total, 2)
    assert bw.risk.max_profit == pytest.approx(expected_bw_profit, abs=0.5)
    assert bw.risk.max_loss == pytest.approx(
        round(100.0 * 100.0 - bw.pricing.mid_cash_total, 2), abs=1.5
    )

    # Explicit custom legs with stock_shares=100 must reproduce Covered Call evaluation identically.
    explicit = evaluate_strategy(
        df,
        strategy_kind="COVERED_CALL",
        legs=[
            StrategyLegInput(
                side="SELL",
                right="C",
                expiry=bw.legs[0].expiry,
                strike=bw.legs[0].strike,
                qty=1,
            )
        ],
        stock_shares=100,
        walls_report=walls,
    )
    assert explicit.pricing == bw.pricing
    assert explicit.risk == bw.risk
    assert explicit.net_greeks == bw.net_greeks
    assert explicit.stock_shares == 100


def test_filter_validation_and_all_fourteen_constraints() -> None:
    with pytest.raises(ValidationError, match="short_delta_min must be <= short_delta_max"):
        StrategyCandidateFilters(short_delta_min=0.40, short_delta_max=0.20)

    df = _chain(spot=100.0, put_wall=90.0, call_wall=110.0)
    ev = evaluate_strategy(df, strategy_kind="BULL_PUT_SPREAD", target_expiry="2026-12-19")
    # Strict floors should each appear in failed_filter_reasons when violated.
    strict = StrategyCandidateFilters(
        min_net_credit_dollars=10_000.0,
        min_ror_pct=500.0,
        min_pop_pct=99.9,
        max_spread_width_dollars=1.0,
        max_risk_dollars=50.0,
        short_delta_min=0.70,
        short_delta_max=0.80,
        min_credit_to_width_pct=95.0,
        min_annualized_ror_pct=2000.0,
        max_slippage_pct=0.01,
        min_leg_open_interest=50_000,
        min_leg_volume=50_000,
        require_positive_natural=True,
        require_outside_1sigma=True,
    )
    assert candidate_passes_filters(ev.pricing, ev.risk, strict, legs=ev.legs) is False
    reasons = set(failed_filter_reasons(ev.pricing, ev.risk, strict, legs=ev.legs))
    assert {
        "min_net_credit_dollars",
        "min_ror_pct",
        "min_pop_pct",
        "max_spread_width_dollars",
        "max_risk_dollars",
        "short_delta_min",
        "min_credit_to_width_pct",
        "min_annualized_ror_pct",
        "max_slippage_pct",
        "min_leg_open_interest",
        "min_leg_volume",
    } <= reasons

    # Negative natural fill gate blocks negative natural credit strategies.
    neg_natural = ev.pricing.model_copy(update={"natural_cash_total": -5.0})
    assert "require_positive_natural" in failed_filter_reasons(
        neg_natural,
        ev.risk,
        StrategyCandidateFilters(require_positive_natural=True),
        legs=ev.legs,
    )
    # 1-sigma cushion gate blocks strategies inside 1-sigma.
    inside_1s = ev.risk.model_copy(update={"outside_1sigma": False})
    assert "require_outside_1sigma" in failed_filter_reasons(
        ev.pricing,
        inside_1s,
        StrategyCandidateFilters(require_outside_1sigma=True),
        legs=ev.legs,
    )


def test_constraint_aware_multi_expiry_search_skips_illiquid_front_expiry() -> None:
    # Front expiry (38d) has huge bid-ask slippage and zero OI; second expiry (66d) is clean.
    df = _chain(
        expiries=[("2026-12-19", 38), ("2027-01-16", 66)],
        oi_by_expiry={"2026-12-19": 5, "2027-01-16": 500},
        vol_by_expiry={"2026-12-19": 1, "2027-01-16": 80},
        spread_mult_by_expiry={"2026-12-19": 12.0, "2027-01-16": 0.5},
    )
    walls = compute_walls(df)
    res = search_best_strategy_candidate(
        df,
        "BULL_PUT_SPREAD",
        filters=StrategyCandidateFilters(
            min_leg_open_interest=100,
            min_leg_volume=10,
            max_slippage_pct=25.0,
        ),
        rank_by="desk_score",
        walls_report=walls,
    )
    assert res.evaluation is not None
    assert res.evaluation.short_expiry == "2027-01-16"
    assert res.desk_score is not None and 0.0 <= res.desk_score.total <= 100.0
    assert res.vol_context is not None and res.vol_context.atm_iv_pct is not None
    assert res.vol_context.skew_25d_pct is not None and res.vol_context.skew_25d_pct > 0.0


def test_desk_score_and_all_rank_objectives() -> None:
    df = _chain(spot=100.0, put_wall=90.0, call_wall=110.0)
    ev = evaluate_strategy(df, strategy_kind="BULL_PUT_SPREAD", target_expiry="2026-12-19")
    _, _, prepared_rows = prepare_rows(df)
    vol_ctx = compute_chain_vol_context(prepared_rows, "2026-12-19", 100.0)
    assert vol_ctx.atm_iv_pct == pytest.approx(35.0, abs=1.0)
    assert vol_ctx.skew_25d_pct is not None

    ds = compute_desk_score(
        ev.pricing,
        ev.risk,
        ev.legs,
        ev.net_greeks,
        primary_put_wall=ev.primary_put_wall,
        primary_call_wall=ev.primary_call_wall,
    )
    assert isinstance(ds, DeskScoreBreakdown)
    assert 0.0 <= ds.total <= 100.0

    objectives: tuple[ScreenerRankBy, ...] = (
        "desk_score",
        "annualized_ror",
        "ev_risk",
        "ror",
        "pop",
        "theta_risk",
    )
    for obj in objectives:
        score = rank_score_for_objective(obj, ev.pricing, ev.risk, ev.net_greeks, ds)
        assert score is not None and math.isfinite(score)


def test_screener_service_exposes_held_shares_badge(tmp_path: Path) -> None:
    repo = CSVRepository(root=tmp_path)
    df = _chain(spot=100.0, put_wall=90.0, call_wall=110.0)
    repo.save_snapshot(
        "NVDA",
        [row for row in df.to_dicts()],
        spot_source="MID",
    )
    clock = _Clock(datetime(2026, 11, 11, 20, 0, tzinfo=UTC))
    settings = Settings(watchlist=WatchlistSettings(hardcoded_tickers=("NVDA",), max_size=20))
    svc = AnalyzerService(
        settings=settings,
        repo=repo,
        broker_client=SimpleNamespace(),  # type: ignore[arg-type]
        fetcher=SimpleNamespace(clock=clock.utc_now, sleep=noop_sleep),  # type: ignore[arg-type]
        corridor=SimpleNamespace(active_stream_count=0),  # type: ignore[arg-type]
    )
    store = WatchlistStore(
        resolve_watchlist_path(repo.storage, root=repo.root),
        settings.watchlist,
        clock=clock.utc_now,
    )
    wl = WatchlistService(store, repo, clock=clock.utc_now, runner=_inline)
    screener = ScreenerService(
        svc.chain_analytics,
        wl,
        repo,
        settings=settings,
        clock=clock.utc_now,
        runner=_inline,
        held_shares_provider=lambda: {"NVDA": 200},
    )
    resp = run_coro(
        screener.run(
            ScreenerRunRequest(
                mode="selected", strategy_kind="COVERED_CALL", rank_by="annualized_ror"
            )
        )
    )
    assert len(resp.rows) == 1
    row = resp.rows[0]
    assert row.status == "ok"
    assert row.held_shares == 200
    assert row.stock_shares == 100
    assert row.desk_score is not None
    assert row.vol_context is not None
    assert row.min_leg_volume is not None and row.min_leg_volume > 0


def test_search_treats_zero_delta_distinctly_from_none() -> None:
    """Valid `delta == 0.0` contracts must not fall back to 0.28 or 0.75 via `or`."""

    def _row(
        strike: float,
        delta: float | None,
        *,
        expiry: str = "2026-12-19",
        dte: int = 38,
        mid: float = 2.0,
    ) -> PreparedRow:
        return PreparedRow(
            expiry=expiry,
            dte=dte,
            strike=strike,
            right="C",
            bid=round(mid - 0.05, 2),
            ask=round(mid + 0.05, 2),
            mid=mid,
            spread_pct=5.0,
            iv=0.35,
            delta=delta,
            gamma=0.02,
            theta=-0.03,
            vega=0.10,
            open_interest=500,
            volume=150,
            option_conid=int(strike * 100),
            last=mid,
            close=mid,
        )

    filters = StrategyCandidateFilters()
    # Debit vertical (`BULL_CALL_SPREAD`): 5 deep-OTM shorts with delta=0.0 must not
    # outrank a 0.25-delta short.
    exp_calls = [
        _row(100.0, 0.55, mid=5.0),
        _row(110.0, 0.25, mid=2.0),
        _row(115.0, 0.0, mid=0.5),
        _row(120.0, 0.0, mid=0.4),
        _row(125.0, 0.0, mid=0.3),
        _row(130.0, 0.0, mid=0.2),
        _row(135.0, 0.0, mid=0.1),
    ]
    pairs = _pairs_for_vertical(
        exp_calls, kind="BULL_CALL_SPREAD", spot=100.0, wall=115.0, filters=filters
    )
    assert pairs
    # First pair's short leg must be the 0.25-delta strike (110.0),
    # not a delta=0.0 strike masquerading as 0.28.
    first_short = pairs[0][0][1][1]
    assert first_short.strike == 110.0
    assert first_short.delta == 0.25

    # Diagonal spread: 6 front-month delta=0.0 calls and 4 back-month delta=0.0 calls
    # must not outrank genuine ~0.28 front / ~0.75 back candidates when building groups.
    base_df = _chain(spot=100.0, expiries=[("2026-12-19", 38), ("2027-01-16", 66)])

    def _quote_fields(mid_val: float) -> dict[str, Any]:
        return {
            "bid": round(mid_val * 0.95, 2),
            "ask": round(mid_val * 1.05, 2),
            "mid": round(mid_val, 2),
            "mark_price": round(mid_val, 2),
            "open_interest": 1_000,
            "volume": 500,
        }

    patched_rows: list[dict[str, Any]] = []
    for raw in base_df.to_dicts():
        row_d = dict(raw)
        if row_d["right"] == "C":
            if row_d["expiry"] == "2026-12-19" and row_d["strike"] >= 100.0:
                if math.isclose(row_d["strike"], 110.0):
                    row_d["delta"] = 0.26
                    row_d.update(_quote_fields(4.0))
                else:
                    row_d["delta"] = 0.0
                    row_d.update(_quote_fields(0.5))
            elif row_d["expiry"] == "2027-01-16" and row_d["strike"] <= 95.0:
                if math.isclose(row_d["strike"], 90.0):
                    row_d["delta"] = 0.74
                    row_d.update(_quote_fields(5.0))
                else:
                    row_d["delta"] = 0.0
                    row_d.update(_quote_fields(15.0))
        patched_rows.append(row_d)
    diag_df = pl.DataFrame(patched_rows, schema=OPTION_CHAIN_POLARS_SCHEMA)
    # Add extra zero-delta strikes on both sides so [:6] / [:4] truncation
    # would drop 110C / 90C if 0.0 fell back to 0.28 / 0.75.
    extra_rows: list[dict[str, Any]] = []
    conid_extra = 990_000
    template = patched_rows[0]
    for strike in (102.0, 104.0, 106.0, 108.0, 112.0, 114.0):
        conid_extra += 1
        extra_rows.append(
            {
                **template,
                "option_conid": conid_extra,
                "expiry": "2026-12-19",
                "dte": 38,
                "strike": strike,
                "right": "C",
                "delta": 0.0,
                **_quote_fields(0.5),
            }
        )
    for strike in (70.0, 75.0, 82.0, 84.0, 86.0):
        conid_extra += 1
        extra_rows.append(
            {
                **template,
                "option_conid": conid_extra,
                "expiry": "2027-01-16",
                "dte": 66,
                "strike": strike,
                "right": "C",
                "delta": 0.0,
                **_quote_fields(15.0),
            }
        )
    diag_full = pl.concat([diag_df, pl.DataFrame(extra_rows, schema=OPTION_CHAIN_POLARS_SCHEMA)])
    # Ensure no duplicate (expiry, strike, right)
    diag_full = diag_full.unique(subset=["expiry", "strike", "right"], keep="first")
    walls = compute_walls(diag_full)
    res = search_best_strategy_candidate(
        diag_full,
        kind="DIAGONAL_SPREAD",
        walls_report=walls,
        filters=StrategyCandidateFilters(min_ror_pct=0.0),
        rank_by="ror",
    )
    assert res.evaluation is not None
    # Verify our genuine 0.74-delta back leg & 0.26-delta front leg remained in the top slice
    strikes_picked = sorted(leg.strike for leg in res.evaluation.legs)
    assert strikes_picked == [90.0, 110.0]
