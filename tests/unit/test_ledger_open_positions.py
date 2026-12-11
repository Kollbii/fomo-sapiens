"""Unit tests for Trade Ledger open position MTM, DTE, and Gateway snapshot reconciliation."""

from __future__ import annotations

from datetime import date

import polars as pl
import pytest

from src.analytics.ledger import build_ledger_report
from src.analytics.ledger.engine import _compute_dte, _compute_profit_captured_pct
from tests.unit._ledger_test_helpers import (
    AS_OF,
    _empty_positions,
    _exec_df,
    _pos_df,
    _ts,
)


def test_open_mtm_separation_live_marks_flex_and_missing_marks() -> None:
    execs = _exec_df(
        [
            # Closed winning put (+200 realized)
            {
                "exec_id": "m-1",
                "underlying": "NVDA",
                "expiry": "20261106",
                "strike": 130.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 2.00,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(15),
            },
            {
                "exec_id": "m-2",
                "underlying": "NVDA",
                "expiry": "20261106",
                "strike": 130.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.0,
                "proceeds": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "EXPIRED",
                "executed_at": _ts(6),
            },
            # Open FIFO multi-lot calls: 1 @ $4.00, 1 @ $6.00; close 1 @ $3.00 -> FIFO realizes +100
            # Remaining open short call: -1 @ $6.00 (cost_basis = -600.0)
            {
                "exec_id": "m-3",
                "underlying": "NVDA",
                "conid": 700001,
                "expiry": "20261218",
                "strike": 145.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 4.00,
                "commission": 0.65,
                "open_close": None,  # GATEWAY_LIVE style
                "executed_at": _ts(8),
            },
            {
                "exec_id": "m-4",
                "underlying": "NVDA",
                "conid": 700001,
                "expiry": "20261218",
                "strike": 145.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 6.00,
                "commission": 0.65,
                "open_close": None,
                "executed_at": _ts(7),
            },
            {
                "exec_id": "m-5",
                "underlying": "NVDA",
                "conid": 700001,
                "expiry": "20261218",
                "strike": 145.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 3.00,
                "commission": 0.65,
                "open_close": None,
                "executed_at": _ts(4),
            },
            # Second open option WITHOUT mark anywhere -> NONE
            {
                "exec_id": "m-6",
                "underlying": "AVGO",
                "expiry": "20261218",
                "strike": 170.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 3.50,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(3),
            },
        ]
    )
    pos = _pos_df(
        [
            {
                "conid": 700001,
                "underlying": "NVDA",
                "asset_class": "OPT",
                "expiry": "20261218",
                "strike": 145.0,
                "right": "C",
                "position": -1.0,
                "avg_cost": 6.00,
                "mark_price": 5.20,
            }
        ]
    )

    # View 1: strictly realized, no unrealized contamination
    v1 = build_ledger_report(execs, pos, view="realized", live_marks={700001: 4.50}, as_of=AS_OF)
    assert v1.open_positions == []
    assert v1.kpis.unrealized_mtm_ex_fee is None
    assert v1.kpis.realized_pnl_ex_fee == pytest.approx(300.0)  # +200 (expired) + 100 (FIFO)

    # View 2 with live mark override (4.50 beats Flex 5.20)
    v2_live = build_ledger_report(
        execs, pos, view="open_mtm", live_marks={700001: 4.50}, as_of=AS_OF
    )
    assert v2_live.kpis.realized_pnl_ex_fee == pytest.approx(300.0)
    assert len(v2_live.open_positions) == 2

    avgo_pos = next(p for p in v2_live.open_positions if p.underlying == "AVGO")
    assert avgo_pos.mark_price is None
    assert avgo_pos.mark_source == "NONE"
    assert avgo_pos.market_value is None
    assert avgo_pos.unrealized_pnl_ex_fee is None
    assert avgo_pos.cost_basis_ex_fee == pytest.approx(350.0)

    nvda_pos = next(p for p in v2_live.open_positions if p.underlying == "NVDA")
    assert nvda_pos.quantity == pytest.approx(-1.0)
    assert nvda_pos.avg_cost_price == pytest.approx(6.00)
    assert nvda_pos.cost_basis_ex_fee == pytest.approx(-600.0)
    assert nvda_pos.mark_price == pytest.approx(4.50)
    assert nvda_pos.mark_source == "LIVE_GATEWAY"
    assert nvda_pos.market_value == pytest.approx(-450.0)
    assert nvda_pos.unrealized_pnl_ex_fee == pytest.approx(150.0)
    assert v2_live.kpis.unrealized_mtm_ex_fee == pytest.approx(150.0)

    # Without live_marks, falls back to FLEX_MARK (5.20 -> +80 MTM)
    v2_flex = build_ledger_report(execs, pos, view="open_mtm", live_marks=None, as_of=AS_OF)
    nvda_flex = next(p for p in v2_flex.open_positions if p.underlying == "NVDA")
    assert nvda_flex.mark_source == "FLEX_MARK"
    assert nvda_flex.unrealized_pnl_ex_fee == pytest.approx(80.0)

    # When ALL open positions lack marks, unrealized_mtm_ex_fee is None
    v2_nomark = build_ledger_report(
        execs.filter(pl.col("underlying") == "AVGO"),
        _empty_positions(),
        view="open_mtm",
        as_of=AS_OF,
    )
    assert v2_nomark.kpis.unrealized_mtm_ex_fee is None


