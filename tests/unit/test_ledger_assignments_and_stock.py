"""Unit tests for Trade Ledger assignment/exercise linkage and FIFO stock lot accounting."""

from __future__ import annotations

from datetime import timedelta

import pytest

from src.analytics.ledger import build_ledger_report, compile_ledger_data, compute_window_start
from tests.unit._ledger_test_helpers import (
    AS_OF,
    _empty_positions,
    _exec_df,
    _pos_df,
    _ts,
)


def test_covered_stock_open_mtm_add_trim_exercise_and_orphan_close() -> None:
    execs = _exec_df(
        [
            # Buy 100 NVDA @ 120.00 + open 1 Covered Call 135C @ 3.00 (still OPEN)
            {
                "exec_id": "s-1",
                "underlying": "NVDA",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 100.0,
                "price": 120.0,
                "commission": 1.00,
                "open_close": "O",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "o-1",
                "underlying": "NVDA",
                "conid": 701001,
                "expiry": "20261218",
                "strike": 135.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 3.00,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(10),
            },
            # Scale-in ADD + TRIM + EXERCISE on AVGO Long Call
            {
                "exec_id": "a-1",
                "underlying": "AVGO",
                "expiry": "20261120",
                "strike": 170.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 4.00,
                "commission": 0.0,
                "open_close": "O",
                "executed_at": _ts(9),
            },
            {
                "exec_id": "a-2",
                "underlying": "AVGO",
                "expiry": "20261120",
                "strike": 170.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 4.00,
                "commission": 0.0,
                "open_close": "O",
                "executed_at": _ts(8),
            },
            {
                "exec_id": "a-3",
                "underlying": "AVGO",
                "expiry": "20261120",
                "strike": 170.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 6.00,
                "commission": 0.0,
                "open_close": "C",
                "executed_at": _ts(5),
            },
            {
                "exec_id": "a-4",
                "underlying": "AVGO",
                "expiry": "20261120",
                "strike": 170.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 0.0,
                "proceeds": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "EXERCISED",
                "executed_at": _ts(2),
            },
            # Pre-window orphan close on PLTR (opened >365d ago, closed inside 1M)
            {
                "exec_id": "orph-1",
                "underlying": "PLTR",
                "expiry": "20261106",
                "strike": 45.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.50,
                "commission": 0.65,
                "realized_pnl_ib": 150.0,
                "open_close": "C",
                "executed_at": _ts(4),
            },
        ]
    )
    pos = _pos_df(
        [
            {
                "conid": 4815747,
                "underlying": "NVDA",
                "asset_class": "STK",
                "position": 100.0,
                "avg_cost": 120.0,
                "mark_price": 132.0,
            },
            {
                "conid": 701001,
                "underlying": "NVDA",
                "asset_class": "OPT",
                "expiry": "20261218",
                "strike": 135.0,
                "right": "C",
                "position": -1.0,
                "avg_cost": 3.00,
                "mark_price": 1.50,
            },
        ]
    )

    # Open MTM without stock gain -> only OPT position (+150)
    mtm_no_stk = build_ledger_report(
        execs, pos, window="1M", view="open_mtm", include_stock_gain=False, as_of=AS_OF
    )
    assert len(mtm_no_stk.open_positions) == 1
    assert mtm_no_stk.open_positions[0].asset_class == "OPT"
    assert mtm_no_stk.kpis.unrealized_mtm_ex_fee == pytest.approx(150.0)

    # Open MTM with stock gain -> OPT (+150) + covered STK (+1200) = +1350
    mtm_with_stk = build_ledger_report(
        execs, pos, window="1M", view="open_mtm", include_stock_gain=True, as_of=AS_OF
    )
    assert len(mtm_with_stk.open_positions) == 2
    stk_pos = next(p for p in mtm_with_stk.open_positions if p.asset_class == "STK")
    assert stk_pos.strategy_type == "COVERED_CALL"
    assert stk_pos.unrealized_pnl_ex_fee == pytest.approx(1200.0)
    assert mtm_with_stk.kpis.unrealized_mtm_ex_fee == pytest.approx(1350.0)

    # Verify AVGO ADD + TRIM + EXERCISE and PLTR orphan close (did NOT open phantom short!)
    avgo_camp = next(c for c in mtm_no_stk.campaigns if c.underlying == "AVGO")
    assert [s.action for s in avgo_camp.steps] == ["OPEN", "ADD", "TRIM", "EXERCISE"]
    assert avgo_camp.contracts_total == pytest.approx(2.0)
    assert avgo_camp.contracts_open == pytest.approx(0.0)
    assert avgo_camp.realized_pnl_ex_fee == pytest.approx(-200.0)  # (+200 trim) + (-400 exercised)
    pltr_camp = next(c for c in mtm_no_stk.campaigns if c.underlying == "PLTR")
    assert pltr_camp.strategy_type == "SHORT_PUT"
    assert pltr_camp.steps[0].summary.startswith("BTC ")
    assert mtm_no_stk.kpis.realized_pnl_ex_fee == pytest.approx(-50.0)  # -200 + 150 orphan
    assert compute_window_start("1W", AS_OF) == AS_OF - timedelta(days=7)
    assert compute_window_start("3M", AS_OF) == AS_OF - timedelta(days=90)
    assert compute_window_start("1Y", AS_OF) == AS_OF - timedelta(days=365)
    assert compute_window_start("ALL", AS_OF) is None


