"""Unit tests for Trade Ledger strategy classification, episode clustering, and roll chains."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Literal

import pytest

from src.analytics.ledger import (
    AggregatedLeg,
    NormalizedExecution,
    build_ledger_report,
    classify_option_legs,
    cluster_option_episodes,
)
from src.analytics.ledger.classifier import (
    aggregate_legs,
    format_legs_position_label,
    format_legs_strike_summary,
    format_step_summary,
    format_utc_iso,
)
from src.storage.ledger_schema import LedgerEventCode, LedgerSide
from tests.unit._ledger_test_helpers import (
    AS_OF,
    _empty_positions,
    _exec_df,
    _leg,
    _pos_df,
    _ts,
)


def test_option_strategy_classifier_covers_all_archetypes() -> None:
    assert classify_option_legs([_leg("20261218", 130, "P", "SLD")]) == "SHORT_PUT"
    assert classify_option_legs([_leg("20261218", 130, "P", "BOT")]) == "LONG_PUT"
    assert classify_option_legs([_leg("20261218", 140, "C", "BOT")]) == "LONG_CALL"
    assert (
        classify_option_legs([_leg("20261218", 140, "C", "SLD")], available_stk_shares=0.0)
        == "NAKED_CALL"
    )
    assert (
        classify_option_legs([_leg("20261218", 140, "C", "SLD")], available_stk_shares=100.0)
        == "COVERED_CALL"
    )
    assert (
        classify_option_legs([_leg("20261218", 135, "P", "SLD"), _leg("20261218", 130, "P", "BOT")])
        == "BULL_PUT_SPREAD"
    )
    assert (
        classify_option_legs([_leg("20261218", 130, "P", "SLD"), _leg("20261218", 135, "P", "BOT")])
        == "BEAR_PUT_SPREAD"
    )
    assert (
        classify_option_legs([_leg("20261218", 130, "C", "BOT"), _leg("20261218", 135, "C", "SLD")])
        == "BULL_CALL_SPREAD"
    )
    assert (
        classify_option_legs([_leg("20261218", 130, "C", "SLD"), _leg("20261218", 135, "C", "BOT")])
        == "BEAR_CALL_SPREAD"
    )
    assert (
        classify_option_legs([_leg("20261218", 140, "C", "SLD"), _leg("20270115", 140, "C", "BOT")])
        == "CALENDAR_SPREAD"
    )
    assert (
        classify_option_legs([_leg("20261218", 140, "C", "SLD"), _leg("20270115", 135, "C", "BOT")])
        == "DIAGONAL_SPREAD"
    )
    assert (
        classify_option_legs([_leg("20261218", 135, "P", "SLD"), _leg("20261218", 135, "C", "SLD")])
        == "STRADDLE"
    )
    assert (
        classify_option_legs([_leg("20261218", 125, "P", "SLD"), _leg("20261218", 145, "C", "SLD")])
        == "STRANGLE"
    )
    assert (
        classify_option_legs(
            [
                _leg("20261218", 120, "P", "BOT"),
                _leg("20261218", 125, "P", "SLD"),
                _leg("20261218", 145, "C", "SLD"),
                _leg("20261218", 150, "C", "BOT"),
            ]
        )
        == "IRON_CONDOR"
    )
    assert (
        classify_option_legs(
            [
                _leg("20261218", 125, "P", "BOT"),
                _leg("20261218", 135, "P", "SLD"),
                _leg("20261218", 135, "C", "SLD"),
                _leg("20261218", 145, "C", "BOT"),
            ]
        )
        == "IRON_BUTTERFLY"
    )
    assert (
        classify_option_legs(
            [
                _leg("20261218", 125, "P", "BOT", qty=1),
                _leg("20261218", 135, "P", "SLD", qty=2),
            ]
        )
        == "CUSTOM_COMBO"
    )


def test_bull_put_spread_shared_order_and_roll_down_out() -> None:
    execs = _exec_df(
        [
            # Open 2x 135/130 Bull Put Spread via shared ib_order_id ("ORD-1") 20d ago
            {
                "exec_id": "bps-1",
                "ib_order_id": "ORD-1",
                "underlying": "AVGO",
                "expiry": "20261120",
                "strike": 135.0,
                "right": "P",
                "side": "SLD",
                "quantity": 2.0,
                "price": 3.20,
                "commission": 1.30,
                "open_close": "O",
                "executed_at": _ts(20),
            },
            {
                "exec_id": "bps-2",
                "ib_order_id": "ORD-1",
                "underlying": "AVGO",
                "expiry": "20261120",
                "strike": 130.0,
                "right": "P",
                "side": "BOT",
                "quantity": 2.0,
                "price": 1.80,
                "commission": 1.30,
                "open_close": "O",
                "executed_at": _ts(20),
            },
            # Roll Down & Out to Dec18 125/120P via shared ib_order_id ("ORD-2") 10d ago
            {
                "exec_id": "bps-3",
                "ib_order_id": "ORD-2",
                "underlying": "AVGO",
                "expiry": "20261120",
                "strike": 135.0,
                "right": "P",
                "side": "BOT",
                "quantity": 2.0,
                "price": 4.50,
                "commission": 1.30,
                "open_close": "C",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "bps-4",
                "ib_order_id": "ORD-2",
                "underlying": "AVGO",
                "expiry": "20261120",
                "strike": 130.0,
                "right": "P",
                "side": "SLD",
                "quantity": 2.0,
                "price": 2.60,
                "commission": 1.30,
                "open_close": "C",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "bps-5",
                "ib_order_id": "ORD-2",
                "underlying": "AVGO",
                "expiry": "20261218",
                "strike": 125.0,
                "right": "P",
                "side": "SLD",
                "quantity": 2.0,
                "price": 3.80,
                "commission": 1.30,
                "open_close": "O",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "bps-6",
                "ib_order_id": "ORD-2",
                "underlying": "AVGO",
                "expiry": "20261218",
                "strike": 120.0,
                "right": "P",
                "side": "BOT",
                "quantity": 2.0,
                "price": 1.90,
                "commission": 1.30,
                "open_close": "O",
                "executed_at": _ts(10),
            },
            # Close 125/120P spread 2d ago (<= 2s clustering without ib_order_id)
            {
                "exec_id": "bps-7",
                "ib_order_id": None,
                "underlying": "AVGO",
                "expiry": "20261218",
                "strike": 125.0,
                "right": "P",
                "side": "BOT",
                "quantity": 2.0,
                "price": 0.40,
                "commission": 1.30,
                "open_close": "C",
                "executed_at": _ts(2),
            },
            {
                "exec_id": "bps-8",
                "ib_order_id": None,
                "underlying": "AVGO",
                "expiry": "20261218",
                "strike": 120.0,
                "right": "P",
                "side": "SLD",
                "quantity": 2.0,
                "price": 0.10,
                "commission": 1.30,
                "open_close": "C",
                "executed_at": _ts(2, hours_offset=1.0 / 3600.0),
            },
        ]
    )

    report = build_ledger_report(execs, _empty_positions(), window="1M", as_of=AS_OF)
    assert len(report.campaigns) == 1
    camp = report.campaigns[0]
    assert camp.underlying == "AVGO"
    assert camp.strategy_type == "BULL_PUT_SPREAD"
    assert camp.status == "CLOSED"
    assert camp.roll_count == 1
    assert camp.contracts_total == pytest.approx(2.0)
    assert camp.contracts_open == pytest.approx(0.0)
    # Open net: +280; Roll: (-380 close + 380 open) = 0; Close: -60 => +220 ex-fee
    assert camp.net_premium_ex_fee == pytest.approx(220.0)
    assert camp.realized_pnl_ex_fee == pytest.approx(220.0)
    # Fees kept strictly sidecar: 8 legs * 1.30 = 10.40
    assert camp.fees == pytest.approx(10.40)
    assert [s.action for s in camp.steps] == ["OPEN", "ROLL", "CLOSE"]
    assert camp.steps[1].roll_label == "Roll Down & Out"
    assert camp.steps[1].realized_pnl_ex_fee == pytest.approx(-100.0)
    assert camp.steps[2].realized_pnl_ex_fee == pytest.approx(320.0)

    assert report.kpis.realized_pnl_ex_fee == pytest.approx(220.0)
    assert report.kpis.net_premium_ex_fee == pytest.approx(220.0)
    assert report.kpis.fees == pytest.approx(10.40)
    assert report.kpis.win_rate_pct == pytest.approx(100.0)
    assert report.kpis.roll_count == 1


def test_covered_call_3_hop_roll_chain_and_include_stock_gain_toggle() -> None:
    execs = _exec_df(
        [
            # Buy 100 NVDA @ $125.00 (40d ago)
            {
                "exec_id": "cc-stk-buy",
                "underlying": "NVDA",
                "asset_class": "STK",
                "side": "BOT",
                "quantity": 100.0,
                "price": 125.0,
                "commission": 1.00,
                "open_close": "O",
                "executed_at": _ts(40),
            },
            # Hop 1: STO 1 130C @ $3.00 (39d ago)
            {
                "exec_id": "cc-1",
                "underlying": "NVDA",
                "expiry": "20261030",
                "strike": 130.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 3.00,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(39),
            },
            # Roll 1 (1-day delayed roll, 4h gap <= 24h, missing ib_order_id): $130C -> $135C
            {
                "exec_id": "cc-2",
                "underlying": "NVDA",
                "expiry": "20261030",
                "strike": 130.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 4.00,
                "commission": 0.65,
                "open_close": "C",
                "executed_at": _ts(25),
            },
            {
                "exec_id": "cc-3",
                "underlying": "NVDA",
                "expiry": "20261106",
                "strike": 135.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 5.50,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(25, hours_offset=4.0),
            },
            # Roll 2 (same-order roll): $135C -> $140C
            {
                "exec_id": "cc-4",
                "ib_order_id": "ROLL-2",
                "underlying": "NVDA",
                "expiry": "20261106",
                "strike": 135.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 3.50,
                "commission": 0.65,
                "open_close": "C",
                "executed_at": _ts(15),
            },
            {
                "exec_id": "cc-5",
                "ib_order_id": "ROLL-2",
                "underlying": "NVDA",
                "expiry": "20261113",
                "strike": 140.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 4.50,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(15),
            },
            # Assignment at $140C (5d ago)
            {
                "exec_id": "cc-6",
                "underlying": "NVDA",
                "expiry": "20261113",
                "strike": 140.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.0,
                "proceeds": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(5),
            },
            {
                "exec_id": "cc-stk-assign",
                "underlying": "NVDA",
                "asset_class": "STK",
                "side": "SLD",
                "quantity": 100.0,
                "price": 140.0,
                "commission": 0.50,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(5),
            },
        ]
    )

    excl = build_ledger_report(
        execs, _empty_positions(), window="ALL", include_stock_gain=False, as_of=AS_OF
    )
    assert len(excl.campaigns) == 1
    c_excl = excl.campaigns[0]
    assert c_excl.strategy_type == "COVERED_CALL"
    assert c_excl.status == "ASSIGNED"
    assert c_excl.roll_count == 2
    assert c_excl.net_premium_ex_fee == pytest.approx(550.0)
    assert c_excl.realized_pnl_ex_fee == pytest.approx(550.0)
    assert c_excl.stock_realized_pnl_ex_fee == pytest.approx(0.0)
    assert c_excl.fees == pytest.approx(5 * 0.65)
    assert [s.roll_label for s in c_excl.steps if s.action == "ROLL"] == [
        "Roll Up & Out",
        "Roll Up & Out",
    ]
    assert excl.kpis.stock_pnl_ex_fee == pytest.approx(0.0)
    assert excl.kpis.total_pnl_ex_fee == pytest.approx(550.0)

    incl = build_ledger_report(
        execs, _empty_positions(), window="ALL", include_stock_gain=True, as_of=AS_OF
    )
    assert len(incl.campaigns) == 1
    c_incl = incl.campaigns[0]
    assert c_incl.strategy_type == "COVERED_CALL"
    assert c_incl.realized_pnl_ex_fee == pytest.approx(550.0)
    assert c_incl.stock_realized_pnl_ex_fee == pytest.approx(1500.0)
    assert c_incl.net_premium_ex_fee == pytest.approx(550.0)
    assert c_incl.fees == pytest.approx(5 * 0.65 + 1.00 + 0.50)
    assert incl.kpis.realized_pnl_ex_fee == pytest.approx(550.0)
    assert incl.kpis.stock_pnl_ex_fee == pytest.approx(1500.0)
    assert incl.kpis.total_pnl_ex_fee == pytest.approx(2050.0)
    assert incl.kpis.net_premium_ex_fee == pytest.approx(550.0)


def test_covered_call_reconstructs_shares_from_open_positions_anchor() -> None:
    # No STK execution in history (shares bought >365d ago), but `open_positions` holds 100 shs.
    execs = _exec_df(
        [
            {
                "exec_id": "opt-only-1",
                "underlying": "PLTR",
                "expiry": "20261218",
                "strike": 55.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 2.40,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(5),
            }
        ]
    )
    pos = _pos_df(
        [
            {
                "underlying": "PLTR",
                "asset_class": "STK",
                "position": 100.0,
                "avg_cost": 42.0,
                "mark_price": 52.0,
            },
            {
                "conid": 88001,
                "underlying": "PLTR",
                "asset_class": "OPT",
                "expiry": "20261218",
                "strike": 55.0,
                "right": "C",
                "position": -1.0,
                "avg_cost": 2.40,
                "mark_price": 1.90,
            },
        ]
    )
    rep = build_ledger_report(execs, pos, window="1M", as_of=AS_OF)
    assert len(rep.campaigns) == 1
    assert rep.campaigns[0].strategy_type == "COVERED_CALL"
    assert rep.campaigns[0].status == "OPEN"


def _norm_opt_exec(
    exec_id: str,
    *,
    ib_order_id: str | None,
    strike: float,
    right: Literal["C", "P"],
    side: LedgerSide,
    dt: datetime,
    seq_index: int,
    event_code: LedgerEventCode = "TRADE",
) -> NormalizedExecution:
    return NormalizedExecution(
        exec_id=exec_id,
        ib_order_id=ib_order_id,
        conid=None,
        underlying_conid=None,
        symbol=f"NVDA 20261218 {strike:g}{right}",
        underlying="NVDA",
        asset_class="OPT",
        expiry="20261218",
        strike=strike,
        right=right,
        multiplier=100,
        side=side,
        quantity=1.0,
        price=2.0,
        proceeds_ex_fee=-200.0 if side == "BOT" else 200.0,
        commission_base=0.65,
        realized_pnl_ib=None,
        open_close="O" if event_code == "TRADE" else "C",
        event_code=event_code,
        executed_at=dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        executed_at_dt=dt,
        source="FLEX_IMPORT",
        seq_index=seq_index,
    )


def test_cluster_option_episodes_merges_simultaneous_distinct_orders_and_keeps_partial_fills() -> (
    None
):
    # 1. Two simultaneous spread legs (1.0s apart <= 2.0s) with DISTINCT ib_order_ids
    #    -> cluster into 1 BULL_PUT_SPREAD campaign
    execs = _exec_df(
        [
            {
                "exec_id": "multi-1",
                "ib_order_id": "ORD-PUT-1",
                "underlying": "NVDA",
                "expiry": "20261218",
                "strike": 135.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 3.50,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "multi-2",
                "ib_order_id": "ORD-PUT-2",
                "underlying": "NVDA",
                "expiry": "20261218",
                "strike": 130.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 2.00,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(10, hours_offset=1.0 / 3600.0),
            },
        ]
    )
    report = build_ledger_report(execs, _empty_positions(), window="1M", as_of=AS_OF)
    assert len(report.campaigns) == 1
    assert report.campaigns[0].strategy_type == "BULL_PUT_SPREAD"
    assert report.campaigns[0].contracts_total == pytest.approx(1.0)

    # 2. Single ib_order_id partial fills > 2.0s apart (10s) still stay in the same episode
    base_dt = AS_OF - timedelta(days=5)
    partial_same_order = [
        _norm_opt_exec(
            "p-1",
            ib_order_id="ORD-PARTIAL",
            strike=135.0,
            right="P",
            side="SLD",
            dt=base_dt,
            seq_index=0,
        ),
        _norm_opt_exec(
            "p-2",
            ib_order_id="ORD-PARTIAL",
            strike=135.0,
            right="P",
            side="SLD",
            dt=base_dt + timedelta(seconds=10),
            seq_index=1,
        ),
    ]
    partial_eps = cluster_option_episodes(partial_same_order)
    assert len(partial_eps) == 1
    assert [e.exec_id for e in partial_eps[0]] == ["p-1", "p-2"]

    # 3. Distinct ib_order_ids > 2.0s apart do NOT merge, and TRADE vs EXPIRED at 0s do NOT merge
    mixed_events = [
        _norm_opt_exec(
            "m-trade-1",
            ib_order_id="ORD-A",
            strike=135.0,
            right="P",
            side="SLD",
            dt=base_dt,
            seq_index=0,
            event_code="TRADE",
        ),
        _norm_opt_exec(
            "m-exp-1",
            ib_order_id="ORD-EXP",
            strike=130.0,
            right="P",
            side="BOT",
            dt=base_dt,
            seq_index=1,
            event_code="EXPIRED",
        ),
        _norm_opt_exec(
            "m-trade-2",
            ib_order_id="ORD-B",
            strike=140.0,
            right="C",
            side="BOT",
            dt=base_dt + timedelta(seconds=3),
            seq_index=2,
            event_code="TRADE",
        ),
    ]
    separated_eps = cluster_option_episodes(mixed_events)
    assert len(separated_eps) == 3
    assert [[e.exec_id for e in ep] for ep in separated_eps] == [
        ["m-trade-1"],
        ["m-exp-1"],
        ["m-trade-2"],
    ]


def test_orphan_close_strategy_classification_across_lifecycle_and_trade_closes() -> None:
    execs = _exec_df(
        [
            # 1) Expired Long Call (closing side="SLD", EXPIRED) -> LONG_CALL
            {
                "exec_id": "orph-lc",
                "underlying": "NVDA",
                "expiry": "20261106",
                "strike": 140.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 0.0,
                "proceeds": 0.0,
                "commission": 0.0,
                "realized_pnl_ib": -250.0,
                "open_close": "C",
                "event_code": "EXPIRED",
                "executed_at": _ts(6),
            },
            # 2) Assigned Short Put (closing side="BOT", ASSIGNED) -> SHORT_PUT
            {
                "exec_id": "orph-sp",
                "underlying": "AVGO",
                "expiry": "20261106",
                "strike": 160.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.0,
                "proceeds": 0.0,
                "commission": 0.0,
                "realized_pnl_ib": 180.0,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(5),
            },
            # 3) Expired Bull Call Spread (SLD lower + BOT upper, EXPIRED) -> BULL_CALL_SPREAD
            {
                "exec_id": "orph-bcs-low",
                "underlying": "CRDO",
                "expiry": "20261106",
                "strike": 40.0,
                "right": "C",
                "side": "SLD",
                "quantity": 2.0,
                "price": 0.0,
                "proceeds": 0.0,
                "commission": 0.0,
                "realized_pnl_ib": -300.0,
                "open_close": "C",
                "event_code": "EXPIRED",
                "executed_at": _ts(4),
            },
            {
                "exec_id": "orph-bcs-high",
                "underlying": "CRDO",
                "expiry": "20261106",
                "strike": 45.0,
                "right": "C",
                "side": "BOT",
                "quantity": 2.0,
                "price": 0.0,
                "proceeds": 0.0,
                "commission": 0.0,
                "realized_pnl_ib": 120.0,
                "open_close": "C",
                "event_code": "EXPIRED",
                "executed_at": _ts(4),
            },
            # 4) Assigned Short Call with >= 100 open shares (side="BOT", ASSIGNED) -> COVERED_CALL
            {
                "exec_id": "orph-cc",
                "underlying": "PLTR",
                "expiry": "20261106",
                "strike": 50.0,
                "right": "C",
                "side": "BOT",
                "quantity": 1.0,
                "price": 0.0,
                "proceeds": 0.0,
                "commission": 0.0,
                "realized_pnl_ib": 140.0,
                "open_close": "C",
                "event_code": "ASSIGNED",
                "executed_at": _ts(3),
            },
            # 5) Closing TRADE orphan on Long Call (side="SLD") -> LONG_CALL, verb stays "STC"
            {
                "exec_id": "orph-lc-trade",
                "underlying": "MSFT",
                "expiry": "20261120",
                "strike": 420.0,
                "right": "C",
                "side": "SLD",
                "quantity": 1.0,
                "price": 5.25,
                "commission": 0.65,
                "realized_pnl_ib": 125.0,
                "open_close": "C",
                "event_code": "TRADE",
                "executed_at": _ts(2),
            },
        ]
    )
    pos = _pos_df(
        [
            {
                "underlying": "PLTR",
                "asset_class": "STK",
                "position": 100.0,
                "avg_cost": 42.0,
                "mark_price": 51.0,
            }
        ]
    )

    report = build_ledger_report(execs, pos, window="1M", as_of=AS_OF)
    by_ticker = {c.underlying: c for c in report.campaigns}

    assert by_ticker["NVDA"].strategy_type == "LONG_CALL"
    assert by_ticker["NVDA"].status == "EXPIRED"
    assert by_ticker["NVDA"].steps[0].action == "EXPIRE"
    assert by_ticker["NVDA"].steps[0].summary.startswith("Expired ")
    assert by_ticker["NVDA"].realized_pnl_ex_fee == pytest.approx(-250.0)

    assert by_ticker["AVGO"].strategy_type == "SHORT_PUT"
    assert by_ticker["AVGO"].status == "ASSIGNED"
    assert by_ticker["AVGO"].steps[0].action == "ASSIGN"
    assert by_ticker["AVGO"].steps[0].summary.startswith("Assigned ")
    assert by_ticker["AVGO"].realized_pnl_ex_fee == pytest.approx(180.0)

    assert by_ticker["CRDO"].strategy_type == "BULL_CALL_SPREAD"
    assert by_ticker["CRDO"].status == "EXPIRED"
    assert by_ticker["CRDO"].contracts_total == pytest.approx(2.0)
    assert by_ticker["CRDO"].steps[0].action == "EXPIRE"
    assert by_ticker["CRDO"].steps[0].summary.startswith("Expired ")
    assert by_ticker["CRDO"].realized_pnl_ex_fee == pytest.approx(-180.0)

    assert by_ticker["PLTR"].strategy_type == "COVERED_CALL"
    assert by_ticker["PLTR"].status == "ASSIGNED"
    assert by_ticker["PLTR"].steps[0].action == "ASSIGN"
    assert by_ticker["PLTR"].steps[0].summary.startswith("Assigned ")
    assert by_ticker["PLTR"].realized_pnl_ex_fee == pytest.approx(140.0)

    assert by_ticker["MSFT"].strategy_type == "LONG_CALL"
    assert by_ticker["MSFT"].status == "CLOSED"
    assert by_ticker["MSFT"].steps[0].action == "CLOSE"
    assert by_ticker["MSFT"].steps[0].summary.startswith("STC ")
    assert by_ticker["MSFT"].steps[0].cashflow_ex_fee == pytest.approx(525.0)
    assert by_ticker["MSFT"].realized_pnl_ex_fee == pytest.approx(125.0)


def test_already_aggregated_fast_paths_and_format_utc_iso() -> None:
    naive = datetime(2026, 11, 20, 9, 5, 7)
    utc_dt = datetime(2026, 11, 20, 9, 5, 7, tzinfo=UTC)
    plus_two = datetime(2026, 11, 20, 11, 5, 7, tzinfo=timezone(timedelta(hours=2)))
    assert format_utc_iso(naive) == "2026-11-20T09:05:07Z"
    assert format_utc_iso(utc_dt) == "2026-11-20T09:05:07Z"
    assert format_utc_iso(plus_two) == "2026-11-20T09:05:07Z"

    raw_legs = [
        AggregatedLeg(
            underlying="NVDA",
            expiry="20261218",
            strike=140.0,
            right="P",
            side="SLD",
            quantity=1.0,
            price=4.0,
            cashflow_ex_fee=400.0,
            fees=0.65,
            multiplier=100,
            conid=700001,
            symbol="NVDA  261218P00140000",
        ),
        AggregatedLeg(
            underlying="NVDA",
            expiry="20261218",
            strike=140.0,
            right="P",
            side="SLD",
            quantity=1.0,
            price=4.2,
            cashflow_ex_fee=420.0,
            fees=0.65,
            multiplier=100,
            conid=None,
            symbol="NVDA  261218P00140000",
        ),
        AggregatedLeg(
            underlying="NVDA",
            expiry="20261218",
            strike=135.0,
            right="P",
            side="BOT",
            quantity=2.0,
            price=2.1,
            cashflow_ex_fee=-420.0,
            fees=1.30,
            multiplier=100,
            conid=700002,
            symbol="NVDA  261218P00135000",
        ),
    ]
    old_legs = [
        AggregatedLeg(
            underlying="NVDA",
            expiry="20261120",
            strike=130.0,
            right="P",
            side="SLD",
            quantity=2.0,
            price=3.0,
            cashflow_ex_fee=600.0,
            fees=1.30,
            multiplier=100,
            conid=700003,
            symbol="NVDA  261120P00130000",
        ),
    ]
    distinct = aggregate_legs(raw_legs)
    assert len(distinct) == 2
    assert distinct[1].conid == 700001
    assert distinct[1].quantity == pytest.approx(2.0)

    assert classify_option_legs(raw_legs) == classify_option_legs(distinct, already_aggregated=True)
    assert format_legs_strike_summary(raw_legs) == format_legs_strike_summary(
        distinct, already_aggregated=True
    )
    assert format_legs_position_label(raw_legs) == format_legs_position_label(
        distinct, already_aggregated=True
    )
    assert format_step_summary(
        "ROLL",
        raw_legs,
        cashflow_ex_fee=120.0,
        contracts=2.0,
        roll_old_legs=old_legs,
    ) == format_step_summary(
        "ROLL",
        distinct,
        cashflow_ex_fee=120.0,
        contracts=2.0,
        roll_old_legs=aggregate_legs(old_legs),
        already_aggregated=True,
    )
