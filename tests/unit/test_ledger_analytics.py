"""Unit tests for pure Polars Trade Ledger analytics (`src/analytics/ledger`)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any, Literal

import polars as pl
import pytest

from src.analytics.ledger import (
    AggregatedLeg,
    CompiledLedgerData,
    LedgerAnalyticsReport,
    NormalizedExecution,
    build_ledger_report,
    classify_option_legs,
    cluster_option_episodes,
    compile_ledger_data,
    compute_window_start,
)
from src.analytics.ledger.classifier import (
    aggregate_legs,
    format_legs_position_label,
    format_legs_strike_summary,
    format_step_summary,
    format_utc_iso,
)
from src.analytics.ledger.engine import (
    _compute_dte,
    _compute_profit_captured_pct,
)
from src.storage.ledger_schema import (
    LEDGER_EXECUTION_COLUMNS,
    LEDGER_EXECUTION_POLARS_SCHEMA,
    LEDGER_POSITION_COLUMNS,
    LEDGER_POSITION_POLARS_SCHEMA,
    LedgerEventCode,
    LedgerSide,
)

AS_OF = datetime(2026, 11, 12, 20, 0, 0, tzinfo=UTC)


def _empty_execs() -> pl.DataFrame:
    return pl.DataFrame(schema=LEDGER_EXECUTION_POLARS_SCHEMA)


def _empty_positions() -> pl.DataFrame:
    return pl.DataFrame(schema=LEDGER_POSITION_POLARS_SCHEMA)


def _exec_df(rows: list[dict[str, Any]]) -> pl.DataFrame:
    if not rows:
        return _empty_execs()
    normalized: list[dict[str, Any]] = []
    for idx, row in enumerate(rows, start=1):
        ac = str(row.get("asset_class", "OPT"))
        mult = int(row.get("multiplier", 1 if ac == "STK" else 100))
        side = str(row["side"])
        qty = float(row["quantity"])
        price = float(row["price"])
        default_proceeds = (-qty * price * mult) if side == "BOT" else (qty * price * mult)
        item: dict[str, Any] = {
            "exec_id": row.get("exec_id", f"ex-{idx:04d}"),
            "ib_order_id": row.get("ib_order_id"),
            "conid": row.get("conid"),
            "underlying_conid": row.get("underlying_conid"),
            "symbol": row.get("symbol", row["underlying"]),
            "underlying": row["underlying"],
            "asset_class": ac,
            "expiry": row.get("expiry"),
            "strike": float(row["strike"]) if row.get("strike") is not None else None,
            "right": row.get("right"),
            "multiplier": mult,
            "side": side,
            "quantity": qty,
            "price": price,
            "proceeds": float(row.get("proceeds", default_proceeds)),
            "commission": float(row.get("commission", 0.0)),
            "realized_pnl_ib": row.get("realized_pnl_ib"),
            "open_close": row.get("open_close"),
            "event_code": row.get("event_code", "TRADE"),
            "currency": row.get("currency", "USD"),
            "fx_rate_to_base": float(row.get("fx_rate_to_base", 1.0)),
            "executed_at": row["executed_at"],
            "source": row.get("source", "FLEX_IMPORT"),
        }
        normalized.append({col: item[col] for col in LEDGER_EXECUTION_COLUMNS})
    return pl.DataFrame(normalized, schema=LEDGER_EXECUTION_POLARS_SCHEMA)


def _pos_df(rows: list[dict[str, Any]]) -> pl.DataFrame:
    if not rows:
        return _empty_positions()
    normalized: list[dict[str, Any]] = []
    for row in rows:
        ac = str(row.get("asset_class", "OPT"))
        mult = int(row.get("multiplier", 1 if ac == "STK" else 100))
        item: dict[str, Any] = {
            "conid": row.get("conid"),
            "symbol": row.get("symbol", row["underlying"]),
            "underlying": row["underlying"],
            "asset_class": ac,
            "expiry": row.get("expiry"),
            "strike": float(row["strike"]) if row.get("strike") is not None else None,
            "right": row.get("right"),
            "multiplier": mult,
            "position": float(row["position"]),
            "avg_cost": float(row.get("avg_cost", 0.0)),
            "mark_price": float(row["mark_price"]) if row.get("mark_price") is not None else None,
            "market_value": (
                float(row["market_value"]) if row.get("market_value") is not None else None
            ),
            "unrealized_pnl": (
                float(row["unrealized_pnl"]) if row.get("unrealized_pnl") is not None else None
            ),
            "source": row.get("source", "FLEX_IMPORT"),
            "updated_at": row.get("updated_at", "2026-11-12T16:00:00Z"),
        }
        normalized.append({col: item[col] for col in LEDGER_POSITION_COLUMNS})
    return pl.DataFrame(normalized, schema=LEDGER_POSITION_POLARS_SCHEMA)


def _ts(days_ago: float, *, hours_offset: float = 0.0) -> str:
    dt = AS_OF - timedelta(days=days_ago) + timedelta(hours=hours_offset)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _leg(
    expiry: str,
    strike: float,
    right: Literal["C", "P"],
    side: Literal["BOT", "SLD"],
    qty: float = 1.0,
) -> AggregatedLeg:
    return AggregatedLeg(
        underlying="NVDA",
        expiry=expiry,
        strike=strike,
        right=right,
        side=side,
        quantity=qty,
        price=2.0,
        cashflow_ex_fee=-200.0 * qty if side == "BOT" else 200.0 * qty,
        fees=0.65,
        multiplier=100,
        conid=None,
        symbol=f"NVDA {expiry} {strike:g}{right}",
    )


def test_empty_ledger_realized_and_open_mtm() -> None:
    report = build_ledger_report(_empty_execs(), _empty_positions(), as_of=AS_OF)
    assert isinstance(report, LedgerAnalyticsReport)
    assert report.available_tickers == []
    assert report.campaigns == []
    assert report.breakdowns == []
    assert report.executions == []
    assert report.open_positions == []
    assert report.chart_points == []
    assert report.kpis.realized_pnl_ex_fee == 0.0
    assert report.kpis.stock_pnl_ex_fee == 0.0
    assert report.kpis.total_pnl_ex_fee == 0.0
    assert report.kpis.net_premium_ex_fee == 0.0
    assert report.kpis.fees == 0.0
    assert report.kpis.win_rate_pct is None
    assert report.kpis.closed_count == 0
    assert report.kpis.open_count == 0
    assert report.kpis.roll_count == 0
    assert report.kpis.unrealized_mtm_ex_fee is None

    mtm_report = build_ledger_report(
        _empty_execs(), _empty_positions(), view="open_mtm", as_of=AS_OF
    )
    assert mtm_report.open_positions == []
    assert mtm_report.kpis.unrealized_mtm_ex_fee is None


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


def test_strict_1m_window_filtering_and_roll_gap_cutoff() -> None:
    execs = _exec_df(
        [
            # Opened 45d ago (outside 1M = 30d window): +$500 cr, $1.30 fee
            {
                "exec_id": "w-open",
                "underlying": "CRDO",
                "expiry": "20261120",
                "strike": 40.0,
                "right": "P",
                "side": "SLD",
                "quantity": 2.0,
                "price": 2.50,
                "commission": 1.30,
                "open_close": "O",
                "executed_at": _ts(45),
            },
            # Closed 10d ago (inside 1M window): -$120 db, $0.70 fee -> +$380 realized in 1M
            {
                "exec_id": "w-close",
                "underlying": "CRDO",
                "expiry": "20261120",
                "strike": 40.0,
                "right": "P",
                "side": "BOT",
                "quantity": 2.0,
                "price": 0.60,
                "commission": 0.70,
                "open_close": "C",
                "executed_at": _ts(10),
            },
            # New trade opened 36h after close (> 24h roll_max_gap_hours) -> separate campaign!
            {
                "exec_id": "w-new",
                "underlying": "CRDO",
                "expiry": "20261218",
                "strike": 42.0,
                "right": "P",
                "side": "SLD",
                "quantity": 2.0,
                "price": 1.50,
                "commission": 0.0,
                "open_close": "O",
                "executed_at": _ts(10, hours_offset=36.0),
            },
        ]
    )

    rep_1m = build_ledger_report(execs, _empty_positions(), window="1M", as_of=AS_OF)
    assert rep_1m.window_start == _ts(30)
    assert len(rep_1m.campaigns) == 2  # No false roll stitching across 36h > 24h!
    assert all(c.roll_count == 0 for c in rep_1m.campaigns)

    closed_camp = next(c for c in rep_1m.campaigns if c.status == "CLOSED")
    # Only the 10d-ago close step is inside 1M!
    assert len(closed_camp.steps) == 1
    assert closed_camp.net_premium_ex_fee == pytest.approx(-120.0)
    assert closed_camp.realized_pnl_ex_fee == pytest.approx(380.0)
    assert closed_camp.fees == pytest.approx(0.70)

    # KPIs for 1M: -120 (close) + 300 (new open) = +180 net premium; +380 realized; 0.70 fees
    assert rep_1m.kpis.net_premium_ex_fee == pytest.approx(180.0)
    assert rep_1m.kpis.realized_pnl_ex_fee == pytest.approx(380.0)
    assert rep_1m.kpis.fees == pytest.approx(0.70)
    assert rep_1m.kpis.closed_count == 1
    assert rep_1m.kpis.open_count == 1

    # Compare against ALL window: +500 - 120 + 300 = +680 net premium, 2.00 fees
    rep_all = build_ledger_report(execs, _empty_positions(), window="ALL", as_of=AS_OF)
    assert rep_all.kpis.net_premium_ex_fee == pytest.approx(680.0)
    assert rep_all.kpis.realized_pnl_ex_fee == pytest.approx(380.0)
    assert rep_all.kpis.fees == pytest.approx(2.00)
    assert compute_window_start("YTD", AS_OF) == datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)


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


def test_group_by_strategy_ticker_executions_and_chart_points() -> None:
    execs = _exec_df(
        [
            {
                "exec_id": "g-1",
                "underlying": "NVDA",
                "expiry": "20261106",
                "strike": 130.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 3.00,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(12),
            },
            {
                "exec_id": "g-2",
                "underlying": "NVDA",
                "expiry": "20261106",
                "strike": 130.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 1.00,
                "commission": 0.65,
                "open_close": "C",
                "executed_at": _ts(9),
            },
            {
                "exec_id": "g-3",
                "underlying": "PLTR",
                "expiry": "20261106",
                "strike": 40.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 2.00,
                "commission": 0.65,
                "open_close": "O",
                "executed_at": _ts(8),
            },
            {
                "exec_id": "g-4",
                "underlying": "PLTR",
                "expiry": "20261106",
                "strike": 40.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 0.0,
                "proceeds": 0.0,
                "commission": 0.0,
                "open_close": "C",
                "event_code": "EXPIRED",
                "executed_at": _ts(6),
            },
        ]
    )

    by_strat = build_ledger_report(
        execs, _empty_positions(), window="1M", group_by="strategy", as_of=AS_OF
    )
    assert by_strat.available_tickers == ["NVDA", "PLTR"]
    strat_map = {b.key: b for b in by_strat.breakdowns}
    assert set(strat_map) == {"SHORT_PUT", "LONG_PUT"}
    assert strat_map["SHORT_PUT"].win_count == 1
    assert strat_map["SHORT_PUT"].loss_count == 0
    assert strat_map["SHORT_PUT"].realized_pnl_ex_fee == pytest.approx(200.0)
    assert strat_map["LONG_PUT"].win_count == 0
    assert strat_map["LONG_PUT"].loss_count == 1
    assert strat_map["LONG_PUT"].realized_pnl_ex_fee == pytest.approx(-200.0)

    by_ticker = build_ledger_report(
        execs, _empty_positions(), window="1M", group_by="ticker", as_of=AS_OF
    )
    tick_map = {b.key: b for b in by_ticker.breakdowns}
    assert set(tick_map) == {"NVDA", "PLTR"}
    assert tick_map["NVDA"].realized_pnl_ex_fee == pytest.approx(200.0)
    assert tick_map["PLTR"].realized_pnl_ex_fee == pytest.approx(-200.0)

    # Chart points accumulate to exact KPIs
    assert len(by_ticker.chart_points) == 4
    assert by_ticker.chart_points[-1].cumulative_realized_ex_fee == pytest.approx(0.0)
    assert by_ticker.chart_points[-1].cumulative_premium_ex_fee == pytest.approx(0.0)
    assert sum(p.fees for p in by_ticker.chart_points) == pytest.approx(1.95)

    # Single-ticker filter keeps `available_tickers` complete while filtering data
    nvda_execs = build_ledger_report(
        execs,
        _empty_positions(),
        window="1M",
        ticker="nvda",
        group_by="executions",
        as_of=AS_OF,
    )
    assert nvda_execs.ticker == "NVDA"
    assert nvda_execs.available_tickers == ["NVDA", "PLTR"]
    assert len(nvda_execs.executions) == 2
    assert nvda_execs.kpis.realized_pnl_ex_fee == pytest.approx(200.0)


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
        execs, pos, window="ALL", view="open_mtm", include_stock_gain=True, as_of=AS_OF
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
            # Stale FLEX_* rows (even with recent updated_at) must NOT resurrect closed contracts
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
                "updated_at": _ts(0),
            },
            {
                "conid": 4815747,
                "underlying": "NVDA",
                "asset_class": "STK",
                "position": 100.0,
                "avg_cost": 120.0,
                "mark_price": 135.0,
                "source": "FLEX_ACTIVITY_365",
                "updated_at": _ts(0),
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
        execs, pos, window="ALL", view="open_mtm", include_stock_gain=True, as_of=AS_OF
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
        execs, pos, window="ALL", view="open_mtm", include_stock_gain=True, as_of=AS_OF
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
        execs, pos, window="ALL", view="open_mtm", include_stock_gain=True, as_of=AS_OF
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


def test_compile_ledger_data_equivalence_and_as_of_fallback() -> None:
    execs = _exec_df(
        [
            {
                "exec_id": "comp-1",
                "underlying": "NVDA",
                "asset_class": "OPT",
                "expiry": "20261218",
                "strike": 140.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 5.0,
                "proceeds": 500.0,
                "commission": 1.0,
                "open_close": "O",
                "executed_at": _ts(1),
            },
            {
                "exec_id": "comp-2",
                "underlying": "AVGO",
                "asset_class": "OPT",
                "expiry": "20261218",
                "strike": 180.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 6.0,
                "proceeds": 600.0,
                "commission": 1.0,
                "open_close": "O",
                "executed_at": _ts(5),
            },
        ]
    )
    pos = _pos_df(
        [
            {
                "conid": 740001,
                "underlying": "NVDA",
                "asset_class": "OPT",
                "expiry": "20261218",
                "strike": 140.0,
                "right": "P",
                "position": -1.0,
                "avg_cost": 5.0,
                "mark_price": 4.0,
                "source": "FLEX_IMPORT",
                "updated_at": _ts(5),
            }
        ]
    )
    compiled = compile_ledger_data(execs, pos)
    assert isinstance(compiled, CompiledLedgerData)

    later = AS_OF + timedelta(days=2)
    views: tuple[Literal["realized", "open_mtm"], ...] = ("realized", "open_mtm")
    for ticker_arg in ("ALL", "NVDA"):
        for view_arg in views:
            uncompiled = build_ledger_report(
                execs,
                pos,
                window="ALL",
                ticker=ticker_arg,
                view=view_arg,
                as_of=later,
            )
            fast = build_ledger_report(
                execs,
                pos,
                window="ALL",
                ticker=ticker_arg,
                view=view_arg,
                as_of=later,
                compiled=compiled,
            )
            assert fast.model_dump() == uncompiled.model_dump()

    # Safely ignores compiled cache when caller requests historical as_of < max_exec_dt
    early_as_of = datetime.fromisoformat(_ts(2).replace("Z", "+00:00"))
    expected_early = build_ledger_report(execs, pos, window="ALL", as_of=early_as_of)
    actual_early = build_ledger_report(
        execs, pos, window="ALL", as_of=early_as_of, compiled=compiled
    )
    assert actual_early.model_dump() == expected_early.model_dump()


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

    # Older 78 DCA shares remain intact in open_mtm with original basis & $19 open fees
    rep_mtm = build_ledger_report(
        execs,
        pos,
        window="ALL",
        ticker="NVDA",
        view="open_mtm",
        include_stock_gain=True,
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
    assert len(rep.campaigns) == 1
    stk_row = rep.campaigns[0]
    assert stk_row.campaign_id == "AVGO-STK"
    assert stk_row.status == "OPEN"
    assert stk_row.contracts_open == pytest.approx(20.0)
    assert stk_row.current_summary == "AVGO 20 shs"
    assert stk_row.net_premium_ex_fee == pytest.approx(0.0)
    assert stk_row.stock_realized_pnl_ex_fee == pytest.approx(800.0)
    assert len(stk_row.steps) == 1
    assert stk_row.steps[0].asset_class == "STK"
    assert stk_row.steps[0].roll_label == "STOCK SOLD"
    assert stk_row.steps[0].contracts == pytest.approx(80.0)

    # Absent from newer GATEWAY_LIVE STK snapshot -> reconciled to CLOSED (0 shs)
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
    rep_all = build_ledger_report(
        execs, pos_flat, window="ALL", ticker="ALL", include_stock_gain=True, as_of=AS_OF
    )
    avgo_closed = next(c for c in rep_all.campaigns if c.campaign_id == "AVGO-STK")
    assert avgo_closed.status == "CLOSED"
    assert avgo_closed.contracts_open == pytest.approx(0.0)
    assert avgo_closed.current_summary == "Closed"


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

    rep_mtm = build_ledger_report(
        execs,
        pos,
        window="ALL",
        ticker="CRDO",
        view="open_mtm",
        include_stock_gain=True,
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
    amd_all = next(c for c in rep_all.campaigns if c.campaign_id == "AMD-STK")
    assert nvda_all.fees == pytest.approx(2.15)
    assert sum(s.fees for s in nvda_all.steps) == pytest.approx(nvda_all.fees)
    nvda_stk_all = next(s for s in nvda_all.steps if s.asset_class == "STK")
    assert nvda_stk_all.fees == pytest.approx(1.50)
    assert "fees $1.00 open + $0.50 close" in nvda_stk_all.summary

    assert amd_all.fees == pytest.approx(2.00)
    assert sum(s.fees for s in amd_all.steps) == pytest.approx(amd_all.fees)
    assert "fees $1.25 open + $0.75 close" in amd_all.steps[0].summary

    # 1W window excludes the 20d-old stock buys -> open fees excluded from BOTH campaign and step
    rep_1w = build_ledger_report(
        execs, _empty_positions(), window="1W", include_stock_gain=True, as_of=AS_OF
    )
    nvda_1w = next(c for c in rep_1w.campaigns if c.underlying == "NVDA")
    amd_1w = next(c for c in rep_1w.campaigns if c.campaign_id == "AMD-STK")
    assert nvda_1w.fees == pytest.approx(0.50)
    assert sum(s.fees for s in nvda_1w.steps) == pytest.approx(nvda_1w.fees)
    assert "open +" not in nvda_1w.steps[-1].summary

    assert amd_1w.fees == pytest.approx(0.75)
    assert sum(s.fees for s in amd_1w.steps) == pytest.approx(amd_1w.fees)
    assert "open +" not in amd_1w.steps[0].summary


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


def test_chart_points_and_pro_kpis_realized_and_open_mtm() -> None:
    """Chart series (fees, after-fee, drawdown) and Pro KPIs compute accurately."""
    # Day 1 (-12d): NVDA short put opens (+$300 credit, $1 fee) -> no realized pnl yet
    # Day 2 (-10d): NVDA closes for $100 (+$200 realized, $1 fee) -> cum_pnl=200, peak=200, dd=0
    # Day 3 (-7d): AMD short put opens (+$200, $1 fee) & closes for $500 (-$300 realized, $1 fee)
    #              -> cum_pnl=-100, peak=200, dd=-300
    # Day 4 (-3d): META short put opens (+$500, $2 fee) & closes for $100 (+$400 realized, $2 fee)
    #              -> cum_pnl=300, peak=300, dd=0
    # Plus two open short puts for open_mtm KPIs:
    # - TSLA 20261117 (dte=5, <=7d), credit $400, mark $1.20 -> pnl=+$280 (70.0% >= 50%)
    # - AAPL 20261127 (dte=15, >7d), credit $600, mark $4.20 -> pnl=+$180 (30.0% < 50%)
    execs = _exec_df(
        [
            {
                "exec_id": "nvda-o",
                "underlying": "NVDA",
                "expiry": "20261120",
                "strike": 120.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 3.00,
                "commission": 1.0,
                "open_close": "O",
                "executed_at": _ts(12),
            },
            {
                "exec_id": "nvda-c",
                "underlying": "NVDA",
                "expiry": "20261120",
                "strike": 120.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 1.00,
                "commission": 1.0,
                "open_close": "C",
                "executed_at": _ts(10),
            },
            {
                "exec_id": "amd-o",
                "underlying": "AMD",
                "expiry": "20261120",
                "strike": 140.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 2.00,
                "commission": 1.0,
                "open_close": "O",
                "executed_at": _ts(7),
            },
            {
                "exec_id": "amd-c",
                "underlying": "AMD",
                "expiry": "20261120",
                "strike": 140.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 5.00,
                "commission": 1.0,
                "open_close": "C",
                "executed_at": _ts(7, hours_offset=2),
            },
            {
                "exec_id": "meta-o",
                "underlying": "META",
                "expiry": "20261120",
                "strike": 550.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 5.00,
                "commission": 2.0,
                "open_close": "O",
                "executed_at": _ts(3),
            },
            {
                "exec_id": "meta-c",
                "underlying": "META",
                "expiry": "20261120",
                "strike": 550.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 1.00,
                "commission": 2.0,
                "open_close": "C",
                "executed_at": _ts(3, hours_offset=2),
            },
            {
                "exec_id": "tsla-o",
                "underlying": "TSLA",
                "expiry": "20261117",
                "strike": 250.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 4.00,
                "commission": 1.0,
                "open_close": "O",
                "executed_at": _ts(2),
                "conid": 7001,
            },
            {
                "exec_id": "aapl-o",
                "underlying": "AAPL",
                "expiry": "20261127",
                "strike": 220.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 6.00,
                "commission": 1.0,
                "open_close": "O",
                "executed_at": _ts(1),
                "conid": 7002,
            },
        ]
    )

    rep_realized = build_ledger_report(execs, _empty_positions(), window="ALL", as_of=AS_OF)
    pts = rep_realized.chart_points
    assert len(pts) == 6
    # Day 1 (-12d = 2026-10-31): +300 prem, 0 pnl, 1 fee
    assert pts[0].period_premium_ex_fee == pytest.approx(300.0)
    assert pts[0].cumulative_fees == pytest.approx(1.0)
    assert pts[0].cumulative_after_fee == pytest.approx(-1.0)
    assert pts[0].drawdown_ex_fee == pytest.approx(0.0)
    # Day 2 (-10d = 2026-11-02): -100 prem, +200 pnl, 1 fee -> cum_pnl=200, cum_fees=2
    assert pts[1].period_premium_ex_fee == pytest.approx(-100.0)
    assert pts[1].cumulative_fees == pytest.approx(2.0)
    assert pts[1].cumulative_after_fee == pytest.approx(198.0)
    assert pts[1].drawdown_ex_fee == pytest.approx(0.0)
    # Day 3 (-7d = 2026-11-05): -300 prem, -300 pnl, 2 fee -> cum_pnl=-100, cum_fees=4, dd=-300
    assert pts[2].period_premium_ex_fee == pytest.approx(-300.0)
    assert pts[2].cumulative_fees == pytest.approx(4.0)
    assert pts[2].cumulative_after_fee == pytest.approx(-104.0)
    assert pts[2].drawdown_ex_fee == pytest.approx(-300.0)
    # Day 4 (-3d = 2026-11-09): +400 prem, +400 pnl, 4 fee -> cum_pnl=300, cum_fees=8, dd=0
    assert pts[3].period_premium_ex_fee == pytest.approx(400.0)
    assert pts[3].cumulative_fees == pytest.approx(8.0)
    assert pts[3].cumulative_after_fee == pytest.approx(292.0)
    assert pts[3].drawdown_ex_fee == pytest.approx(0.0)

    k_real = rep_realized.kpis
    # Closed campaigns: +200, -300, +400 -> gross_wins=600, gross_losses=-300
    assert k_real.profit_factor == pytest.approx(2.0)
    assert k_real.avg_win_ex_fee == pytest.approx(300.0)
    assert k_real.avg_loss_ex_fee == pytest.approx(-300.0)
    assert k_real.expectancy_ex_fee == pytest.approx(100.0)
    assert k_real.max_drawdown_ex_fee == pytest.approx(-300.0)
    assert k_real.best_campaign_pnl == pytest.approx(400.0)
    assert k_real.worst_campaign_pnl == pytest.approx(-300.0)
    # Total fees across 5 campaigns in window: 2 + 2 + 4 + 1 + 1 = 10 -> 10 / 600 * 100 = 1.7%
    assert k_real.fee_drag_pct == pytest.approx(1.7)
    assert k_real.expiring_soon_count == 0
    assert k_real.next_expiry is None
    assert k_real.next_expiry_dte is None
    assert k_real.avg_credit_captured_pct is None
    assert k_real.tp50_ready_count == 0

    rep_mtm = build_ledger_report(
        execs,
        _empty_positions(),
        window="ALL",
        view="open_mtm",
        live_marks={7001: 1.20, 7002: 4.20},
        as_of=AS_OF,
    )
    k_mtm = rep_mtm.kpis
    assert k_mtm.expiring_soon_count == 1
    assert k_mtm.next_expiry == "20261117"
    assert k_mtm.next_expiry_dte == 5
    # Short credit sum = 400 + 600 = 1000, MTM sum = 280 + 180 = 460 -> 46.0%
    assert k_mtm.avg_credit_captured_pct == pytest.approx(46.0)
    assert k_mtm.tp50_ready_count == 1


def test_pro_kpis_zero_loss_and_no_win_fee_drag_edge_cases() -> None:
    """Zero-loss yields profit_factor=None; zero-win loss uses abs(total_pnl) for fee_drag."""
    win_only = _exec_df(
        [
            {
                "exec_id": "w-o",
                "underlying": "NVDA",
                "expiry": "20261120",
                "strike": 120.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 2.00,
                "commission": 1.0,
                "open_close": "O",
                "executed_at": _ts(5),
            },
            {
                "exec_id": "w-c",
                "underlying": "NVDA",
                "expiry": "20261120",
                "strike": 120.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 1.00,
                "commission": 1.0,
                "open_close": "C",
                "executed_at": _ts(2),
            },
        ]
    )
    rep_win = build_ledger_report(win_only, _empty_positions(), window="ALL", as_of=AS_OF)
    assert rep_win.kpis.profit_factor is None
    assert rep_win.kpis.avg_win_ex_fee == pytest.approx(100.0)
    assert rep_win.kpis.avg_loss_ex_fee is None
    assert rep_win.kpis.expectancy_ex_fee == pytest.approx(100.0)
    assert rep_win.kpis.fee_drag_pct == pytest.approx(2.0)

    loss_only = _exec_df(
        [
            {
                "exec_id": "l-o",
                "underlying": "AMD",
                "expiry": "20261120",
                "strike": 140.0,
                "right": "P",
                "side": "SLD",
                "quantity": 1.0,
                "price": 1.00,
                "commission": 1.0,
                "open_close": "O",
                "executed_at": _ts(5),
            },
            {
                "exec_id": "l-c",
                "underlying": "AMD",
                "expiry": "20261120",
                "strike": 140.0,
                "right": "P",
                "side": "BOT",
                "quantity": 1.0,
                "price": 3.00,
                "commission": 1.0,
                "open_close": "C",
                "executed_at": _ts(2),
            },
        ]
    )
    rep_loss = build_ledger_report(loss_only, _empty_positions(), window="ALL", as_of=AS_OF)
    assert rep_loss.kpis.profit_factor == pytest.approx(0.0)
    assert rep_loss.kpis.avg_win_ex_fee is None
    assert rep_loss.kpis.avg_loss_ex_fee == pytest.approx(-200.0)
    assert rep_loss.kpis.expectancy_ex_fee == pytest.approx(-200.0)
    assert rep_loss.kpis.max_drawdown_ex_fee == pytest.approx(-200.0)
    assert rep_loss.kpis.fee_drag_pct == pytest.approx(1.0)
