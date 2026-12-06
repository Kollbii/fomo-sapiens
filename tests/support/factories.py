"""Shared offline test factories (threadless async runners, IB stubs, chain fixtures)."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any, TypeVar

import anyio
import anyio.to_thread
import numpy as np
import polars as pl
import pytest

from src.analytics.bsm_fallback import DAYS_PER_YEAR, DEFAULT_RISK_FREE_RATE, bsm_greeks, bsm_price
from src.storage.schema import OPTION_CHAIN_POLARS_SCHEMA, OptionContractRow, OptionRight
from src.web import api as web_api
from src.web import backtest_api
from tests.support.ib_fakes import FakeEvent, FakeLedgerIB, make_flex_client

__all__ = [
    "FakeLedgerIB",
    "OfflineIB",
    "inline_to_thread",
    "make_backtest_chain_rows",
    "make_chain_df",
    "make_flex_client",
    "patch_inline_threads",
    "trading_days",
]

_T = TypeVar("_T")


async def inline_to_thread(func: Callable[[], _T]) -> _T:
    """Run synchronous service runner callbacks inline without spawning worker threads."""
    return func()


class OfflineIB:
    """Offline IB stub whose `connectAsync` fails immediately if IBKR is contacted."""

    def __init__(
        self,
        fail_exc: Exception | None = None,
        fail_message: str = "IBKR must never be contacted by offline tests",
    ) -> None:
        self._fail_exc: Exception = (
            fail_exc if fail_exc is not None else AssertionError(fail_message)
        )
        self.errorEvent = FakeEvent()
        self.wrapper = SimpleNamespace(clientId=0)
        self.client = SimpleNamespace(connectAsync=self._connect_async)

    async def _connect_async(self, *_args: Any, **_kwargs: Any) -> None:
        raise self._fail_exc

    def isConnected(self) -> bool:  # noqa: N802
        return False

    def disconnect(self) -> None:
        return None


def patch_inline_threads(monkeypatch: pytest.MonkeyPatch, app: Any) -> Any:
    """Run AnyIO and route threadpool adapters inline inside `run_coro` and tag ASGI 2.4."""

    async def _run_sync_inline(func: Callable[..., Any], *args: Any, **_kwargs: Any) -> Any:
        return func(*args)

    async def _in_thread_inline(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        return fn(*args, **kwargs)

    monkeypatch.setattr(anyio.to_thread, "run_sync", _run_sync_inline)
    monkeypatch.setattr(backtest_api, "_in_thread", _in_thread_inline)
    monkeypatch.setattr(web_api, "_in_thread", _in_thread_inline)
    monkeypatch.setattr(
        anyio.CancelScope,
        "__new__",
        lambda _cls, **_kw: contextlib.nullcontext(),
    )

    async def _asgi_24(scope: Any, receive: Any, send: Any) -> None:
        patched_scope = {**scope, "asgi": {"version": "3.0", "spec_version": "2.4"}}
        await app(patched_scope, receive, send)

    return _asgi_24


def trading_days(start: date, count: int) -> list[date]:
    """Generate `count` weekday dates starting from `start` (inclusive)."""
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def make_chain_df(
    *,
    snapshot_id: str,
    ts_utc: datetime,
    market_date: str,
    spot: float = 100.0,
    strikes: tuple[float, ...] = (85.0, 90.0, 95.0, 100.0, 105.0, 110.0, 115.0),
    expiries: tuple[tuple[str, int], ...] = (("2026-12-18", 38), ("2027-01-15", 66)),
    iv: float = 0.35,
    spread_half: float = 0.05,
    put_quote_bias: float = 0.0,
    omit_greeks: bool = False,
    overrides: dict[tuple[str, float, OptionRight], dict[str, Any]] | None = None,
    conid_base: int = 20_000,
    volume: int = 150,
    default_oi: int = 800,
    wall_oi_95_105: tuple[int, int] | None = None,
    close_offset: float = 0.05,
) -> pl.DataFrame:
    """Build a synthetic BSM-priced 27-column Polars option chain DataFrame."""
    rows: list[dict[str, Any]] = []
    conid = conid_base
    ts_str = ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    day_d = date.fromisoformat(market_date)
    for expiry, explicit_dte in expiries:
        dte = (
            explicit_dte if explicit_dte >= 0 else max(0, (date.fromisoformat(expiry) - day_d).days)
        )
        t_years = max(float(dte), 0.5) / DAYS_PER_YEAR
        for strike in strikes:
            for right in ("C", "P"):
                right_lit: OptionRight = "C" if right == "C" else "P"
                conid += 1
                s_arr = np.array([spot], dtype=np.float64)
                k_arr = np.array([strike], dtype=np.float64)
                t_arr = np.array([t_years], dtype=np.float64)
                iv_arr = np.array([iv], dtype=np.float64)
                c_arr = np.array([right_lit == "C"], dtype=np.bool_)
                theo = float(
                    bsm_price(s_arr, k_arr, t_arr, DEFAULT_RISK_FREE_RATE, iv_arr, c_arr)[0]
                )
                if right_lit == "P" and put_quote_bias != 0.0:
                    theo = max(0.10, theo + put_quote_bias)
                d_arr, g_arr, th_arr, v_arr = bsm_greeks(
                    s_arr, k_arr, t_arr, DEFAULT_RISK_FREE_RATE, iv_arr, c_arr
                )
                bid = round(max(0.05, theo - spread_half), 2)
                ask = round(max(0.10, theo + spread_half), 2)
                mid = round((bid + ask) / 2.0, 2)
                oi = default_oi
                if wall_oi_95_105 is not None:
                    if right_lit == "P" and abs(strike - 95.0) < 0.01:
                        oi = wall_oi_95_105[0]
                    elif right_lit == "C" and abs(strike - 105.0) < 0.01:
                        oi = wall_oi_95_105[1]
                row: dict[str, Any] = {
                    "snapshot_id": snapshot_id,
                    "snapshot_ts_utc": ts_str,
                    "market_date": market_date,
                    "market_data_type": 3,
                    "underlying": "NVDA",
                    "underlying_conid": 4815,
                    "underlying_price": spot,
                    "option_conid": conid,
                    "expiry": expiry,
                    "dte": dte,
                    "strike": strike,
                    "moneyness_pct": round((strike - spot) / spot * 100.0, 4),
                    "right": right_lit,
                    "bid": bid,
                    "ask": ask,
                    "mid": mid,
                    "last": mid,
                    "close": round(max(0.05, mid - close_offset), 2),
                    "mark_price": mid,
                    "volume": volume,
                    "open_interest": oi,
                    "iv": None if omit_greeks else iv,
                    "delta": None if omit_greeks else float(d_arr[0]),
                    "gamma": None if omit_greeks else float(g_arr[0]),
                    "theta": None if omit_greeks else float(th_arr[0]),
                    "vega": None if omit_greeks else float(v_arr[0]),
                    "greeks_source": "NONE" if omit_greeks else "IBKR_MODEL",
                }
                if overrides and (expiry, strike, right_lit) in overrides:
                    row.update(overrides[(expiry, strike, right_lit)])
                rows.append(row)
    return pl.DataFrame(rows, schema=OPTION_CHAIN_POLARS_SCHEMA)


def make_backtest_chain_rows(
    *,
    snapshot_id: str,
    ts_utc: str,
    market_date: str,
    expiry: str,
    spot: float,
    short_put_mid: float,
    long_put_mid: float,
    market_data_type: int = 3,
    include_quotes: bool = True,
    call_strikes: tuple[tuple[float, float], ...] = ((145.0, 5.20), (150.0, 3.10)),
    volume: int = 100,
    iv: float = 0.42,
    put_delta: float = -0.22,
    round_bid_ask_from_mid: bool = False,
) -> list[dict[str, Any]]:
    """Build 5-contract synthetic NVDA option chain dict rows for backtest API fixtures."""
    contracts: list[tuple[int, float, OptionRight, float, float, float]] = [
        (
            9001,
            130.0,
            "P",
            long_put_mid * 0.65,
            long_put_mid * 0.65 - 0.10,
            long_put_mid * 0.65 + 0.10,
        ),
        (9002, 135.0, "P", long_put_mid, long_put_mid - 0.10, long_put_mid + 0.10),
        (9003, 140.0, "P", short_put_mid, short_put_mid - 0.10, short_put_mid + 0.10),
        (
            9004,
            call_strikes[0][0],
            "C",
            call_strikes[0][1],
            call_strikes[0][1] - 0.10,
            call_strikes[0][1] + 0.10,
        ),
        (
            9005,
            call_strikes[1][0],
            "C",
            call_strikes[1][1],
            call_strikes[1][1] - 0.10,
            call_strikes[1][1] + 0.10,
        ),
    ]
    dte = (date.fromisoformat(expiry) - date.fromisoformat(market_date)).days
    rows: list[dict[str, Any]] = []
    for conid, strike, right, mid_val, bid_raw, ask_raw in contracts:
        mid = (round(mid_val, 2) if round_bid_ask_from_mid else mid_val) if include_quotes else None
        if include_quotes:
            if round_bid_ask_from_mid and mid is not None:
                bid = round(max(0.05, mid - 0.10), 2)
                ask = round(mid + 0.10, 2)
            else:
                bid = round(max(0.05, bid_raw), 2)
                ask = round(max(0.10, ask_raw), 2)
        else:
            bid = None
            ask = None
        close_px = round(mid_val, 2) if (include_quotes and not round_bid_ask_from_mid) else mid
        rows.append(
            OptionContractRow(
                snapshot_id=snapshot_id,
                snapshot_ts_utc=ts_utc,
                market_date=market_date,
                market_data_type=market_data_type,
                underlying="NVDA",
                underlying_conid=4815747,
                underlying_price=spot,
                option_conid=conid,
                expiry=expiry,
                dte=dte,
                strike=strike,
                moneyness_pct=(strike - spot) / spot,
                right=right,
                bid=bid,
                ask=ask,
                mid=mid,
                last=mid,
                close=close_px,
                mark_price=mid,
                volume=volume,
                open_interest=500,
                iv=iv,
                delta=put_delta if right == "P" else 0.25,
                gamma=0.02,
                theta=-0.04,
                vega=0.11,
                greeks_source="IBKR_MODEL",
            ).model_dump()
        )
    return rows
