"""Unit tests for PortfolioService, Portfolio schemas, and LedgerService account summary sync."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ib_async import AccountValue, CommissionReport, Contract, Execution, Fill, Position
from pydantic import ValidationError

from src.broker.client import IBKRBrokerClient
from src.core.config import IBKRSettings, LedgerSettings, Settings, StorageSettings
from src.core.exceptions import ConfigurationError, GatewayConnectionError, RefreshBusyError
from src.services.analyzer import AnalyzerService
from src.services.ledger import LedgerService
from src.services.schemas import (
    PortfolioStandingResponse,
    PortfolioSyncRequest,
    PortfolioSyncResponse,
)
from src.storage.csv_repository import CSVRepository
from src.storage.ledger_repository import LedgerRepository
from src.storage.ledger_schema import AccountSummarySnapshot, LedgerPositionRow
from tests.support.aio import noop_sleep, run_coro
from tests.support.factories import (
    FakeLedgerIB,
    OfflineIB,
    inline_to_thread,
    make_chain_df,
    make_flex_client,
)


def _make_settings(
    tmp_path: Path,
    *,
    gateway_enabled: bool = True,
    flex_token: str | None = None,
    flex_act_id: str | None = None,
) -> Settings:
    storage = StorageSettings(
        snapshots_dir=str(tmp_path / "snapshots"),
        latest_dir=str(tmp_path / "latest"),
        metadata_index_file=str(tmp_path / "metadata" / "snapshot_index.json"),
    )
    ledger = LedgerSettings(
        ledger_dir=str(tmp_path / "ledger"),
        gateway_sync_enabled=gateway_enabled,
        gateway_include_stock=True,
        flex_token=flex_token,
        flex_activity_query_id=flex_act_id,
    )
    ibkr = IBKRSettings(
        market_data_mode="DELAYED",
        default_market_data_type=3,
        fallback_market_data_type=4,
    )
    return Settings(storage=storage, ledger=ledger, ibkr=ibkr)


def test_portfolio_schemas_forbid_extra_fields() -> None:
    req = PortfolioSyncRequest(refresh_marks=False)
    assert req.refresh_marks is False
    with pytest.raises(ValidationError):
        PortfolioSyncRequest(refresh_marks=True, extra_field=1)  # type: ignore[call-arg]


def test_portfolio_service_get_standing_offline_with_cached_chain_and_bsm_fallback(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 11, 12, 16, 0, 0, tzinfo=UTC)
    settings = _make_settings(tmp_path, gateway_enabled=False)
    repo = CSVRepository(settings.storage, root=tmp_path)
    offline_ib = OfflineIB()
    broker = IBKRBrokerClient(settings, ib_factory=lambda: offline_ib)

    analyzer = AnalyzerService(
        settings=settings,
        repo=repo,
        broker_client=broker,
        runner=inline_to_thread,
    )
    analyzer.fetcher.clock = lambda: now

    # Save cached NVDA option chain snapshot
    chain_df = make_chain_df(
        snapshot_id="NVDA_20261112_153000",
        ts_utc=datetime(2026, 11, 12, 15, 30, 0, tzinfo=UTC),
        market_date="2026-11-12",
        spot=100.0,
        iv=0.35,
        wall_oi_95_105=(5000, 9000),
    )
    repo.save_snapshot("NVDA", chain_df.to_dicts())

    # Save account summary + open positions (NVDA cached chain + AVGO STK+OPT BSM fallback)
    analyzer.ledger.repo.save_account_summary(
        AccountSummarySnapshot(
            source="GATEWAY_LIVE",
            currency="USD",
            account_type="MARGIN",
            net_liquidation=200_000.0,
            total_cash_value=80_000.0,
            excess_liquidity=120_000.0,
            maint_margin_req=40_000.0,
            cushion=0.60,
            updated_at="2026-11-12T15:45:00Z",
        )
    )
    analyzer.ledger.repo.replace_positions(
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
            ),
            LedgerPositionRow(
                conid=4350,
                symbol="AVGO",
                underlying="AVGO",
                asset_class="STK",
                position=100.0,
                avg_cost=170.0,
                mark_price=180.0,
                source="GATEWAY_LIVE",
                updated_at="2026-11-12T15:45:00Z",
            ),
            LedgerPositionRow(
                conid=700002,
                symbol="AVGO  261218C00190000",
                underlying="AVGO",
                asset_class="OPT",
                expiry="20261218",
                strike=190.0,
                right="C",
                position=-1.0,
                avg_cost=4.00,
                mark_price=3.50,
                source="GATEWAY_LIVE",
                updated_at="2026-11-12T15:45:00Z",
            ),
        ]
    )
    analyzer.ledger.repo.save_sync_state(
        last_sync_at="2026-11-12T15:45:00Z",
        last_sync_mode="gateway",
    )

    resp = analyzer.portfolio.get_portfolio_standing()
    assert isinstance(resp, PortfolioStandingResponse)
    assert resp.gateway_sync_enabled is False
    assert resp.last_account_sync_at == "2026-11-12T15:45:00Z"
    assert resp.last_positions_sync_at == "2026-11-12T15:45:00Z"
    assert resp.report.account is not None
    assert resp.report.account.net_liquidation == pytest.approx(200_000.0)
    assert resp.report.position_count == 3
    assert resp.report.underlying_count == 2

    by_und = {g.underlying: g for g in resp.report.groups}
    nvda = by_und["NVDA"]
    assert nvda.has_cached_chain is True
    assert nvda.spot_source == "CACHED_CHAIN"
    assert nvda.spot_price == pytest.approx(100.0)
    assert nvda.cached_chain_summary is not None
    assert nvda.cached_chain_summary.primary_call_wall_strike == pytest.approx(105.0)
    assert nvda.cached_chain_summary.primary_put_wall_strike == pytest.approx(95.0)
    assert nvda.cached_chain_summary.atm_iv == pytest.approx(0.35)
    assert nvda.legs[0].greeks_source == "CACHED_CHAIN"

    avgo = by_und["AVGO"]
    assert avgo.has_cached_chain is False
    assert avgo.spot_source == "OPEN_STK"
    assert avgo.spot_price == pytest.approx(180.0)
    avgo_opt = next(leg for leg in avgo.legs if leg.asset_class == "OPT")
    assert avgo_opt.greeks_source == "BSM_LOCAL"
    assert avgo_opt.iv is not None and avgo_opt.iv > 0.0
    assert avgo_opt.delta is not None


def test_portfolio_service_sync_account_standing_gating_busy_teardown_and_persistence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ts = datetime(2026, 11, 12, 16, 0, 0, tzinfo=UTC)

    # 1. Disabled -> ConfigurationError
    disabled_cfg = _make_settings(tmp_path / "dis", gateway_enabled=False)
    disabled_repo = CSVRepository(disabled_cfg.storage, root=tmp_path / "dis")
    disabled_svc = AnalyzerService(
        settings=disabled_cfg,
        repo=disabled_repo,
        broker_client=IBKRBrokerClient(disabled_cfg, ib_factory=FakeLedgerIB),
        runner=inline_to_thread,
    )
    with pytest.raises(ConfigurationError, match="ENABLE_GATEWAY_LEDGER_SYNC"):
        run_coro(disabled_svc.portfolio.sync_account_standing())

    # 2. Busy lock -> RefreshBusyError
    enabled_cfg = _make_settings(tmp_path / "en", gateway_enabled=True)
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
        AccountValue("U1234567", "NetLiquidation", "100000", "USD", ""),
        AccountValue("U1234567", "ExcessLiquidity", "60000", "USD", ""),
        AccountValue("DU999999", "NetLiquidation", "150000", "USD", ""),
        AccountValue("DU999999", "ExcessLiquidity", "90000", "USD", ""),
    ]
    fake_ib.positions_result = [
        Position(account="U1234567", contract=opt_c, position=-2.0, avgCost=540.0),
        Position(account="DU999999", contract=stk_c, position=20.0, avgCost=180.0),
    ]
    fake_ib.quote_by_conid = {
        700001: (4.9, 5.1, 5.0, 4.95),
        4350: (181.0, 181.2, 181.1, 180.5),
    }

    broker = IBKRBrokerClient(enabled_cfg, ib_factory=lambda: fake_ib)
    en_repo = CSVRepository(enabled_cfg.storage, root=tmp_path / "en")
    analyzer = AnalyzerService(
        settings=enabled_cfg,
        repo=en_repo,
        broker_client=broker,
        runner=inline_to_thread,
    )
    analyzer.fetcher.clock = lambda: ts
    analyzer.fetcher.sleep = noop_sleep
    analyzer.ledger.now_fn = lambda: ts
    analyzer.ledger.sleep = noop_sleep
    analyzer.portfolio.now_fn = lambda: ts
    analyzer.portfolio.sleep = noop_sleep

    assert run_coro(analyzer.acquire_refresh("refresh:NVDA")) is True
    with pytest.raises(RefreshBusyError) as busy_exc:
        run_coro(analyzer.portfolio.sync_account_standing())
    assert busy_exc.value.owner == "refresh:NVDA"
    analyzer.release_refresh()

    # 3. Teardown of Corridor + Screener streams + full sync + mark refresh + zero account IDs
    stopped_calls: list[str] = []

    async def _stop_corridor() -> int:
        stopped_calls.append("corridor")
        return 3

    async def _stop_screener() -> int:
        stopped_calls.append("screener")
        return 5

    analyzer.portfolio.corridor_stopper = _stop_corridor
    analyzer.portfolio.screener_stopper = _stop_screener

    sync_res = run_coro(analyzer.portfolio.sync_account_standing(refresh_marks=True))
    assert isinstance(sync_res, PortfolioSyncResponse)
    assert stopped_calls == ["corridor", "screener"]
    assert sync_res.account_synced is True
    assert sync_res.positions_count == 2
    assert sync_res.marks_refreshed == 2
    assert sync_res.synced_at == "2026-11-12T16:00:00Z"
    assert any("Wall Corridor" in n for n in sync_res.notices)
    assert any("Best Option screener" in n for n in sync_res.notices)
    assert sync_res.report.account is not None
    assert sync_res.report.account.account_count == 2
    assert sync_res.report.account.net_liquidation == pytest.approx(250_000.0)
    assert analyzer.ledger._live_marks[700001] == pytest.approx(5.0)
    assert not analyzer.refresh_lock.locked()

    persisted_json = analyzer.ledger.repo.account_summary_path.read_text(encoding="utf-8")
    for acct_id in ("U1234567", "DU999999"):
        assert acct_id not in persisted_json
        assert acct_id not in sync_res.model_dump_json()

    sync_state = analyzer.ledger.repo.load_sync_state()
    assert sync_state["last_account_sync_at"] == "2026-11-12T16:00:00Z"
    assert sync_state["account_summary_source"] == "GATEWAY_LIVE"

    # 4. Empty account summary + refresh_marks=False preserves existing summary & adds notice
    fake_ib.account_summary_result = []
    no_acct_res = run_coro(analyzer.portfolio.sync_account_standing(refresh_marks=False))
    assert no_acct_res.account_synced is False
    assert no_acct_res.marks_refreshed == 0
    assert any("no monetary fields" in n for n in no_acct_res.notices)
    assert analyzer.ledger.repo.load_account_summary() is not None

    # 5. Exception during sync releases refresh_lock cleanly
    async def _failing_acct_summary(_account: str = "") -> list[Any]:
        raise GatewayConnectionError("Gateway dropped")

    monkeypatch.setattr(fake_ib, "accountSummaryAsync", _failing_acct_summary)
    with pytest.raises(GatewayConnectionError):
        run_coro(analyzer.portfolio.sync_account_standing())
    assert not analyzer.refresh_lock.locked()


def test_ledger_service_sync_and_import_account_summary_precedence(tmp_path: Path) -> None:
    now = datetime(2026, 11, 12, 18, 0, 0, tzinfo=UTC)
    settings = _make_settings(
        tmp_path,
        gateway_enabled=True,
        flex_token="secret-flex-tok",
        flex_act_id="ACT365",
    )

    xml_with_nav = b"""<?xml version="1.0" encoding="UTF-8"?>