def test_put_spread_assignment_option_a_linkage_stock_steps_and_cache() -> None:
    execs = _exec_df(
        [
            # Pre-existing buy-and-hold DCA shares (78 shares @ $198 avg, $19 total open fees)
            {
                "exec_id": "dca-1",
                "underlying": "NVDA",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 50.0,
                "price": 195.0,
                "commission": 10.0,
                "open_close": "O",
                "executed_at": _ts(40),
            },
            {
                "exec_id": "dca-2",
                "underlying": "NVDA",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 28.0,
                "price": 203.0,
                "commission": 9.0,
                "open_close": "O",
                "executed_at": _ts(25),
            },
            # Open Dec04 $205/$200 Bull Put Spread (+$135 credit, $1.11 fees)
            {
                "exec_id": "bps-open-short",
                "underlying": "NVDA",
                "expiry": "20261204",
                "strike": 205.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 5.75,
                "commission": 0.56,
                "open_close": "O",
                "executed_at": _ts(15),
            },
            {
                "exec_id": "bps-open-long",
                "underlying": "NVDA",
                "expiry": "20261204",
                "strike": 200.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 4.40,
                "commission": 0.55,
                "open_close": "O",
                "executed_at": _ts(15),
            },
            # Short $205P assigned (-$20,500 on 100 shs @ $205)
            {
                "exec_id": "bps-assign-opt",
                "ib_order_id": "7094235917",
                "underlying": "NVDA",
                "expiry": "20261204",
                "strike": 205.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.0,
                "proceeds": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(2),
            },
            {
                "exec_id": "bps-assign-stk",
                "ib_order_id": "7094235984",
                "underlying": "NVDA",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 100.0,
                "price": 205.0,
                "commission": 0.0,
                "open_close": "O",
                "event_code": "ASSIGNED",
                "executed_at": _ts(2),
            },
            # Combo exit next day: sell $200P @ $58.96 + sell 100 shs @ $141.09
            {
                "exec_id": "bps-exit-opt",
                "ib_order_id": "1667256579",
                "underlying": "NVDA",
                "expiry": "20261204",
                "strike": 200.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 58.96,
                "commission": 0.76,
                "open_close": None,
                "source": "GATEWAY_LIVE",
                "executed_at": _ts(1),
            },
            {
                "exec_id": "bps-exit-stk",
                "ib_order_id": "1667256579",
                "underlying": "NVDA",
                "asset_class": "STK",
                "side": "SLD",
                "quantity": 100.0,
                "price": 141.09,
                "commission": 1.29,
                "open_close": None,
                "source": "GATEWAY_LIVE",
                "executed_at": _ts(1),
            },
        ]
    )
    pos = _pos_df(
        [
            {
                "conid": 4815747,
                "underlying": "NVDA",
                "asset_class": "STK",
                "position": 78.0,
                "avg_cost": 198.85,
                "mark_price": 145.98,
                "source": "GATEWAY_LIVE",
                "updated_at": _ts(0, hours_offset=-1.0),
            }
        ]
    )
    compiled = compile_ledger_data(execs, pos)

    # include_stock_gain=False preserves pure option accounting and option-only 3 steps
    rep_opt = build_ledger_report(
        execs,
        pos,
        window="ALL",
        ticker="NVDA",
        include_stock_gain=False,
        as_of=AS_OF,
        compiled=compiled,
    )
    assert len(rep_opt.campaigns) == 1
    c_opt = rep_opt.campaigns[0]
    assert c_opt.realized_pnl_ex_fee == pytest.approx(6031.0)
    assert c_opt.stock_realized_pnl_ex_fee == pytest.approx(0.0)
    assert c_opt.fees == pytest.approx(1.87)
    assert [s.action for s in c_opt.steps] == ["OPEN", "ASSIGN", "CLOSE"]

    # include_stock_gain=True matches assigned 100sh lot (Option A), nets -$360.00, emits 4 steps
    rep_stk = build_ledger_report(
        execs,
        pos,
        window="ALL",
        ticker="NVDA",
        include_stock_gain=True,
        as_of=AS_OF,
        compiled=compiled,
    )
    assert len(rep_stk.campaigns) == 1  # No stray NVDA-STK row!
    c_stk = rep_stk.campaigns[0]
    assert c_stk.strategy_type == "BULL_PUT_SPREAD"
    assert c_stk.status == "CLOSED"
    assert c_stk.net_premium_ex_fee == pytest.approx(6031.0)
    assert c_stk.realized_pnl_ex_fee == pytest.approx(6031.0)
    assert c_stk.stock_realized_pnl_ex_fee == pytest.approx(-6391.0)
    assert c_stk.fees == pytest.approx(3.16)
    assert rep_stk.kpis.total_pnl_ex_fee == pytest.approx(-360.0)
    assert rep_stk.kpis.win_rate_pct == pytest.approx(0.0)
    assert [s.action for s in c_stk.steps] == ["OPEN", "ASSIGN", "CLOSE", "CLOSE"]
    assert [s.step_index for s in c_stk.steps] == [1, 2, 3, 4]
    assert c_stk.steps[3].asset_class == "STK"
    assert c_stk.steps[3].roll_label == "STOCK SOLD"
    assert c_stk.steps[3].contracts == pytest.approx(100.0)
    assert c_stk.steps[3].cashflow_ex_fee == pytest.approx(14109.0)
    assert c_stk.steps[3].realized_pnl_ex_fee == pytest.approx(-6391.0)
    assert c_stk.steps[3].fees == pytest.approx(1.29)

    # Re-calling with include_stock_gain=False verifies compiled cache was never mutated
    rep_opt_again = build_ledger_report(
        execs,
        pos,
        window="ALL",
        ticker="NVDA",
        include_stock_gain=False,
        as_of=AS_OF,
        compiled=compiled,
    )
    assert [s.action for s in rep_opt_again.campaigns[0].steps] == ["OPEN", "ASSIGN", "CLOSE"]

    # Older 78 standalone DCA shares stay out of option-linked Open MTM, but stay in Standing
    rep_mtm_linked = build_ledger_report(
        execs,
        pos,
        window="ALL",
        ticker="NVDA",
        view="open_mtm",
        include_stock_gain=True,
        as_of=AS_OF,
    )
    assert rep_mtm_linked.open_positions == []

    rep_mtm = build_ledger_report(
        execs,
        pos,
        window="ALL",
        ticker="NVDA",
        view="open_mtm",
        include_stock_gain=True,
        include_standalone_open_stocks=True,
        as_of=AS_OF,
    )
    assert len(rep_mtm.open_positions) == 1
    stk_open = rep_mtm.open_positions[0]
    assert stk_open.quantity == pytest.approx(78.0)
    assert stk_open.cost_basis_ex_fee == pytest.approx(50 * 195.0 + 28 * 203.0)
    assert stk_open.fees == pytest.approx(19.0)