def test_open_position_view_populates_conid_and_opened_at() -> None:
    execs = _exec_df(
        [
            # Two OPT lots for same NVDA contract at different timestamps -> earliest opened_at
            {
                "exec_id": "op-1",
                "underlying": "NVDA",
                "conid": 700111,
                "expiry": "20261218",
                "strike": 140.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 3.0,
                "open_close": "O",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "op-2",
                "underlying": "NVDA",
                "conid": 700111,
                "expiry": "20261218",
                "strike": 140.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 3.5,
                "open_close": "O",
                "executed_at": _ts(4),
            },
            # Two STK lots for NVDA at different timestamps -> earliest executed_at
            {
                "exec_id": "stk-1",
                "underlying": "NVDA",
                "asset_class": "STK",
                "conid": 4815747,
                "side": "BOT",
                "quantity": 50.0,
                "price": 120.0,
                "open_close": "O",
                "executed_at": _ts(12),
            },
            {
                "exec_id": "stk-2",
                "underlying": "NVDA",
                "asset_class": "STK",
                "conid": 4815747,
                "side": "BOT",
                "quantity": 50.0,
                "price": 125.0,
                "open_close": "O",
                "executed_at": _ts(6),
            },
        ]
    )
    pos = _pos_df(
        [
            # Matched STK (overrides/confirms conid)
            {
                "conid": 4815747,
                "underlying": "NVDA",
                "asset_class": "STK",
                "position": 100.0,
                "avg_cost": 122.5,
                "mark_price": 130.0,
                "updated_at": _ts(1),
            },
            # Unmatched OPT position (no executions) -> uses pos_row.conid and pos_row.updated_at
            {
                "conid": 990001,
                "underlying": "AVGO",
                "asset_class": "OPT",
                "expiry": "20270115",
                "strike": 180.0,
                "right": "P",
                "position": -1.0,
                "avg_cost": 4.0,
                "mark_price": 3.2,
                "updated_at": "2026-11-11T18:30:00Z",
            },
            # Unmatched STK position with blank updated_at -> opened_at=None
            {
                "conid": 880002,
                "underlying": "PLTR",
                "asset_class": "STK",
                "position": 100.0,
                "avg_cost": 40.0,
                "mark_price": 45.0,
                "updated_at": "",
            },
        ]
    )

    rep = build_ledger_report(
        execs,
        pos,
        window="ALL",
        view="open_mtm",
        include_stock_gain=True,
        include_standalone_open_stocks=True,
        as_of=AS_OF,
    )
    by_key = {p.position_key: p for p in rep.open_positions}

    nvda_opt = by_key["OPT:NVDA:20261218:140:C"]
    assert nvda_opt.conid == 700111
    assert nvda_opt.opened_at == _ts(10)

    nvda_stk = by_key["STK:NVDA"]
    assert nvda_stk.conid == 4815747
    assert nvda_stk.opened_at == _ts(12)

    avgo_opt = by_key["OPT:AVGO:20270115:180:P"]
    assert avgo_opt.conid == 990001
    assert avgo_opt.opened_at == "2026-11-11T18:30:00Z"

    pltr_stk = by_key["STK:PLTR"]
    assert pltr_stk.conid == 880002
    assert pltr_stk.opened_at is None


