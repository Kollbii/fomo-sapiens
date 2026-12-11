"""Pure portfolio standing, Greeks enrichment, and account health analytics."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Literal, TypeGuard

import numpy as np
import numpy.typing as npt

from src.analytics.bsm_fallback import (
    DAYS_PER_YEAR,
    DEFAULT_RISK_FREE_RATE,
    INTRINSIC_TOLERANCE,
    IV_LOWER_BOUND,
    MIN_DTE_YEARS_NUMERATOR,
    bsm_greeks,
    bsm_price,
    solve_implied_volatility,
)
from src.analytics.ledger.models import LedgerOpenPositionView, MarkSource
from src.analytics.portfolio.models import (
    AccountHealthMetrics,
    CachedChainContractQuote,
    CachedChainInput,
    CushionTier,
    DailyPnlSource,
    GreeksSourceKind,
    MoneynessKind,
    PortfolioLegView,
    PortfolioStandingReport,
    PortfolioUnderlyingGroup,
    SpotSourceKind,
)
from src.core.time_utils import utc_now_iso
from src.storage.ledger_schema import AccountSummarySnapshot

_EPS: float = 1e-9
_NEAR_DTE_THRESHOLD: int = 14
_ATM_BAND_PCT: float = 0.5
_CONCENTRATION_WARN_PCT: float = 25.0
_CUSHION_HEALTHY_PCT: float = 30.0
_CUSHION_WATCH_PCT: float = 15.0

_MARK_PRIORITY: dict[MarkSource, int] = {
    "LIVE_GATEWAY": 2,
    "FLEX_MARK": 1,
    "NONE": 0,
}


def _is_finite_pos(value: float | None) -> TypeGuard[float]:
    return value is not None and math.isfinite(value) and value > 0.0


def _finite_or_none(value: float | None) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return float(value)


def _infer_multiplier(pos: LedgerOpenPositionView) -> int:
    if pos.asset_class == "STK":
        return 1
    if pos.avg_cost_price > _EPS and abs(pos.quantity) > _EPS:
        ratio = abs(pos.cost_basis_ex_fee) / (abs(pos.quantity) * pos.avg_cost_price)
        rounded = round(ratio)
        if rounded > 0 and abs(ratio - rounded) <= 0.05:
            return int(rounded)
    return 100


def _resolve_underlying_spot(
    positions: Sequence[LedgerOpenPositionView],
    cached: CachedChainInput | None,
    as_of_utc: str,
) -> tuple[float | None, SpotSourceKind, str | None]:
    best_stk: LedgerOpenPositionView | None = None
    best_rank = (-1, -1.0)
    for pos in positions:
        if pos.asset_class != "STK" or not _is_finite_pos(pos.mark_price):
            continue
        rank = (_MARK_PRIORITY.get(pos.mark_source, 0), abs(pos.quantity))
        if rank > best_rank:
            best_rank = rank
            best_stk = pos

    if best_stk is not None and best_stk.mark_price is not None:
        return float(best_stk.mark_price), "OPEN_STK", as_of_utc

    if cached is not None and _is_finite_pos(cached.context.spot_price):
        return (
            float(cached.context.spot_price),
            "CACHED_CHAIN",
            cached.context.snapshot_ts_utc,
        )

    return None, "NONE", None


def _alt_expiry_format(expiry: str) -> str | None:
    text = expiry.strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        compact = text.replace("-", "")
        return compact if compact.isdigit() else None
    return None


def _lookup_cached_quote(
    cached: CachedChainInput | None,
    expiry: str | None,
    strike: float | None,
    right: Literal["C", "P"] | None,
) -> CachedChainContractQuote | None:
    if cached is None or expiry is None or strike is None or right is None:
        return None
    rounded_strike = round(float(strike), 6)
    exp_clean = expiry.strip()
    quote = cached.contracts.get((exp_clean, rounded_strike, right))
    if quote is not None:
        return quote
    alt = _alt_expiry_format(exp_clean)
    if alt is not None:
        return cached.contracts.get((alt, rounded_strike, right))
    return None


def _compute_moneyness_and_intrinsic(
    *,
    spot: float | None,
    strike: float | None,
    right: Literal["C", "P"] | None,
    mark_price: float | None,
    quantity: float,
    multiplier: int,
) -> tuple[MoneynessKind | None, float | None, float | None, float | None, float | None]:
    if not _is_finite_pos(spot) or not _is_finite_pos(strike) or right not in ("C", "P"):
        return None, None, None, None, None
    if right == "C":
        signed_itm_pct = ((spot - strike) / spot) * 100.0
        intrinsic = max(0.0, spot - strike)
    else:
        signed_itm_pct = ((strike - spot) / spot) * 100.0
        intrinsic = max(0.0, strike - spot)

    if abs(signed_itm_pct) <= _ATM_BAND_PCT:
        moneyness: MoneynessKind = "ATM"
    elif signed_itm_pct > 0.0:
        moneyness = "ITM"
    else:
        moneyness = "OTM"

    if mark_price is not None and math.isfinite(mark_price):
        extrinsic = max(0.0, mark_price - intrinsic)
        extrinsic_total = extrinsic * abs(quantity) * multiplier
    else:
        extrinsic = None
        extrinsic_total = None

    return moneyness, signed_itm_pct, intrinsic, extrinsic, extrinsic_total


def _compute_daily_leg_metrics(
    *,
    mark_price: float | None,
    prior_close: float | None,
    quantity: float,
    multiplier: int,
) -> tuple[float | None, float | None, float | None, float | None, float | None]:
    if not _is_finite_pos(prior_close):
        return None, None, None, None, None
    pclose = float(prior_close)
    if mark_price is None or not math.isfinite(mark_price):
        return pclose, None, None, None, None
    daily_change = float(mark_price) - pclose
    daily_change_pct = (daily_change / pclose) * 100.0
    daily_pnl = float(quantity) * daily_change * int(multiplier)
    prior_mv_abs = abs(float(quantity) * pclose * int(multiplier))
    daily_pnl_pct = (daily_pnl / prior_mv_abs) * 100.0 if prior_mv_abs > _EPS else None
    return pclose, daily_change, daily_change_pct, daily_pnl, daily_pnl_pct


def _build_initial_leg(
    pos: LedgerOpenPositionView,
    *,
    spot: float | None,
    net_liq: float | None,
    cached: CachedChainInput | None,
    prior_closes: Mapping[int, float] | None = None,
    spot_closes: Mapping[str, float] | None = None,
) -> tuple[PortfolioLegView, bool]:
    """Construct a `PortfolioLegView` and flag whether it needs BSM fallback Greeks."""
    mult = _infer_multiplier(pos)

    mark_price = _finite_or_none(pos.mark_price)
    if pos.market_value is not None and math.isfinite(pos.market_value):
        market_value: float | None = float(pos.market_value)
    elif mark_price is not None:
        market_value = pos.quantity * mark_price * mult
    else:
        market_value = None

    if pos.unrealized_pnl_ex_fee is not None and math.isfinite(pos.unrealized_pnl_ex_fee):
        unrealized_pnl: float | None = float(pos.unrealized_pnl_ex_fee)
    elif market_value is not None:
        unrealized_pnl = market_value - pos.cost_basis_ex_fee
    else:
        unrealized_pnl = None

    unrealized_pnl_pct = (
        (unrealized_pnl / abs(pos.cost_basis_ex_fee)) * 100.0
        if unrealized_pnl is not None and abs(pos.cost_basis_ex_fee) > _EPS
        else None
    )
    net_liq_pct = (
        (abs(market_value) / net_liq) * 100.0
        if market_value is not None and net_liq is not None and net_liq > 0.0
        else None
    )

    quote = (
        _lookup_cached_quote(cached, pos.expiry, pos.strike, pos.right)
        if pos.asset_class == "OPT"
        else None
    )
    raw_prior_close: float | None = None
    if prior_closes is not None and pos.conid is not None and pos.conid > 0:
        cand = prior_closes.get(pos.conid)
        if _is_finite_pos(cand):
            raw_prior_close = float(cand)
    if raw_prior_close is None and pos.asset_class == "STK":
        if spot_closes is not None:
            sc = spot_closes.get(pos.underlying)
            if _is_finite_pos(sc):
                raw_prior_close = float(sc)
        if (
            raw_prior_close is None
            and cached is not None
            and _is_finite_pos(cached.context.prior_close)
        ):
            raw_prior_close = float(cached.context.prior_close)
    elif raw_prior_close is None and quote is not None and _is_finite_pos(quote.close):
        raw_prior_close = float(quote.close)

    prior_close, daily_change, daily_change_pct, daily_pnl, daily_pnl_pct = (
        _compute_daily_leg_metrics(
            mark_price=mark_price,
            prior_close=raw_prior_close,
            quantity=pos.quantity,
            multiplier=mult,
        )
    )

    if pos.asset_class == "STK":
        leg = PortfolioLegView(
            position_key=pos.position_key,
            conid=pos.conid,
            symbol=pos.symbol,
            underlying=pos.underlying,
            asset_class="STK",
            strategy_type=pos.strategy_type,
            expiry=None,
            strike=None,
            right=None,
            multiplier=mult,
            quantity=pos.quantity,
            dte=None,
            opened_at=pos.opened_at,
            campaign_id=pos.campaign_id,
            avg_cost_price=pos.avg_cost_price,
            mark_price=mark_price,
            mark_source=pos.mark_source,
            prior_close=prior_close,
            daily_change=daily_change,
            daily_change_pct=daily_change_pct,
            daily_pnl=daily_pnl,
            daily_pnl_pct=daily_pnl_pct,
            cost_basis_ex_fee=pos.cost_basis_ex_fee,
            market_value=market_value,
            unrealized_pnl_ex_fee=unrealized_pnl,
            unrealized_pnl_pct=unrealized_pnl_pct,
            fees=pos.fees,
            net_liq_pct=net_liq_pct,
            delta=1.0,
            position_delta_shares=pos.quantity,
            greeks_source="NONE",
        )
        return leg, False

    moneyness, itm_otm_pct, intrinsic, extrinsic, extrinsic_total = (
        _compute_moneyness_and_intrinsic(
            spot=spot,
            strike=pos.strike,
            right=pos.right,
            mark_price=mark_price,
            quantity=pos.quantity,
            multiplier=mult,
        )
    )

    iv: float | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    greeks_source: GreeksSourceKind = "NONE"
    needs_bsm = False

    if quote is not None and quote.delta is not None and math.isfinite(quote.delta):
        iv = _finite_or_none(quote.iv)
        delta = float(quote.delta)
        gamma = _finite_or_none(quote.gamma)
        theta = _finite_or_none(quote.theta)
        vega = _finite_or_none(quote.vega)
        greeks_source = "CACHED_CHAIN"
    elif (
        _is_finite_pos(spot)
        and _is_finite_pos(pos.strike)
        and pos.right in ("C", "P")
        and pos.dte is not None
        and _is_finite_pos(mark_price)
    ):
        needs_bsm = True

    pos_delta_shares = (pos.quantity * mult * delta) if delta is not None else None
    pos_theta_daily = (pos.quantity * mult * theta) if theta is not None else None

    leg = PortfolioLegView(
        position_key=pos.position_key,
        conid=pos.conid,
        symbol=pos.symbol,
        underlying=pos.underlying,
        asset_class="OPT",
        strategy_type=pos.strategy_type,
        expiry=pos.expiry,
        strike=pos.strike,
        right=pos.right,
        multiplier=mult,
        quantity=pos.quantity,
        dte=pos.dte,
        opened_at=pos.opened_at,
        campaign_id=pos.campaign_id,
        avg_cost_price=pos.avg_cost_price,
        mark_price=mark_price,
        mark_source=pos.mark_source,
        prior_close=prior_close,
        daily_change=daily_change,
        daily_change_pct=daily_change_pct,
        daily_pnl=daily_pnl,
        daily_pnl_pct=daily_pnl_pct,
        cost_basis_ex_fee=pos.cost_basis_ex_fee,
        market_value=market_value,
        unrealized_pnl_ex_fee=unrealized_pnl,
        unrealized_pnl_pct=unrealized_pnl_pct,
        fees=pos.fees,
        net_liq_pct=net_liq_pct,
        moneyness=moneyness,
        itm_otm_pct=itm_otm_pct,
        intrinsic_value=intrinsic,
        extrinsic_value=extrinsic,
        extrinsic_total=extrinsic_total,
        iv=iv,
        delta=delta,
        gamma=gamma,
        theta=theta,
        vega=vega,
        position_delta_shares=pos_delta_shares,
        position_theta_daily=pos_theta_daily,
        greeks_source=greeks_source,
    )
    return leg, needs_bsm


def _apply_bsm_batch(
    pending: list[tuple[str, int, PortfolioLegView, float, float, float, float]],
    legs_by_underlying: dict[str, list[PortfolioLegView]],
    *,
    risk_free_rate: float,
) -> None:
    """Solve vectorized IV and Greeks for all option legs lacking cached Greeks."""
    if not pending:
        return

    n = len(pending)
    mark_arr: npt.NDArray[np.float64] = np.empty(n, dtype=np.float64)
    spot_arr: npt.NDArray[np.float64] = np.empty(n, dtype=np.float64)
    strike_arr: npt.NDArray[np.float64] = np.empty(n, dtype=np.float64)
    dte_arr: npt.NDArray[np.float64] = np.empty(n, dtype=np.float64)
    is_call_arr: npt.NDArray[np.bool_] = np.empty(n, dtype=np.bool_)

    for idx, (_, _, leg, spot, mark_val, strike_val, dte_val) in enumerate(pending):
        mark_arr[idx] = mark_val
        spot_arr[idx] = spot
        strike_arr[idx] = strike_val
        dte_arr[idx] = dte_val
        is_call_arr[idx] = leg.right == "C"

    t_years: npt.NDArray[np.float64] = np.maximum(dte_arr, MIN_DTE_YEARS_NUMERATOR) / DAYS_PER_YEAR
    solved_iv, solved_mask = solve_implied_volatility(
        mark_price=mark_arr,
        spot=spot_arr,
        strike=strike_arr,
        t_years=t_years,
        risk_free_rate=risk_free_rate,
        is_call=is_call_arr,
    )

    delta_out: npt.NDArray[np.float64] = np.full(n, np.nan, dtype=np.float64)
    gamma_out: npt.NDArray[np.float64] = np.full(n, np.nan, dtype=np.float64)
    theta_out: npt.NDArray[np.float64] = np.full(n, np.nan, dtype=np.float64)
    vega_out: npt.NDArray[np.float64] = np.full(n, np.nan, dtype=np.float64)

    if bool(np.any(solved_mask)):
        d_val, g_val, th_val, v_val = bsm_greeks(
            spot_arr[solved_mask],
            strike_arr[solved_mask],
            t_years[solved_mask],
            risk_free_rate,
            solved_iv[solved_mask],
            is_call_arr[solved_mask],
        )
        delta_out[solved_mask] = d_val
        gamma_out[solved_mask] = g_val
        theta_out[solved_mask] = th_val
        vega_out[solved_mask] = v_val

    unsolved_mask = ~solved_mask
    p_low_arr: npt.NDArray[np.float64] = np.full(n, np.nan, dtype=np.float64)
    if bool(np.any(unsolved_mask)):
        low_iv = np.full(int(np.count_nonzero(unsolved_mask)), IV_LOWER_BOUND, dtype=np.float64)
        p_low_arr[unsolved_mask] = bsm_price(
            spot_arr[unsolved_mask],
            strike_arr[unsolved_mask],
            t_years[unsolved_mask],
            risk_free_rate,
            low_iv,
            is_call_arr[unsolved_mask],
        )

    for idx, (underlying, leg_idx, leg, spot, _, _, _) in enumerate(pending):
        if bool(solved_mask[idx]):
            iv_val: float | None = float(solved_iv[idx])
            delta_val = float(delta_out[idx])
            gamma_val = float(gamma_out[idx])
            theta_val = float(theta_out[idx])
            vega_val = float(vega_out[idx])
            source: GreeksSourceKind = "BSM_LOCAL"
        else:
            is_call = bool(is_call_arr[idx])
            strike = float(strike_arr[idx])
            mark = float(mark_arr[idx])
            intrinsic = max(0.0, spot - strike) if is_call else max(0.0, strike - spot)
            p_low = float(p_low_arr[idx])
            if intrinsic > 0.0 and (
                mark <= intrinsic + INTRINSIC_TOLERANCE
                or (math.isfinite(p_low) and mark <= p_low + 1e-8)
            ):
                iv_val = None
                delta_val = 1.0 if is_call else -1.0
                gamma_val = 0.0
                theta_val = 0.0
                vega_val = 0.0
                source = "BSM_LOCAL"
            elif intrinsic == 0.0 and mark <= INTRINSIC_TOLERANCE:
                iv_val = None
                delta_val = 0.0
                gamma_val = 0.0
                theta_val = 0.0
                vega_val = 0.0
                source = "BSM_LOCAL"
            else:
                continue

        legs_by_underlying[underlying][leg_idx] = leg.model_copy(
            update={
                "iv": iv_val,
                "delta": delta_val,
                "gamma": gamma_val,
                "theta": theta_val,
                "vega": vega_val,
                "position_delta_shares": leg.quantity * leg.multiplier * delta_val,
                "position_theta_daily": leg.quantity * leg.multiplier * theta_val,
                "greeks_source": source,
            }
        )


def _sum_optional(values: Sequence[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return sum(present) if present else None


def _build_strategy_tags(
    legs: Sequence[PortfolioLegView],
    *,
    stock_shares: float,
    short_calls: float,
) -> list[str]:
    tags: list[str] = []
    for leg in legs:
        if leg.strategy_type not in tags:
            tags.append(leg.strategy_type)

    if stock_shares >= 100.0 - 1e-6 and short_calls > 0.0:
        if "NAKED_CALL" in tags:
            if "COVERED_CALL" in tags:
                tags = [t for t in tags if t != "NAKED_CALL"]
            else:
                tags = ["COVERED_CALL" if t == "NAKED_CALL" else t for t in tags]
        elif "COVERED_CALL" not in tags:
            tags.append("COVERED_CALL")
    return tags


def _build_underlying_group(
    underlying: str,
    legs: Sequence[PortfolioLegView],
    *,
    spot_price: float | None,
    spot_source: SpotSourceKind,
    spot_as_of: str | None,
    spot_prior_close: float | None,
    cached: CachedChainInput | None,
    net_liq: float | None,
) -> PortfolioUnderlyingGroup:
    sorted_legs = sorted(
        legs,
        key=lambda leg: (
            0 if leg.asset_class == "STK" else 1,
            leg.expiry or "",
            leg.strike or 0.0,
            leg.right or "",
            leg.position_key,
        ),
    )
    stk_legs = [leg for leg in sorted_legs if leg.asset_class == "STK"]
    opt_legs = [leg for leg in sorted_legs if leg.asset_class == "OPT"]

    stock_shares = sum(leg.quantity for leg in stk_legs)
    if stk_legs:
        abs_qty_sum = sum(abs(leg.quantity) for leg in stk_legs)
        if len(stk_legs) == 1:
            stock_avg_cost: float | None = stk_legs[0].avg_cost_price
        elif abs_qty_sum > _EPS:
            stock_avg_cost = (
                sum(abs(leg.quantity) * leg.avg_cost_price for leg in stk_legs) / abs_qty_sum
            )
        else:
            stock_avg_cost = None
    else:
        stock_avg_cost = None

    stock_mv = _sum_optional([leg.market_value for leg in stk_legs])
    stock_pnl = _sum_optional([leg.unrealized_pnl_ex_fee for leg in stk_legs])

    option_contracts_net = sum(leg.quantity for leg in opt_legs)
    short_calls = sum(
        abs(leg.quantity) for leg in opt_legs if leg.right == "C" and leg.quantity < 0.0
    )
    short_puts = sum(
        abs(leg.quantity) for leg in opt_legs if leg.right == "P" and leg.quantity < 0.0
    )
    long_calls = sum(leg.quantity for leg in opt_legs if leg.right == "C" and leg.quantity > 0.0)
    long_puts = sum(leg.quantity for leg in opt_legs if leg.right == "P" and leg.quantity > 0.0)

    option_mv = _sum_optional([leg.market_value for leg in opt_legs])
    option_pnl = _sum_optional([leg.unrealized_pnl_ex_fee for leg in opt_legs])

    total_mv = _sum_optional([stock_mv, option_mv])
    total_pnl = _sum_optional([stock_pnl, option_pnl])
    total_cost_basis_abs = sum(
        abs(leg.cost_basis_ex_fee) for leg in sorted_legs if leg.unrealized_pnl_ex_fee is not None
    )
    total_unrealized_pnl_pct = (
        (total_pnl / total_cost_basis_abs) * 100.0
        if total_pnl is not None and total_cost_basis_abs > _EPS
        else None
    )

    total_daily_pnl = _sum_optional([leg.daily_pnl for leg in sorted_legs])
    total_prior_mv_abs = sum(
        abs(leg.quantity * leg.prior_close * leg.multiplier)
        for leg in sorted_legs
        if leg.daily_pnl is not None and leg.prior_close is not None and leg.prior_close > 0.0
    )
    total_daily_pnl_pct = (
        (total_daily_pnl / total_prior_mv_abs) * 100.0
        if total_daily_pnl is not None and total_prior_mv_abs > _EPS
        else None
    )

    resolved_spot_prior = spot_prior_close if _is_finite_pos(spot_prior_close) else None
    if resolved_spot_prior is None:
        for stk_leg in stk_legs:
            if _is_finite_pos(stk_leg.prior_close):
                resolved_spot_prior = float(stk_leg.prior_close)
                break
    if (
        resolved_spot_prior is None
        and cached is not None
        and _is_finite_pos(cached.context.prior_close)
    ):
        resolved_spot_prior = float(cached.context.prior_close)

    if _is_finite_pos(spot_price) and _is_finite_pos(resolved_spot_prior):
        spot_change_val = float(spot_price) - float(resolved_spot_prior)
        spot_change: float | None = spot_change_val
        spot_change_pct: float | None = (spot_change_val / float(resolved_spot_prior)) * 100.0
    else:
        spot_change = None
        spot_change_pct = None

    net_liq_pct = (
        (abs(total_mv) / net_liq) * 100.0
        if total_mv is not None and net_liq is not None and net_liq > 0.0
        else None
    )

    net_delta_shares = _sum_optional([leg.position_delta_shares for leg in sorted_legs])
    net_theta_daily = _sum_optional([leg.position_theta_daily for leg in sorted_legs])

    opt_dtes = [leg.dte for leg in opt_legs if leg.dte is not None]
    nearest_dte = min(opt_dtes) if opt_dtes else None

    strategy_tags = _build_strategy_tags(
        sorted_legs, stock_shares=stock_shares, short_calls=short_calls
    )
    has_itm_short = any(leg.quantity < 0.0 and leg.moneyness == "ITM" for leg in opt_legs)
    has_near_dte = any(leg.dte is not None and leg.dte <= _NEAR_DTE_THRESHOLD for leg in opt_legs)

    return PortfolioUnderlyingGroup(
        underlying=underlying,
        spot_price=spot_price,
        spot_source=spot_source,
        spot_as_of=spot_as_of,
        spot_prior_close=resolved_spot_prior,
        spot_change=spot_change,
        spot_change_pct=spot_change_pct,
        stock_shares=stock_shares,
        stock_avg_cost=stock_avg_cost,
        stock_market_value=stock_mv,
        stock_unrealized_pnl=stock_pnl,
        option_contracts_net=option_contracts_net,
        short_calls=short_calls,
        short_puts=short_puts,
        long_calls=long_calls,
        long_puts=long_puts,
        option_market_value=option_mv,
        option_unrealized_pnl=option_pnl,
        total_market_value=total_mv,
        total_unrealized_pnl=total_pnl,
        total_unrealized_pnl_pct=total_unrealized_pnl_pct,
        total_daily_pnl=total_daily_pnl,
        total_daily_pnl_pct=total_daily_pnl_pct,
        net_liq_pct=net_liq_pct,
        net_delta_shares=net_delta_shares,
        net_theta_daily=net_theta_daily,
        nearest_dte=nearest_dte,
        strategy_tags=strategy_tags,
        has_itm_short_option=has_itm_short,
        has_near_dte_option=has_near_dte,
        has_cached_chain=cached is not None,
        cached_chain_summary=cached.context if cached is not None else None,
        legs=sorted_legs,
    )


def _compute_cushion_tier(cushion_pct: float | None) -> CushionTier:
    if cushion_pct is None:
        return "UNKNOWN"
    if cushion_pct >= _CUSHION_HEALTHY_PCT:
        return "HEALTHY"
    if cushion_pct >= _CUSHION_WATCH_PCT:
        return "WATCH"
    return "CRITICAL"


def _compute_health_metrics(
    *,
    account: AccountSummarySnapshot | None,
    net_liq: float | None,
    groups: Sequence[PortfolioUnderlyingGroup],
) -> AccountHealthMetrics:
    margin_utilization_pct: float | None = None
    init_margin_pct: float | None = None
    cushion_pct: float | None = None
    cash_pct_of_nav: float | None = None

    if account is not None:
        if account.cushion is not None and math.isfinite(account.cushion):
            cushion_pct = float(account.cushion) * 100.0
        elif (
            net_liq is not None
            and account.excess_liquidity is not None
            and math.isfinite(account.excess_liquidity)
        ):
            cushion_pct = (float(account.excess_liquidity) / net_liq) * 100.0

        if net_liq is not None:
            if account.maint_margin_req is not None and math.isfinite(account.maint_margin_req):
                margin_utilization_pct = (float(account.maint_margin_req) / net_liq) * 100.0
            if account.init_margin_req is not None and math.isfinite(account.init_margin_req):
                init_margin_pct = (float(account.init_margin_req) / net_liq) * 100.0
            if account.total_cash_value is not None and math.isfinite(account.total_cash_value):
                cash_pct_of_nav = (float(account.total_cash_value) / net_liq) * 100.0

    cushion_tier = _compute_cushion_tier(cushion_pct)

    total_stock_mv = sum(g.stock_market_value for g in groups if g.stock_market_value is not None)
    total_option_mv = sum(
        g.option_market_value for g in groups if g.option_market_value is not None
    )
    total_unrealized_pnl = _sum_optional([g.total_unrealized_pnl for g in groups])
    acct_cost_basis_abs = sum(
        abs(leg.cost_basis_ex_fee)
        for g in groups
        for leg in g.legs
        if leg.unrealized_pnl_ex_fee is not None
    )
    total_unrealized_pnl_pct = (
        (total_unrealized_pnl / acct_cost_basis_abs) * 100.0
        if total_unrealized_pnl is not None and acct_cost_basis_abs > _EPS
        else None
    )

    open_daily_pnl = _sum_optional([g.total_daily_pnl for g in groups])
    if account is not None and account.daily_pnl is not None and math.isfinite(account.daily_pnl):
        total_daily_pnl: float | None = float(account.daily_pnl)
        daily_pnl_source: DailyPnlSource = "IBKR_PNL"
    elif open_daily_pnl is not None:
        total_daily_pnl = open_daily_pnl
        daily_pnl_source = "OPEN_POSITIONS"
    else:
        total_daily_pnl = None
        daily_pnl_source = "NONE"

    total_daily_pnl_pct: float | None = None
    if total_daily_pnl is not None:
        if net_liq is not None and (net_liq - total_daily_pnl) > _EPS:
            total_daily_pnl_pct = (total_daily_pnl / (net_liq - total_daily_pnl)) * 100.0
        else:
            acct_prior_mv_abs = sum(
                abs(leg.quantity * leg.prior_close * leg.multiplier)
                for g in groups
                for leg in g.legs
                if leg.daily_pnl is not None
                and leg.prior_close is not None
                and leg.prior_close > 0.0
            )
            if acct_prior_mv_abs > _EPS:
                total_daily_pnl_pct = (total_daily_pnl / acct_prior_mv_abs) * 100.0

    delta_dollars_parts = [
        g.net_delta_shares * g.spot_price
        for g in groups
        if g.net_delta_shares is not None and g.spot_price is not None
    ]
    portfolio_net_delta_dollars = sum(delta_dollars_parts) if delta_dollars_parts else None
    portfolio_net_theta_daily = _sum_optional([g.net_theta_daily for g in groups])

    itm_short_count = sum(
        1
        for g in groups
        for leg in g.legs
        if leg.asset_class == "OPT" and leg.quantity < 0.0 and leg.moneyness == "ITM"
    )
    near_dte_count = sum(
        1
        for g in groups
        for leg in g.legs
        if leg.asset_class == "OPT" and leg.dte is not None and leg.dte <= _NEAR_DTE_THRESHOLD
    )

    conc_candidates = [g for g in groups if g.net_liq_pct is not None]
    if conc_candidates:
        top_group = max(conc_candidates, key=lambda g: (g.net_liq_pct or 0.0, g.underlying))
        top_concentration_ticker: str | None = top_group.underlying
        top_concentration_pct: float | None = top_group.net_liq_pct
    else:
        top_concentration_ticker = None
        top_concentration_pct = None

    return AccountHealthMetrics(
        margin_utilization_pct=margin_utilization_pct,
        init_margin_pct=init_margin_pct,
        cushion_pct=cushion_pct,
        cushion_tier=cushion_tier,
        cash_pct_of_nav=cash_pct_of_nav,
        total_stock_mv=total_stock_mv,
        total_option_mv=total_option_mv,
        total_unrealized_pnl=total_unrealized_pnl,
        total_unrealized_pnl_pct=total_unrealized_pnl_pct,
        total_daily_pnl=total_daily_pnl,
        total_daily_pnl_pct=total_daily_pnl_pct,
        daily_pnl_source=daily_pnl_source,
        portfolio_net_delta_dollars=portfolio_net_delta_dollars,
        portfolio_net_theta_daily=portfolio_net_theta_daily,
        itm_short_count=itm_short_count,
        near_dte_count=near_dte_count,
        top_concentration_ticker=top_concentration_ticker,
        top_concentration_pct=top_concentration_pct,
    )


def _build_warnings(
    *,
    account: AccountSummarySnapshot | None,
    health: AccountHealthMetrics,
    groups: Sequence[PortfolioUnderlyingGroup],
    position_count: int,
) -> list[str]:
    warnings: list[str] = []

    if account is None and position_count > 0:
        warnings.append(
            "Account balance summary is unavailable; margin cushion and allocation percentages "
            "cannot be computed."
        )

    if health.cushion_tier == "CRITICAL" and health.cushion_pct is not None:
        warnings.append(
            f"Maintenance margin cushion is critical at {health.cushion_pct:.1f}% "
            f"(below {_CUSHION_WATCH_PCT:.0f}%)."
        )
    elif health.cushion_tier == "WATCH" and health.cushion_pct is not None:
        warnings.append(
            f"Maintenance margin cushion is elevated on watch at {health.cushion_pct:.1f}% "
            f"(below {_CUSHION_HEALTHY_PCT:.0f}%)."
        )

    if health.itm_short_count > 0:
        noun = "position is" if health.itm_short_count == 1 else "positions are"
        warnings.append(f"{health.itm_short_count} short option {noun} currently in the money.")

    if health.near_dte_count > 0:
        noun = "position expires" if health.near_dte_count == 1 else "positions expire"
        warnings.append(f"{health.near_dte_count} option {noun} within {_NEAR_DTE_THRESHOLD} days.")

    if (
        health.top_concentration_ticker is not None
        and health.top_concentration_pct is not None
        and health.top_concentration_pct >= _CONCENTRATION_WARN_PCT
    ):
        warnings.append(
            f"{health.top_concentration_ticker} accounts for "
            f"{health.top_concentration_pct:.1f}% of net liquidation value."
        )

    missing_spot_tickers = [
        g.underlying
        for g in groups
        if g.spot_price is None and any(leg.asset_class == "OPT" for leg in g.legs)
    ]
    if missing_spot_tickers:
        tickers_str = ", ".join(missing_spot_tickers)
        warnings.append(
            f"Underlying spot price is unavailable for {tickers_str}; "
            "option moneyness and Greeks could not be estimated."
        )

    unmarked_count = sum(1 for g in groups for leg in g.legs if leg.mark_price is None)
    if unmarked_count > 0:
        noun = "position lacks" if unmarked_count == 1 else "positions lack"
        warnings.append(
            f"{unmarked_count} open {noun} a market price; market value and unrealized P&L "
            "are incomplete."
        )

    return warnings


def build_portfolio_standing(
    open_positions: Sequence[LedgerOpenPositionView],
    *,
    account: AccountSummarySnapshot | None = None,
    cached_chains: Mapping[str, CachedChainInput] | None = None,
    prior_closes: Mapping[int, float] | None = None,
    spot_closes: Mapping[str, float] | None = None,
    risk_free_rate: float = DEFAULT_RISK_FREE_RATE,
    as_of: datetime | None = None,
) -> PortfolioStandingReport:
    """Build a pure portfolio standing report from open ledger positions and cached chains."""
    as_of_utc = utc_now_iso(as_of)
    chains_map: Mapping[str, CachedChainInput] = cached_chains or {}
    spot_closes_map: Mapping[str, float] = spot_closes or {}

    net_liq: float | None = (
        float(account.net_liquidation)
        if account is not None and _is_finite_pos(account.net_liquidation)
        else None
    )

    positions_by_underlying: dict[str, list[LedgerOpenPositionView]] = defaultdict(list)
    for pos in open_positions:
        positions_by_underlying[pos.underlying].append(pos)

    spot_by_underlying: dict[str, tuple[float | None, SpotSourceKind, str | None]] = {}
    legs_by_underlying: dict[str, list[PortfolioLegView]] = defaultdict(list)
    bsm_pending: list[tuple[str, int, PortfolioLegView, float, float, float, float]] = []

    for underlying, u_positions in sorted(positions_by_underlying.items()):
        cached = chains_map.get(underlying)
        spot_price, spot_source, spot_as_of = _resolve_underlying_spot(
            u_positions, cached, as_of_utc
        )
        spot_by_underlying[underlying] = (spot_price, spot_source, spot_as_of)

        for pos in u_positions:
            leg, needs_bsm = _build_initial_leg(
                pos,
                spot=spot_price,
                net_liq=net_liq,
                cached=cached,
                prior_closes=prior_closes,
                spot_closes=spot_closes_map,
            )
            leg_idx = len(legs_by_underlying[underlying])
            legs_by_underlying[underlying].append(leg)
            if (
                needs_bsm
                and spot_price is not None
                and leg.mark_price is not None
                and leg.strike is not None
                and leg.dte is not None
            ):
                bsm_pending.append(
                    (
                        underlying,
                        leg_idx,
                        leg,
                        spot_price,
                        leg.mark_price,
                        leg.strike,
                        float(leg.dte),
                    )
                )

    _apply_bsm_batch(bsm_pending, legs_by_underlying, risk_free_rate=risk_free_rate)

    groups: list[PortfolioUnderlyingGroup] = []
    for underlying, legs in legs_by_underlying.items():
        spot_price, spot_source, spot_as_of = spot_by_underlying[underlying]
        groups.append(
            _build_underlying_group(
                underlying,
                legs,
                spot_price=spot_price,
                spot_source=spot_source,
                spot_as_of=spot_as_of,
                spot_prior_close=spot_closes_map.get(underlying),
                cached=chains_map.get(underlying),
                net_liq=net_liq,
            )
        )

    groups.sort(key=lambda g: (-abs(g.total_market_value or 0.0), g.underlying))

    health = _compute_health_metrics(account=account, net_liq=net_liq, groups=groups)
    position_count = len(open_positions)
    warnings = _build_warnings(
        account=account,
        health=health,
        groups=groups,
        position_count=position_count,
    )

    return PortfolioStandingReport(
        as_of_utc=as_of_utc,
        account=account,
        health=health,
        groups=groups,
        position_count=position_count,
        underlying_count=len(groups),
        warnings=warnings,
    )
