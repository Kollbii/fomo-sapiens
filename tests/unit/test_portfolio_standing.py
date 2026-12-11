"""Unit tests for pure portfolio standing & account health analytics."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

import numpy as np
import numpy.typing as npt
import pytest

from src.analytics.bsm_fallback import DAYS_PER_YEAR, DEFAULT_RISK_FREE_RATE, bsm_greeks, bsm_price
from src.analytics.ledger.models import LedgerOpenPositionView, LedgerStrategyType, MarkSource
from src.analytics.portfolio import (
    CachedChainContext,
    CachedChainContractQuote,
    CachedChainInput,
    build_portfolio_standing,
)
from src.storage.ledger_schema import AccountSummarySnapshot

_AS_OF = datetime(2026, 12, 10, 18, 30, 0, tzinfo=UTC)


def _make_account(
    *,
    net_liquidation: float | None = 100_000.0,
    total_cash_value: float | None = 35_000.0,
    init_margin_req: float | None = 20_000.0,
    maint_margin_req: float | None = 15_000.0,
    excess_liquidity: float | None = 40_000.0,
    cushion: float | None = 0.40,
    daily_pnl: float | None = None,
) -> AccountSummarySnapshot:
    return AccountSummarySnapshot(
        source="GATEWAY_LIVE",
        currency="USD",
        account_type="MARGIN",
        account_count=1,
        net_liquidation=net_liquidation,
        total_cash_value=total_cash_value,
        init_margin_req=init_margin_req,
        maint_margin_req=maint_margin_req,
        excess_liquidity=excess_liquidity,
        cushion=cushion,
        daily_pnl=daily_pnl,
        updated_at="2026-12-10T18:30:00Z",
    )


def _make_stk(
    underlying: str = "XYZ",
    *,
    conid: int | None = None,
    quantity: float = 100.0,
    avg_cost: float = 130.0,
    mark_price: float | None = 145.0,
    mark_source: MarkSource = "LIVE_GATEWAY",
    strategy_type: LedgerStrategyType = "STOCK_LOT",
) -> LedgerOpenPositionView:
    cost_basis = quantity * avg_cost
    mv = (quantity * mark_price) if mark_price is not None else None
    pnl = (mv - cost_basis) if mv is not None else None
    return LedgerOpenPositionView(
        position_key=f"STK:{underlying}:{mark_source}",
        conid=conid,
        underlying=underlying,
        asset_class="STK",
        strategy_type=strategy_type,
        symbol=underlying,
        quantity=quantity,
        avg_cost_price=avg_cost,
        mark_price=mark_price,
        mark_source=mark_source,
        cost_basis_ex_fee=cost_basis,
        market_value=mv,
        unrealized_pnl_ex_fee=pnl,
        fees=1.0,
    )


def _make_opt(
    underlying: str = "XYZ",
    *,
    conid: int | None = None,
    expiry: str = "20261224",
    strike: float = 140.0,
    right: Literal["C", "P"] = "C",
    quantity: float = -1.0,
    avg_cost: float = 4.0,
    mark_price: float | None = 7.20,
    mark_source: MarkSource = "LIVE_GATEWAY",
    strategy_type: LedgerStrategyType = "NAKED_CALL",
    dte: int | None = 14,
    multiplier: int = 100,
) -> LedgerOpenPositionView:
    cost_basis = quantity * avg_cost * multiplier
    mv = (quantity * mark_price * multiplier) if mark_price is not None else None
    pnl = (mv - cost_basis) if mv is not None else None
    return LedgerOpenPositionView(
        position_key=f"OPT:{underlying}:{expiry}:{strike:g}:{right}",
        conid=conid,
        underlying=underlying,
        asset_class="OPT",
        strategy_type=strategy_type,
        symbol=f"{underlying} {expiry} {strike:g}{right}",
        expiry=expiry,
        strike=strike,
        right=right,
        quantity=quantity,
        avg_cost_price=avg_cost,
        mark_price=mark_price,
        mark_source=mark_source,
        cost_basis_ex_fee=cost_basis,
        market_value=mv,
        unrealized_pnl_ex_fee=pnl,
        fees=1.05,
        dte=dte,
    )


def test_empty_portfolio_and_no_account_summary() -> None:
    report = build_portfolio_standing([], account=None, cached_chains=None, as_of=_AS_OF)

    assert report.as_of_utc == "2026-12-10T18:30:00Z"
    assert report.account is None
    assert report.position_count == 0
    assert report.underlying_count == 0
    assert report.groups == []
    assert report.warnings == []

    h = report.health
    assert h.cushion_tier == "UNKNOWN"
    assert h.cushion_pct is None
    assert h.margin_utilization_pct is None
    assert h.init_margin_pct is None
    assert h.cash_pct_of_nav is None
    assert h.total_stock_mv == 0.0
    assert h.total_option_mv == 0.0
    assert h.total_unrealized_pnl is None
    assert h.portfolio_net_delta_dollars is None
    assert h.portfolio_net_theta_daily is None
    assert h.itm_short_count == 0
    assert h.near_dte_count == 0
    assert h.top_concentration_ticker is None
    assert h.top_concentration_pct is None


def test_covered_call_grouping_moneyness_intrinsic_extrinsic_and_tags() -> None:
    stk = _make_stk("XYZ", quantity=100.0, avg_cost=130.0, mark_price=145.0)
    short_call = _make_opt(
        "XYZ",
        expiry="20261224",
        strike=140.0,
        right="C",
        quantity=-1.0,
        avg_cost=4.0,
        mark_price=7.20,
        strategy_type="NAKED_CALL",
        dte=14,
    )
    account = _make_account(net_liquidation=50_000.0, cushion=0.38)

    report = build_portfolio_standing([stk, short_call], account=account, as_of=_AS_OF)

    assert report.position_count == 2
    assert report.underlying_count == 1
    grp = report.groups[0]
    assert grp.underlying == "XYZ"
    assert grp.spot_price == pytest.approx(145.0)
    assert grp.spot_source == "OPEN_STK"
    assert grp.spot_as_of == "2026-12-10T18:30:00Z"
    assert grp.stock_shares == pytest.approx(100.0)
    assert grp.stock_avg_cost == pytest.approx(130.0)
    assert grp.stock_market_value == pytest.approx(14_500.0)
    assert grp.stock_unrealized_pnl == pytest.approx(1_500.0)
    assert grp.short_calls == pytest.approx(1.0)
    assert grp.option_contracts_net == pytest.approx(-1.0)
    assert grp.option_market_value == pytest.approx(-720.0)
    assert grp.option_unrealized_pnl == pytest.approx(-320.0)
    assert grp.total_market_value == pytest.approx(13_780.0)
    assert grp.total_unrealized_pnl == pytest.approx(1_180.0)
    assert grp.net_liq_pct == pytest.approx((13_780.0 / 50_000.0) * 100.0)
    assert "COVERED_CALL" in grp.strategy_tags
    assert "NAKED_CALL" not in grp.strategy_tags
    assert grp.has_itm_short_option is True
    assert grp.has_near_dte_option is True
    assert grp.nearest_dte == 14

    stk_leg, opt_leg = grp.legs
    assert stk_leg.delta == pytest.approx(1.0)
    assert stk_leg.position_delta_shares == pytest.approx(100.0)

    # Call ITM check: spot=145, strike=140 -> +3.448% ITM, intrinsic=5.0, extrinsic=2.20
    assert opt_leg.moneyness == "ITM"
    assert opt_leg.itm_otm_pct == pytest.approx(((145.0 - 140.0) / 145.0) * 100.0)
    assert opt_leg.itm_otm_pct is not None and opt_leg.itm_otm_pct > 0.0
    assert opt_leg.intrinsic_value == pytest.approx(5.0)
    assert opt_leg.extrinsic_value == pytest.approx(2.20)
    assert opt_leg.extrinsic_total == pytest.approx(220.0)
    assert opt_leg.greeks_source == "BSM_LOCAL"
    assert opt_leg.iv is not None and opt_leg.iv > 0.0
    assert opt_leg.delta is not None and 0.5 < opt_leg.delta < 1.0
    assert opt_leg.position_delta_shares == pytest.approx(-100.0 * opt_leg.delta)
    assert opt_leg.theta is not None and opt_leg.theta < 0.0
    assert opt_leg.position_theta_daily is not None
    assert opt_leg.position_theta_daily == pytest.approx(-100.0 * opt_leg.theta)
    assert opt_leg.position_theta_daily > 0.0  # short option earns positive daily theta

    assert opt_leg.position_delta_shares is not None
    assert grp.net_delta_shares == pytest.approx(100.0 + opt_leg.position_delta_shares)
    assert grp.net_theta_daily == pytest.approx(opt_leg.position_theta_daily)


def test_spot_priority_prefers_live_gateway_stk_and_falls_back_to_cached_chain() -> None:
    flex_stk = _make_stk("AAA", mark_price=99.0, mark_source="FLEX_MARK")
    live_stk = _make_stk("AAA", mark_price=101.5, mark_source="LIVE_GATEWAY")
    opt_bbb = _make_opt("BBB", expiry="20270115", strike=200.0, right="P", quantity=-1.0, dte=36)

    cached_bbb = CachedChainInput(
        context=CachedChainContext(
            underlying="BBB",
            spot_price=210.0,
            snapshot_ts_utc="2026-12-10T17:00:00Z",
            market_date="2026-12-10",
            expiry_count=3,
        ),
        contracts={},
    )

    report = build_portfolio_standing(
        [flex_stk, live_stk, opt_bbb],
        cached_chains={"BBB": cached_bbb},
        as_of=_AS_OF,
    )
    by_ticker = {g.underlying: g for g in report.groups}
    assert by_ticker["AAA"].spot_price == pytest.approx(101.5)
    assert by_ticker["AAA"].spot_source == "OPEN_STK"
    assert by_ticker["BBB"].spot_price == pytest.approx(210.0)
    assert by_ticker["BBB"].spot_source == "CACHED_CHAIN"
    assert by_ticker["BBB"].spot_as_of == "2026-12-10T17:00:00Z"
    assert by_ticker["BBB"].has_cached_chain is True


def test_greeks_cached_chain_vs_bsm_vs_deep_itm_intrinsic_and_dte_zero() -> None:
    spot = 150.0
    dte = 30
    t_years: npt.NDArray[np.float64] = np.array([dte / DAYS_PER_YEAR], dtype=np.float64)
    true_iv: npt.NDArray[np.float64] = np.array([0.32], dtype=np.float64)
    strike_bsm: npt.NDArray[np.float64] = np.array([155.0], dtype=np.float64)
    spot_arr: npt.NDArray[np.float64] = np.array([spot], dtype=np.float64)
    is_call_true: npt.NDArray[np.bool_] = np.array([True], dtype=np.bool_)
    bsm_mark = float(
        bsm_price(spot_arr, strike_bsm, t_years, DEFAULT_RISK_FREE_RATE, true_iv, is_call_true)[0]
    )
    exp_d, exp_g, exp_th, exp_v = bsm_greeks(
        spot_arr, strike_bsm, t_years, DEFAULT_RISK_FREE_RATE, true_iv, is_call_true
    )

    # 1. Cached chain quote (strike precision normalized + ISO expiry cross-format)
    opt_cached = _make_opt(
        "NVDA",
        expiry="20270115",
        strike=150.0000004,
        right="C",
        quantity=2.0,
        mark_price=8.0,
        dte=36,
    )
    # 2. BSM fallback leg
    opt_bsm = _make_opt(
        "NVDA",
        expiry="20270109",
        strike=155.0,
        right="C",
        quantity=1.0,
        mark_price=bsm_mark,
        dte=dte,
    )
    # 3. Deep ITM Put with mark <= intrinsic (intrinsic = 200 - 150 = 50, mark = 49.50)
    opt_deep_itm = _make_opt(
        "NVDA",
        expiry="20270109",
        strike=200.0,
        right="P",
        quantity=-1.0,
        mark_price=49.50,
        dte=30,
    )
    # 4. DTE=0 OTM Call with positive extrinsic
    opt_dte0 = _make_opt(
        "NVDA",
        expiry="20261210",
        strike=152.0,
        right="C",
        quantity=-1.0,
        mark_price=0.35,
        dte=0,
    )

    cached_nvda = CachedChainInput(
        context=CachedChainContext(
            underlying="NVDA",
            spot_price=spot,
            snapshot_ts_utc="2026-12-10T18:00:00Z",
        ),
        contracts={
            ("2027-01-15", 150.0000004, "C"): CachedChainContractQuote(
                expiry="2027-01-15",
                strike=150.0,
                right="C",
                mark=8.0,
                iv=0.45,
                delta=0.54,
                gamma=0.025,
                theta=-0.12,
                vega=0.18,
            )
        },
    )

    report = build_portfolio_standing(
        [opt_cached, opt_bsm, opt_deep_itm, opt_dte0],
        cached_chains={"NVDA": cached_nvda},
        as_of=_AS_OF,
    )

    legs = {leg.position_key: leg for leg in report.groups[0].legs}

    leg_cached = legs[opt_cached.position_key]
    assert leg_cached.greeks_source == "CACHED_CHAIN"
    assert leg_cached.iv == pytest.approx(0.45)
    assert leg_cached.delta == pytest.approx(0.54)
    assert leg_cached.position_delta_shares == pytest.approx(2.0 * 100 * 0.54)
    assert leg_cached.position_theta_daily == pytest.approx(2.0 * 100 * -0.12)

    leg_bsm = legs[opt_bsm.position_key]
    assert leg_bsm.greeks_source == "BSM_LOCAL"
    assert leg_bsm.iv == pytest.approx(0.32, abs=1e-4)
    assert leg_bsm.delta == pytest.approx(float(exp_d[0]), abs=1e-4)
    assert leg_bsm.gamma == pytest.approx(float(exp_g[0]), abs=1e-4)
    assert leg_bsm.theta == pytest.approx(float(exp_th[0]), abs=1e-4)
    assert leg_bsm.vega == pytest.approx(float(exp_v[0]), abs=1e-4)

    leg_deep = legs[opt_deep_itm.position_key]
    assert leg_deep.greeks_source == "BSM_LOCAL"
    assert leg_deep.iv is None
    assert leg_deep.delta == pytest.approx(-1.0)
    assert leg_deep.gamma == pytest.approx(0.0)
    assert leg_deep.theta == pytest.approx(0.0)
    assert leg_deep.vega == pytest.approx(0.0)
    assert leg_deep.position_delta_shares == pytest.approx(100.0)  # -1 * 100 * (-1.0)

    leg_dte0 = legs[opt_dte0.position_key]
    assert leg_dte0.greeks_source == "BSM_LOCAL"
    assert leg_dte0.delta is not None and 0.0 < leg_dte0.delta < 0.5


def test_null_mark_and_null_spot_propagate_without_fabricating_values() -> None:
    unmarked_opt = _make_opt(
        "ORCL",
        strike=180.0,
        right="P",
        quantity=-1.0,
        avg_cost=3.0,
        mark_price=None,
        mark_source="NONE",
        dte=21,
    )
    report = build_portfolio_standing([unmarked_opt], account=_make_account(), as_of=_AS_OF)

    grp = report.groups[0]
    assert grp.spot_price is None
    assert grp.spot_source == "NONE"
    assert grp.option_market_value is None
    assert grp.option_unrealized_pnl is None
    assert grp.total_market_value is None
    assert grp.total_unrealized_pnl is None
    assert grp.net_liq_pct is None

    leg = grp.legs[0]
    assert leg.mark_price is None
    assert leg.market_value is None
    assert leg.unrealized_pnl_ex_fee is None
    assert leg.moneyness is None
    assert leg.greeks_source == "NONE"
    assert report.health.total_unrealized_pnl is None
    assert any("spot price is unavailable" in w.lower() for w in report.warnings)
    assert any("market price" in w.lower() for w in report.warnings)


@pytest.mark.parametrize(
    ("cushion", "excess_liq", "net_liq", "expected_tier", "expected_pct"),
    [
        (0.35, 35_000.0, 100_000.0, "HEALTHY", 35.0),
        (0.30, 30_000.0, 100_000.0, "HEALTHY", 30.0),
        (0.22, 22_000.0, 100_000.0, "WATCH", 22.0),
        (0.15, 15_000.0, 100_000.0, "WATCH", 15.0),
        (0.10, 10_000.0, 100_000.0, "CRITICAL", 10.0),
        (0.0, 0.0, 100_000.0, "CRITICAL", 0.0),
        (None, 25_000.0, 100_000.0, "WATCH", 25.0),
        (None, None, 100_000.0, "UNKNOWN", None),
        (None, 25_000.0, None, "UNKNOWN", None),
    ],
)
def test_cushion_tiers_and_fallback_calculation(
    cushion: float | None,
    excess_liq: float | None,
    net_liq: float | None,
    expected_tier: str,
    expected_pct: float | None,
) -> None:
    account = _make_account(
        net_liquidation=net_liq,
        excess_liquidity=excess_liq,
        cushion=cushion,
    )
    report = build_portfolio_standing([], account=account, as_of=_AS_OF)

    assert report.health.cushion_tier == expected_tier
    if expected_pct is None:
        assert report.health.cushion_pct is None
    else:
        assert report.health.cushion_pct == pytest.approx(expected_pct)


def test_risk_radar_concentration_sorting_and_clean_warnings() -> None:
    # Group 1: NVDA big position (30,000 MV -> 30% of 100k NAV), ITM short call + near DTE
    nvda_stk = _make_stk("NVDA", quantity=200.0, avg_cost=120.0, mark_price=150.0)
    nvda_short_itm = _make_opt(
        "NVDA",
        expiry="20261218",
        strike=140.0,
        right="C",
        quantity=-1.0,
        mark_price=11.0,
        dte=8,
    )
    # Group 2: AAPL smaller position (10,000 MV -> 10% of 100k NAV), OTM put near DTE=10
    aapl_stk = _make_stk("AAPL", quantity=50.0, avg_cost=190.0, mark_price=200.0)
    aapl_short_put = _make_opt(
        "AAPL",
        expiry="20261220",
        strike=180.0,
        right="P",
        quantity=-1.0,
        mark_price=0.80,
        strategy_type="SHORT_PUT",
        dte=10,
    )

    account = _make_account(
        net_liquidation=100_000.0,
        total_cash_value=20_000.0,
        init_margin_req=40_000.0,
        maint_margin_req=32_000.0,
        cushion=0.12,  # CRITICAL
    )

    report = build_portfolio_standing(
        [aapl_stk, aapl_short_put, nvda_stk, nvda_short_itm],
        account=account,
        as_of=_AS_OF,
    )

    assert [g.underlying for g in report.groups] == ["NVDA", "AAPL"]
    h = report.health
    assert h.cushion_tier == "CRITICAL"
    assert h.margin_utilization_pct == pytest.approx(32.0)
    assert h.init_margin_pct == pytest.approx(40.0)
    assert h.cash_pct_of_nav == pytest.approx(20.0)
    assert h.itm_short_count == 1
    assert h.near_dte_count == 2
    assert h.top_concentration_ticker == "NVDA"
    assert h.top_concentration_pct == pytest.approx((28_900.0 / 100_000.0) * 100.0)
    assert h.portfolio_net_delta_dollars is not None
    assert h.portfolio_net_theta_daily is not None

    joined = " | ".join(report.warnings)
    assert "critical" in joined.lower()
    assert "in the money" in joined.lower()
    assert "14 days" in joined.lower()
    assert "NVDA" in joined
    # Ensure no raw internal enum jargon leaked into human-readable warnings
    for jargon in ("BSM_LOCAL", "CACHED_CHAIN", "LIVE_GATEWAY", "FLEX_MARK", "CRITICAL"):
        assert jargon not in joined


def test_daily_move_daily_pnl_and_account_source_precedence() -> None:
    nvda_stk = _make_stk("NVDA", conid=4815, quantity=100.0, avg_cost=120.0, mark_price=150.0)
    nvda_short_call = _make_opt(
        "NVDA",
        conid=700001,
        expiry="20261218",
        strike=145.0,
        right="C",
        quantity=-1.0,
        avg_cost=6.0,
        mark_price=4.0,
        strategy_type="COVERED_CALL",
        dte=35,
    )
    avgo_long_put = _make_opt(
        "AVGO",
        conid=700002,
        expiry="20261218",
        strike=180.0,
        right="P",
        quantity=2.0,
        avg_cost=3.0,
        mark_price=3.6,
        strategy_type="LONG_PUT",
        dte=35,
    )
    avgo_chain = CachedChainInput(
        context=CachedChainContext(
            underlying="AVGO",
            spot_price=185.0,
            prior_close=186.0,
            snapshot_ts_utc="2026-11-12T15:30:00Z",
        ),
        contracts={
            ("2026-12-18", 180.0, "P"): CachedChainContractQuote(
                expiry="2026-12-18",
                strike=180.0,
                right="P",
                mark=3.6,
                close=3.0,
            )
        },
    )

    # 1. Open-position fallback daily P&L when account.daily_pnl is None
    acct_no_day = _make_account(net_liquidation=100_000.0)
    report_open = build_portfolio_standing(
        [nvda_stk, nvda_short_call, avgo_long_put],
        account=acct_no_day,
        cached_chains={"AVGO": avgo_chain},
        prior_closes={4815: 145.0, 700001: 5.0},
        spot_closes={"NVDA": 145.0},
        as_of=_AS_OF,
    )
    groups = {g.underlying: g for g in report_open.groups}
    nvda = groups["NVDA"]
    assert nvda.spot_prior_close == pytest.approx(145.0)
    assert nvda.spot_change == pytest.approx(5.0)
    assert nvda.spot_change_pct == pytest.approx((5.0 / 145.0) * 100.0)
    # Stock: +100 * (150 - 145) = +500; Short call: -1 * (4 - 5) * 100 = +100 -> Total +600
    assert nvda.total_daily_pnl == pytest.approx(600.0)
    # Prior MV abs = 100*145 + 1*5*100 = 15,000 -> +4.0%
    assert nvda.total_daily_pnl_pct == pytest.approx((600.0 / 15_000.0) * 100.0)
    # Unrl: STK (+3000 on 12000) + Short Call (+200 on 600) = +3200 / 12600 = 25.3968%
    assert nvda.total_unrealized_pnl_pct == pytest.approx((3_200.0 / 12_600.0) * 100.0)

    nvda_opt_leg = next(leg for leg in nvda.legs if leg.asset_class == "OPT")
    assert nvda_opt_leg.daily_change == pytest.approx(-1.0)
    assert nvda_opt_leg.daily_change_pct == pytest.approx(-20.0)
    assert nvda_opt_leg.daily_pnl == pytest.approx(100.0)
    assert nvda_opt_leg.daily_pnl_pct == pytest.approx(20.0)

    avgo = groups["AVGO"]
    # Cached option close=3.0 -> +2 * (3.6 - 3.0) * 100 = +120 (+20%)
    assert avgo.total_daily_pnl == pytest.approx(120.0)
    assert avgo.total_daily_pnl_pct == pytest.approx(20.0)

    assert report_open.health.daily_pnl_source == "OPEN_POSITIONS"
    assert report_open.health.total_daily_pnl == pytest.approx(720.0)
    # Prior-day NAV = 100,000 - 720 = 99,280
    assert report_open.health.total_daily_pnl_pct == pytest.approx((720.0 / 99_280.0) * 100.0)

    # 2. IBKR reqPnL takes precedence over open-position sum when present
    acct_with_day = _make_account(net_liquidation=100_000.0, daily_pnl=850.0)
    report_ibkr = build_portfolio_standing(
        [nvda_stk, nvda_short_call, avgo_long_put],
        account=acct_with_day,
        cached_chains={"AVGO": avgo_chain},
        prior_closes={4815: 145.0, 700001: 5.0},
        spot_closes={"NVDA": 145.0},
        as_of=_AS_OF,
    )
    assert report_ibkr.health.daily_pnl_source == "IBKR_PNL"
    assert report_ibkr.health.total_daily_pnl == pytest.approx(850.0)
    assert report_ibkr.health.total_daily_pnl_pct == pytest.approx((850.0 / 99_150.0) * 100.0)

    # 3. No prior close & no account daily_pnl -> daily_pnl_source == "NONE"
    report_none = build_portfolio_standing([nvda_stk], account=acct_no_day, as_of=_AS_OF)
    assert report_none.health.daily_pnl_source == "NONE"
    assert report_none.health.total_daily_pnl is None
    assert report_none.health.total_daily_pnl_pct is None