def test_closed_positions_not_resurrected_by_stale_flex_while_newer_gateway_kept() -> None:
    execs = _exec_df(
        [
            # NVDA OPT closed to zero at _ts(2)
            {
                "exec_id": "cl-nvda-opt-1",
                "underlying": "NVDA",
                "conid": 710001,
                "expiry": "20261218",
                "strike": 140.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 3.00,
                "open_close": "O",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "cl-nvda-opt-2",
                "underlying": "NVDA",
                "conid": 710001,
                "expiry": "20261218",
                "strike": 140.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 1.00,
                "open_close": "C",
                "executed_at": _ts(2),
            },
            # NVDA STK closed to zero at _ts(2)
            {
                "exec_id": "cl-nvda-stk-1",
                "underlying": "NVDA",
                "asset_class": "STK",
                "conid": 4815747,
                "side": "BOT",
                "quantity": 100.0,
                "price": 120.0,
                "open_close": "O",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "cl-nvda-stk-2",
                "underlying": "NVDA",
                "asset_class": "STK",
                "conid": 4815747,
                "side": "SLD",
                "quantity": 100.0,
                "price": 130.0,
                "open_close": "C",
                "executed_at": _ts(2),
            },
            # CRDO OPT & STK closed to zero at _ts(2) (stale GATEWAY_LIVE <= _ts(2))
            {
                "exec_id": "cl-crdo-opt-1",
                "underlying": "CRDO",
                "conid": 710002,
                "expiry": "20261218",
                "strike": 45.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 2.00,
                "open_close": "O",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "cl-crdo-opt-2",
                "underlying": "CRDO",
                "conid": 710002,
                "expiry": "20261218",
                "strike": 45.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 3.00,
                "open_close": "C",
                "executed_at": _ts(2),
            },
            {
                "exec_id": "cl-crdo-stk-1",
                "underlying": "CRDO",
                "asset_class": "STK",
                "conid": 710003,
                "side": "BOT",
                "quantity": 50.0,
                "price": 40.0,
                "open_close": "O",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "cl-crdo-stk-2",
                "underlying": "CRDO",
                "asset_class": "STK",
                "conid": 710003,
                "side": "SLD",
                "quantity": 50.0,
                "price": 44.0,
                "open_close": "C",
                "executed_at": _ts(2),
            },
            # AVGO OPT & STK closed at _ts(3), then reopened live via newer GATEWAY_LIVE (_ts(1))
            {
                "exec_id": "cl-avgo-opt-1",
                "underlying": "AVGO",
                "conid": 710004,
                "expiry": "20261218",
                "strike": 170.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 4.00,
                "open_close": "O",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "cl-avgo-opt-2",
                "underlying": "AVGO",
                "conid": 710004,
                "expiry": "20261218",
                "strike": 170.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 1.50,
                "open_close": "C",
                "executed_at": _ts(3),
            },
            {
                "exec_id": "cl-avgo-stk-1",
                "underlying": "AVGO",
                "asset_class": "STK",
                "conid": 710005,
                "side": "BOT",
                "quantity": 50.0,
                "price": 150.0,
                "open_close": "O",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "cl-avgo-stk-2",
                "underlying": "AVGO",
                "asset_class": "STK",
                "conid": 710005,
                "side": "SLD",
                "quantity": 50.0,
                "price": 160.0,
                "open_close": "C",
                "executed_at": _ts(3),
            },
        ]
    )
    pos = _pos_df(
        [
            # Stale FLEX_* rows (updated_at <= closing exec) must NOT resurrect closed contracts
            {
                "conid": 710001,
                "underlying": "NVDA",
                "asset_class": "OPT",
                "expiry": "20261218",
                "strike": 140.0,
                "right": "C",
                "position": -1.0,
                "avg_cost": 3.00,
                "mark_price": 2.00,
                "source": "FLEX_ACTIVITY_365",
                "updated_at": _ts(3),
            },
            {
                "conid": 4815747,
                "underlying": "NVDA",
                "asset_class": "STK",
                "position": 100.0,
                "avg_cost": 120.0,
                "mark_price": 135.0,
                "source": "FLEX_ACTIVITY_365",
                "updated_at": _ts(3),
            },
            # Stale GATEWAY_LIVE rows with updated_at <= latest_exec_at must NOT resurrect
            {
                "conid": 710002,
                "underlying": "CRDO",
                "asset_class": "OPT",
                "expiry": "20261218",
                "strike": 45.0,
                "right": "C",
                "position": 1.0,
                "avg_cost": 2.00,
                "mark_price": 2.50,
                "source": "GATEWAY_LIVE",
                "updated_at": _ts(2),
            },
            {
                "conid": 710003,
                "underlying": "CRDO",
                "asset_class": "STK",
                "position": 50.0,
                "avg_cost": 40.0,
                "mark_price": 45.0,
                "source": "GATEWAY_LIVE",
                "updated_at": _ts(2),
            },
            # Newer GATEWAY_LIVE rows (updated_at > latest_exec_at) ARE kept as live/reopened
            {
                "conid": 710004,
                "underlying": "AVGO",
                "asset_class": "OPT",
                "expiry": "20261218",
                "strike": 170.0,
                "right": "P",
                "position": -2.0,
                "avg_cost": 3.50,
                "mark_price": 3.00,
                "source": "GATEWAY_LIVE",
                "updated_at": _ts(1),
            },
            {
                "conid": 710005,
                "underlying": "AVGO",
                "asset_class": "STK",
                "position": 80.0,
                "avg_cost": 162.0,
                "mark_price": 165.0,
                "source": "GATEWAY_LIVE",
                "updated_at": _ts(1),
            },
        ]
    )

    rep_with_stk = build_ledger_report(
        execs,
        pos,
        window="ALL",
        view="open_mtm",
        include_stock_gain=True,
        include_standalone_open_stocks=True,
        as_of=AS_OF,
    )
    by_key = {p.position_key: p for p in rep_with_stk.open_positions}
    assert set(by_key) == {"OPT:AVGO:20261218:170:P", "STK:AVGO"}

    avgo_opt = by_key["OPT:AVGO:20261218:170:P"]
    assert avgo_opt.quantity == pytest.approx(-2.0)
    assert avgo_opt.cost_basis_ex_fee == pytest.approx(-700.0)
    assert avgo_opt.unrealized_pnl_ex_fee == pytest.approx(100.0)

    avgo_stk = by_key["STK:AVGO"]
    assert avgo_stk.quantity == pytest.approx(80.0)
    assert avgo_stk.cost_basis_ex_fee == pytest.approx(12960.0)
    assert avgo_stk.unrealized_pnl_ex_fee == pytest.approx(240.0)

    rep_opt_only = build_ledger_report(
        execs, pos, window="ALL", view="open_mtm", include_stock_gain=False, as_of=AS_OF
    )
    assert [p.position_key for p in rep_opt_only.open_positions] == ["OPT:AVGO:20261218:170:P"]