<FlexQueryResponse queryName="Ledger" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" toDate="20261112">
      <Trades>
        <Trade accountId="U1234567" currency="USD" assetCategory="OPT"
               symbol="NVDA  261218C00140000" underlyingSymbol="NVDA" conid="700001"
               multiplier="100" strike="140" expiry="20261218" putCall="C"
               dateTime="20261112;153000" quantity="-1" tradePrice="5.40"
               proceeds="540.0" ibCommission="-1.0" buySell="SELL"
               openCloseIndicator="O" ibExecID="flex-e1" levelOfDetail="EXECUTION" />
      </Trades>
      <EquitySummaryInBase>
        <EquitySummaryByReportDateInBase accountId="U1234567" currency="USD"
            reportDate="20261112" cash="30000" stock="0" options="-540" total="29460" />
      </EquitySummaryInBase>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="BASE_SUMMARY"
            endingCash="30000" endingSettledCash="29000" toDate="20261112" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""
    flex_client, _ = make_flex_client({"ACT365": xml_with_nav})
    fake_ib = FakeLedgerIB(offline=True)
    ledger_repo = LedgerRepository(settings.ledger.ledger_dir, root=tmp_path)
    svc = LedgerService(
        settings=settings,
        repo=ledger_repo,
        broker_client=IBKRBrokerClient(settings, ib_factory=lambda: fake_ib),
        flex_client=flex_client,
        now_fn=lambda: now,
        sleep=noop_sleep,
        runner=inline_to_thread,
    )

    # 1. Flex sync extracts & persists FLEX_NAV when Gateway is offline
    res_flex = run_coro(svc.sync_ledger(mode="full", include_gateway=False))
    assert res_flex.executions_inserted == 1
    acct_flex = ledger_repo.load_account_summary()
    assert acct_flex is not None
    assert acct_flex.source == "FLEX_NAV"
    assert acct_flex.net_liquidation == pytest.approx(29_460.0)
    assert acct_flex.settled_cash == pytest.approx(29_000.0)

    # 2. Older Activity CSV import must NOT overwrite newer FLEX_NAV
    older_csv = (
        b"Statement,Header,Field Name,Field Value\n"
        b'Statement,Data,Period,"November 1, 2026 - November 10, 2026"\n'
        b"Net Asset Value,Header,Asset Class,Current Total\n"
        b"Net Asset Value,Data,Total,11111.00\n"
    )
    svc.import_ledger_file("older.csv", older_csv)
    acct_after_older = ledger_repo.load_account_summary()
    assert acct_after_older is not None
    assert acct_after_older.source == "FLEX_NAV"
    assert acct_after_older.net_liquidation == pytest.approx(29_460.0)

    # 3. Newer Activity CSV import DOES overwrite FLEX_NAV
    newer_csv = (
        b"Statement,Header,Field Name,Field Value\n"
        b'Statement,Data,Period,"November 1, 2026 - November 15, 2026"\n'
        b"Account Information,Header,Field Name,Field Value\n"
        b"Account Information,Data,Account,U9999999\n"
        b"Net Asset Value,Header,Asset Class,Current Total\n"
        b"Net Asset Value,Data,Total,55555.00\n"
    )
    svc.import_ledger_file("newer.csv", newer_csv)
    acct_after_newer = ledger_repo.load_account_summary()
    assert acct_after_newer is not None
    assert acct_after_newer.source == "ACTIVITY_CSV"
    assert acct_after_newer.net_liquidation == pytest.approx(55_555.0)
    assert "U9999999" not in json.dumps(acct_after_newer.model_dump())

    # 4. Gateway sync saves GATEWAY_LIVE; subsequent Flex/CSV never overwrites GATEWAY_LIVE
    live_ib = FakeLedgerIB(offline=False)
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
    live_ib.fills_opt = [
        Fill(
            contract=opt_c,
            execution=Execution(
                execId="gw-exec-1",
                acctNumber="U1234567",
                side="SLD",
                shares=1.0,
                price=5.40,
                orderId=101,
            ),
            commissionReport=CommissionReport(execId="gw-exec-1", commission=1.0, currency="USD"),
            time=now,
        )
    ]
    live_ib.positions_result = [
        Position(account="U1234567", contract=opt_c, position=-1.0, avgCost=540.0)
    ]
    live_ib.account_summary_result = [
        AccountValue("U1234567", "NetLiquidation", "120000", "USD", ""),
        AccountValue("U1234567", "MaintMarginReq", "24000", "USD", ""),
        AccountValue("U1234567", "ExcessLiquidity", "96000", "USD", ""),
        AccountValue("U1234567", "Cushion", "0.80", "", ""),
    ]
    svc_gw = LedgerService(
        settings=settings,
        repo=ledger_repo,
        broker_client=IBKRBrokerClient(settings, ib_factory=lambda: live_ib),
        flex_client=flex_client,
        now_fn=lambda: now,
        sleep=noop_sleep,
        runner=inline_to_thread,
    )
    gw_res = run_coro(svc_gw.sync_ledger(mode="full", include_gateway=True))
    assert gw_res.gateway_synced is True
    acct_gw = ledger_repo.load_account_summary()
    assert acct_gw is not None
    assert acct_gw.source == "GATEWAY_LIVE"
    assert acct_gw.net_liquidation == pytest.approx(120_000.0)
    assert acct_gw.cushion == pytest.approx(0.80)

    # Re-importing even a newer CSV must NOT overwrite GATEWAY_LIVE
    future_csv = (
        b"Statement,Header,Field Name,Field Value\n"
        b'Statement,Data,Period,"November 1, 2026 - December 31, 2026"\n'
        b"Net Asset Value,Header,Asset Class,Current Total\n"
        b"Net Asset Value,Data,Total,99999.00\n"
    )
    svc_gw.import_ledger_file("future.csv", future_csv)
    acct_preserved = ledger_repo.load_account_summary()
    assert acct_preserved is not None
    assert acct_preserved.source == "GATEWAY_LIVE"
    assert acct_preserved.net_liquidation == pytest.approx(120_000.0)

    # 5. Gateway sync where accountSummaryAsync returns empty still succeeds with concise notice
    live_ib.account_summary_result = []
    gw_empty_acct = run_coro(svc_gw.sync_ledger(mode="full", include_gateway=True))
    assert gw_empty_acct.gateway_synced is True
    assert any("no monetary fields" in n for n in gw_empty_acct.notices)


