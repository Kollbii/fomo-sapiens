"""Tests for Account Standing schema, repository persistence, Gateway sync, and Flex/CSV parsers."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ib_async import AccountValue, Contract, Position
from pydantic import ValidationError

from src.broker.client import IBKRBrokerClient
from src.broker.flex import (
    parse_activity_csv_account_summary,
    parse_flex_xml_account_summary,
)
from src.broker.ledger_sync import (
    fetch_gateway_account_summary,
    fetch_gateway_positions,
    refresh_open_position_quotes,
)
from src.core.config import IBKRSettings, LedgerSettings, Settings
from src.core.exceptions import ConfigurationError, StorageSchemaError
from src.storage.ledger_repository import LedgerRepository, LedgerSyncState
from src.storage.ledger_schema import AccountSummarySnapshot, LedgerPositionRow
from tests.support.aio import noop_sleep, run_coro
from tests.support.ib_fakes import FakeLedgerIB


class _FakeAccountIB(FakeLedgerIB):
    """Local `FakeLedgerIB` extension adding `accountSummaryAsync` for unit tests."""

    def __init__(self, *, offline: bool = False) -> None:
        super().__init__(offline=offline)
        self.account_summary_calls = 0
        self.account_summary_result: list[Any] = []

    async def accountSummaryAsync(self, account: str = "") -> list[Any]:  # noqa: N802
        self.account_summary_calls += 1
        return list(self.account_summary_result)


def _settings(*, enabled: bool = True) -> Settings:
    return Settings(
        ibkr=IBKRSettings(
            market_data_mode="DELAYED",
            default_market_data_type=3,
            fallback_market_data_type=4,
        ),
        ledger=LedgerSettings(gateway_sync_enabled=enabled),
    )


def test_account_summary_snapshot_validation() -> None:
    snap = AccountSummarySnapshot(
        source="GATEWAY_LIVE",
        currency=" eur ",
        account_type=" Margin ",
        account_count=2,
        net_liquidation="125,432.50",
        total_cash_value="25,000.00",
        settled_cash=24_500.0,
        accrued_cash=math.nan,
        buying_power=1e10,  # IBKR sentinel -> None
        equity_with_loan="--",
        gross_position_value=100_000.0,
        cushion=0.42,
        leverage=0.80,
        day_trades_remaining="-1",
        updated_at="20261112;153000",
    )
    assert snap.currency == "EUR"
    assert snap.account_type == "Margin"
    assert snap.account_count == 2
    assert snap.net_liquidation == pytest.approx(125_432.50)
    assert snap.total_cash_value == pytest.approx(25_000.0)
    assert snap.settled_cash == pytest.approx(24_500.0)
    assert snap.accrued_cash is None
    assert snap.buying_power is None
    assert snap.equity_with_loan is None
    assert snap.day_trades_remaining is None
    assert snap.updated_at == "2026-11-12T15:30:00Z"

    # Defaults & integer day_trades_remaining >= 0
    snap_default = AccountSummarySnapshot(
        source="FLEX_NAV",
        currency="   ",
        account_type="   ",
        day_trades_remaining=3,
        updated_at=datetime(2026, 11, 12, 16, 0, 0, tzinfo=UTC),
    )
    assert snap_default.currency == "USD"
    assert snap_default.account_type is None
    assert snap_default.account_count == 1
    assert snap_default.day_trades_remaining == 3
    assert snap_default.updated_at == "2026-11-12T16:00:00Z"

    # Negative day_trades_remaining int -> None
    snap_neg_dt = AccountSummarySnapshot(
        source="ACTIVITY_CSV",
        day_trades_remaining=-1,
        updated_at="2026-11-12T16:00:00Z",
    )
    assert snap_neg_dt.day_trades_remaining is None

    # extra="forbid" rejects account IDs and unknown fields
    with pytest.raises(ValidationError):
        AccountSummarySnapshot(
            source="GATEWAY_LIVE",
            updated_at="2026-11-12T16:00:00Z",
            accountId="U1234567",  # type: ignore[call-arg]
        )

    # Invalid values rejected
    for bad_kwargs in (
        {"source": "UNKNOWN_SOURCE", "updated_at": "2026-11-12T16:00:00Z"},
        {"source": "GATEWAY_LIVE", "account_count": 0, "updated_at": "2026-11-12T16:00:00Z"},
        {
            "source": "GATEWAY_LIVE",
            "net_liquidation": "not-a-num",
            "updated_at": "2026-11-12T16:00:00Z",
        },
        {"source": "GATEWAY_LIVE", "net_liquidation": True, "updated_at": "2026-11-12T16:00:00Z"},
        {
            "source": "GATEWAY_LIVE",
            "day_trades_remaining": True,
            "updated_at": "2026-11-12T16:00:00Z",
        },
        {"source": "GATEWAY_LIVE", "currency": "TOOLONGCURR", "updated_at": "2026-11-12T16:00:00Z"},
        {"source": "GATEWAY_LIVE", "updated_at": "not-a-timestamp"},
    ):
        with pytest.raises(ValidationError):
            AccountSummarySnapshot(**bad_kwargs)


def test_ledger_repository_account_summary_round_trip_cache_and_corrupt_recovery(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    repo = LedgerRepository(tmp_path / "ledger")
    assert repo.load_account_summary() is None

    snap = AccountSummarySnapshot(
        source="GATEWAY_LIVE",
        currency="USD",
        account_type="INDIVIDUAL",
        account_count=1,
        net_liquidation=150_000.0,
        total_cash_value=50_000.0,
        settled_cash=48_000.0,
        excess_liquidity=90_000.0,
        cushion=0.60,
        leverage=0.67,
        day_trades_remaining=3,
        updated_at="2026-11-12T15:30:00Z",
    )
    saved = repo.save_account_summary(snap)
    assert saved == snap
    assert repo.account_summary_path.is_file()
    assert list(repo.ledger_dir.glob(".*.tmp")) == []

    # Cache hit returns equal model without failing if file isn't re-parsed
    loaded = repo.load_account_summary()
    assert loaded == snap

    # Verify stat-sig cache hit directly, then invalidate by updating file on disk
    assert repo._acct_cache_sig is not None
    assert repo._acct_cache_data == snap
    updated = snap.model_copy(
        update={"net_liquidation": 155_000.0, "updated_at": "2026-11-12T16:00:00Z"}
    )
    repo.account_summary_path.write_text(
        json.dumps(updated.model_dump(), indent=2), encoding="utf-8"
    )
    reloaded = repo.load_account_summary()
    assert reloaded == updated

    # Corrupt JSON -> logs warning and returns None
    with caplog.at_level("WARNING"):
        repo.account_summary_path.write_text("{corrupt-json", encoding="utf-8")
        assert repo.load_account_summary() is None
    assert "account_summary.json corrupt" in caplog.text

    # Schema-invalid JSON (extra accountId) -> logs warning and returns None
    repo.account_summary_path.write_text(
        json.dumps(
            {
                "source": "GATEWAY_LIVE",
                "accountId": "U1234567",
                "updated_at": "2026-11-12T16:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    assert repo.load_account_summary() is None


def test_ledger_sync_state_backward_compatibility_and_account_metadata(tmp_path: Path) -> None:
    repo = LedgerRepository(tmp_path / "ledger")
    repo.ensure_layout()

    # Legacy sync_state.json without last_account_sync_at / account_summary_source
    legacy_payload = {
        "last_sync_at": "2026-11-10T12:00:00Z",
        "last_sync_mode": "full",
        "source_counts": {"FLEX_IMPORT": 2},
        "total_executions": 0,
        "open_positions_count": 0,
        "recommended_incremental_mode": "full",
    }
    repo.sync_state_path.write_text(json.dumps(legacy_payload), encoding="utf-8")
    loaded_legacy = repo.load_sync_state()
    assert loaded_legacy["last_sync_at"] == "2026-11-10T12:00:00Z"
    assert loaded_legacy["last_account_sync_at"] is None
    assert loaded_legacy["account_summary_source"] is None

    # Saving account summary backfills load_sync_state() when sync_state fields are None
    snap = AccountSummarySnapshot(
        source="FLEX_NAV",
        net_liquidation=100_000.0,
        updated_at="2026-11-12T17:00:00Z",
    )
    repo.save_account_summary(snap)
    loaded_with_acct = repo.load_sync_state()
    assert loaded_with_acct["last_account_sync_at"] == "2026-11-12T17:00:00Z"
    assert loaded_with_acct["account_summary_source"] == "FLEX_NAV"

    # Calling save_sync_state without explicit account args preserves account_summary.json metadata
    saved_state = repo.save_sync_state(
        last_sync_at="2026-11-12T18:00:00Z",
        last_sync_mode="monthly",
    )
    assert saved_state["last_account_sync_at"] == "2026-11-12T17:00:00Z"
    assert saved_state["account_summary_source"] == "FLEX_NAV"

    # Explicit override on save_sync_state works too
    saved_override = repo.save_sync_state(
        last_sync_at="2026-11-12T19:00:00Z",
        last_sync_mode="gateway",
        last_account_sync_at="2026-11-12T19:00:00Z",
        account_summary_source="GATEWAY_LIVE",
    )
    assert saved_override["last_account_sync_at"] == "2026-11-12T19:00:00Z"
    assert saved_override["account_summary_source"] == "GATEWAY_LIVE"
    assert LedgerSyncState.model_validate(saved_override).account_summary_source == "GATEWAY_LIVE"


def test_fetch_gateway_account_summary_gating_stripping_and_aggregation() -> None:
    # 1. Opt-in gating
    disabled_ib = _FakeAccountIB()
    disabled_broker = IBKRBrokerClient(_settings(enabled=False), ib_factory=lambda: disabled_ib)
    with pytest.raises(ConfigurationError, match="ENABLE_GATEWAY_LEDGER_SYNC"):
        run_coro(fetch_gateway_account_summary(disabled_broker))
    assert not disabled_broker.is_connected
    assert disabled_ib.account_summary_calls == 0

    ts = datetime(2026, 11, 12, 15, 30, 0, tzinfo=UTC)

    # 2. Empty / $LEDGER-only / BASE-only -> returns None
    empty_ib = _FakeAccountIB()
    empty_ib.account_summary_result = [
        AccountValue("U1234567", "$LEDGER:USD", "50000", "USD", ""),
        AccountValue("U1234567", "NetLiquidation", "50000", "BASE", ""),
    ]
    empty_broker = IBKRBrokerClient(_settings(enabled=True), ib_factory=lambda: empty_ib)
    assert run_coro(fetch_gateway_account_summary(empty_broker, clock=lambda: ts)) is None

    # 3. Single account: filters $LEDGER:* and BASE, uses IBKR Cushion/Leverage, strips U1234567
    single_ib = _FakeAccountIB()
    single_ib.account_summary_result = [
        AccountValue("U1234567", "AccountType", "INDIVIDUAL", "", ""),
        AccountValue("U1234567", "$LEDGER:ALL", "999999", "USD", ""),
        AccountValue("U1234567", "TotalCashValue", "30000", "BASE", ""),  # duplicate BASE ignored
        AccountValue("U1234567", "NetLiquidation", "120000", "USD", ""),
        AccountValue("U1234567", "TotalCashValue", "30000", "USD", ""),
        AccountValue("U1234567", "SettledCash", "28000", "USD", ""),
        AccountValue("U1234567", "AccruedCash", "125.5", "USD", ""),
        AccountValue("U1234567", "BuyingPower", "240000", "USD", ""),
        AccountValue("U1234567", "EquityWithLoanValue", "119500", "USD", ""),
        AccountValue("U1234567", "GrossPositionValue", "90000", "USD", ""),
        AccountValue("U1234567", "InitMarginReq", "22000", "USD", ""),
        AccountValue("U1234567", "MaintMarginReq", "18000", "USD", ""),
        AccountValue("U1234567", "AvailableFunds", "98000", "USD", ""),
        AccountValue("U1234567", "ExcessLiquidity", "102000", "USD", ""),
        AccountValue("U1234567", "Cushion", "0.85", "", ""),
        AccountValue("U1234567", "LookAheadInitMarginReq", "23000", "USD", ""),
        AccountValue("U1234567", "LookAheadMaintMarginReq", "19000", "USD", ""),
        AccountValue("U1234567", "LookAheadExcessLiquidity", "101000", "USD", ""),
        AccountValue("U1234567", "RegTEquity", "120000", "USD", ""),
        AccountValue("U1234567", "RegTMargin", "45000", "USD", ""),
        AccountValue("U1234567", "SMA", "75000", "USD", ""),
        AccountValue("U1234567", "Leverage", "0.75", "", ""),
        AccountValue("U1234567", "DayTradesRemaining", "-1", "", ""),
    ]
    single_broker = IBKRBrokerClient(_settings(enabled=True), ib_factory=lambda: single_ib)
    single_snap = run_coro(fetch_gateway_account_summary(single_broker, clock=lambda: ts))
    assert single_snap is not None
    assert single_snap.source == "GATEWAY_LIVE"
    assert single_snap.currency == "USD"
    assert single_snap.account_type == "INDIVIDUAL"
    assert single_snap.account_count == 1
    assert single_snap.net_liquidation == pytest.approx(120_000.0)
    assert single_snap.total_cash_value == pytest.approx(30_000.0)
    assert single_snap.settled_cash == pytest.approx(28_000.0)
    assert single_snap.accrued_cash == pytest.approx(125.5)
    assert single_snap.buying_power == pytest.approx(240_000.0)
    assert single_snap.equity_with_loan == pytest.approx(119_500.0)
    assert single_snap.gross_position_value == pytest.approx(90_000.0)
    assert single_snap.init_margin_req == pytest.approx(22_000.0)
    assert single_snap.maint_margin_req == pytest.approx(18_000.0)
    assert single_snap.available_funds == pytest.approx(98_000.0)
    assert single_snap.excess_liquidity == pytest.approx(102_000.0)
    assert single_snap.cushion == pytest.approx(0.85)
    assert single_snap.look_ahead_init_margin == pytest.approx(23_000.0)
    assert single_snap.look_ahead_maint_margin == pytest.approx(19_000.0)
    assert single_snap.look_ahead_excess_liquidity == pytest.approx(101_000.0)
    assert single_snap.reg_t_equity == pytest.approx(120_000.0)
    assert single_snap.reg_t_margin == pytest.approx(45_000.0)
    assert single_snap.sma == pytest.approx(75_000.0)
    assert single_snap.leverage == pytest.approx(0.75)
    assert single_snap.day_trades_remaining is None
    assert single_snap.updated_at == "2026-11-12T15:30:00Z"
    assert "U1234567" not in repr(single_snap)
    assert "U1234567" not in single_snap.model_dump_json()

    # Single-account fallback calculation when Cushion/Leverage tags omitted
    fallback_ib = _FakeAccountIB()
    fallback_ib.account_summary_result = [
        AccountValue("U1234567", "NetLiquidation", "100000", "USD", ""),
        AccountValue("U1234567", "ExcessLiquidity", "40000", "USD", ""),
        AccountValue("U1234567", "GrossPositionValue", "60000", "USD", ""),
    ]
    fallback_broker = IBKRBrokerClient(_settings(enabled=True), ib_factory=lambda: fallback_ib)
    fallback_snap = run_coro(fetch_gateway_account_summary(fallback_broker, clock=lambda: ts))
    assert fallback_snap is not None
    assert fallback_snap.cushion == pytest.approx(0.40)
    assert fallback_snap.leverage == pytest.approx(0.60)

    # 4. Multi-account aggregation: sums monetary fields, prevents per-account dup double-count,
    #    recomputes cushion & leverage from summed totals, strips both account IDs.
    multi_ib = _FakeAccountIB()
    multi_ib.account_summary_result = [
        AccountValue("U1234567", "AccountType", "MARGIN", "", ""),
        AccountValue("U1234567", "NetLiquidation", "100000", "USD", ""),
        AccountValue("U1234567", "NetLiquidation", "100000", "USD", ""),  # dup inside same acct
        AccountValue("U1234567", "ExcessLiquidity", "40000", "USD", ""),
        AccountValue("U1234567", "GrossPositionValue", "80000", "USD", ""),
        AccountValue("U1234567", "Cushion", "0.99", "", ""),  # ignored when account_count > 1
        AccountValue("U1234567", "Leverage", "9.99", "", ""),  # ignored when account_count > 1
        AccountValue("DU999999", "AccountType", "MARGIN", "", ""),
        AccountValue("DU999999", "NetLiquidation", "300000", "USD", ""),
        AccountValue("DU999999", "ExcessLiquidity", "160000", "USD", ""),
        AccountValue("DU999999", "GrossPositionValue", "120000", "USD", ""),
        AccountValue("DU999999", "DayTradesRemaining", "2", "", ""),
    ]
    multi_broker = IBKRBrokerClient(_settings(enabled=True), ib_factory=lambda: multi_ib)
    multi_snap = run_coro(fetch_gateway_account_summary(multi_broker, clock=lambda: ts))
    assert multi_snap is not None
    assert multi_snap.account_count == 2
    assert multi_snap.account_type == "MARGIN"
    assert multi_snap.net_liquidation == pytest.approx(400_000.0)
    assert multi_snap.excess_liquidity == pytest.approx(200_000.0)
    assert multi_snap.gross_position_value == pytest.approx(200_000.0)
    assert multi_snap.cushion == pytest.approx(0.50)
    assert multi_snap.leverage == pytest.approx(0.50)
    assert multi_snap.day_trades_remaining == 2
    for acct_id in ("U1234567", "DU999999"):
        assert acct_id not in repr(multi_snap)
        assert acct_id not in multi_snap.model_dump_json()


def test_fetch_gateway_positions_gating_and_stripping() -> None:
    disabled_ib = _FakeAccountIB()
    disabled_broker = IBKRBrokerClient(_settings(enabled=False), ib_factory=lambda: disabled_ib)
    with pytest.raises(ConfigurationError, match="ENABLE_GATEWAY_LEDGER_SYNC"):
        run_coro(fetch_gateway_positions(disabled_broker))
    assert disabled_ib.positions_calls == 0

    ts = datetime(2026, 11, 12, 15, 30, 0, tzinfo=UTC)
    fake_ib = _FakeAccountIB()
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
    fut_c = Contract(secType="FUT", conId=9999, symbol="ES", currency="USD")
    fake_ib.positions_result = [
        Position(account="U1234567", contract=opt_c, position=-2.0, avgCost=540.0),
        Position(account="U1234567", contract=stk_c, position=15.0, avgCost=180.0),
        Position(account="U1234567", contract=fut_c, position=1.0, avgCost=5900.0),
        Position(account="U1234567", contract=opt_c, position=0.0, avgCost=0.0),
    ]

    broker = IBKRBrokerClient(_settings(enabled=True), ib_factory=lambda: fake_ib)
    positions = run_coro(fetch_gateway_positions(broker, include_stock=True, clock=lambda: ts))
    assert fake_ib.positions_calls == 1
    assert len(positions) == 2
    assert {p.asset_class for p in positions} == {"OPT", "STK"}
    assert "U1234567" not in repr(positions)

    opt_only = run_coro(fetch_gateway_positions(broker, include_stock=False, clock=lambda: ts))
    assert len(opt_only) == 1
    assert opt_only[0].asset_class == "OPT"


def test_parse_flex_xml_account_summary() -> None:
    xml_payload = b"""<?xml version="1.0" encoding="UTF-8"?>