def test_gateway_snapshot_suppresses_absent_older_lots_and_reconciles_resized_positions() -> None:
    execs = _exec_df(
        [
            # Absent older OPT & STK lots (opened _ts(8) < gw_*_snapshot_ts _ts(1)) -> suppressed
            {
                "exec_id": "gw-abs-opt",
                "underlying": "MSFT",
                "conid": 720001,
                "expiry": "20261218",
                "strike": 420.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 5.00,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(8),
            },
            {
                "exec_id": "gw-abs-stk",
                "underlying": "MSFT",
                "asset_class": "STK",
                "conid": 720002,
                "side": "BOT",
                "quantity": 100.0,
                "price": 400.0,
                "commission": 1.00,
                "open_close": "O",
                "executed_at": _ts(8),
            },
            # Absent newer OPT & STK lots (opened AFTER gw_*_snapshot_ts at _ts(1)) -> kept
            {
                "exec_id": "gw-new-opt",
                "underlying": "PLTR",
                "conid": 720003,
                "expiry": "20261218",
                "strike": 55.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 2.00,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(0, hours_offset=-1.0),
            },
            {
                "exec_id": "gw-new-stk",
                "underlying": "PLTR",
                "asset_class": "STK",
                "conid": 720004,
                "side": "BOT",
                "quantity": 25.0,
                "price": 50.0,
                "commission": 0.50,
                "open_close": "O",
                "executed_at": _ts(0, hours_offset=-1.0),
            },
            # Scaled-down same-direction OPT (-2 -> -1) & STK (+100 -> +40)
            {
                "exec_id": "gw-sd-opt",
                "underlying": "NVDA",
                "conid": 720005,
                "expiry": "20261218",
                "strike": 140.0,
                "right": "C",
                "side": "SLD",
                "quantity": 2.0,
                "price": 5.00,
                "commission": 1.30,
                "open_close": "O",
                "executed_at": _ts(5),
            },
            {
                "exec_id": "gw-sd-stk",
                "underlying": "NVDA",
                "asset_class": "STK",
                "conid": 720006,
                "side": "BOT",
                "quantity": 100.0,
                "price": 120.0,
                "commission": 1.00,
                "open_close": "O",
                "executed_at": _ts(5),
            },
            # Expanded same-direction OPT (-1 -> -3) & STK (+50 -> +120)
            {
                "exec_id": "gw-exp-opt",
                "underlying": "AVGO",
                "conid": 720007,
                "expiry": "20261218",
                "strike": 180.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 4.00,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(5),
            },
            {
                "exec_id": "gw-exp-stk",
                "underlying": "AVGO",
                "asset_class": "STK",
                "conid": 720008,
                "side": "BOT",
                "quantity": 50.0,
                "price": 160.0,
                "commission": 1.00,
                "open_close": "O",
                "executed_at": _ts(5),
            },
            # Flipped-direction OPT (-1 -> +2) & STK (+20 -> -30)
            {
                "exec_id": "gw-flip-opt",
                "underlying": "AMD",
                "conid": 720009,
                "expiry": "20261218",
                "strike": 150.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 3.00,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(5),
            },
            {
                "exec_id": "gw-flip-stk",
                "underlying": "AMD",
                "asset_class": "STK",
                "conid": 720010,
                "side": "BOT",
                "quantity": 20.0,
                "price": 140.0,
                "commission": 1.00,
                "open_close": "O",
                "executed_at": _ts(5),
            },
        ]
    )
    pos = _pos_df(
        [
            {
                "conid": 720005,
                "underlying": "NVDA",
                "asset_class": "OPT",
                "expiry": "20261218",
                "strike": 140.0,
                "right": "C",
                "position": -1.0,
                "avg_cost": 5.00,
                "mark_price": 4.00,
                "source": "GATEWAY_LIVE",
                "updated_at": _ts(1),
            },
            {
                "conid": 720006,
                "underlying": "NVDA",
                "asset_class": "STK",
                "position": 40.0,
                "avg_cost": 120.0,
                "mark_price": 130.0,
                "source": "GATEWAY_LIVE",
                "updated_at": _ts(1),
            },
            {
                "conid": 720007,
                "underlying": "AVGO",
                "asset_class": "OPT",
                "expiry": "20261218",
                "strike": 180.0,
                "right": "C",
                "position": -3.0,
                "avg_cost": 4.50,
                "mark_price": 4.00,
                "source": "GATEWAY_LIVE",
                "updated_at": _ts(1),
            },
            {
                "conid": 720008,
                "underlying": "AVGO",
                "asset_class": "STK",
                "position": 120.0,
                "avg_cost": 165.0,
                "mark_price": 170.0,
                "source": "GATEWAY_LIVE",
                "updated_at": _ts(1),
            },
            {
                "conid": 720009,
                "underlying": "AMD",
                "asset_class": "OPT",
                "expiry": "20261218",
                "strike": 150.0,
                "right": "P",
                "position": 2.0,
                "avg_cost": 2.50,
                "mark_price": 3.50,
                "source": "GATEWAY_LIVE",
                "updated_at": _ts(1),
            },
            {
                "conid": 720010,
                "underlying": "AMD",
                "asset_class": "STK",
                "position": -30.0,
                "avg_cost": 145.0,
                "mark_price": 140.0,
                "source": "GATEWAY_LIVE",
                "updated_at": _ts(1),
            },
        ]
    )

    rep = build_ledger_report(
        execs,
        pos,
        window="ALL",
        view="open_mtm",
        include_stock_gain=True,
        include_standalone_open_stocks=True,
        as_of=AS_OF,
    )
    by_key = {p.position_key: p for p in rep.open_positions}

    assert "OPT:MSFT:20261218:420:C" not in by_key
    assert "STK:MSFT" not in by_key
    assert "OPT:PLTR:20261218:55:P" in by_key
    assert "STK:PLTR" in by_key

    # Scaled-down same-direction resize
    nvda_opt = by_key["OPT:NVDA:20261218:140:C"]
    assert nvda_opt.quantity == pytest.approx(-1.0)
    assert nvda_opt.avg_cost_price == pytest.approx(5.00)
    assert nvda_opt.cost_basis_ex_fee == pytest.approx(-500.0)
    assert nvda_opt.fees == pytest.approx(0.65)
    assert nvda_opt.unrealized_pnl_ex_fee == pytest.approx(100.0)

    nvda_stk = by_key["STK:NVDA"]
    assert nvda_stk.quantity == pytest.approx(40.0)
    assert nvda_stk.avg_cost_price == pytest.approx(120.0)
    assert nvda_stk.cost_basis_ex_fee == pytest.approx(4800.0)
    assert nvda_stk.fees == pytest.approx(0.40)
    assert nvda_stk.unrealized_pnl_ex_fee == pytest.approx(400.0)

    # Expanded same-direction resize
    avgo_opt = by_key["OPT:AVGO:20261218:180:C"]
    assert avgo_opt.quantity == pytest.approx(-3.0)
    assert avgo_opt.avg_cost_price == pytest.approx(4.50)
    assert avgo_opt.cost_basis_ex_fee == pytest.approx(-1350.0)
    assert avgo_opt.unrealized_pnl_ex_fee == pytest.approx(150.0)

    avgo_stk = by_key["STK:AVGO"]
    assert avgo_stk.quantity == pytest.approx(120.0)
    assert avgo_stk.avg_cost_price == pytest.approx(165.0)
    assert avgo_stk.cost_basis_ex_fee == pytest.approx(19800.0)
    assert avgo_stk.unrealized_pnl_ex_fee == pytest.approx(600.0)

    # Flipped-direction resize (also unlinks campaign and reclassifies strategy)
    amd_opt = by_key["OPT:AMD:20261218:150:P"]
    assert amd_opt.quantity == pytest.approx(2.0)
    assert amd_opt.avg_cost_price == pytest.approx(2.50)
    assert amd_opt.cost_basis_ex_fee == pytest.approx(500.0)
    assert amd_opt.unrealized_pnl_ex_fee == pytest.approx(200.0)
    assert amd_opt.strategy_type == "LONG_PUT"
    assert amd_opt.campaign_id is None

    amd_stk = by_key["STK:AMD"]
    assert amd_stk.quantity == pytest.approx(-30.0)
    assert amd_stk.avg_cost_price == pytest.approx(145.0)
    assert amd_stk.cost_basis_ex_fee == pytest.approx(-4350.0)
    assert amd_stk.unrealized_pnl_ex_fee == pytest.approx(150.0)