def test_separate_stock_liquidation_bear_call_assignment_and_wheel_precedence() -> None:
    execs = _exec_df(
        [
            # 1) ORCL: Bull Put Spread assigned -> stock sold separately BEFORE long put closed
            {
                "exec_id": "orcl-o1",
                "underlying": "ORCL",
                "expiry": "20260724",
                "strike": 182.5,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 9.16,
                "commission": 0.71,
                "open_close": "O",
                "executed_at": _ts(20),
            },
            {
                "exec_id": "orcl-o2",
                "underlying": "ORCL",
                "expiry": "20260724",
                "strike": 180.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 8.07,
                "commission": 0.69,
                "open_close": "O",
                "executed_at": _ts(20),
            },
            {
                "exec_id": "orcl-a-opt",
                "underlying": "ORCL",
                "expiry": "20260724",
                "strike": 182.5,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.0,
                "proceeds": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "orcl-a-stk",
                "underlying": "ORCL",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 100.0,
                "price": 182.5,
                "commission": 0.0,
                "open_close": "O",
                "event_code": "ASSIGNED",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "orcl-c-stk",
                "underlying": "ORCL",
                "asset_class": "STK",
                "side": "SLD",
                "quantity": 100.0,
                "price": 130.05,
                "commission": 1.29,
                "open_close": "C",
                "executed_at": _ts(9),
            },
            {
                "exec_id": "orcl-c-opt",
                "underlying": "ORCL",
                "expiry": "20260724",
                "strike": 180.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 47.60,
                "commission": 0.87,
                "open_close": "C",
                "executed_at": _ts(9, hours_offset=3.5),
            },
            # 2) Bear Call Spread assigned short shares @ $100 -> covered @ $103
            {
                "exec_id": "bcs-o1",
                "underlying": "CRDO",
                "expiry": "20261120",
                "strike": 100.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 3.00,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(15),
            },
            {
                "exec_id": "bcs-o2",
                "underlying": "CRDO",
                "expiry": "20261120",
                "strike": 105.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 1.00,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(15),
            },
            {
                "exec_id": "bcs-a-opt",
                "underlying": "CRDO",
                "expiry": "20261120",
                "strike": 100.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.0,
                "proceeds": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(6),
            },
            {
                "exec_id": "bcs-a-stk",
                "underlying": "CRDO",
                "asset_class": "STK",
                "side": "SLD",
                "quantity": 100.0,
                "price": 100.0,
                "commission": 0.0,
                "open_close": "O",
                "event_code": "ASSIGNED",
                "executed_at": _ts(6),
            },
            {
                "exec_id": "bcs-c-stk",
                "underlying": "CRDO",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 100.0,
                "price": 103.0,
                "commission": 1.00,
                "open_close": "C",
                "executed_at": _ts(5),
            },
            {
                "exec_id": "bcs-c-opt",
                "underlying": "CRDO",
                "expiry": "20261120",
                "strike": 105.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 1.20,
                "commission": 0.65,
                "open_close": "C",
                "executed_at": _ts(5),
            },
            # 3) Wheel: Short Put @ $40 assigned, then CC @ $44 assigned -> Pass 1 keeps on CC
            {
                "exec_id": "whl-sp-open",
                "underlying": "PLTR",
                "expiry": "20261106",
                "strike": 40.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 1.50,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(18),
            },
            {
                "exec_id": "whl-sp-assign",
                "underlying": "PLTR",
                "expiry": "20261106",
                "strike": 40.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.0,
                "proceeds": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(12),
            },
            {
                "exec_id": "whl-sp-stk",
                "underlying": "PLTR",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 100.0,
                "price": 40.0,
                "commission": 0.0,
                "open_close": "O",
                "event_code": "ASSIGNED",
                "executed_at": _ts(12),
            },
            {
                "exec_id": "whl-cc-open",
                "underlying": "PLTR",
                "expiry": "20261113",
                "strike": 44.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 0.90,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(11),
            },
            {
                "exec_id": "whl-cc-assign",
                "underlying": "PLTR",
                "expiry": "20261113",
                "strike": 44.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.0,
                "proceeds": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(4),
            },
            {
                "exec_id": "whl-cc-stk",
                "underlying": "PLTR",
                "asset_class": "STK",
                "side": "SLD",
                "quantity": 100.0,
                "price": 44.0,
                "commission": 0.50,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(4),
            },
        ]
    )

    rep = build_ledger_report(
        execs, _empty_positions(), window="ALL", include_stock_gain=True, as_of=AS_OF
    )
    by_u = {c.underlying: c for c in rep.campaigns}
    assert set(by_u) == {"ORCL", "CRDO", "PLTR"}

    orcl = by_u["ORCL"]
    assert orcl.realized_pnl_ex_fee == pytest.approx(4869.0)
    assert orcl.stock_realized_pnl_ex_fee == pytest.approx(-5245.0)
    assert orcl.fees == pytest.approx(3.56)
    assert [s.action for s in orcl.steps] == ["OPEN", "ASSIGN", "CLOSE", "CLOSE"]
    assert orcl.steps[2].asset_class == "STK"
    assert orcl.steps[2].roll_label == "STOCK SOLD"

    crdo = by_u["CRDO"]
    assert crdo.strategy_type == "BEAR_CALL_SPREAD"
    assert crdo.realized_pnl_ex_fee == pytest.approx(320.0)
    assert crdo.stock_realized_pnl_ex_fee == pytest.approx(-300.0)
    assert crdo.steps[-1].asset_class == "STK" or crdo.steps[-2].asset_class == "STK"
    stk_step = next(s for s in crdo.steps if s.asset_class == "STK")
    assert stk_step.roll_label == "STOCK COVERED"
    assert stk_step.cashflow_ex_fee == pytest.approx(-10300.0)

    pltr_camps = sorted(
        (c for c in rep.campaigns if c.underlying == "PLTR"), key=lambda c: c.opened_at
    )
    assert len(pltr_camps) == 2
    assert pltr_camps[0].strategy_type == "SHORT_PUT"
    assert pltr_camps[0].stock_realized_pnl_ex_fee == pytest.approx(0.0)
    assert pltr_camps[1].strategy_type == "COVERED_CALL"
    assert pltr_camps[1].stock_realized_pnl_ex_fee == pytest.approx(400.0)


