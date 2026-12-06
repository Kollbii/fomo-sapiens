"""PagedOptionChainFetcher: <= 80/page pagination, Type 3 -> 4 fallback, pacing and cleanup."""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from ib_async import Option, OptionComputation

from src.broker.client import QUALIFY_CHUNK_PAUSE_SEC, QUALIFY_CHUNK_SIZE, IBKRBrokerClient
from src.broker.fetcher import (
    DELAYED_GENERIC_TICKS,
    LIVE_OPRA_GENERIC_TICKS,
    PACING_COOLDOWN_SEC,
    PAGE_PACING_CHUNK_SIZE,
    PAGE_PACING_PAUSE_SEC,
    ChainFetchProgress,
    ExactContractSpec,
    PagedOptionChainFetcher,
    _contract_key,
    empty_quote_ratio,
    empty_real_quote_ratio,
    has_real_quote,
    paginate_contracts,
)
from src.core.config import IBKRSettings, OptionsChainSettings, Settings
from src.core.exceptions import (
    GatewayConnectionError,
    GatewayTimeoutError,
    InvalidTickerError,
    OptionChainFetchError,
    PacingViolationError,
)
from tests.support.aio import noop_sleep, run_coro, run_virtual_loop
from tests.support.ib_fakes import FakeChainIB


def test_paginate_contracts_splits_by_80_and_enforces_400_cap() -> None:
    items = list(range(205))
    pages = paginate_contracts(items, max_per_page=80, max_pages=5)
    assert [len(p) for p in pages] == [80, 80, 45]

    with pytest.raises(PacingViolationError):
        paginate_contracts(list(range(401)), max_per_page=80, max_pages=5)