def test_stale_gateway_snapshot_does_not_revert_later_partial_close() -> None:
    execs = _exec_df(
        [
            # T1: open -2 OPT and +100 STK for NVDA, plus -2 OPT and +100 STK for AVGO
            {
                "exec_id": "t1-nvda-opt-open",
                "underlying": "NVDA",
                "conid": 730001,
                "expiry": "20261218",
                "strike": 140.0,
                "right": "C",
                "side": "SLD",
                "quantity": 2.0,
                "price": 5.00,
                "commission": 1.30,
                "open_close": "O",
                "executed_at": _ts(5),
            },
            {
                "exec_id": "t1-nvda-stk-open",
                "underlying": "NVDA",
                "asset_class": "STK",
                "conid": 730002,
                "side": "BOT",
                "quantity": 100.0,
                "price": 120.0,
                "commission": 1.00,
                "open_close": "O",
                "executed_at": _ts(5),
            },
            {
                "exec_id": "t1-avgo-opt-open",
                "underlying": "AVGO",
                "conid": 730003,
                "expiry": "20261218",
                "strike": 180.0,
                "right": "C",
                "side": "SLD",
                "quantity": 2.0,
                "price": 4.00,
                "commission": 1.30,
                "open_close": "O",
                "executed_at": _ts(5),
            },
            {
                "exec_id": "t1-avgo-stk-open",
                "underlying": "AVGO",
                "asset_class": "STK",
                "conid": 730004,
                "side": "BOT",
                "quantity": 100.0,
                "price": 160.0,
                "commission": 1.00,
                "open_close": "O",
                "executed_at": _ts(5),
            },
            # T3 > T2: partial closes without a new Gateway snapshot after T2
            {
                "exec_id": "t3-nvda-opt-trim",
                "underlying": "NVDA",
                "conid": 730001,
                "expiry": "20261218",
                "strike": 140.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 4.50,
                "commission": 0.65,
                "open_close": "C",
                "executed_at": _ts(1),
            },
            {
                "exec_id": "t3-nvda-stk-trim",
                "underlying": "NVDA",
                "asset_class": "STK",
                "conid": 730002,
                "side": "SLD",
                "quantity": 50.0,
                "price": 128.0,
                "commission": 0.50,
                "open_close": "C",
                "executed_at": _ts(1),
            },
            {
                "exec_id": "t3-avgo-opt-trim",
                "underlying": "AVGO",
                "conid": 730003,
                "expiry": "20261218",
                "strike": 180.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 3.00,
                "commission": 0.65,
                "open_close": "C",
                "executed_at": _ts(1),
            },
            {
                "exec_id": "t3-avgo-stk-trim",
                "underlying": "AVGO",
                "asset_class": "STK",
                "conid": 730004,
                "side": "SLD",
                "quantity": 50.0,
                "price": 165.0,
                "commission": 0.50,
                "open_close": "C",
                "executed_at": _ts(1),
            },
        ]
    )
    # T2 snapshot (_ts(3)): has NVDA pre-trim quantities and omits AVGO
    pos = _pos_df(
        [
            {
                "conid": 730001,
                "underlying": "NVDA",
                "asset_class": "OPT",
                "expiry": "20261218",
                "strike": 140.0,
                "right": "C",
                "position": -2.0,
                "avg_cost": 5.00,
                "mark_price": 4.00,
                "source": "GATEWAY_LIVE",
                "updated_at": _ts(3),
            },
            {
                "conid": 730002,
                "underlying": "NVDA",
                "asset_class": "STK",
                "position": 100.0,
                "avg_cost": 120.0,
                "mark_price": 130.0,
                "source": "GATEWAY_LIVE",
                "updated_at": _ts(3),
            },
        ]
    )

    rep = build_ledger_report(
        execs,
        pos,
        window="ALL",
        view="open_mtm",
        include_stock_gain=True,
        include_standalone_open_stocks=True,
        as_of=AS_OF,
    )
    by_key = {p.position_key: p for p in rep.open_positions}

    nvda_opt = by_key["OPT:NVDA:20261218:140:C"]
    assert nvda_opt.quantity == pytest.approx(-1.0)
    assert nvda_opt.cost_basis_ex_fee == pytest.approx(-500.0)
    assert nvda_opt.fees == pytest.approx(0.65)
    assert nvda_opt.unrealized_pnl_ex_fee == pytest.approx(100.0)

    nvda_stk = by_key["STK:NVDA"]
    assert nvda_stk.quantity == pytest.approx(50.0)
    assert nvda_stk.cost_basis_ex_fee == pytest.approx(6000.0)
    assert nvda_stk.fees == pytest.approx(0.50)
    assert nvda_stk.unrealized_pnl_ex_fee == pytest.approx(500.0)

    # Contracts active at T3 > T2 also remain visible even if absent from T2 Gateway snapshot
    assert by_key["OPT:AVGO:20261218:180:C"].quantity == pytest.approx(-1.0)
    assert by_key["STK:AVGO"].quantity == pytest.approx(50.0)