def test_standalone_stock_lot_gateway_reconciliation_and_steps() -> None:
    execs = _exec_df(
        [
            {
                "exec_id": "stk-open-1",
                "underlying": "AVGO",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 100.0,
                "price": 170.0,
                "commission": 1.00,
                "open_close": "O",
                "executed_at": _ts(10),
            },
            # Simulate un-deduped duplicate buy in history while Gateway proves 20 shs remain
            {
                "exec_id": "stk-open-dup",
                "underlying": "AVGO",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 100.0,
                "price": 170.0,
                "commission": 0.0,
                "open_close": None,
                "source": "GATEWAY_LIVE",
                "executed_at": _ts(9),
            },
            {
                "exec_id": "stk-sell-1",
                "underlying": "AVGO",
                "asset_class": "STK",
                "side": "SLD",
                "quantity": 80.0,
                "price": 180.0,
                "commission": 1.20,
                "open_close": "C",
                "executed_at": _ts(2),
            },
        ]
    )
    pos = _pos_df(
        [
            {
                "conid": 313130367,
                "underlying": "AVGO",
                "asset_class": "STK",
                "position": 20.0,
                "avg_cost": 170.0,
                "source": "GATEWAY_LIVE",
                "updated_at": _ts(1),
            }
        ]
    )
    rep = build_ledger_report(
        execs, pos, window="ALL", ticker="AVGO", include_stock_gain=True, as_of=AS_OF
    )
    # Standalone stock sells must not create synthetic STOCK_LOT campaigns or inflate KPIs/charts
    assert rep.campaigns == []
    assert rep.breakdowns == []
    assert rep.chart_points == []
    assert rep.kpis.total_pnl_ex_fee == pytest.approx(0.0)
    assert rep.kpis.stock_pnl_ex_fee == pytest.approx(0.0)

    # Stock fills remain auditable in Executions when Include Option-Linked Stock is enabled
    rep_execs = build_ledger_report(
        execs,
        pos,
        window="ALL",
        ticker="AVGO",
        group_by="executions",
        include_stock_gain=True,
        as_of=AS_OF,
    )
    assert len(rep_execs.executions) == 3
    sell_exec = next(ex for ex in rep_execs.executions if ex.exec_id == "stk-sell-1")
    assert sell_exec.strategy_type == "STOCK_LOT"
    assert sell_exec.realized_pnl_ex_fee == pytest.approx(800.0)

    # Standalone open shares stay hidden in Open MTM, but reconcile in Account Standing
    rep_mtm_linked = build_ledger_report(
        execs,
        pos,
        window="ALL",
        ticker="AVGO",
        view="open_mtm",
        include_stock_gain=True,
        as_of=AS_OF,
    )
    assert rep_mtm_linked.open_positions == []

    rep_mtm_full = build_ledger_report(
        execs,
        pos,
        window="ALL",
        ticker="AVGO",
        view="open_mtm",
        include_stock_gain=True,
        include_standalone_open_stocks=True,
        as_of=AS_OF,
    )
    assert len(rep_mtm_full.open_positions) == 1
    assert rep_mtm_full.open_positions[0].quantity == pytest.approx(20.0)

    # Absent from newer GATEWAY_LIVE STK snapshot -> reconciled to 0 shs (not listed)
    pos_flat = _pos_df(
        [
            {
                "conid": 4815747,
                "underlying": "NVDA",
                "asset_class": "STK",
                "position": 10.0,
                "avg_cost": 140.0,
                "source": "GATEWAY_LIVE",
                "updated_at": _ts(1),
            }
        ]
    )
    rep_all_flat = build_ledger_report(
        execs,
        pos_flat,
        window="ALL",
        ticker="ALL",
        view="open_mtm",
        include_stock_gain=True,
        include_standalone_open_stocks=True,
        as_of=AS_OF,
    )
    assert all(p.underlying != "AVGO" for p in rep_all_flat.open_positions)