<FlexQueryResponse queryName="NAV" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" toDate="20261112">
      <EquitySummaryInBase>
        <EquitySummaryByReportDateInBase accountId="U1234567" currency="USD"
            reportDate="20261111" cash="20000" stock="60000" options="-1500" total="78500" />
        <EquitySummaryByReportDateInBase accountId="U1234567" currency="USD"
            reportDate="20261112" cash="25000.50" stock="70000" options="-2000" total="93000.50" />
      </EquitySummaryInBase>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD"
            endingCash="10000" endingSettledCash="9000" toDate="20261112" />
        <CashReportCurrency accountId="U1234567" currency="BASE_SUMMARY"
            endingCash="25000.50" endingSettledCash="24100.25" toDate="20261112" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""
    snap = parse_flex_xml_account_summary(xml_payload)
    assert snap is not None
    assert snap.source == "FLEX_NAV"
    assert snap.currency == "USD"
    assert snap.account_count == 1
    assert snap.net_liquidation == pytest.approx(93_000.50)
    assert snap.total_cash_value == pytest.approx(25_000.50)
    assert snap.settled_cash == pytest.approx(24_100.25)
    assert snap.gross_position_value == pytest.approx(72_000.0)
    assert snap.updated_at == "2026-11-12T00:00:00Z"
    assert "U1234567" not in repr(snap)
    assert "U1234567" not in snap.model_dump_json()

    # Trades-only XML without NAV/Cash returns None
    no_nav_xml = (
        b"<FlexQueryResponse><FlexStatements><FlexStatement accountId='U1234567'>"
        b"<Trades/></FlexStatement></FlexStatements></FlexQueryResponse>"
    )
    assert parse_flex_xml_account_summary(no_nav_xml) is None

    # DTD/ENTITY rejection preserved
    xxe_xml = b"<!DOCTYPE foo [<!ENTITY bar 'baz'>]><FlexQueryResponse/>"
    with pytest.raises(StorageSchemaError, match="DTD/ENTITY"):
        parse_flex_xml_account_summary(xxe_xml)