def test_open_position_dte_and_profit_captured_lot_and_unmatched() -> None:
    """`dte` and `profit_captured_pct` populate for lot-backed & unmatched OPT/STK rows."""
    as_of_d = date(2026, 11, 12)
    assert _compute_dte("20261119", as_of_d) == 7
    assert _compute_dte("2026-11-27", as_of_d) == 15
    assert _compute_dte("20261101", as_of_d) == 0
    assert _compute_dte(None, as_of_d) is None
    assert _compute_dte("invalid", as_of_d) is None
    assert _compute_dte("20261345", as_of_d) is None

    assert _compute_profit_captured_pct("OPT", -1.0, -200.0, 120.0) == 60.0
    assert _compute_profit_captured_pct("OPT", 1.0, 200.0, 50.0) == 25.0
    assert _compute_profit_captured_pct("STK", 10.0, 1000.0, -150.0) == -15.0
    assert _compute_profit_captured_pct("OPT", -1.0, -200.0, None) is None
    assert _compute_profit_captured_pct("STK", 10.0, 0.0, 10.0) is None

    execs = _exec_df(
        [
            # Lot-backed short put (expiring in 5d, credit $400, mark $1.60 -> +$240 = 60.0%)
            {
                "exec_id": "lot-sp-1",
                "underlying": "NVDA",
                "expiry": "20261117",
                "strike": 130.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 4.00,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(5),
                "conid": 9001,
            },
            # Lot-backed long call (past expiry -> 0 DTE, debit $200, mark $2.50 -> +$50 = 25.0%)
            {
                "exec_id": "lot-lc-1",
                "underlying": "AMD",
                "expiry": "20261110",
                "strike": 150.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 2.00,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(10),
                "conid": 9002,
            },
            # Lot-backed stock (100 shares @ $100 = $10000 basis, mark $110 -> +$1000 = 10.0%)
            {
                "exec_id": "lot-stk-1",
                "underlying": "MSFT",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 100.0,
                "price": 100.0,
                "commission": 1.00,
                "open_close": "O",
                "executed_at": _ts(8),
                "conid": 9003,
            },
        ]
    )
    positions = _pos_df(
        [
            # Unmatched short call (expiring in 20d, credit $300, mark $1.80 -> +$120 = 40.0%)
            {
                "conid": 9004,
                "underlying": "META",
                "asset_class": "OPT",
                "expiry": "20261202",
                "strike": 600.0,
                "right": "C",
                "position": -1.0,
                "avg_cost": 3.00,
                "mark_price": 1.80,
                "updated_at": _ts(1),
            },
            # Unmatched stock (50 shares @ $200 = $10000 basis, mark $190 -> -$500 = -5.0%)
            {
                "conid": 9005,
                "underlying": "ORCL",
                "asset_class": "STK",
                "position": 50.0,
                "avg_cost": 200.0,
                "mark_price": 190.0,
                "updated_at": _ts(1),
            },
        ]
    )

    rep = build_ledger_report(
        execs,
        positions,
        window="ALL",
        view="open_mtm",
        include_stock_gain=True,
        include_standalone_open_stocks=True,
        live_marks={9001: 1.60, 9002: 2.50, 9003: 110.0},
        as_of=AS_OF,
    )
    by_key = {p.position_key: p for p in rep.open_positions}

    nvda_sp = by_key["OPT:NVDA:20261117:130:P"]
    assert nvda_sp.dte == 5
    assert nvda_sp.profit_captured_pct == 60.0

    amd_lc = by_key["OPT:AMD:20261110:150:C"]
    assert amd_lc.dte == 0
    assert amd_lc.profit_captured_pct == 25.0

    msft_stk = by_key["STK:MSFT"]
    assert msft_stk.dte is None
    assert msft_stk.profit_captured_pct == 10.0

    meta_sc = by_key["OPT:META:20261202:600:C"]
    assert meta_sc.dte == 20
    assert meta_sc.profit_captured_pct == 40.0

    orcl_stk = by_key["STK:ORCL"]
    assert orcl_stk.dte is None
    assert orcl_stk.profit_captured_pct == -5.0