def test_bull_put_spread_assigned_then_protective_put_exercised_preserves_dca_lots() -> None:
    """Exercise of protective put matches the assigned lot before older DCA stock lots."""
    execs = _exec_df(
        [
            # Preexisting DCA buy-and-hold lots (24 shares, $11.30 commissions)
            {
                "exec_id": "dca-1",
                "underlying": "CRDO",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 10.0,
                "price": 120.0,
                "commission": 5.00,
                "open_close": "O",
                "executed_at": _ts(60),
            },
            {
                "exec_id": "dca-2",
                "underlying": "CRDO",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 14.0,
                "price": 140.0,
                "commission": 6.30,
                "open_close": "O",
                "executed_at": _ts(20),
            },
            # Bull Put Spread +$180 credit ($0.48 commission)
            {
                "exec_id": "bps-sp",
                "ib_order_id": "5001",
                "underlying": "CRDO",
                "expiry": "20261127",
                "strike": 155.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 9.20,
                "commission": 0.24,
                "open_close": "O",
                "executed_at": _ts(15),
            },
            {
                "exec_id": "bps-lp",
                "ib_order_id": "5001",
                "underlying": "CRDO",
                "expiry": "20261127",
                "strike": 150.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 7.40,
                "commission": 0.24,
                "open_close": "O",
                "executed_at": _ts(15),
            },
            # Short $155P assigned ($0 commission)
            {
                "exec_id": "bps-assign-opt",
                "ib_order_id": "7123142800",
                "underlying": "CRDO",
                "expiry": "20261127",
                "strike": 155.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(5),
            },
            {
                "exec_id": "bps-assign-stk",
                "ib_order_id": "7123142802",
                "underlying": "CRDO",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 100.0,
                "price": 155.0,
                "commission": 0.0,
                "open_close": "O",
                "event_code": "ASSIGNED",
                "executed_at": _ts(5),
            },
            # Next day: protective $150P exercised (distinct order IDs for OPT vs STK)
            {
                "exec_id": "bps-exer-opt",
                "ib_order_id": "7133534791",
                "underlying": "CRDO",
                "expiry": "20261127",
                "strike": 150.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "EXERCISED",
                "executed_at": _ts(4),
            },
            {
                "exec_id": "bps-exer-stk",
                "ib_order_id": "7133534840",
                "underlying": "CRDO",
                "asset_class": "STK",
                "side": "SLD",
                "quantity": 100.0,
                "price": 150.0,
                "commission": 0.31,
                "open_close": "C",
                "event_code": "EXERCISED",
                "executed_at": _ts(4),
            },
        ]
    )
    pos = _pos_df(
        [
            {
                "conid": 541265127,
                "underlying": "CRDO",
                "asset_class": "STK",
                "position": 24.0,
                "avg_cost": 131.67,
                "mark_price": 120.43,
                "source": "GATEWAY_LIVE",
                "updated_at": _ts(0, hours_offset=-1.0),
            }
        ]
    )

    rep = build_ledger_report(
        execs, pos, window="ALL", ticker="CRDO", include_stock_gain=True, as_of=AS_OF
    )
    assert len(rep.campaigns) == 1
    camp = rep.campaigns[0]
    assert camp.strategy_type == "BULL_PUT_SPREAD"
    assert camp.status == "CLOSED"
    assert camp.realized_pnl_ex_fee == pytest.approx(180.0)
    assert camp.stock_realized_pnl_ex_fee == pytest.approx(-500.0)
    assert camp.fees == pytest.approx(0.79)
    assert sum(s.fees for s in camp.steps) == pytest.approx(camp.fees)
    assert [s.action for s in camp.steps] == ["OPEN", "ASSIGN", "EXERCISE", "CLOSE"]
    assert camp.steps[3].asset_class == "STK"
    assert camp.steps[3].roll_label == "STOCK SOLD"
    assert camp.steps[3].strike_summary == "STK $155 -> $150.00"
    assert camp.steps[3].fees == pytest.approx(0.31)

    rep_mtm_linked = build_ledger_report(
        execs,
        pos,
        window="ALL",
        ticker="CRDO",
        view="open_mtm",
        include_stock_gain=True,
        as_of=AS_OF,
    )
    assert rep_mtm_linked.open_positions == []

    rep_mtm = build_ledger_report(
        execs,
        pos,
        window="ALL",
        ticker="CRDO",
        view="open_mtm",
        include_stock_gain=True,
        include_standalone_open_stocks=True,
        as_of=AS_OF,
    )
    assert len(rep_mtm.open_positions) == 1
    stk_open = rep_mtm.open_positions[0]
    assert stk_open.quantity == pytest.approx(24.0)
    assert stk_open.cost_basis_ex_fee == pytest.approx(10 * 120.0 + 14 * 140.0)
    assert stk_open.fees == pytest.approx(11.30)