def test_parse_activity_csv_account_summary() -> None:
    activity_csv = (
        "Statement,Header,Field Name,Field Value\n"
        'Statement,Data,Period,"November 1, 2026 - November 12, 2026"\n'
        "Account Information,Header,Field Name,Field Value\n"
        "Account Information,Data,Account,U9999999\n"
        "Account Information,Data,Account Type,Individual\n"
        "Account Information,Data,Base Currency,USD\n"
        "Net Asset Value,Header,Asset Class,Prior Total,Current Long,"
        "Current Short,Current Total,Change\n"
        'Net Asset Value,Data,Cash,20000.00,25000.00,0.00,"25,000.00",5000.00\n'
        'Net Asset Value,Data,Stock,65000.00,70000.00,0.00,"70,000.00",5000.00\n'
        'Net Asset Value,Data,Options,-1000.00,0.00,-1200.00,"-1,200.00",-200.00\n'
        'Net Asset Value,Data,Total,84000.00,95000.00,-1200.00,"93,800.00",9800.00\n'
        "Cash Report,Header,Currency Summary,Total,Securities,Futures,\n"
        "Cash Report,Data,Base Currency Summary,,,,\n"
        'Cash Report,Data,Ending Cash,"25,000.00",25000.00,0.00,\n'
        'Cash Report,Data,Ending Settled Cash,"24,500.00",24500.00,0.00,\n'
        "Cash Report,Data,USD,,,,\n"
        "Cash Report,Data,Ending Cash,15000.00,15000.00,0.00,\n"
        "Cash Report,Data,Ending Settled Cash,15000.00,15000.00,0.00,\n"
    )
    snap = parse_activity_csv_account_summary(activity_csv)
    assert snap is not None
    assert snap.source == "ACTIVITY_CSV"
    assert snap.currency == "USD"
    assert snap.account_type == "Individual"
    assert snap.account_count == 1
    assert snap.net_liquidation == pytest.approx(93_800.0)
    assert snap.total_cash_value == pytest.approx(25_000.0)
    assert snap.settled_cash == pytest.approx(24_500.0)
    assert snap.gross_position_value == pytest.approx(71_200.0)
    assert snap.updated_at == "2026-11-12T00:00:00Z"
    assert "U9999999" not in repr(snap)
    assert "U9999999" not in snap.model_dump_json()

    # Activity CSV with Trades only returns None
    trades_only = (
        "Statement,Header,Field Name,Field Value\n"
        'Statement,Data,Period,"November 1, 2026 - November 12, 2026"\n'
        "Trades,Header,Symbol,Quantity\n"
    )
    assert parse_activity_csv_account_summary(trades_only) is None

    # Flat Flex CSV returns None
    flat_csv = "Symbol,Quantity\nNVDA,-1\n"
    assert parse_activity_csv_account_summary(flat_csv) is None

    # NUL byte raises StorageSchemaError
    with pytest.raises(StorageSchemaError, match="NUL byte"):
        parse_activity_csv_account_summary(b"Statement,Header,Field Name\x00\n")