def test_fetcher_cancels_mkt_data_on_exception() -> None:
    fake_ib = FakeChainIB()
    client = IBKRBrokerClient(Settings(), ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(client, sleep=noop_sleep)

    contracts = [
        Option("NVDA", "20261211", float(130 + i), "C", "SMART", conId=i + 1) for i in range(5)
    ]

    async def _boom_sleep(sec: float) -> None:
        if sec == PAGE_PACING_PAUSE_SEC:
            return
        raise RuntimeError("simulated poll failure")

    fetcher.sleep = _boom_sleep
    # Tickers have no usable quotes so poll_until invokes _boom_sleep on the first poll
    fake_ib.ticker_factory = lambda c, _t: SimpleNamespace(
        contract=c, bid=-1.0, ask=-1.0, last=-1.0, close=-1.0
    )

    with pytest.raises(RuntimeError, match="simulated poll failure"):
        run_coro(fetcher._fetch_page_delayed(contracts))

    # Every subscribed contract MUST be cancelled despite the exception
    assert len(fake_ib.subscribed) == 5
    assert fake_ib.cancelled == contracts


def test_fetcher_type3_to_type4_auto_fallback_when_over_80pct_empty() -> None:
    fake_ib = FakeChainIB()
    client = IBKRBrokerClient(Settings(), ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(client, sleep=noop_sleep)

    contracts = [
        Option("NVDA", "20261211", float(130 + i), "C", "SMART", conId=i + 1) for i in range(10)
    ]

    def _factory(contract: Any, _ticks: str) -> Any:
        # Under Type 3: 9 of 10 contracts are empty (90% > 80%)
        if client.current_type == 3:
            if contract.conId == 1:
                return SimpleNamespace(contract=contract, bid=5.0, ask=5.2, last=5.1, close=5.0)
            return SimpleNamespace(contract=contract, bid=-1.0, ask=-1.0, last=-1.0, close=-1.0)
        # Under Type 4 (Delayed-Frozen): closing prices populate
        return SimpleNamespace(contract=contract, bid=-1.0, ask=-1.0, last=-1.0, close=4.75)

    fake_ib.ticker_factory = _factory
    tickers = run_coro(fetcher._fetch_page_delayed(contracts))

    assert client.current_type == 4
    assert fake_ib.market_data_types == [4]
    assert empty_quote_ratio(tickers) == 0.0
    # 10 subscribed & cancelled on pass 1 (Type 3) + 10 subscribed & cancelled on pass 2 (Type 4)
    assert len(fake_ib.subscribed) == 20
    assert len(fake_ib.cancelled) == 20
    assert all(t[1] == DELAYED_GENERIC_TICKS for t in fake_ib.subscribed)


def test_fetcher_live_opra_hook_and_pacing_cooldown() -> None:
    live_settings = Settings(
        ibkr=IBKRSettings(
            market_data_mode="LIVE",
            default_market_data_type=1,
            fallback_market_data_type=2,
        )
    )
    fake_ib = FakeChainIB()
    client = IBKRBrokerClient(live_settings, ib_factory=lambda: fake_ib)
    sleeps: list[float] = []

    async def _record_sleep(sec: float) -> None:
        sleeps.append(sec)

    fetcher = PagedOptionChainFetcher(client, live_settings, sleep=_record_sleep)

    def _live_factory(contract: Any, _ticks: str) -> Any:
        # Trigger pacing warning 100 during page 1
        if contract.conId == 1:
            fake_ib.errorEvent.emit(-1, 100, "Max rate of messages exceeded", None)
        return SimpleNamespace(
            contract=contract,
            bid=6.0,
            ask=6.2,
            last=6.1,
            close=6.0,
            volume=50,
            callOpenInterest=300,
            putOpenInterest=300,
            modelGreeks=OptionComputation(
                tickAttrib=0, impliedVol=0.35, delta=0.5, gamma=0.04, vega=0.2, theta=-0.1
            ),
        )

    fake_ib.ticker_factory = _live_factory
    contracts = [
        Option("NVDA", "20261211", float(100 + i), "C", "SMART", conId=i + 1) for i in range(85)
    ]
    tickers, pages_fetched = run_coro(fetcher.fetch_pages(contracts))

    assert pages_fetched == 2
    assert len(tickers) == 85
    assert all(t[1] == LIVE_OPRA_GENERIC_TICKS for t in fake_ib.subscribed)
    assert fetcher.active_cooldown_sec == PACING_COOLDOWN_SEC
    assert PACING_COOLDOWN_SEC in sleeps


def test_end_to_end_fetch_option_chain_multi_page() -> None:
    fake_ib = FakeChainIB()
    now = datetime(2026, 11, 11, 15, 30, 0, tzinfo=UTC)
    market_date = date(2026, 11, 11)
    # 30 and 120 DTE are retained, 125 drops, 60 shares ISO week with Fri 58 -> 7 weekly expiries
    expirations = [
        (market_date + timedelta(days=d)).strftime("%Y%m%d")
        for d in (30, 35, 37, 43, 50, 58, 60, 93, 120, 125)
    ]
    strikes = [float(s) for s in range(110, 175, 5)]  # 11 in +-20% -> 7 * 11 * 2 = 154 contracts
    fake_ib.chains_result = [
        SimpleNamespace(
            exchange="SMART",
            tradingClass="NVDA",
            multiplier="100",
            expirations=expirations,
            strikes=strikes,
        )
    ]

    def _ticker_factory(contract: Any, _ticks: str) -> Any:
        if getattr(contract, "secType", "") == "STK":
            return SimpleNamespace(contract=contract, bid=139.9, ask=140.1, last=140.0, close=139.5)
        return SimpleNamespace(
            contract=contract,
            bid=5.0,
            ask=5.4,
            last=5.2,
            close=5.1,
            volume=80,
            callOpenInterest=-1,
            putOpenInterest=-1,
            modelGreeks=None,
        )

    fake_ib.ticker_factory = _ticker_factory
    client = IBKRBrokerClient(Settings(), ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(client, clock=lambda: now, sleep=noop_sleep)

    result = run_coro(fetcher.fetch_option_chain("NVDA", range_pct=0.20, strike_step=5.0))
    assert result.snapshot_id == "NVDA_20261111_153000"
    assert [m.dte for m in result.plan.expirations] == [30, 37, 43, 50, 58, 93, 120]
    assert result.pages_fetched == 2  # 154 contracts -> 80 + 74
    assert len(result.rows) == 154
    assert len(fake_ib.subscribed) == len(fake_ib.cancelled)
    assert all(r.greeks_source == "NONE" for r in result.rows)
    assert all(r.mark_price == pytest.approx(5.2) for r in result.rows)


def test_qualify_option_contracts_emits_notice_on_partial_reject() -> None:
    fake_ib = FakeChainIB()
    market_date = date(2026, 11, 11)
    exps = [(market_date + timedelta(days=37)).strftime("%Y%m%d")]
    fake_ib.chains_result = [
        SimpleNamespace(
            exchange="SMART",
            tradingClass="NVDA",
            multiplier="100",
            expirations=exps,
            strikes=[135.0, 140.0, 145.0],
        )
    ]

    def _partial_qualify(*contracts: Any) -> list[Any]:
        # Simulate underlying qualification succeeding cleanly, but rejecting 1 option contract.
        if len(contracts) == 1 and getattr(contracts[0], "secType", "") == "STK":
            contracts[0].conId = 4815
            return [contracts[0]]
        kept: list[Any] = []
        for idx, c in enumerate(contracts):
            if idx == 0:
                c.conId = 0  # dropped by IBKR Error 200
                continue
            c.conId = 9000 + idx
            kept.append(c)
        return kept

    fake_ib.qualify_handler = _partial_qualify
    fake_ib.ticker_factory = lambda c, _t: (
        SimpleNamespace(contract=c, bid=139.9, ask=140.1, last=140.0, close=139.8)
        if getattr(c, "secType", "") == "STK"
        else SimpleNamespace(
            contract=c,
            bid=5.0,
            ask=5.4,
            last=5.2,
            close=5.1,
            volume=20,
            callOpenInterest=100,
            putOpenInterest=100,
            modelGreeks=None,
        )
    )
    client = IBKRBrokerClient(Settings(), ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(
        client,
        clock=lambda: datetime(2026, 11, 11, 15, 30, 0, tzinfo=UTC),
        sleep=noop_sleep,
    )
    res = run_coro(fetcher.fetch_option_chain("NVDA", range_pct=0.20, strike_step=5.0))
    assert len(res.rows) == 5  # 6 candidates minus 1 rejected
    assert any("filtered out 1 unqualified" in n.lower() for n in res.notices)


def test_fetcher_burst_pacing_yields_and_mid_batch_disconnect_raises_gateway_error() -> None:
    fake_ib = FakeChainIB()
    client = IBKRBrokerClient(Settings(), ib_factory=lambda: fake_ib)
    run_coro(client.ensure_connected())
    sleeps: list[float] = []

    async def _rec_sleep(sec: float) -> None:
        sleeps.append(sec)

    fetcher = PagedOptionChainFetcher(client, sleep=_rec_sleep)
    contracts = [
        Option("NVDA", "20261211", float(100 + i), "C", "SMART", conId=i + 1)
        for i in range(PAGE_PACING_CHUNK_SIZE * 2 + 5)
    ]
    tickers, pages = run_coro(fetcher.fetch_pages(contracts))
    assert pages == 1
    assert len(tickers) == len(contracts)
    # 3 chunks during subscribe (idx 0, 20, 40) + 3 chunks during cancel = 6 pacing pauses
    assert sleeps.count(PAGE_PACING_PAUSE_SEC) == 6
    assert len(fake_ib.cancelled) == len(contracts)

    # Now simulate a mid-batch socket drop inside reqMktData / poll loop -> GatewayConnectionError
    fake_ib2 = FakeChainIB()
    client2 = IBKRBrokerClient(Settings(), ib_factory=lambda: fake_ib2)
    run_coro(client2.ensure_connected())
    fake_ib2.errorEvent.emit(-1, 1100, "Connectivity between IB and Trader Workstation lost", None)

    def _drop_factory(contract: Any, _ticks: str) -> Any:
        if contract.conId == 3:
            fake_ib2._connected = False
            raise ConnectionResetError("connection lost mid-page")
        return SimpleNamespace(contract=contract, bid=5.0, ask=5.2, last=5.1, close=5.0)

    fake_ib2.ticker_factory = _drop_factory
    fetcher2 = PagedOptionChainFetcher(client2, sleep=noop_sleep)
    with pytest.raises(GatewayConnectionError, match=r"market-data collection.*IBKR 1100"):
        run_coro(fetcher2._fetch_page_delayed(contracts[:5]))
    assert not client2.is_connected
    # Already-subscribed contracts prior to socket failure are still cancelled cleanly
    assert fake_ib2.cancelled == contracts[:2]


def test_cancel_paced_cancels_all_contracts_on_cancelled_error() -> None:
    fake_ib = FakeChainIB()
    client = IBKRBrokerClient(Settings(), ib_factory=lambda: fake_ib)
    run_coro(client.ensure_connected())

    calls = 0

    async def _cancel_sleep(_sec: float) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise asyncio.CancelledError()

    fetcher = PagedOptionChainFetcher(client, sleep=_cancel_sleep)
    contracts = [
        Option("NVDA", "20261211", float(100 + i), "C", "SMART", conId=i + 1)
        for i in range(PAGE_PACING_CHUNK_SIZE + 5)
    ]
    with pytest.raises(asyncio.CancelledError):
        run_coro(fetcher._cancel_paced(contracts))
    assert len(fake_ib.cancelled) == len(contracts)


def test_fetch_exact_contracts_quotes_dedupes_and_skips_expired() -> None:
    fake_ib = FakeChainIB()
    now = datetime(2026, 11, 11, 15, 30, 0, tzinfo=UTC)
    live_exp = "2026-12-18"
    live_ib_exp = "20261218"
    expired_exp = "2026-11-06"

    def _qualify(*contracts: Any) -> list[Any]:
        out: list[Any] = []
        for idx, c in enumerate(contracts, start=1):
            if c.secType == "STK":
                c.conId = 4815
            elif int(getattr(c, "conId", 0) or 0) <= 0:
                c.conId = 9000 + idx
            out.append(c)
        return out

    fake_ib.qualify_handler = _qualify
    fake_ib.ticker_factory = lambda c, _ticks: (
        SimpleNamespace(contract=c, bid=139.9, ask=140.1, last=140.0, close=139.5)
        if c.secType == "STK"
        else SimpleNamespace(
            contract=c,
            bid=2.40,
            ask=2.60,
            last=2.50,
            close=2.30,
            volume=50,
            callOpenInterest=200,
            putOpenInterest=200,
            modelGreeks=OptionComputation(
                tickAttrib=0, impliedVol=0.45, delta=0.32, gamma=0.02, theta=-0.05, vega=0.14
            ),
        )
    )

    client = IBKRBrokerClient(Settings(), ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(client, clock=lambda: now, sleep=noop_sleep)

    specs = [
        ExactContractSpec(option_conid=0, expiry=live_exp, strike=130.0, right="P"),
        # Duplicate leg with known conId should win deduplication so only 1 option is queried
        ExactContractSpec(option_conid=7701, expiry=live_exp, strike=130.0, right="P"),
        ExactContractSpec(option_conid=7702, expiry=live_exp, strike=125.0, right="P"),
        ExactContractSpec(option_conid=7703, expiry=expired_exp, strike=120.0, right="P"),
    ]
    res = run_coro(fetcher.fetch_exact_contracts("NVDA", specs, underlying_conid=4815))
    assert res.underlying_price == pytest.approx(140.0)
    assert res.spot_source == "LAST"
    assert len(res.rows) == 2
    assert {r.option_conid for r in res.rows} == {7701, 7702}
    assert {r.expiry for r in res.rows} == {live_exp}
    assert len(res.missing) == 1
    assert res.missing[0].expiry == expired_exp
    assert all(
        c.lastTradeDateOrContractMonth == live_ib_exp
        for c in fake_ib.cancelled
        if c.secType == "OPT"
    )

    with pytest.raises(InvalidTickerError):
        run_coro(fetcher.fetch_exact_contracts("../BAD", specs))
    with pytest.raises(OptionChainFetchError, match="No contracts"):
        run_coro(fetcher.fetch_exact_contracts("NVDA", []))
    with pytest.raises(OptionChainFetchError, match="expired"):
        run_coro(
            fetcher.fetch_exact_contracts(
                "NVDA",
                [ExactContractSpec(option_conid=7703, expiry=expired_exp, strike=120.0, right="P")],
                4815,
            )
        )
    cap = fetcher.max_contracts_per_page * fetcher.max_pages_per_refresh
    too_many = [
        ExactContractSpec(option_conid=1000 + i, expiry=live_exp, strike=100.0 + i, right="C")
        for i in range(cap + 1)
    ]
    with pytest.raises(PacingViolationError):
        run_coro(fetcher.fetch_exact_contracts("NVDA", too_many, underlying_conid=4815))

    # Real-quote helper sanity (recognizes delayedBid/delayedAsk too)
    assert has_real_quote(SimpleNamespace(delayedBid=1.2, delayedAsk=None, close=1.0))
    assert not has_real_quote(SimpleNamespace(bid=None, ask=None, last=1.0, close=1.0))
    assert (
        empty_real_quote_ratio([SimpleNamespace(close=1.0), SimpleNamespace(bid=1.0, ask=1.2)])
        == 0.5
    )


def test_two_pass_sequential_short_dte_fetch_merges_and_cleans_up() -> None:
    fake_ib = FakeChainIB()
    now = datetime(2026, 11, 13, 15, 30, 0, tzinfo=UTC)  # Friday 2026-11-13
    mkt = date(2026, 11, 13)
    exps = [(mkt + timedelta(days=d)).strftime("%Y%m%d") for d in (0, 7, 14, 28, 35, 63)]
    strikes = [135.0, 140.0, 145.0]
    fake_ib.chains_result = [
        SimpleNamespace(
            exchange="SMART",
            tradingClass="NVDA",
            multiplier="100",
            expirations=exps,
            strikes=strikes,
        )
    ]

    active_opt_lines: set[int] = set()
    max_concurrent_opt_lines = 0
    stk_sub_count = 0
    orig_req = fake_ib.reqMktData
    orig_cancel = fake_ib.cancelMktData

    def _tracking_req(contract: Any, genericTickList: str = "", *args: Any, **kwargs: Any) -> Any:  # noqa: N803
        nonlocal max_concurrent_opt_lines, stk_sub_count
        if getattr(contract, "secType", "") == "STK":
            stk_sub_count += 1
        else:
            active_opt_lines.add(int(getattr(contract, "conId", 0)))
            max_concurrent_opt_lines = max(max_concurrent_opt_lines, len(active_opt_lines))
        return orig_req(contract, genericTickList, *args, **kwargs)

    def _tracking_cancel(contract: Any) -> None:
        if getattr(contract, "secType", "") != "STK":
            active_opt_lines.discard(int(getattr(contract, "conId", 0)))
        orig_cancel(contract)

    fake_ib.reqMktData = _tracking_req  # type: ignore[method-assign]
    fake_ib.cancelMktData = _tracking_cancel  # type: ignore[method-assign]
    fake_ib.ticker_factory = lambda c, _t: (
        SimpleNamespace(contract=c, bid=139.9, ask=140.1, last=140.0, close=139.8)
        if getattr(c, "secType", "") == "STK"
        else SimpleNamespace(
            contract=c,
            bid=4.0,
            ask=4.4,
            last=4.2,
            close=4.1,
            volume=50,
            callOpenInterest=100,
            putOpenInterest=100,
            modelGreeks=None,
        )
    )

    client = IBKRBrokerClient(Settings(), ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(client, clock=lambda: now, sleep=noop_sleep)

    res = run_coro(
        fetcher.fetch_option_chain("NVDA", range_pct=0.20, strike_step=5.0, include_short_dte=True)
    )
    # 1 spot lookup total (Pass 2 reused Pass 1 underlying/spot/chains); zero active lines remain.
    assert stk_sub_count == 1
    assert active_opt_lines == set()
    # Pass 1 had 2 exp * 3 strikes * 2 = 12 contracts; Pass 2 had 4 exp * 3 * 2 = 24 contracts.
    assert res.primary_contract_count == 12
    assert res.short_dte_contract_count == 24
    assert res.short_dte_range == (0, 29)
    assert len(res.rows) == 36
    assert max_concurrent_opt_lines <= 24
    assert sorted({r.dte for r in res.rows}) == [0, 7, 14, 28, 35, 63]
    # All merged rows carry unified snapshot metadata and (expiry, strike, right) sort.
    assert {r.snapshot_id for r in res.rows} == {res.snapshot_id}
    assert {r.snapshot_ts_utc for r in res.rows} == {res.snapshot_ts_utc}
    assert {r.market_date for r in res.rows} == {res.market_date}
    assert {r.underlying_price for r in res.rows} == {140.0}
    assert res.rows == sorted(res.rows, key=lambda r: (r.expiry, r.strike, r.right))
    assert any(
        "Synced 30\u2013120d (12 contracts) + 0\u201329d for Backtest (24 contracts) "
        "-> 36 total archived" in n
        for n in res.notices
    )


def test_two_pass_boundary_clamping_and_nonfatal_pass2_error() -> None:
    fake_ib = FakeChainIB()
    now = datetime(2026, 11, 13, 15, 30, 0, tzinfo=UTC)
    mkt = date(2026, 11, 13)
    # Only DTE 30 and 37 exist (nothing in [0, 29])
    exps = [(mkt + timedelta(days=d)).strftime("%Y%m%d") for d in (30, 37)]
    fake_ib.chains_result = [
        SimpleNamespace(
            exchange="SMART",
            tradingClass="NVDA",
            multiplier="100",
            expirations=exps,
            strikes=[135.0, 140.0, 145.0],
        )
    ]
    fake_ib.ticker_factory = lambda c, _t: (
        SimpleNamespace(contract=c, bid=139.9, ask=140.1, last=140.0, close=139.8)
        if getattr(c, "secType", "") == "STK"
        else SimpleNamespace(contract=c, bid=5.0, ask=5.2, last=5.1, close=5.0, volume=10)
    )

    client = IBKRBrokerClient(Settings(), ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(client, clock=lambda: now, sleep=noop_sleep)

    # Even with short_dte_max=30, boundary clamps to 29 -> no double-fetch of DTE 30.
    res = run_coro(
        fetcher.fetch_option_chain(
            "NVDA",
            range_pct=0.20,
            strike_step=5.0,
            include_short_dte=True,
            short_dte_min=0,
            short_dte_max=30,
        )
    )
    assert res.primary_contract_count == 12
    assert res.short_dte_contract_count == 0
    assert len(res.rows) == 12
    assert any("Backtest short-DTE [0, 29] sync skipped" in n for n in res.notices)

    # Explicit dte_min=0..120 skips Pass 2 completely so no duplicate fetch occurs.
    res_wide = run_coro(
        fetcher.fetch_option_chain(
            "NVDA", range_pct=0.20, strike_step=5.0, dte_min=0, dte_max=120, include_short_dte=True
        )
    )
    assert res_wide.short_dte_range is None
    assert not any("sync skipped" in n for n in res_wide.notices)


def test_two_pass_propagates_disconnect_and_cancelled_errors() -> None:
    fake_ib = FakeChainIB()
    now = datetime(2026, 11, 13, 15, 30, 0, tzinfo=UTC)
    mkt = date(2026, 11, 13)
    exps = [(mkt + timedelta(days=d)).strftime("%Y%m%d") for d in (7, 37)]
    fake_ib.chains_result = [
        SimpleNamespace(
            exchange="SMART",
            tradingClass="NVDA",
            multiplier="100",
            expirations=exps,
            strikes=[140.0],
        )
    ]

    def _drop_on_short_dte(contract: Any, _ticks: str) -> Any:
        if getattr(contract, "secType", "") == "STK":
            return SimpleNamespace(contract=contract, bid=139.9, ask=140.1, last=140.0, close=139.8)
        if str(getattr(contract, "lastTradeDateOrContractMonth", "")) == exps[0]:
            fake_ib._connected = False
            raise ConnectionResetError("socket dropped during pass 2")
        return SimpleNamespace(contract=contract, bid=5.0, ask=5.2, last=5.1, close=5.0)

    fake_ib.ticker_factory = _drop_on_short_dte
    client = IBKRBrokerClient(Settings(), ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(client, clock=lambda: now, sleep=noop_sleep)

    with pytest.raises(GatewayConnectionError):
        run_coro(
            fetcher.fetch_option_chain(
                "NVDA", range_pct=0.20, strike_step=5.0, include_short_dte=True
            )
        )


def test_merge_and_dedupe_rows_prefers_better_quote_then_pass1() -> None:
    from src.broker.fetcher import _merge_and_dedupe_rows
    from src.storage.schema import OptionContractRow

    def _make_row(
        dte: int, expiry: str, bid: float | None, ask: float | None, conid: int
    ) -> OptionContractRow:
        return OptionContractRow(
            snapshot_id="NVDA_20261113_153000",
            snapshot_ts_utc="2026-11-13T15:30:00Z",
            market_date="2026-11-13",
            market_data_type=3,
            underlying="NVDA",
            underlying_conid=4815,
            underlying_price=140.0,
            option_conid=conid,
            expiry=expiry,
            dte=dte,
            strike=140.0,
            moneyness_pct=0.0,
            right="C",
            bid=bid,
            ask=ask,
            last=None,
            close=2.0,
            volume=10,
            open_interest=50,
            iv=None,
            delta=None,
            gamma=None,
            theta=None,
            vega=None,
            greeks_source="NONE",
        )

    p1 = [_make_row(30, "2026-12-13", None, None, 101)]
    p2 = [_make_row(30, "2026-12-13", 3.1, 3.3, 102), _make_row(0, "2026-11-13", 1.1, 1.2, 103)]
    merged = _merge_and_dedupe_rows(p1, p2)
    assert [r.option_conid for r in merged] == [103, 102]  # sorted by expiry; better quote wins

    p1_good = [_make_row(30, "2026-12-13", 3.0, 3.2, 201)]
    p2_tie = [_make_row(30, "2026-12-13", 3.1, 3.3, 202)]
    merged_tie = _merge_and_dedupe_rows(p1_good, p2_tie)
    assert [r.option_conid for r in merged_tie] == [201]  # Pass 1 wins tie


# ------------------------------------------------- partial capture (progress collector)
_PROGRESS_NOW = datetime(2026, 11, 13, 15, 30, 0, tzinfo=UTC)  # Friday 2026-11-13


def _small_page_settings() -> Settings:
    # 6 contracts/page: Pass 1 (DTE 35, 63) = 2 pages, Pass 2 (DTE 0, 7, 14, 28) = 4 pages.
    return Settings(options_chain=OptionsChainSettings(max_contracts_per_page=6))


def _two_pass_fake_ib() -> FakeChainIB:
    fake_ib = FakeChainIB()
    mkt = date(2026, 11, 13)
    exps = [(mkt + timedelta(days=d)).strftime("%Y%m%d") for d in (0, 7, 14, 28, 35, 63)]
    fake_ib.chains_result = [
        SimpleNamespace(
            exchange="SMART",
            tradingClass="NVDA",
            multiplier="100",
            expirations=exps,
            strikes=[135.0, 140.0, 145.0],
        )
    ]
    return fake_ib


def _stk_ticker(contract: Any) -> Any:
    return SimpleNamespace(contract=contract, bid=139.9, ask=140.1, last=140.0, close=139.8)


def _opt_ticker(contract: Any, *, quoted: bool = True) -> Any:
    if not quoted:
        return SimpleNamespace(contract=contract, bid=None, ask=None, last=None, close=None)
    return SimpleNamespace(
        contract=contract,
        bid=4.0,
        ask=4.4,
        last=4.2,
        close=4.1,
        volume=50,
        callOpenInterest=100,
        putOpenInterest=100,
        modelGreeks=None,
    )


def _assert_every_line_cancelled(fake_ib: FakeChainIB) -> None:
    subscribed = Counter(id(sub[0]) for sub in fake_ib.subscribed)
    cancelled = Counter(id(c) for c in fake_ib.cancelled)
    assert subscribed == cancelled


def test_progress_collector_equals_result_on_success() -> None:
    fake_ib = _two_pass_fake_ib()
    fake_ib.ticker_factory = lambda c, _t: _stk_ticker(c) if c.secType == "STK" else _opt_ticker(c)
    client = IBKRBrokerClient(_small_page_settings(), ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(client, clock=lambda: _PROGRESS_NOW, sleep=noop_sleep)
    progress = ChainFetchProgress()
    progress.notices.append("stale notice from an older fetch")

    res = run_coro(
        fetcher.fetch_option_chain(
            "NVDA", range_pct=0.20, strike_step=5.0, include_short_dte=True, progress=progress
        )
    )
    assert progress.completed is True
    assert progress.plan is res.plan
    assert progress.short_plan is not None
    assert progress.short_dte_range == (0, 29)
    assert progress.context is not None
    assert progress.pages_finished == res.pages_fetched == 6
    assert progress.contracts_finished == 36
    assert progress.rows(progress.context) == res.rows
    assert progress.page_quote_counts() == res.page_quote_counts
    assert "stale notice from an older fetch" not in progress.notices
    assert res.partial is False
    _assert_every_line_cancelled(fake_ib)

    # Building a "partial" from a complete collector yields the very same rows.
    partial = fetcher.build_partial_result(progress)
    assert partial is not None
    assert partial.partial is True
    assert partial.rows == res.rows
    assert partial.snapshot_id == res.snapshot_id

    # Single pass (no Pass 2): rows stay in fetch order exactly like the normal result.
    res1 = run_coro(
        fetcher.fetch_option_chain("NVDA", range_pct=0.20, strike_step=5.0, progress=progress)
    )
    reused: Any = progress
    assert reused.short_plan is None
    assert reused.pages_finished == 2
    assert reused.context is not None
    assert reused.rows(reused.context) == res1.rows


def test_progress_keeps_finished_pages_when_pass2_is_cancelled_mid_page() -> None:
    fake_ib = _two_pass_fake_ib()
    opt_subs = 0
    in_flight: list[Any] = []

    def _factory(contract: Any, _ticks: str) -> Any:
        nonlocal opt_subs
        if contract.secType == "STK":
            return _stk_ticker(contract)
        opt_subs += 1
        if opt_subs == 19:  # first line of Pass 2 page 2 (12 Pass 1 + 6 Pass 2 page 1 before)
            task = asyncio.current_task()
            assert task is not None
            task.cancel()  # real task cancellation, delivered at the page's next await (poll)
        if opt_subs >= 19:
            in_flight.append(contract)
            return _opt_ticker(contract, quoted=False)
        return _opt_ticker(contract)

    fake_ib.ticker_factory = _factory

    async def _yield(_sec: float) -> None:
        await asyncio.sleep(0)

    client = IBKRBrokerClient(_small_page_settings(), ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(client, clock=lambda: _PROGRESS_NOW, sleep=_yield)
    progress = ChainFetchProgress()

    with pytest.raises(asyncio.CancelledError):
        run_virtual_loop(
            fetcher.fetch_option_chain(
                "NVDA", range_pct=0.20, strike_step=5.0, include_short_dte=True, progress=progress
            )
        )

    # Cleanup ran on CancelledError: every opened line (incl. the in-flight page) was cancelled.
    assert len(in_flight) == 6
    _assert_every_line_cancelled(fake_ib)
    assert all(any(c is f for c in fake_ib.cancelled) for f in in_flight)
    assert client._link_scope_since is None

    # Collector: 2 finished Pass 1 pages + 1 finished Pass 2 page; the in-flight page is absent.
    assert progress.completed is False
    assert progress.pages_finished == 3
    assert progress.contracts_finished == 18
    partial = fetcher.build_partial_result(progress)
    assert partial is not None
    assert partial.partial is True
    assert partial.primary_contract_count == 12
    assert partial.short_dte_contract_count == 6
    assert partial.short_dte_range == (0, 29)
    assert partial.pages_fetched == 3
    assert len(partial.rows) == 18
    assert sorted({r.dte for r in partial.rows}) == [0, 35, 63]
    in_flight_keys = {_contract_key(c) for c in in_flight}
    assert not in_flight_keys & {(r.expiry, round(r.strike, 4), r.right) for r in partial.rows}
    # Pass 2 rows share the Pass 1 snapshot context (unified snapshot metadata).
    assert progress.context is not None
    assert {r.snapshot_id for r in partial.rows} == {progress.context.snapshot_id}
    assert partial.plan is progress.plan
    assert any("Partial snapshot: kept 18 contract(s) from 3" in n for n in partial.notices)


def test_upstream_loss_mid_page_fails_fast_and_keeps_finished_pages() -> None:
    fake_ib = _two_pass_fake_ib()
    opt_subs = 0
    polls: list[float] = []

    def _factory(contract: Any, _ticks: str) -> Any:
        nonlocal opt_subs
        if contract.secType == "STK":
            return _stk_ticker(contract)
        opt_subs += 1
        if opt_subs == 7:  # first line of Pass 1 page 2: the Gateway loses its upstream
            fake_ib.errorEvent.emit(-1, 1100, "Connectivity between IB and TWS lost", None)
        return _opt_ticker(contract, quoted=opt_subs < 7)

    async def _rec_sleep(sec: float) -> None:
        polls.append(sec)

    fake_ib.ticker_factory = _factory
    settings = Settings(
        options_chain=OptionsChainSettings(
            max_contracts_per_page=6,
            page_poll_interval_sec=0.17,
        )
    )
    client = IBKRBrokerClient(settings, ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(client, clock=lambda: _PROGRESS_NOW, sleep=_rec_sleep)
    progress = ChainFetchProgress()

    with pytest.raises(GatewayConnectionError) as exc_info:
        run_coro(
            fetcher.fetch_option_chain(
                "NVDA", range_pct=0.20, strike_step=5.0, include_short_dte=True, progress=progress
            )
        )
    assert not isinstance(exc_info.value, GatewayTimeoutError)
    assert "lost its upstream connection during market-data collection (6 contracts)" in str(
        exc_info.value
    )
    assert "IBKR 1100" in str(exc_info.value)
    # Fast-fail: the empty page was not polled for the full window (no poll-interval sleeps).
    assert settings.options_chain.page_poll_interval_sec not in polls
    # Upstream loss alone keeps the local socket; all lines are closed; 1 page was kept.
    assert client.is_connected
    _assert_every_line_cancelled(fake_ib)
    assert opt_subs == 12
    assert progress.pages_finished == 1
    partial = fetcher.build_partial_result(progress)
    assert partial is not None
    assert len(partial.rows) == 6
    assert partial.primary_contract_count == 6
    assert partial.short_dte_contract_count == 0
    assert partial.short_dte_range is None
    assert {r.dte for r in partial.rows} == {35}

    # No page finished -> nothing to save.
    empty = ChainFetchProgress()
    assert fetcher.build_partial_result(empty) is None
    empty.plan = partial.plan
    assert fetcher.build_partial_result(empty) is None


def test_upstream_loss_during_exact_prefetch_propagates_instead_of_fallback() -> None:
    fake_ib = _two_pass_fake_ib()
    fake_ib.ticker_factory = lambda c, _t: _stk_ticker(c) if c.secType == "STK" else _opt_ticker(c)

    def _details(_probe: Any) -> list[Any]:
        fake_ib.errorEvent.emit(-1, 2110, "Connectivity between TWS and server is broken", None)
        return []

    fake_ib.contract_details_handler = _details
    client = IBKRBrokerClient(
        Settings(options_chain=OptionsChainSettings(prefetch_exact_strikes=True)),
        ib_factory=lambda: fake_ib,
    )
    fetcher = PagedOptionChainFetcher(client, clock=lambda: _PROGRESS_NOW, sleep=noop_sleep)
    progress = ChainFetchProgress()
    with pytest.raises(GatewayConnectionError, match=r"exact contract prefetch.*IBKR 2110"):
        run_coro(
            fetcher.fetch_option_chain("NVDA", range_pct=0.20, strike_step=5.0, progress=progress)
        )
    assert progress.plan is None
    assert fetcher.build_partial_result(progress) is None
    _assert_every_line_cancelled(fake_ib)  # the spot line was closed


def test_stage_timeout_in_fetch_raises_gateway_timeout_error_with_cleanup() -> None:
    fake_ib = _two_pass_fake_ib()
    fake_ib.ticker_factory = lambda c, _t: _stk_ticker(c) if c.secType == "STK" else _opt_ticker(c)
    settings = Settings(
        ibkr=IBKRSettings(request_timeout_sec=5.0),
        options_chain=OptionsChainSettings(max_contracts_per_page=6),
    )
    orig_qualify = fake_ib.qualifyContractsAsync

    async def _qualify(*contracts: Any) -> list[Any]:
        if contracts and contracts[0].secType == "OPT":
            await asyncio.get_running_loop().create_future()  # never answered
        return await orig_qualify(*contracts)

    fake_ib.qualifyContractsAsync = _qualify  # type: ignore[method-assign]
    client = IBKRBrokerClient(settings, ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(client, clock=lambda: _PROGRESS_NOW, sleep=noop_sleep)
    progress = ChainFetchProgress()
    with pytest.raises(
        GatewayTimeoutError, match=r"contract qualification \(6 contracts\) within 5 s"
    ):
        run_virtual_loop(
            fetcher.fetch_option_chain("NVDA", range_pct=0.20, strike_step=5.0, progress=progress)
        )
    assert progress.plan is not None  # plan kept for metadata, but no page finished
    assert fetcher.build_partial_result(progress) is None
    assert not client.is_connected
    assert client.connection_state == "timeout_reset"
    assert "contract qualification (6 contracts)" in (client.connection_notice or "")
    _assert_every_line_cancelled(fake_ib)


def test_qualify_option_contracts_chunks_above_ten_with_pacing() -> None:
    fake_ib = FakeChainIB()
    market_date = date(2026, 11, 11)
    exps = [(market_date + timedelta(days=37)).strftime("%Y%m%d")]
    strikes = [125.0, 130.0, 135.0, 140.0, 145.0, 150.0, 155.0]
    fake_ib.chains_result = [
        SimpleNamespace(
            exchange="SMART",
            tradingClass="NVDA",
            multiplier="100",
            expirations=exps,
            strikes=strikes,
        )
    ]
    opt_batch_sizes: list[int] = []
    sleeps: list[float] = []
    orig_qualify = fake_ib.qualifyContractsAsync

    async def _track_qualify(*contracts: Any) -> list[Any]:
        if contracts and getattr(contracts[0], "secType", "") == "OPT":
            opt_batch_sizes.append(len(contracts))
        return await orig_qualify(*contracts)

    async def _rec_sleep(sec: float) -> None:
        sleeps.append(sec)

    fake_ib.qualifyContractsAsync = _track_qualify  # type: ignore[method-assign]
    fake_ib.ticker_factory = lambda c, _t: (
        SimpleNamespace(contract=c, bid=139.9, ask=140.1, last=140.0, close=139.8)
        if getattr(c, "secType", "") == "STK"
        else SimpleNamespace(
            contract=c,
            bid=5.0,
            ask=5.4,
            last=5.2,
            close=5.1,
            volume=20,
            callOpenInterest=100,
            putOpenInterest=100,
            modelGreeks=None,
        )
    )
    client = IBKRBrokerClient(Settings(), ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(
        client,
        clock=lambda: datetime(2026, 11, 11, 15, 30, 0, tzinfo=UTC),
        sleep=_rec_sleep,
    )
    res = run_coro(fetcher.fetch_option_chain("NVDA", range_pct=0.20, strike_step=5.0))
    assert opt_batch_sizes == [QUALIFY_CHUNK_SIZE, 14 - QUALIFY_CHUNK_SIZE]
    assert QUALIFY_CHUNK_PAUSE_SEC in sleeps
    assert len(res.rows) == 14


def test_known_conids_seeded_and_reused_across_dte_shift_and_pass2() -> None:
    fake_ib = FakeChainIB()
    clock_state = [datetime(2026, 11, 11, 15, 30, 0, tzinfo=UTC)]
    exp_pass1 = "20261218"  # 37 DTE on Nov 11, 36 DTE on Nov 12
    exp_pass2 = "20261120"  # 9 DTE on Nov 11, 8 DTE on Nov 12
    fake_ib.chains_result = [
        SimpleNamespace(
            exchange="SMART",
            tradingClass="NVDA",
            multiplier="100",
            expirations=[exp_pass2, exp_pass1],
            strikes=[135.0, 140.0],
        )
    ]
    fake_ib.ticker_factory = lambda c, _t: _stk_ticker(c) if c.secType == "STK" else _opt_ticker(c)

    qualified_calls: list[list[tuple[str, float, str]]] = []
    next_conid = 50_000

    async def _track_qualify(*contracts: Any) -> list[Any]:
        nonlocal next_conid
        if contracts and getattr(contracts[0], "secType", "") == "OPT":
            qualified_calls.append(
                [
                    (
                        str(c.lastTradeDateOrContractMonth),
                        float(c.strike),
                        str(c.right),
                    )
                    for c in contracts
                ]
            )
            for c in contracts:
                next_conid += 1
                c.conId = next_conid
            return list(contracts)
        for c in contracts:
            c.conId = 4815
        return list(contracts)

    fake_ib.qualifyContractsAsync = _track_qualify  # type: ignore[method-assign]

    seed_calls: list[str] = []

    def _loader(sym: str) -> dict[tuple[str, float, str], int]:
        seed_calls.append(sym)
        return {
            (exp_pass1, 140.0, "C"): 77_001,
            (exp_pass1, 140.0, "P"): 77_002,
        }

    client = IBKRBrokerClient(Settings(), ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(
        client,
        clock=lambda: clock_state[0],
        sleep=noop_sleep,
        known_conids_loader=_loader,
    )

    # Pull 1 (Day 1, DTE=37 / 9): 140 C/P from disk seed are skipped; 135 C/P and Pass 2 qualify.
    res1 = run_coro(
        fetcher.fetch_option_chain("NVDA", range_pct=0.20, strike_step=5.0, include_short_dte=True)
    )
    assert seed_calls == ["NVDA"]
    assert len(qualified_calls) == 2  # Pass 1 (135 C/P) + Pass 2 (4 contracts)
    assert sorted(qualified_calls[0]) == [(exp_pass1, 135.0, "C"), (exp_pass1, 135.0, "P")]
    assert len(qualified_calls[1]) == 4
    assert {
        r.option_conid for r in res1.rows if r.expiry == "2026-12-18" and r.strike == 140.0
    } == {
        77_001,
        77_002,
    }

    # Pull 2 (Day 2, DTE shifted 37->36, 9->8): ALL contracts reuse session cache (0 OPT qualifies).
    qualified_calls.clear()
    clock_state[0] = clock_state[0] + timedelta(days=1)
    res2 = run_coro(
        fetcher.fetch_option_chain("NVDA", range_pct=0.20, strike_step=5.0, include_short_dte=True)
    )
    assert seed_calls == ["NVDA"]  # disk seed called only once per session
    assert qualified_calls == []
    assert len(res2.rows) == 8
    assert sorted({r.dte for r in res2.rows}) == [8, 36]


def test_non_standard_trading_class_or_multiplier_ignores_disk_conid_seed() -> None:
    fake_ib = FakeChainIB()
    now = datetime(2026, 11, 11, 15, 30, 0, tzinfo=UTC)
    exp = (now.date() + timedelta(days=37)).strftime("%Y%m%d")
    fake_ib.chains_result = [
        SimpleNamespace(
            exchange="SMART",
            tradingClass="NVDA2",
            multiplier="100",
            expirations=[exp],
            strikes=[140.0],
        )
    ]
    fake_ib.ticker_factory = lambda c, _t: _stk_ticker(c) if c.secType == "STK" else _opt_ticker(c)
    loader_calls: list[str] = []
    qualified_opts: list[int] = []

    async def _track_qualify(*contracts: Any) -> list[Any]:
        for idx, c in enumerate(contracts, start=1):
            if getattr(c, "secType", "") == "OPT":
                qualified_opts.append(int(getattr(c, "conId", 0) or 0))
                c.conId = 88_000 + idx
            else:
                c.conId = 4815
        return list(contracts)

    def _non_std_loader(sym: str) -> dict[tuple[str, float, str], int]:
        loader_calls.append(sym)
        return {(exp, 140.0, "C"): 99_999}

    fake_ib.qualifyContractsAsync = _track_qualify  # type: ignore[method-assign]
    client = IBKRBrokerClient(Settings(), ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(
        client,
        clock=lambda: now,
        sleep=noop_sleep,
        known_conids_loader=_non_std_loader,
    )

    # First pull qualifies NVDA2 via IBKR without touching standard disk seed.
    res1 = run_coro(fetcher.fetch_option_chain("NVDA", range_pct=0.20, strike_step=5.0))
    assert loader_calls == []
    assert qualified_opts == [0, 0]
    assert {r.option_conid for r in res1.rows} == {88_001, 88_002}

    # Second pull in same session still reuses in-session qualified NVDA2 conIds!
    qualified_opts.clear()
    res2 = run_coro(fetcher.fetch_option_chain("NVDA", range_pct=0.20, strike_step=5.0))
    assert qualified_opts == []
    assert {r.option_conid for r in res2.rows} == {88_001, 88_002}


def test_stale_precached_conid_triggers_error_200_self_heal_and_requalifies() -> None:
    fake_ib = FakeChainIB()
    now = datetime(2026, 11, 11, 15, 30, 0, tzinfo=UTC)
    exp = (now.date() + timedelta(days=37)).strftime("%Y%m%d")
    # 3 strikes * 2 rights = 6 contracts -> with max_contracts_per_page=4: Page 1 (4), Page 2 (2).
    strikes = [135.0, 140.0, 145.0]
    fake_ib.chains_result = [
        SimpleNamespace(
            exchange="SMART",
            tradingClass="NVDA",
            multiplier="100",
            expirations=[exp],
            strikes=strikes,
        )
    ]

    stale_conids = {
        (exp, 135.0, "C"): 91_001,
        (exp, 135.0, "P"): 91_002,
        (exp, 140.0, "C"): 91_003,
        (exp, 140.0, "P"): 91_004,
        (exp, 145.0, "C"): 91_005,
        (exp, 145.0, "P"): 91_006,
    }
    seed_calls: list[str] = []
    qualify_batches: list[list[tuple[float, str, int]]] = []
    orig_req = fake_ib.reqMktData

    async def _qualify(*contracts: Any) -> list[Any]:
        if contracts and getattr(contracts[0], "secType", "") == "STK":
            contracts[0].conId = 4815
            return [contracts[0]]
        qualify_batches.append(
            [(float(c.strike), str(c.right), int(getattr(c, "conId", 0) or 0)) for c in contracts]
        )
        kept: list[Any] = []
        for idx, c in enumerate(contracts):
            if float(c.strike) == 145.0 and str(c.right) == "P":
                # Simulate 1 stale/delisted contract rejected by IBKR during re-qualification
                c.conId = 0
                continue
            c.conId = 60_000 + idx
            kept.append(c)
        return kept

    fake_ib.qualifyContractsAsync = _qualify  # type: ignore[method-assign]

    def _req_mkt_data(contract: Any, genericTickList: str = "", *args: Any, **kwargs: Any) -> Any:  # noqa: N803
        ticker = orig_req(contract, genericTickList, *args, **kwargs)
        if (
            getattr(contract, "secType", "") == "OPT"
            and int(getattr(contract, "conId", 0)) >= 91_000
        ):
            fake_ib.errorEvent.emit(
                100, 200, "No security definition has been found for the request", contract
            )
            # Empty quotes for stale conId (must NOT trigger Type 3 -> 4 fallback before heal!)
            return SimpleNamespace(
                contract=contract,
                bid=-1.0,
                ask=-1.0,
                last=-1.0,
                close=-1.0,
                volume=0,
                callOpenInterest=0,
                putOpenInterest=0,
                modelGreeks=None,
            )
        return ticker

    fake_ib.reqMktData = _req_mkt_data  # type: ignore[method-assign]
    fake_ib.ticker_factory = lambda c, _t: _stk_ticker(c) if c.secType == "STK" else _opt_ticker(c)

    def _stale_loader(sym: str) -> dict[tuple[str, float, str], int]:
        seed_calls.append(sym)
        return stale_conids

    settings = Settings(options_chain=OptionsChainSettings(max_contracts_per_page=4))
    client = IBKRBrokerClient(settings, ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(
        client,
        settings,
        clock=lambda: now,
        sleep=noop_sleep,
        known_conids_loader=_stale_loader,
    )

    res = run_coro(fetcher.fetch_option_chain("NVDA", range_pct=0.20, strike_step=5.0))
    # Initial pass skipped qualify; Page 1 hit Error 200 -> reset all 6 unverified conIds & healed!
    assert qualify_batches == [
        [(135.0, "C", 0), (135.0, "P", 0), (140.0, "C", 0), (140.0, "P", 0)],
        [(145.0, "C", 0), (145.0, "P", 0)],
    ]
    assert len(res.rows) == 5  # 6 minus 1 rejected on re-qualify
    assert all(60_000 <= r.option_conid < 60_010 for r in res.rows)
    assert res.market_data_type == 3  # stayed Type 3 instead of false Type 3 -> 4 switch
    assert len(fake_ib.subscribed) == len(fake_ib.cancelled)  # 100% cancel parity incl. failed try
    assert any("error 200" in n.lower() for n in res.notices)
    assert any("filtered out 1 unqualified" in n.lower() for n in res.notices)

    # Subsequent pull in the same session ignores stale disk seed and reuses healed conIds cleanly.
    qualify_batches.clear()
    res2 = run_coro(fetcher.fetch_option_chain("NVDA", range_pct=0.20, strike_step=5.0))
    assert seed_calls == ["NVDA"]
    # Only the rejected (145.0, P) isn't cached, so only that 1 contract tries qualify and drops.
    assert qualify_batches == [[(145.0, "P", 0)]]
    assert len(res2.rows) == 5


def test_fetch_option_chain_forwards_spot_envelope_to_both_passes() -> None:
    fake_ib = FakeChainIB()
    now = datetime(2026, 11, 20, 15, 30, 0, tzinfo=UTC)
    mkt = date(2026, 11, 20)
    exps = [(mkt + timedelta(days=d)).strftime("%Y%m%d") for d in (14, 35)]
    strikes = [float(s) for s in range(95, 250, 5)]
    fake_ib.chains_result = [
        SimpleNamespace(
            exchange="SMART",
            tradingClass="NVDA",
            multiplier="100",
            expirations=exps,
            strikes=strikes,
        )
    ]
    fake_ib.ticker_factory = lambda c, _t: (
        SimpleNamespace(contract=c, bid=124.9, ask=125.1, last=125.0, close=124.8)
        if getattr(c, "secType", "") == "STK"
        else _opt_ticker(c)
    )
    client = IBKRBrokerClient(Settings(), ib_factory=lambda: fake_ib)
    fetcher = PagedOptionChainFetcher(client, clock=lambda: now, sleep=noop_sleep)

    res = run_coro(
        fetcher.fetch_option_chain(
            "NVDA",
            range_pct=0.20,
            strike_step=5.0,
            include_short_dte=True,
            spot_envelope=(125.0, 200.0),
        )
    )
    pass1_strikes = {r.strike for r in res.rows if r.dte == 35}
    pass2_strikes = {r.strike for r in res.rows if r.dte == 14}
    assert 125.0 in pass1_strikes and 205.0 in pass1_strikes
    assert 125.0 in pass2_strikes and 205.0 in pass2_strikes
    assert any("historical spot envelope" in n.lower() for n in res.notices)