def test_same_timestamp_assigned_and_exercised_spread_and_bear_call_exercise() -> None:
    """Same-timestamp pin exercises enqueue ASSIGNED opens first and link Bear Call exercises."""
    pin_ts = _ts(3)
    execs = _exec_df(
        [
            # 1) CRDO: Bull Put Spread with same-timestamp ASSIGNED & EXERCISED; SLD id < BOT id
            {
                "exec_id": "pin-dca",
                "underlying": "CRDO",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 10.0,
                "price": 110.0,
                "commission": 2.00,
                "open_close": "O",
                "executed_at": _ts(30),
            },
            {
                "exec_id": "pin-bps-1",
                "ib_order_id": "6001",
                "underlying": "CRDO",
                "expiry": "20261127",
                "strike": 155.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 9.0,
                "commission": 0.25,
                "open_close": "O",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "pin-bps-2",
                "ib_order_id": "6001",
                "underlying": "CRDO",
                "expiry": "20261127",
                "strike": 150.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 7.0,
                "commission": 0.25,
                "open_close": "O",
                "executed_at": _ts(10),
            },
            # Intentionally order EXERCISED sell id alphabetically before ASSIGNED buy id
            {
                "exec_id": "a-exer-stk",
                "ib_order_id": "9002",
                "underlying": "CRDO",
                "asset_class": "STK",
                "side": "SLD",
                "quantity": 100.0,
                "price": 150.0,
                "commission": 0.30,
                "open_close": "C",
                "event_code": "EXERCISED",
                "executed_at": pin_ts,
            },
            {
                "exec_id": "z-assign-stk",
                "ib_order_id": "9001",
                "underlying": "CRDO",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 100.0,
                "price": 155.0,
                "commission": 0.0,
                "open_close": "O",
                "event_code": "ASSIGNED",
                "executed_at": pin_ts,
            },
            {
                "exec_id": "z-assign-opt",
                "ib_order_id": "9003",
                "underlying": "CRDO",
                "expiry": "20261127",
                "strike": 155.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": pin_ts,
            },
            {
                "exec_id": "a-exer-opt",
                "ib_order_id": "9004",
                "underlying": "CRDO",
                "expiry": "20261127",
                "strike": 150.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "EXERCISED",
                "executed_at": pin_ts,
            },
            # 2) ORCL: Bear Call Spread short call ASSIGNED -> long call EXERCISED with prior short
            {
                "exec_id": "orcl-short-pre",
                "underlying": "ORCL",
                "asset_class": "STK",
                "side": "SLD",
                "quantity": 25.0,
                "price": 90.0,
                "commission": 3.50,
                "open_close": "O",
                "executed_at": _ts(25),
            },
            {
                "exec_id": "orcl-sc",
                "ib_order_id": "7001",
                "underlying": "ORCL",
                "expiry": "20261127",
                "strike": 100.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 6.0,
                "commission": 0.30,
                "open_close": "O",
                "executed_at": _ts(12),
            },
            {
                "exec_id": "orcl-lc",
                "ib_order_id": "7001",
                "underlying": "ORCL",
                "expiry": "20261127",
                "strike": 105.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 3.5,
                "commission": 0.30,
                "open_close": "O",
                "executed_at": _ts(12),
            },
            {
                "exec_id": "orcl-asg-opt",
                "ib_order_id": "7010",
                "underlying": "ORCL",
                "expiry": "20261127",
                "strike": 100.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(4),
            },
            {
                "exec_id": "orcl-asg-stk",
                "ib_order_id": "7011",
                "underlying": "ORCL",
                "asset_class": "STK",
                "side": "SLD",
                "quantity": 100.0,
                "price": 100.0,
                "commission": 0.0,
                "open_close": "O",
                "event_code": "ASSIGNED",
                "executed_at": _ts(4),
            },
            {
                "exec_id": "orcl-ex-opt",
                "ib_order_id": "7020",
                "underlying": "ORCL",
                "expiry": "20261127",
                "strike": 105.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "EXERCISED",
                "executed_at": _ts(3),
            },
            {
                "exec_id": "orcl-ex-stk",
                "ib_order_id": "7021",
                "underlying": "ORCL",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 100.0,
                "price": 105.0,
                "commission": 0.40,
                "open_close": "C",
                "event_code": "EXERCISED",
                "executed_at": _ts(3),
            },
        ]
    )

    rep = build_ledger_report(
        execs, _empty_positions(), window="ALL", include_stock_gain=True, as_of=AS_OF
    )
    by_u = {c.underlying: c for c in rep.campaigns}

    crdo = by_u["CRDO"]
    assert crdo.stock_realized_pnl_ex_fee == pytest.approx(-500.0)
    assert crdo.fees == pytest.approx(0.80)
    assert sum(s.fees for s in crdo.steps) == pytest.approx(crdo.fees)

    orcl = by_u["ORCL"]
    assert orcl.strategy_type == "BEAR_CALL_SPREAD"
    assert orcl.realized_pnl_ex_fee == pytest.approx(250.0)
    assert orcl.stock_realized_pnl_ex_fee == pytest.approx(-500.0)
    assert orcl.fees == pytest.approx(1.00)
    assert sum(s.fees for s in orcl.steps) == pytest.approx(orcl.fees)
    stk_step = next(s for s in orcl.steps if s.asset_class == "STK")
    assert stk_step.roll_label == "STOCK COVERED"
    assert stk_step.strike_summary == "STK $100 -> $105.00"