def test_gateway_daily_pnl_cleanup_and_quote_prior_close() -> None:
    snap = AccountSummarySnapshot(
        source="GATEWAY_LIVE",
        daily_pnl="-245.50",
        unrealized_pnl=1.7976931348623157e308,  # IBKR double sentinel -> None
        realized_pnl="120.25",
        updated_at="2026-11-12T15:30:00Z",
    )
    assert snap.daily_pnl == pytest.approx(-245.50)
    assert snap.unrealized_pnl is None
    assert snap.realized_pnl == pytest.approx(120.25)

    class _FakePnlIB(_FakeAccountIB):
        def __init__(self, *, fail_cancel_noop: bool = False) -> None:
            super().__init__()
            self.pnl_sub: list[tuple[str, str]] = []
            self.pnl_cancel: list[tuple[str, str]] = []
            self.raise_on_req = fail_cancel_noop

        def reqPnL(self, account: str, modelCode: str = "") -> Any:  # noqa: N802, N803
            if self.raise_on_req:
                raise RuntimeError("boom U9999")
            self.pnl_sub.append((account, modelCode))
            return SimpleNamespace(
                dailyPnL=315.40 if account == "U1234567" else -15.40,
                unrealizedPnL=1000.0,
                realizedPnL=200.0 if account == "U1234567" else float("nan"),
            )

        def cancelPnL(self, account: str, modelCode: str = "") -> None:  # noqa: N802, N803
            self.pnl_cancel.append((account, modelCode))

        def reqMktData(self, contract: Any, *_args: Any, **_kwargs: Any) -> Any:  # noqa: N802
            return SimpleNamespace(bid=104.0, ask=106.0, last=105.0, close=101.25)

        def cancelMktData(self, contract: Any) -> None:  # noqa: N802
            self.cancelled.append(contract)

    ib = _FakePnlIB()
    ib.account_summary_result = [
        AccountValue("U1234567", "NetLiquidation", "100000", "USD", ""),
        AccountValue("DU888888", "NetLiquidation", "50000", "USD", ""),
    ]
    ts = datetime(2026, 11, 12, 15, 30, 0, tzinfo=UTC)
    broker = IBKRBrokerClient(_settings(enabled=True), ib_factory=lambda: ib)
    summary = run_coro(fetch_gateway_account_summary(broker, clock=lambda: ts, sleep=noop_sleep))
    assert summary is not None
    assert summary.daily_pnl == pytest.approx(300.0)
    assert summary.unrealized_pnl == pytest.approx(2000.0)
    assert summary.realized_pnl == pytest.approx(200.0)
    assert set(ib.pnl_sub) == {("U1234567", ""), ("DU888888", "")}
    assert set(ib.pnl_cancel) == {("U1234567", ""), ("DU888888", "")}
    for acct_id in ("U1234567", "DU888888"):
        assert acct_id not in summary.model_dump_json()

    # Polling/reqPnL error still keeps accountSummary intact with daily_pnl=None
    ib_err = _FakePnlIB(fail_cancel_noop=True)
    ib_err.account_summary_result = [
        AccountValue("U1234567", "NetLiquidation", "100000", "USD", "")
    ]
    err_summary = run_coro(
        fetch_gateway_account_summary(
            IBKRBrokerClient(_settings(enabled=True), ib_factory=lambda: ib_err),
            clock=lambda: ts,
            sleep=noop_sleep,
        )
    )
    assert err_summary is not None
    assert err_summary.daily_pnl is None

    # refresh_open_position_quotes returns (mark, prior_close)
    quotes = run_coro(
        refresh_open_position_quotes(
            broker,
            [
                LedgerPositionRow(
                    conid=4815,
                    symbol="NVDA",
                    underlying="NVDA",
                    asset_class="STK",
                    position=100.0,
                    avg_cost=95.0,
                    source="GATEWAY_LIVE",
                    updated_at="2026-11-12T15:30:00Z",
                )
            ],
            sleep=noop_sleep,
        )
    )
    assert quotes == {4815: (105.0, 101.25)}
    assert len(ib.cancelled) == 1