def test_flex_snapshot_reconciliation_and_option_linked_open_stock_scope() -> None:
    """Newer FLEX_* snapshots reconcile FIFO + pre-ledger; Open MTM filters standalone stocks."""
    execs = _exec_df(
        [
            # CRDO: bought/sold 5 shs (FIFO net=0), yet 30 pre-ledger shs remain in FLEX snapshot
            {
                "exec_id": "flex-crdo-buy",
                "underlying": "CRDO",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 5.0,
                "price": 120.0,
                "open_close": "O",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "flex-crdo-sell",
                "underlying": "CRDO",
                "asset_class": "STK",
                "side": "SLD",
                "quantity": 5.0,
                "price": 140.0,
                "open_close": "C",
                "executed_at": _ts(5),
            },
            # AVGO: FIFO bought 20 shs @ $150, newer FLEX snapshot shows 50 shs @ $142 avg
            {
                "exec_id": "flex-avgo-buy",
                "underlying": "AVGO",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 20.0,
                "price": 150.0,
                "open_close": "O",
                "executed_at": _ts(8),
            },
            # PLTR: Covered Call (-1C) + 100 pre-ledger shares in FLEX snapshot
            {
                "exec_id": "flex-pltr-cc",
                "underlying": "PLTR",
                "expiry": "20261218",
                "strike": 55.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 2.50,
                "open_close": "O",
                "executed_at": _ts(6),
            },
            # MSFT: Short put assigned 100 shs (option-linked open stock lot)
            {
                "exec_id": "flex-msft-sp",
                "underlying": "MSFT",
                "expiry": "20261106",
                "strike": 400.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 4.00,
                "open_close": "O",
                "executed_at": _ts(20),
            },
            {
                "exec_id": "flex-msft-sp-asg",
                "underlying": "MSFT",
                "expiry": "20261106",
                "strike": 400.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.0,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(7),
            },
            {
                "exec_id": "flex-msft-stk-asg",
                "underlying": "MSFT",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 100.0,
                "price": 400.0,
                "open_close": "O",
                "event_code": "ASSIGNED",
                "executed_at": _ts(7),
            },
        ]
    )
    pos = _pos_df(
        [
            {
                "conid": 541265127,
                "underlying": "CRDO",
                "asset_class": "STK",
                "position": 30.0,
                "avg_cost": 110.0,
                "mark_price": 150.0,
                "source": "FLEX_ACTIVITY_365",
                "updated_at": _ts(1),
            },
            {
                "conid": 313130367,
                "underlying": "AVGO",
                "asset_class": "STK",
                "position": 50.0,
                "avg_cost": 142.0,
                "mark_price": 170.0,
                "source": "FLEX_ACTIVITY_365",
                "updated_at": _ts(1),
            },
            {
                "conid": 459209963,
                "underlying": "PLTR",
                "asset_class": "STK",
                "position": 100.0,
                "avg_cost": 35.0,
                "mark_price": 50.0,
                "source": "FLEX_ACTIVITY_365",
                "updated_at": _ts(1),
            },
            {
                "conid": 272093,
                "underlying": "MSFT",
                "asset_class": "STK",
                "position": 100.0,
                "avg_cost": 400.0,
                "mark_price": 410.0,
                "source": "FLEX_ACTIVITY_365",
                "updated_at": _ts(1),
            },
            # Position-only Covered Call (no executions for TSLA) still links 100 shs to CC
            {
                "conid": 76792991,
                "underlying": "TSLA",
                "asset_class": "STK",
                "position": 100.0,
                "avg_cost": 250.0,
                "mark_price": 260.0,
                "source": "FLEX_ACTIVITY_365",
                "updated_at": _ts(1),
            },
            {
                "conid": 76792992,
                "underlying": "TSLA",
                "asset_class": "OPT",
                "expiry": "20261218",
                "strike": 270.0,
                "right": "C",
                "position": -1.0,
                "avg_cost": 8.0,
                "mark_price": 6.5,
                "source": "FLEX_ACTIVITY_365",
                "updated_at": _ts(1),
            },
        ]
    )

    # Full Account Standing scope sees all 5 stocks + PLTR/TSLA CC options
    rep_full = build_ledger_report(
        execs,
        pos,
        window="ALL",
        view="open_mtm",
        include_stock_gain=True,
        include_standalone_open_stocks=True,
        as_of=AS_OF,
    )
    by_full = {p.position_key: p for p in rep_full.open_positions}
    assert by_full["STK:CRDO"].quantity == pytest.approx(30.0)
    assert by_full["STK:CRDO"].avg_cost_price == pytest.approx(110.0)
    assert by_full["STK:CRDO"].strategy_type == "STOCK_LOT"
    assert by_full["STK:AVGO"].quantity == pytest.approx(50.0)
    assert by_full["STK:AVGO"].avg_cost_price == pytest.approx(142.0)
    assert by_full["STK:PLTR"].strategy_type == "COVERED_CALL"
    assert by_full["STK:MSFT"].strategy_type == "SHORT_PUT"
    assert by_full["STK:TSLA"].strategy_type == "COVERED_CALL"

    # Trade Ledger Open MTM scope includes ONLY option-linked stocks (PLTR CC, MSFT asg, TSLA CC)
    rep_ledger = build_ledger_report(
        execs,
        pos,
        window="ALL",
        view="open_mtm",
        include_stock_gain=True,
        include_standalone_open_stocks=False,
        as_of=AS_OF,
    )
    by_ledger = {p.position_key: p for p in rep_ledger.open_positions}
    assert set(by_ledger) == {
        "OPT:PLTR:20261218:55:C",
        "STK:PLTR",
        "STK:MSFT",
        "OPT:TSLA:20261218:270:C",
        "STK:TSLA",
    }