def test_stock_step_fees_reconcile_open_and_close_fees_in_window() -> None:
    """Stock timeline step fees always sum to campaign fees across window filters."""
    execs = _exec_df(
        [
            # Covered Call shares bought 20d ago ($1.00 buy fee) and called away 2d ago ($0.50 fee)
            {
                "exec_id": "cc-stk-buy",
                "underlying": "NVDA",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 100.0,
                "price": 130.0,
                "commission": 1.00,
                "open_close": "O",
                "executed_at": _ts(20),
            },
            {
                "exec_id": "cc-opt-sell",
                "underlying": "NVDA",
                "expiry": "20261120",
                "strike": 140.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 2.00,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(19),
            },
            {
                "exec_id": "cc-opt-asg",
                "underlying": "NVDA",
                "expiry": "20261120",
                "strike": 140.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(2),
            },
            {
                "exec_id": "cc-stk-asg",
                "underlying": "NVDA",
                "asset_class": "STK",
                "side": "SLD",
                "quantity": 100.0,
                "price": 140.0,
                "commission": 0.50,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(2),
            },
            # Standalone stock buy 20d ago ($1.25) and sell 2d ago ($0.75)
            {
                "exec_id": "stk-buy",
                "underlying": "AMD",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 50.0,
                "price": 150.0,
                "commission": 1.25,
                "open_close": "O",
                "executed_at": _ts(20),
            },
            {
                "exec_id": "stk-sell",
                "underlying": "AMD",
                "asset_class": "STK",
                "side": "SLD",
                "quantity": 50.0,
                "price": 160.0,
                "commission": 0.75,
                "open_close": "C",
                "executed_at": _ts(2),
            },
        ]
    )

    rep_all = build_ledger_report(
        execs, _empty_positions(), window="ALL", include_stock_gain=True, as_of=AS_OF
    )
    nvda_all = next(c for c in rep_all.campaigns if c.underlying == "NVDA")
    assert all(c.underlying != "AMD" for c in rep_all.campaigns)
    assert nvda_all.fees == pytest.approx(2.15)
    assert sum(s.fees for s in nvda_all.steps) == pytest.approx(nvda_all.fees)
    nvda_stk_all = next(s for s in nvda_all.steps if s.asset_class == "STK")
    assert nvda_stk_all.fees == pytest.approx(1.50)
    assert "fees $1.00 open + $0.50 close" in nvda_stk_all.summary

    # 1W window excludes the 20d-old stock buys -> open fees excluded from BOTH campaign and step
    rep_1w = build_ledger_report(
        execs, _empty_positions(), window="1W", include_stock_gain=True, as_of=AS_OF
    )
    nvda_1w = next(c for c in rep_1w.campaigns if c.underlying == "NVDA")
    assert all(c.underlying != "AMD" for c in rep_1w.campaigns)
    assert nvda_1w.fees == pytest.approx(0.50)
    assert sum(s.fees for s in nvda_1w.steps) == pytest.approx(nvda_1w.fees)
    assert "open +" not in nvda_1w.steps[-1].summary


