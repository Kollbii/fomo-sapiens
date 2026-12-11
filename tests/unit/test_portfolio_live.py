"""Unit tests for PortfolioLiveService: spot-first <=90 allocation, live ticks, and exclusion."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ib_async import AccountValue, Contract, Position

from src.analytics.strategies import PresetStrategyKind, StrategyLegInput
from src.broker.client import IBKRBrokerClient
from src.broker.corridor import CORRIDOR_MAX_CONTRACTS, DEFAULT_CORRIDOR_MAX_CONTRACTS
from src.core.config import (
    ALLOWED_STREAM_INTERVALS_SEC,
    DEFAULT_STREAM_INTERVAL_SEC,
    CorridorSettings,
    IBKRSettings,
    LedgerSettings,
    PaperTrackerSettings,
    Settings,
    StorageSettings,
    WatchlistSettings,
)
from src.core.exceptions import InvalidRequestError, PortfolioLiveBusyError
from src.services.analyzer import AnalyzerService
from src.services.schemas import (
    PortfolioLiveFrame,
    PortfolioLiveStopResponse,
    ScreenerLiveRequest,
    ScreenerRow,
    ScreenerRunRequest,
    ScreenerRunResponse,
    ScreenerStatusCounts,
    StrategyEvaluateRequest,
)
from src.storage.csv_repository import CSVRepository
from src.storage.ledger_schema import AccountSummarySnapshot, LedgerPositionRow
from tests.support.aio import noop_sleep, run_coro
from tests.support.factories import inline_to_thread, make_chain_df
from tests.support.ib_fakes import FakeChainIB

_NOW = datetime(2026, 11, 12, 16, 0, tzinfo=UTC)
_E1 = (_NOW.date() + timedelta(days=30)).isoformat()
_E2 = (_NOW.date() + timedelta(days=60)).isoformat()


class _PortfolioStreamIB(FakeChainIB):
    """FakeChainIB with ordered sub/cancel tracking plus async account/ledger stubs."""

    def __init__(self) -> None:
        super().__init__()
        self.open_lines: set[tuple[Any, ...]] = set()
        self.double_subscriptions: list[tuple[Any, ...]] = []
        self.stray_cancels: list[tuple[Any, ...]] = []
        self.account_summary_calls = 0
        self.account_summary_result: list[Any] = []
        self.positions_result: list[Any] = []
        self.fills_opt: list[Any] = []
        self.fills_stk: list[Any] = []
        self.spot_prices: dict[str, float] = {}
        self.opt_mids: dict[tuple[str, str, float, str], float] = {}
        self.active_tickers: dict[tuple[Any, ...], Any] = {}
        self.ticker_factory = self._make_ticker

    @staticmethod
    def _key(contract: Any) -> tuple[Any, ...]:
        if getattr(contract, "secType", "") == "STK":
            return ("STK", contract.symbol)
        return (
            contract.symbol,
            contract.lastTradeDateOrContractMonth,
            float(contract.strike),
            contract.right,
        )

    def _make_ticker(self, contract: Any, _ticks: str) -> Any:
        if getattr(contract, "secType", "") == "STK":
            px = self.spot_prices.get(contract.symbol, 100.0)
            return SimpleNamespace(
                contract=contract,
                bid=px - 0.1,
                ask=px + 0.1,
                last=px,
                close=px - 0.5,
            )
        k = (
            contract.symbol,
            contract.lastTradeDateOrContractMonth,
            float(contract.strike),
            contract.right,
        )
        mid = self.opt_mids.get(k, 5.0)
        return SimpleNamespace(
            contract=contract,
            bid=round(max(0.05, mid - 0.1), 2),
            ask=round(mid + 0.1, 2),
            last=mid,
            close=mid,
            volume=200,
            callOpenInterest=800,
            putOpenInterest=750,
            modelGreeks=None,
        )

    def reqMktData(  # noqa: N802
        self,
        contract: Any,
        genericTickList: str = "",  # noqa: N803
        snapshot: bool = False,
        regulatorySnapshot: bool = False,  # noqa: N803
    ) -> Any:
        key = self._key(contract)
        if key in self.open_lines:
            self.double_subscriptions.append(key)
        tk = super().reqMktData(contract, genericTickList, snapshot, regulatorySnapshot)
        self.open_lines.add(key)
        self.active_tickers[key] = tk
        return tk

    def set_spot(self, symbol: str, price: float) -> None:
        self.spot_prices[symbol] = price
        tk = self.active_tickers.get(("STK", symbol))
        if tk is not None:
            tk.bid = price - 0.1
            tk.ask = price + 0.1
            tk.last = price
            tk.close = price - 0.5

    def set_opt_mid(self, symbol: str, expiry: str, strike: float, right: str, mid: float) -> None:
        k = (symbol, expiry, float(strike), right)
        self.opt_mids[k] = mid
        tk = self.active_tickers.get(k)
        if tk is not None:
            tk.bid = round(max(0.05, mid - 0.1), 2)
            tk.ask = round(mid + 0.1, 2)
            tk.last = mid
            tk.close = mid

    def cancelMktData(self, contract: Any) -> None:  # noqa: N802
        key = self._key(contract)
        if key not in self.open_lines:
            self.stray_cancels.append(key)
        super().cancelMktData(contract)
        self.open_lines.discard(key)
        self.active_tickers.pop(key, None)

    async def accountSummaryAsync(self, account: str = "") -> list[Any]:  # noqa: N802
        self.account_summary_calls += 1
        return list(self.account_summary_result)

    async def reqPositionsAsync(self) -> list[Any]:  # noqa: N802
        return list(self.positions_result)

    async def reqExecutionsAsync(self, execFilter: Any = None) -> list[Any]:  # noqa: N802, N803
        sec_type = getattr(execFilter, "secType", "") if execFilter is not None else ""
        if sec_type == "OPT":
            return list(self.fills_opt)
        if sec_type == "STK":
            return list(self.fills_stk)
        return [*self.fills_opt, *self.fills_stk]


def _make_settings(tmp_path: Path, *, gateway_enabled: bool = True) -> Settings:
    return Settings(
        ibkr=IBKRSettings(
            market_data_mode="DELAYED",
            default_market_data_type=3,
            fallback_market_data_type=4,
        ),
        watchlist=WatchlistSettings(max_size=25),
        corridor=CorridorSettings(
            default_window_strikes=2,
            default_max_contracts=DEFAULT_CORRIDOR_MAX_CONTRACTS,
            hard_max_contracts=CORRIDOR_MAX_CONTRACTS,
            stream_poll_interval_sec=0.25,
        ),
        storage=StorageSettings(
            data_dir=str(tmp_path),
            snapshots_dir=str(tmp_path / "snapshots"),
            latest_dir=str(tmp_path / "latest"),
            metadata_index_file=str(tmp_path / "metadata" / "snapshot_index.json"),
        ),
        ledger=LedgerSettings(
            ledger_dir=str(tmp_path / "ledger"),
            gateway_sync_enabled=gateway_enabled,
            gateway_include_stock=True,
        ),
        tracker=PaperTrackerSettings(tracked_dir=str(tmp_path / "tracked")),
    )


def _make_analyzer(
    tmp_path: Path,
    *,
    gateway_enabled: bool = True,
) -> tuple[AnalyzerService, _PortfolioStreamIB]:
    settings = _make_settings(tmp_path, gateway_enabled=gateway_enabled)
    ib = _PortfolioStreamIB()
    broker = IBKRBrokerClient(settings, ib_factory=lambda: ib)
    repo = CSVRepository(settings.storage, root=tmp_path)
    analyzer = AnalyzerService(
        settings=settings,
        repo=repo,
        broker_client=broker,
        runner=inline_to_thread,
    )
    analyzer.fetcher.clock = lambda: _NOW
    analyzer.fetcher.sleep = noop_sleep
    analyzer.corridor.clock = lambda: _NOW
    analyzer.corridor.sleep = noop_sleep
    analyzer.live_legs.clock = lambda: _NOW
    analyzer.live_legs.sleep = noop_sleep
    analyzer.screener_live.clock = lambda: _NOW
    analyzer.portfolio.now_fn = lambda: _NOW
    analyzer.portfolio.sleep = noop_sleep
    analyzer.portfolio_live_legs.clock = lambda: _NOW
    analyzer.portfolio_live_legs.sleep = noop_sleep
    analyzer.portfolio_live.clock = lambda: _NOW
    analyzer.ledger.now_fn = lambda: _NOW
    analyzer.ledger.sleep = noop_sleep
    return analyzer, ib


def _assert_all_released(analyzer: AnalyzerService, ib: _PortfolioStreamIB) -> None:
    assert not ib.open_lines
    assert len(ib.cancelled) == len(ib.subscribed)
    assert ib.double_subscriptions == [] and ib.stray_cancels == []
    assert analyzer.portfolio_live.active_stream_count == 0


def test_portfolio_live_spot_first_budget_and_overflow(tmp_path: Path) -> None:
    assert ALLOWED_STREAM_INTERVALS_SEC == (1, 3, 5, 10, 60)
    assert DEFAULT_STREAM_INTERVAL_SEC == 3

    # 1. 3 underlyings + 90 distinct option strikes (plus 1 duplicate contract) ->
    #    3 spots + 87 options = 90 lines, 3 lowest-priority options in overflow_position_keys.
    analyzer, ib = _make_analyzer(tmp_path / "cap90", gateway_enabled=False)
    positions: list[LedgerPositionRow] = []
    # 45 near-DTE NVDA options, 45 later-DTE AVGO options, 1 MSFT option (89 total -> wait 90)
    for i in range(45):
        positions.append(
            LedgerPositionRow(
                conid=700_000 + i,
                symbol=f"NVDA  261212C{100 + i:05d}000",
                underlying="NVDA",
                asset_class="OPT",
                expiry=_E1.replace("-", ""),
                strike=100.0 + i,
                right="C",
                position=-1.0,
                avg_cost=3.0 + i * 0.05,
                source="GATEWAY_LIVE",
                updated_at="2026-11-12T15:30:00Z",
            )
        )
    for i in range(44):
        positions.append(
            LedgerPositionRow(
                conid=800_000 + i,
                symbol=f"AVGO  270111P{150 + i:05d}000",
                underlying="AVGO",
                asset_class="OPT",
                expiry=_E2.replace("-", ""),
                strike=150.0 + i,
                right="P",
                position=-1.0,
                avg_cost=2.0 + i * 0.05,
                source="GATEWAY_LIVE",
                updated_at="2026-11-12T15:30:00Z",
            )
        )
    positions.append(
        LedgerPositionRow(
            conid=900_001,
            symbol="MSFT  270111P00400000",
            underlying="MSFT",
            asset_class="OPT",
            expiry=_E2.replace("-", ""),
            strike=400.0,
            right="P",
            position=-1.0,
            avg_cost=0.50,
            source="GATEWAY_LIVE",
            updated_at="2026-11-12T15:30:00Z",
        )
    )
    analyzer.ledger.repo.replace_positions(positions)

    stream = run_coro(analyzer.portfolio_live.open_live_stream(max_frames=1))
    frame = run_coro(anext(stream))
    assert frame.lines_used == 90
    assert frame.lines_budget == 90
    assert frame.option_lines_budget == 88
    assert frame.interval_sec == 3.0
    assert len(frame.subscribed_position_keys) == 87
    assert len(frame.overflow_position_keys) == 3
    assert any("exceed the 90-line IBKR streaming budget" in n for n in frame.notices)
    run_coro(stream.aclose())
    _assert_all_released(analyzer, ib)

    # 2. > 90 unique underlyings (92 STK positions) -> 90 spots allocated, 2 overflow
    analyzer2, ib2 = _make_analyzer(tmp_path / "stk92", gateway_enabled=False)
    letters = [
        "".join(p)
        for p in itertools.islice(itertools.product("ABCDEFGHIJKLMNOPQRSTUVWXYZ", repeat=3), 92)
    ]
    stk_positions = [
        LedgerPositionRow(
            conid=50_000 + idx,
            symbol=sym,
            underlying=sym,
            asset_class="STK",
            position=10.0,
            avg_cost=float(100 + idx),
            mark_price=float(105 + idx),
            source="GATEWAY_LIVE",
            updated_at="2026-11-12T15:30:00Z",
        )
        for idx, sym in enumerate(letters)
    ]
    analyzer2.ledger.repo.replace_positions(stk_positions)
    stream2 = run_coro(analyzer2.portfolio_live.open_live_stream(max_frames=1))
    frame2 = run_coro(anext(stream2))
    assert frame2.lines_used == 90
    assert len(frame2.subscribed_position_keys) == 90
    assert len(frame2.overflow_position_keys) == 2
    assert frame2.report is not None
    assert frame2.report.position_count == 92
    run_coro(stream2.aclose())
    _assert_all_released(analyzer2, ib2)

    # 3. Stock-only portfolio (2 STK positions) streams live spots and updates STK MTM
    analyzer3, ib3 = _make_analyzer(tmp_path / "stkonly", gateway_enabled=False)
    ib3.spot_prices = {"NVDA": 125.0, "AVGO": 185.0}
    analyzer3.ledger.repo.replace_positions(
        [
            LedgerPositionRow(
                conid=4815,
                symbol="NVDA",
                underlying="NVDA",
                asset_class="STK",
                position=100.0,
                avg_cost=100.0,
                mark_price=110.0,
                source="GATEWAY_LIVE",
                updated_at="2026-11-12T15:30:00Z",
            ),
            LedgerPositionRow(
                conid=4350,
                symbol="AVGO",
                underlying="AVGO",
                asset_class="STK",
                position=50.0,
                avg_cost=170.0,
                mark_price=175.0,
                source="GATEWAY_LIVE",
                updated_at="2026-11-12T15:30:00Z",
            ),
        ]
    )
    stream3 = run_coro(analyzer3.portfolio_live.open_live_stream(interval_sec=5.0, max_frames=1))
    frame3 = run_coro(anext(stream3))
    assert frame3.lines_used == 2
    assert frame3.interval_sec == 5.0
    assert frame3.report is not None
    by_und = {g.underlying: g for g in frame3.report.groups}
    assert by_und["NVDA"].spot_price == pytest.approx(125.0)
    assert by_und["NVDA"].stock_unrealized_pnl == pytest.approx(2500.0)
    assert by_und["AVGO"].spot_price == pytest.approx(185.0)
    assert by_und["AVGO"].stock_unrealized_pnl == pytest.approx(750.0)
    run_coro(stream3.aclose())
    _assert_all_released(analyzer3, ib3)


def test_portfolio_live_streams_quotes_live_account_changed_keys_and_zero_disk_writes(
    tmp_path: Path,
) -> None:
    # 1. Gateway sync enabled: live quotes + live accountSummaryAsync + changed_keys + 0 disk writes
    analyzer, ib = _make_analyzer(tmp_path / "live", gateway_enabled=True)
    chain_df = make_chain_df(
        snapshot_id="NVDA_20261112_153000",
        ts_utc=datetime(2026, 11, 12, 15, 30, 0, tzinfo=UTC),
        market_date="2026-11-12",
        spot=100.0,
        expiries=((_E1, 30),),
    )
    analyzer.repo.save_snapshot("NVDA", chain_df.to_dicts())
    analyzer.ledger.repo.save_account_summary(
        AccountSummarySnapshot(
            source="GATEWAY_LIVE",
            net_liquidation=100_000.0,
            total_cash_value=50_000.0,
            excess_liquidity=60_000.0,
            cushion=0.60,
            updated_at="2026-11-12T15:00:00Z",
        )
    )
    analyzer.ledger.repo.replace_positions(
        [
            LedgerPositionRow(
                conid=700001,
                symbol="NVDA  261212C00105000",
                underlying="NVDA",
                asset_class="OPT",
                expiry=_E1.replace("-", ""),
                strike=105.0,
                right="C",
                position=-2.0,
                avg_cost=5.00,
                mark_price=4.50,
                source="GATEWAY_LIVE",
                updated_at="2026-11-12T15:00:00Z",
            )
        ]
    )
    analyzer.ledger.repo.save_sync_state(
        last_sync_at="2026-11-12T15:00:00Z",
        last_sync_mode="gateway",
    )

    acct_before = analyzer.ledger.repo.account_summary_path.read_text(encoding="utf-8")
    pos_before = analyzer.ledger.repo.positions_path.read_text(encoding="utf-8")
    sync_before = analyzer.ledger.repo.sync_state_path.read_text(encoding="utf-8")

    ib.spot_prices = {"NVDA": 102.0}
    ib.opt_mids = {("NVDA", _E1.replace("-", ""), 105.0, "C"): 4.0}
    ib.account_summary_result = [
        AccountValue("U1234567", "NetLiquidation", "110000", "USD", ""),
        AccountValue("U1234567", "TotalCashValue", "55000", "USD", ""),
        AccountValue("U1234567", "BuyingPower", "220000", "USD", ""),
        AccountValue("U1234567", "MaintMarginReq", "22000", "USD", ""),
        AccountValue("U1234567", "ExcessLiquidity", "88000", "USD", ""),
        AccountValue("U1234567", "Cushion", "0.80", "", ""),
    ]

    stream = run_coro(analyzer.portfolio_live.open_live_stream(interval_sec=3.0, max_frames=2))
    frame1 = run_coro(anext(stream))
    assert frame1.sequence == 1
    assert frame1.account_live is True
    assert frame1.report is not None
    assert frame1.report.account is not None
    assert frame1.report.account.net_liquidation == pytest.approx(110_000.0)
    assert frame1.report.groups[0].spot_price == pytest.approx(102.0)
    assert frame1.report.groups[0].legs[0].mark_price == pytest.approx(4.0)
    assert "kpi:nav" in frame1.changed_keys
    assert "spot:NVDA" in frame1.changed_keys
    assert "U1234567" not in frame1.model_dump_json()

    # Mutate live quotes and live account values for tick 2
    ib.set_spot("NVDA", 104.0)
    ib.set_opt_mid("NVDA", _E1.replace("-", ""), 105.0, "C", 3.5)
    ib.account_summary_result = [
        AccountValue("U1234567", "NetLiquidation", "112000", "USD", ""),
        AccountValue("U1234567", "TotalCashValue", "55000", "USD", ""),
        AccountValue("U1234567", "BuyingPower", "220000", "USD", ""),
        AccountValue("U1234567", "MaintMarginReq", "22000", "USD", ""),
        AccountValue("U1234567", "ExcessLiquidity", "90000", "USD", ""),
        AccountValue("U1234567", "Cushion", "0.8035", "", ""),
    ]
    frame2 = run_coro(anext(stream))
    assert frame2.sequence == 2
    assert "kpi:nav" in frame2.changed_keys
    assert "spot:NVDA" in frame2.changed_keys
    assert "kpi:cash" not in frame2.changed_keys  # unchanged
    assert any(k.startswith("leg:") for k in frame2.changed_keys)

    with pytest.raises(StopAsyncIteration):
        run_coro(anext(stream))
    _assert_all_released(analyzer, ib)

    # Zero disk writes during live streaming
    assert analyzer.ledger.repo.account_summary_path.read_text(encoding="utf-8") == acct_before
    assert analyzer.ledger.repo.positions_path.read_text(encoding="utf-8") == pos_before
    assert analyzer.ledger.repo.sync_state_path.read_text(encoding="utf-8") == sync_before

    # 2. gateway_sync_enabled=False -> persisted account snapshot + 1-time notice + 0 account calls
    analyzer_off, ib_off = _make_analyzer(tmp_path / "static_acct", gateway_enabled=False)
    analyzer_off.ledger.repo.save_account_summary(
        AccountSummarySnapshot(
            source="FLEX_NAV",
            net_liquidation=95_000.0,
            total_cash_value=40_000.0,
            updated_at="2026-11-12T15:00:00Z",
        )
    )
    analyzer_off.ledger.repo.replace_positions(
        [
            LedgerPositionRow(
                conid=4815,
                symbol="NVDA",
                underlying="NVDA",
                asset_class="STK",
                position=50.0,
                avg_cost=100.0,
                source="FLEX_IMPORT",
                updated_at="2026-11-12T15:00:00Z",
            )
        ]
    )
    stream_off = run_coro(analyzer_off.portfolio_live.open_live_stream(max_frames=2))
    off_f1 = run_coro(anext(stream_off))
    assert off_f1.account_live is False
    assert off_f1.report is not None and off_f1.report.account is not None
    assert off_f1.report.account.net_liquidation == pytest.approx(95_000.0)
    assert any("ENABLE_GATEWAY_LEDGER_SYNC=false" in n for n in off_f1.notices)
    off_f2 = run_coro(anext(stream_off))
    assert off_f2.notices == []
    assert ib_off.account_summary_calls == 0
    run_coro(stream_off.aclose())
    _assert_all_released(analyzer_off, ib_off)

    # 3. Invalid interval_sec and PortfolioLiveBusyError when lock is held
    for bad_iv in (0.5, 61.0):
        with pytest.raises(InvalidRequestError, match="interval_sec"):
            run_coro(analyzer.portfolio_live.open_live_stream(interval_sec=bad_iv))

    ib.subscribed.clear()
    assert run_coro(analyzer.acquire_refresh("refresh:NVDA")) is True
    try:
        with pytest.raises(PortfolioLiveBusyError):
            run_coro(analyzer.portfolio_live.open_live_stream())
        assert ib.subscribed == []
    finally:
        analyzer.release_refresh()


def _seed_corridor_and_screener(analyzer: AnalyzerService) -> ScreenerLiveRequest:
    chain_df = make_chain_df(
        snapshot_id="NVDA_20261112_153000",
        ts_utc=datetime(2026, 11, 12, 15, 30, 0, tzinfo=UTC),
        market_date="2026-11-12",
        spot=100.0,
        expiries=((_E1, 30),),
        strikes=(85.0, 90.0, 95.0, 100.0, 105.0, 110.0, 115.0),
        wall_oi_95_105=(5000, 9000),
    )
    analyzer.repo.save_snapshot("NVDA", chain_df.to_dicts())
    analyzer.ledger.repo.replace_positions(
        [
            LedgerPositionRow(
                conid=700001,
                symbol="NVDA  261212P00095000",
                underlying="NVDA",
                asset_class="OPT",
                expiry=_E1.replace("-", ""),
                strike=95.0,
                right="P",
                position=-1.0,
                avg_cost=2.50,
                source="GATEWAY_LIVE",
                updated_at="2026-11-12T15:30:00Z",
            )
        ]
    )
    eval_res = analyzer.chain_analytics.evaluate_strategy(
        StrategyEvaluateRequest(
            ticker="NVDA",
            snapshot_id="NVDA_20261112_153000",
            strategy_kind="BULL_PUT_SPREAD",
            legs=[
                StrategyLegInput(strike=95.0, right="P", side="SELL", expiry=_E1, qty=1),
                StrategyLegInput(strike=90.0, right="P", side="BUY", expiry=_E1, qty=1),
            ],
        )
    )
    kind: PresetStrategyKind = "BULL_PUT_SPREAD"
    row_id = "NVDA:BULL_PUT_SPREAD"
    row = ScreenerRow(
        row_id=row_id,
        ticker="NVDA",
        status="ok",
        strategy_kind=kind,
        snapshot_id="NVDA_20261112_153000",
        snapshot_ts_utc="2026-11-12T15:30:00Z",
        is_today_et=True,
        market_data_type=3,
        underlying_price=100.0,
        short_expiry=_E1,
        short_dte=30,
        legs=eval_res.legs,
        legs_label="95P / 90P",
        pricing=eval_res.pricing,
        risk=eval_res.risk,
        net_greeks=eval_res.net_greeks,
        min_leg_open_interest=800,
        min_leg_volume=150,
    )

    async def _fake_run(request: ScreenerRunRequest) -> ScreenerRunResponse:
        return ScreenerRunResponse(
            mode=request.mode,
            params=analyzer.screener.resolve_params(request),
            generated_at_utc="2026-11-12T16:00:00Z",
            today_et="2026-11-12",
            tickers=["NVDA"],
            rows=[row],
            counts=ScreenerStatusCounts(ok=1),
        )

    analyzer.screener.run = _fake_run  # type: ignore[method-assign]
    return ScreenerLiveRequest(mode="best", row_ids=[row_id])


def test_portfolio_live_three_way_mutual_exclusion_and_cleanup(tmp_path: Path) -> None:
    analyzer, ib = _make_analyzer(tmp_path / "excl", gateway_enabled=True)
    scr_req = _seed_corridor_and_screener(analyzer)

    # 1. Start Corridor stream, then Portfolio live stops Corridor with notice
    corridor_gen = run_coro(analyzer.open_corridor_stream("NVDA", target_expiry=_E1))
    c_frame = run_coro(anext(corridor_gen))
    assert c_frame.sequence == 1
    assert analyzer.corridor.active_stream_count == 1

    p_stream = run_coro(analyzer.portfolio_live.open_live_stream())
    p_frame = run_coro(anext(p_stream))
    assert p_frame.sequence == 1
    assert analyzer.corridor.active_stream_count == 0
    assert any("Wall Corridor" in n for n in p_frame.notices)
    run_coro(corridor_gen.aclose())

    # 2. Screener live stops Portfolio live -> Portfolio emits stopped frame with screener_stream
    s_stream = run_coro(analyzer.screener_live.open_live_stream(scr_req, interval_sec=2.0))
    s_frame = run_coro(anext(s_stream))
    assert s_frame.sequence == 1
    assert analyzer.portfolio_live.active_stream_count == 0
    assert any("Portfolio Standing" in n for n in s_frame.notices)

    p_stopped: PortfolioLiveFrame = run_coro(anext(p_stream))
    assert p_stopped.stopped is True
    assert p_stopped.stop_reason == "screener_stream"
    assert p_stopped.lines_used == 0
    run_coro(p_stream.aclose())

    # 3. Portfolio live stops Screener live with notice
    p_stream2 = run_coro(analyzer.portfolio_live.open_live_stream())
    p_frame2 = run_coro(anext(p_stream2))
    assert analyzer.screener_live.active_stream_count == 0
    assert any("Best Option screener" in n for n in p_frame2.notices)
    s_stopped = run_coro(anext(s_stream))
    assert s_stopped.stopped is True
    assert s_stopped.stop_reason == "portfolio_stream"
    run_coro(s_stream.aclose())

    # 4. Corridor stream stops Portfolio live
    corridor_gen2 = run_coro(
        analyzer.open_corridor_stream("NVDA", target_expiry=_E1, poll_interval_sec=2.0)
    )
    c_frame2 = run_coro(anext(corridor_gen2))
    assert any("Portfolio Standing" in n for n in c_frame2.notices)
    p_stopped2 = run_coro(anext(p_stream2))
    assert p_stopped2.stopped is True
    assert p_stopped2.stop_reason == "corridor_stream"
    run_coro(p_stream2.aclose())
    run_coro(corridor_gen2.aclose())

    # 5. RefreshCoordinator.stop_live_feeds and sync_account_standing stop Portfolio live stream
    ib.positions_result = [
        Position(
            account="U1234567",
            contract=Contract(
                secType="OPT",
                conId=700001,
                symbol="NVDA",
                localSymbol="NVDA  261212P00095000",
                lastTradeDateOrContractMonth=_E1.replace("-", ""),
                strike=95.0,
                right="P",
                multiplier="100",
                currency="USD",
            ),
            position=-1.0,
            avgCost=250.0,
        )
    ]
    p_stream3 = run_coro(analyzer.portfolio_live.open_live_stream())
    _ = run_coro(anext(p_stream3))
    sync_res = run_coro(analyzer.portfolio.sync_account_standing(refresh_marks=False))
    assert any("Portfolio Standing stream" in n for n in sync_res.notices)
    p_stopped3 = run_coro(anext(p_stream3))
    assert p_stopped3.stopped is True
    assert p_stopped3.stop_reason == "portfolio_sync"
    run_coro(p_stream3.aclose())

    # 6. Manual stop via stop_live_streams releases 100% of lines
    p_stream4 = run_coro(analyzer.portfolio_live.open_live_stream())
    _ = run_coro(anext(p_stream4))
    stop_res = run_coro(analyzer.portfolio_live.stop_live_streams(reason="manual_stop"))
    assert isinstance(stop_res, PortfolioLiveStopResponse)
    assert stop_res.stopped_subscriptions == 2  # 1 spot + 1 option
    assert stop_res.reason == "manual_stop"
    p_stopped4 = run_coro(anext(p_stream4))
    assert p_stopped4.stopped is True
    assert p_stopped4.stop_reason == "manual_stop"
    run_coro(p_stream4.aclose())

    # 7. RefreshCoordinator.stop_live_feeds stops active portfolio stream
    p_stream5 = run_coro(analyzer.portfolio_live.open_live_stream())
    _ = run_coro(anext(p_stream5))
    stopped_all = run_coro(analyzer.refresh_coordinator.stop_live_feeds(reason="refresh_chain"))
    assert stopped_all.portfolio_lines == 2
    run_coro(p_stream5.aclose())
    _assert_all_released(analyzer, ib)


def test_portfolio_live_propagates_prior_closes_and_throttles_req_pnl(tmp_path: Path) -> None:
    analyzer, ib = _make_analyzer(tmp_path, gateway_enabled=True)
    pnl_calls: list[str] = []

    def _req_pnl(acct: str, _model: str = "") -> Any:
        pnl_calls.append(acct)
        return SimpleNamespace(dailyPnL=510.0, unrealizedPnL=2000.0, realizedPnL=100.0)

    def _cancel_pnl(_acct: str, _model: str = "") -> None:
        return None

    ib.reqPnL = _req_pnl  # type: ignore[attr-defined]
    ib.cancelPnL = _cancel_pnl  # type: ignore[attr-defined]
    ib.account_summary_result = [
        AccountValue("U1234567", "NetLiquidation", "105000", "USD", ""),
        AccountValue("U1234567", "TotalCashValue", "50000", "USD", ""),
    ]
    ib.set_spot("NVDA", 104.0)
    analyzer.ledger.repo.replace_positions(
        [
            LedgerPositionRow(
                conid=4815,
                symbol="NVDA",
                underlying="NVDA",
                asset_class="STK",
                position=50.0,
                avg_cost=95.0,
                source="GATEWAY_LIVE",
                updated_at="2026-11-12T15:30:00Z",
            )
        ]
    )
    stream = run_coro(analyzer.portfolio_live.open_live_stream(interval_sec=3.0, max_frames=2))
    f1 = run_coro(anext(stream))
    assert f1.report is not None
    assert f1.report.groups[0].spot_prior_close == pytest.approx(103.5)
    assert f1.report.groups[0].spot_change == pytest.approx(0.5)
    assert f1.report.groups[0].total_daily_pnl == pytest.approx(25.0)
    assert f1.report.health.total_daily_pnl == pytest.approx(510.0)
    assert f1.report.health.daily_pnl_source == "IBKR_PNL"
    assert "kpi:daily_pnl" in f1.changed_keys
    assert len(pnl_calls) == 1

    # Second tick inside 10s throttle reuses cached reqPnL without calling reqPnL again
    f2 = run_coro(anext(stream))
    assert f2.report is not None
    assert f2.report.health.total_daily_pnl == pytest.approx(510.0)
    assert f2.report.health.daily_pnl_source == "IBKR_PNL"
    assert len(pnl_calls) == 1
    run_coro(stream.aclose())
    _assert_all_released(analyzer, ib)