def test_portfolio_sync_persists_daily_pnl_and_prior_close_for_standing(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, gateway_enabled=True)

    class _PnlMarkIB(FakeLedgerIB):
        def reqPnL(self, acct: str, model: str = "") -> Any:  # noqa: N802
            return SimpleNamespace(dailyPnL=450.0, unrealizedPnL=2000.0, realizedPnL=0.0)

        def cancelPnL(self, acct: str, model: str = "") -> None:  # noqa: N802
            return None

        def reqMktData(self, contract: Any, *_args: Any, **_kwargs: Any) -> Any:  # noqa: N802
            return SimpleNamespace(bid=149.8, ask=150.2, last=150.0, close=146.0)

        def cancelMktData(self, contract: Any) -> None:  # noqa: N802
            return None

    live_ib = _PnlMarkIB(offline=False)
    stk_c = Contract(secType="STK", conId=4815, symbol="NVDA", currency="USD")
    live_ib.positions_result = [
        Position(account="U1234567", contract=stk_c, position=100.0, avgCost=130.0)
    ]
    live_ib.account_summary_result = [
        AccountValue("U1234567", "NetLiquidation", "125000", "USD", ""),
        AccountValue("U1234567", "TotalCashValue", "30000", "USD", ""),
    ]

    analyzer = AnalyzerService(
        settings=settings,
        repo=CSVRepository(settings.storage, root=tmp_path),
        broker_client=IBKRBrokerClient(settings, ib_factory=lambda: live_ib),
        runner=inline_to_thread,
    )
    analyzer.portfolio.now_fn = lambda: datetime(2026, 11, 12, 16, 0, 0, tzinfo=UTC)
    analyzer.portfolio.sleep = noop_sleep
    sync_res = run_coro(analyzer.portfolio.sync_account_standing(refresh_marks=True))
    assert sync_res.account_synced is True
    assert sync_res.marks_refreshed == 1
    assert sync_res.report.account is not None
    assert sync_res.report.account.daily_pnl == pytest.approx(450.0)
    assert sync_res.report.health.total_daily_pnl == pytest.approx(450.0)
    assert sync_res.report.health.daily_pnl_source == "IBKR_PNL"

    nvda = sync_res.report.groups[0]
    assert nvda.spot_prior_close == pytest.approx(146.0)
    assert nvda.spot_change == pytest.approx(4.0)
    assert nvda.total_daily_pnl == pytest.approx(400.0)

    # Cached get_portfolio_standing retains _live_prior_closes & persisted daily_pnl
    standing_res = analyzer.portfolio.get_portfolio_standing()
    assert standing_res.report.health.total_daily_pnl == pytest.approx(450.0)
    assert standing_res.report.groups[0].total_daily_pnl == pytest.approx(400.0)