def test_pre_ledger_covered_call_assignment_uses_ibkr_basis_or_omits_when_absent() -> None:
    """Closing pre-ledger shares links IBKR realized basis when available and omits otherwise."""
    execs = _exec_df(
        [
            # Covered call on PLTR shares bought >365d ago (with realized_pnl_ib = +399.50 net)
            {
                "exec_id": "pre-cc-open",
                "underlying": "PLTR",
                "expiry": "20261120",
                "strike": 44.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 1.20,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(15),
            },
            {
                "exec_id": "pre-cc-asg-opt",
                "underlying": "PLTR",
                "expiry": "20261120",
                "strike": 44.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(2),
            },
            {
                "exec_id": "pre-cc-asg-stk",
                "underlying": "PLTR",
                "asset_class": "STK",
                "side": "SLD",
                "quantity": 100.0,
                "price": 44.0,
                "proceeds": 4400.0,
                "commission": 0.50,
                "realized_pnl_ib": 399.50,  # +400 ex-fee after adding $0.50 close commission
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(2),
            },
            # Covered call on AMD pre-ledger shares WITHOUT realized_pnl_ib -> omitted (not $0)
            {
                "exec_id": "pre-amd-open",
                "underlying": "AMD",
                "expiry": "20261120",
                "strike": 160.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 2.00,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(15),
            },
            {
                "exec_id": "pre-amd-asg-opt",
                "underlying": "AMD",
                "expiry": "20261120",
                "strike": 160.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(2),
            },
            {
                "exec_id": "pre-amd-asg-stk",
                "underlying": "AMD",
                "asset_class": "STK",
                "side": "SLD",
                "quantity": 100.0,
                "price": 160.0,
                "proceeds": 16000.0,
                "commission": 0.50,
                "realized_pnl_ib": None,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(2),
            },
            # Pre-ledger standalone stock sell with realized_pnl_ib -> execution attribution only
            {
                "exec_id": "pre-crdo-sell",
                "underlying": "CRDO",
                "asset_class": "STK",
                "side": "SLD",
                "quantity": 10.0,
                "price": 150.0,
                "proceeds": 1500.0,
                "commission": 0.40,
                "realized_pnl_ib": 299.60,  # +300 ex-fee
                "open_close": "C",
                "executed_at": _ts(3),
            },
        ]
    )

    rep = build_ledger_report(
        execs, _empty_positions(), window="ALL", include_stock_gain=True, as_of=AS_OF
    )
    by_u = {c.underlying: c for c in rep.campaigns}
    assert set(by_u) == {"PLTR", "AMD"}

    pltr = by_u["PLTR"]
    assert pltr.realized_pnl_ex_fee == pytest.approx(120.0)
    assert pltr.stock_realized_pnl_ex_fee == pytest.approx(400.0)
    assert pltr.fees == pytest.approx(1.15)
    stk_step = next(s for s in pltr.steps if s.asset_class == "STK")
    assert stk_step.roll_label == "STOCK SOLD"
    assert "IBKR basis $40.00" in stk_step.summary
    assert stk_step.realized_pnl_ex_fee == pytest.approx(400.0)

    amd = by_u["AMD"]
    assert amd.stock_realized_pnl_ex_fee == pytest.approx(0.0)
    assert all(s.asset_class == "OPT" for s in amd.steps)

    assert rep.kpis.stock_pnl_ex_fee == pytest.approx(400.0)
    assert rep.kpis.total_pnl_ex_fee == pytest.approx(720.0)

    rep_execs = build_ledger_report(
        execs,
        _empty_positions(),
        window="ALL",
        group_by="executions",
        include_stock_gain=True,
        as_of=AS_OF,
    )
    crdo_exec = next(ex for ex in rep_execs.executions if ex.exec_id == "pre-crdo-sell")
    assert crdo_exec.realized_pnl_ex_fee == pytest.approx(300.0)
