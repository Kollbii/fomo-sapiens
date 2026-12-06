"""Unit tests for Trade Ledger KPIs, windowing, breakdowns, and compiled equivalence."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

import pytest

from src.analytics.ledger import (
    CompiledLedgerData,
    LedgerAnalyticsReport,
    build_ledger_report,
    compile_ledger_data,
    compute_window_start,
)
from tests.unit._ledger_test_helpers import (
    AS_OF,
    _empty_execs,
    _empty_positions,
    _exec_df,
    _pos_df,
    _ts,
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
