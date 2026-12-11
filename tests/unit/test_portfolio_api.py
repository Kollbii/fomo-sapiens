"""ASGI tests for Portfolio Standing & Sync API routes (`/api/portfolio`, `/api/portfolio/sync`)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from ib_async import AccountValue, Contract, Position

from src.broker.client import IBKRBrokerClient
from src.core.config import IBKRSettings, LedgerSettings, Settings, StorageSettings
from src.main import create_app
from src.services.analyzer import AnalyzerService
from src.services.schemas import PortfolioLiveFrame, PortfolioLiveStopResponse
from src.storage.csv_repository import CSVRepository
from src.storage.ledger_schema import AccountSummarySnapshot, LedgerPositionRow
from src.web._stream_helpers import iter_with_sse_heartbeats
from tests.support.aio import noop_sleep, run_virtual_loop
from tests.support.factories import FakeLedgerIB, OfflineIB, make_chain_df, patch_inline_threads


def _make_app(
    tmp_path: Path,
    *,
    gateway_sync_enabled: bool = False,
    ib_obj: Any | None = None,
) -> tuple[Any, AnalyzerService]:
    cfg = Settings(
        ibkr=IBKRSettings(
            market_data_mode="DELAYED",
            default_market_data_type=3,
            fallback_market_data_type=4,
        ),
        storage=StorageSettings(
            snapshots_dir=str(tmp_path / "snapshots"),
            latest_dir=str(tmp_path / "latest"),
            metadata_index_file=str(tmp_path / "metadata" / "snapshot_index.json"),
        ),
        ledger=LedgerSettings(
            ledger_dir=str(tmp_path / "ledger"),
            gateway_sync_enabled=gateway_sync_enabled,
            gateway_include_stock=True,
        ),
    )
    repo = CSVRepository(cfg.storage, root=tmp_path)
    ib_stub = ib_obj if ib_obj is not None else OfflineIB()
    broker = IBKRBrokerClient(cfg, ib_factory=lambda: ib_stub)
    app = create_app(settings=cfg, repo=repo, broker_client=broker)
    svc: AnalyzerService = app.state.service
    fixed_now = datetime(2026, 11, 12, 16, 0, tzinfo=UTC)
    svc.fetcher.clock = lambda: fixed_now
    svc.fetcher.sleep = noop_sleep
    svc.ledger.now_fn = lambda: fixed_now
    svc.ledger.sleep = noop_sleep
    svc.portfolio.now_fn = lambda: fixed_now
    svc.portfolio.sleep = noop_sleep
    return app, svc


def test_get_portfolio_offline_and_cached_chain_enrichment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, svc = _make_app(tmp_path, gateway_sync_enabled=False)
    asgi_app = patch_inline_threads(monkeypatch, app)

    chain_df = make_chain_df(
        snapshot_id="NVDA_20261112_153000",
        ts_utc=datetime(2026, 11, 12, 15, 30, 0, tzinfo=UTC),
        market_date="2026-11-12",
        spot=100.0,
        iv=0.35,
        wall_oi_95_105=(5000, 9000),
    )
    svc.repo.save_snapshot("NVDA", chain_df.to_dicts())
    svc.ledger.repo.save_account_summary(
        AccountSummarySnapshot(
            source="GATEWAY_LIVE",
            currency="USD",
            account_type="MARGIN",
            net_liquidation=150_000.0,
            total_cash_value=60_000.0,
            settled_cash=55_000.0,
            buying_power=220_000.0,
            init_margin_req=35_000.0,
            maint_margin_req=28_000.0,
            excess_liquidity=122_000.0,
            cushion=0.8133,
            updated_at="2026-11-12T15:45:00Z",
        )
    )
    svc.ledger.repo.replace_positions(
        [
            LedgerPositionRow(
                conid=700001,
                symbol="NVDA  261218C00105000",
                underlying="NVDA",
                asset_class="OPT",
                expiry="20261218",
                strike=105.0,
                right="C",
                position=-1.0,
                avg_cost=4.50,
                mark_price=3.20,
                source="GATEWAY_LIVE",
                updated_at="2026-11-12T15:45:00Z",
            )
        ]
    )

    async def _exercise() -> None:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=asgi_app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                r_html = await client.get("/")
                assert r_html.status_code == 200
                assert 'id="portfolio-advisor-card"' in r_html.text
                assert 'href="/static/css/portfolio_advisor.css?v=20261210b"' in r_html.text

                r = await client.get("/api/portfolio")
                assert r.status_code == 200
                body = r.json()
                assert body["gateway_sync_enabled"] is False
                assert body["report"]["account"]["net_liquidation"] == pytest.approx(150_000.0)
                assert body["report"]["position_count"] == 1
                nvda = body["report"]["groups"][0]
                assert nvda["underlying"] == "NVDA"
                assert nvda["has_cached_chain"] is True
                assert nvda["cached_chain_summary"]["primary_call_wall_strike"] == pytest.approx(
                    105.0
                )
                assert nvda["legs"][0]["greeks_source"] == "CACHED_CHAIN"
                assert "U1234567" not in r.text
                assert "account_id" not in r.text

    run_virtual_loop(_exercise())


def test_post_portfolio_sync_422_409_and_200_without_account_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Disabled -> 422
    app_dis, _ = _make_app(tmp_path / "dis", gateway_sync_enabled=False)
    asgi_dis = patch_inline_threads(monkeypatch, app_dis)

    async def _check_disabled() -> None:
        async with app_dis.router.lifespan_context(app_dis):
            transport = httpx.ASGITransport(app=asgi_dis)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                res = await client.post("/api/portfolio/sync", json={"refresh_marks": True})
                assert res.status_code == 422
                assert res.json()["error_code"] == "CONFIGURATION_ERROR"

    run_virtual_loop(_check_disabled())

    # 2. Enabled -> 409 when busy, 200 when free (with zero account IDs)
    fake_ib = FakeLedgerIB()
    opt_c = Contract(
        secType="OPT",
        conId=700001,
        symbol="NVDA",
        localSymbol="NVDA  261218C00140000",
        lastTradeDateOrContractMonth="20261218",
        strike=140.0,
        right="C",
        multiplier="100",
        currency="USD",
    )
    stk_c = Contract(secType="STK", conId=4350, symbol="AVGO", currency="USD")
    fake_ib.account_summary_result = [
        AccountValue("U1234567", "AccountType", "MARGIN", "", ""),
        AccountValue("U1234567", "NetLiquidation", "120000", "USD", ""),
        AccountValue("U1234567", "ExcessLiquidity", "75000", "USD", ""),
        AccountValue("DU999999", "NetLiquidation", "80000", "USD", ""),
        AccountValue("DU999999", "ExcessLiquidity", "50000", "USD", ""),
    ]
    fake_ib.positions_result = [
        Position(account="U1234567", contract=opt_c, position=-1.0, avgCost=540.0),
        Position(account="DU999999", contract=stk_c, position=100.0, avgCost=175.0),
    ]
    fake_ib.quote_by_conid = {
        700001: (4.8, 5.0, 4.9, 4.85),
        4350: (180.0, 180.2, 180.1, 179.9),
    }

    app_en, svc_en = _make_app(tmp_path / "en", gateway_sync_enabled=True, ib_obj=fake_ib)
    asgi_en = patch_inline_threads(monkeypatch, app_en)

    async def _check_busy_and_success() -> None:
        async with app_en.router.lifespan_context(app_en):
            transport = httpx.ASGITransport(app=asgi_en)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                acquired = await svc_en.acquire_refresh("refresh:NVDA")
                assert acquired is True
                try:
                    busy_res = await client.post(
                        "/api/portfolio/sync", json={"refresh_marks": True}
                    )
                    assert busy_res.status_code == 409
                    assert busy_res.json()["error_code"] == "REFRESH_BUSY"
                finally:
                    svc_en.release_refresh()

                ok_res = await client.post("/api/portfolio/sync", json={"refresh_marks": True})
                assert ok_res.status_code == 200
                data = ok_res.json()
                assert data["account_synced"] is True
                assert data["positions_count"] == 2
                assert data["marks_refreshed"] >= 1
                assert data["report"]["account"]["net_liquidation"] == pytest.approx(200_000.0)
                assert "U1234567" not in ok_res.text
                assert "DU999999" not in ok_res.text
                assert "account_id" not in ok_res.text

    run_virtual_loop(_check_busy_and_success())


def test_iter_with_sse_heartbeats_emits_comment_and_closes() -> None:
    closed = 0

    async def _slow_stream() -> AsyncIterator[str]:
        nonlocal closed
        try:
            await asyncio.sleep(0.08)
            yield "event: open\ndata: {}\n\n"
            yield 'event: frame\ndata: {"sequence":1}\n\n'
        finally:
            closed += 1

    async def _exercise() -> list[str]:
        chunks: list[str] = []
        async for chunk in iter_with_sse_heartbeats(_slow_stream(), heartbeat_sec=0.02):
            chunks.append(chunk)
        return chunks

    chunks = asyncio.run(_exercise())
    assert ": heartbeat\n\n" in chunks
    assert "event: open\ndata: {}\n\n" in chunks
    assert 'event: frame\ndata: {"sequence":1}\n\n' in chunks
    assert closed == 1


def test_portfolio_stream_sse_events_validation_busy_and_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, svc = _make_app(tmp_path, gateway_sync_enabled=False)
    asgi_app = patch_inline_threads(monkeypatch, app)

    class _FakePortfolioStream:
        def __init__(self, items: list[PortfolioLiveFrame]) -> None:
            self.stream_id = "portfolio-test1"
            self._items = list(items)
            self.closed = 0

        def __aiter__(self) -> _FakePortfolioStream:
            return self

        async def __anext__(self) -> PortfolioLiveFrame:
            if not self._items:
                raise StopAsyncIteration
            return self._items.pop(0)

        async def aclose(self) -> None:
            self.closed += 1

    frames = [
        PortfolioLiveFrame(
            stream_id="portfolio-test1",
            sequence=1,
            updated_ts_utc="2026-11-12T16:00:00Z",
            interval_sec=5.0,
            market_data_type=3,
            market_data_label="Delayed",
            lines_used=2,
            lines_budget=90,
            option_lines_budget=88,
            subscribed_position_keys=["OPT:NVDA:20261218:105:C"],
            changed_keys=["leg:OPT:NVDA:20261218:105:C"],
        ),
        PortfolioLiveFrame(
            stream_id="portfolio-test1",
            sequence=2,
            updated_ts_utc="2026-11-12T16:00:05Z",
            interval_sec=5.0,
            market_data_type=3,
            market_data_label="Delayed",
            lines_used=0,
            lines_budget=90,
            option_lines_budget=88,
            stopped=True,
            stop_reason="refresh_chain",
            stop_message="Paused for chain refresh.",
        ),
    ]
    fake_stream = _FakePortfolioStream(frames)
    seen_calls: list[dict[str, Any]] = []

    async def _fake_open(**kwargs: Any) -> _FakePortfolioStream:
        seen_calls.append(kwargs)
        return fake_stream

    stop_reasons: list[str] = []

    async def _fake_stop(*, reason: str = "manual_stop") -> PortfolioLiveStopResponse:
        stop_reasons.append(reason)
        return PortfolioLiveStopResponse(
            stopped_subscriptions=3,
            stopped_at_utc="2026-11-12T16:00:10Z",
            reason="manual_stop",
        )

    async def _exercise() -> None:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=asgi_app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                # 1. Invalid interval_sec bounds -> 422
                assert (
                    await client.get("/api/portfolio/stream?interval_sec=0.5")
                ).status_code == 422
                assert (
                    await client.get("/api/portfolio/stream?interval_sec=61")
                ).status_code == 422

                # 2. Real refresh_lock held -> 409 REFRESH_BUSY
                assert await svc.acquire_refresh("refresh:NVDA")
                try:
                    busy_res = await client.get("/api/portfolio/stream?interval_sec=3")
                    assert busy_res.status_code == 409
                    assert busy_res.json()["error_code"] == "REFRESH_BUSY"
                finally:
                    svc.release_refresh()

                # 3. SSE stream open -> frame -> stopped + clean close
                monkeypatch.setattr(svc.portfolio_live, "open_live_stream", _fake_open)
                monkeypatch.setattr(svc.portfolio_live, "stop_live_streams", _fake_stop)
                sse_res = await client.get("/api/portfolio/stream?interval_sec=5&max_frames=2")
                assert sse_res.status_code == 200
                assert sse_res.headers["content-type"].startswith("text/event-stream")
                blocks = [b for b in sse_res.text.strip().split("\n\n") if not b.startswith(":")]
                parsed: list[tuple[str, dict[str, Any]]] = []
                for blk in blocks:
                    ev_name, data_txt = "", ""
                    for ln in blk.splitlines():
                        if ln.startswith("event:"):
                            ev_name = ln.partition(":")[2].strip()
                        elif ln.startswith("data:"):
                            data_txt = ln.partition(":")[2].strip()
                    parsed.append((ev_name, json.loads(data_txt)))
                assert [ev for ev, _ in parsed] == ["open", "frame", "stopped"]
                assert parsed[0][1]["interval_sec"] == 5.0
                assert parsed[1][1]["lines_used"] == 2
                assert parsed[2][1]["stop_reason"] == "refresh_chain"
                assert fake_stream.closed == 1
                assert seen_calls[0]["interval_sec"] == 5.0
                assert seen_calls[0]["max_frames"] == 2

                # 4. POST /api/portfolio/stop
                stop_res = await client.post("/api/portfolio/stop")
                assert stop_res.status_code == 200
                assert stop_res.json()["stopped_subscriptions"] == 3
                assert stop_reasons == ["manual_stop"]

    run_virtual_loop(_exercise())
