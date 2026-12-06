"""Campaign windowing, breakdowns, execution views, chart series, and KPI builders."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from src.analytics.ledger.classifier import (
    NormalizedExecution,
    NormalizedPosition,
    format_expiry_short,
    format_strike,
    format_utc_iso,
)
from src.analytics.ledger.extract import _EPS, _parse_utc_dt_and_iso
from src.analytics.ledger.models import (
    LedgerBreakdownRow,
    LedgerCampaignRow,
    LedgerChartPoint,
    LedgerExecutionView,
    LedgerGroupBy,
    LedgerKPIs,
    LedgerOpenPositionView,
    LedgerStrategyType,
    LedgerView,
    RollStep,
)
from src.analytics.ledger.open_positions import _stk_pos_key, _StkPosKey
from src.analytics.ledger.rolls import (
    CampaignRecord,
    StkLot,
    StkRealization,
    resolve_campaign_status,
)
from src.storage.ledger_schema import LedgerSide

_STRATEGY_LABELS: dict[LedgerStrategyType, str] = {
    "BULL_PUT_SPREAD": "Bull Put Spread",
    "BEAR_CALL_SPREAD": "Bear Call Spread",
    "BULL_CALL_SPREAD": "Bull Call Spread",
    "BEAR_PUT_SPREAD": "Bear Put Spread",
    "IRON_CONDOR": "Iron Condor",
    "IRON_BUTTERFLY": "Iron Butterfly",
    "DIAGONAL_SPREAD": "Diagonal Spread",
    "CALENDAR_SPREAD": "Calendar Spread",
    "STRANGLE": "Strangle",
    "STRADDLE": "Straddle",
    "COVERED_CALL": "Covered Call",
    "NAKED_CALL": "Naked Call",
    "SHORT_PUT": "Short Put",
    "LONG_CALL": "Long Call",
    "LONG_PUT": "Long Put",
    "CUSTOM_COMBO": "Custom Combo",
    "STOCK_LOT": "Stock Lot",
}


def _format_chart_date_label(date_str: str, *, include_year: bool) -> str:
    # `date_str` is `YYYY-MM-DD`.
    if len(date_str) == 10 and date_str[4] == "-" and date_str[7] == "-":
        pseudo_expiry = date_str.replace("-", "")
        short = format_expiry_short(pseudo_expiry)
        if include_year:
            return f"{short} '{date_str[2:4]}"
        return short
    return date_str


def _build_stock_roll_steps(
    reals: Sequence[StkRealization],
    *,
    in_window: Callable[[datetime], bool] | None = None,
) -> list[RollStep]:
    """Build chronological `RollStep(asset_class='STK')` rows grouped by closing execution."""
    if not reals:
        return []
    grouped: dict[tuple[str, LedgerSide, str], list[StkRealization]] = defaultdict(list)
    for r in reals:
        grouped[(r.close_exec_id, r.close_side, r.close_executed_at)].append(r)

    steps: list[RollStep] = []
    for idx, key in enumerate(sorted(grouped, key=lambda k: (k[2], k[0])), start=1):
        _eid, close_side, close_ts = key
        grp = grouped[key]
        qty = sum(r.quantity for r in grp)
        pnl = sum(r.realized_pnl_ex_fee for r in grp)
        close_fees = sum(r.close_fee_slice for r in grp)
        open_fees = sum(
            r.open_fee_slice for r in grp if in_window is None or in_window(r.open_executed_at_dt)
        )
        total_fees = close_fees + open_fees
        close_price = grp[0].close_price
        cashflow = (qty * close_price) if close_side == "SLD" else (-qty * close_price)
        if qty > _EPS:
            avg_open = (
                (qty * close_price - pnl) / qty
                if close_side == "SLD"
                else (qty * close_price + pnl) / qty
            )
        else:
            avg_open = grp[0].open_price
        roll_label = "STOCK SOLD" if close_side == "SLD" else "STOCK COVERED"
        fee_note = (
            f"; fees ${open_fees:.2f} open + ${close_fees:.2f} close" if open_fees > _EPS else ""
        )
        steps.append(
            RollStep(
                step_index=idx,
                executed_at=close_ts,
                action="CLOSE",
                asset_class="STK",
                roll_label=roll_label,
                summary=(
                    f"{close_side} {qty:g} shs @ ${close_price:.2f} "
                    f"(basis ${avg_open:.2f}{fee_note})"
                ),
                expiry=None,
                strike_summary=f"STK {format_strike(round(avg_open, 2))} -> ${close_price:.2f}",
                contracts=qty,
                cashflow_ex_fee=cashflow,
                realized_pnl_ex_fee=pnl,
                fees=total_fees,
                ib_order_id=grp[0].ib_order_id,
            )
        )
    return steps


def _build_window_campaigns(
    all_campaigns: Sequence[CampaignRecord],
    *,
    stk_reals_by_camp: Mapping[str, list[StkRealization]],
    campaign_open_contracts_map: Mapping[str, float],
    camp_mtm_sums: Mapping[str, float],
    include_stock_gain: bool,
    view: LedgerView,
    compiled_mode: bool,
    in_window: Any,
    daily_pnl: dict[str, float],
    daily_premium: dict[str, float],
    daily_fees: dict[str, float],
) -> list[LedgerCampaignRow]:
    window_campaigns: list[LedgerCampaignRow] = []
    for camp in all_campaigns:
        steps_in_win = [s for s in camp.steps if in_window(_parse_utc_dt_and_iso(s.executed_at)[0])]
        camp_stk_reals = stk_reals_by_camp.get(camp.campaign_id, []) if include_stock_gain else []
        if not steps_in_win and not camp_stk_reals:
            continue

        contracts_open = campaign_open_contracts_map.get(camp.campaign_id, 0.0)
        status = resolve_campaign_status(camp, contracts_open)

        net_prem = sum(s.cashflow_ex_fee for s in steps_in_win)
        opt_realized = sum(s.realized_pnl_ex_fee for s in steps_in_win)
        opt_fees = sum(s.fees for s in steps_in_win)
        rolls_in_win = sum(1 for s in steps_in_win if s.action == "ROLL")

        stk_pnl = sum(r.realized_pnl_ex_fee for r in camp_stk_reals) if include_stock_gain else 0.0
        stk_fees = 0.0
        if include_stock_gain:
            for r in camp_stk_reals:
                stk_fees += r.close_fee_slice
                if in_window(r.open_executed_at_dt):
                    stk_fees += r.open_fee_slice

        for s in steps_in_win:
            d_key = s.executed_at[:10]
            daily_pnl[d_key] += s.realized_pnl_ex_fee
            daily_premium[d_key] += s.cashflow_ex_fee
            daily_fees[d_key] += s.fees

        if include_stock_gain:
            for r in camp_stk_reals:
                close_d = r.close_executed_at[:10]
                daily_pnl[close_d] += r.realized_pnl_ex_fee
                daily_fees[close_d] += r.close_fee_slice
                if in_window(r.open_executed_at_dt):
                    daily_fees[r.open_executed_at[:10]] += r.open_fee_slice

        if include_stock_gain and camp_stk_reals:
            stk_steps = _build_stock_roll_steps(camp_stk_reals, in_window=in_window)
            merged_steps = sorted(
                [*(s.model_copy() for s in steps_in_win), *stk_steps],
                key=lambda s: (s.executed_at, 0 if s.asset_class == "OPT" else 1),
            )
            display_steps = [
                s.model_copy(update={"step_index": idx})
                for idx, s in enumerate(merged_steps, start=1)
            ]
            last_activity_at = max(
                camp.last_activity_at,
                max(r.close_executed_at for r in camp_stk_reals),
            )
        else:
            display_steps = (
                [s.model_copy() for s in steps_in_win] if compiled_mode else steps_in_win
            )
            last_activity_at = camp.last_activity_at

        window_campaigns.append(
            LedgerCampaignRow(
                campaign_id=camp.campaign_id,
                underlying=camp.underlying,
                strategy_type=camp.strategy_type,
                status=status,
                opened_at=camp.opened_at,
                last_activity_at=last_activity_at,
                roll_count=rolls_in_win,
                initial_summary=camp.initial_summary,
                current_summary=camp.current_summary,
                contracts_total=camp.contracts_total,
                contracts_open=contracts_open,
                net_premium_ex_fee=net_prem,
                realized_pnl_ex_fee=opt_realized,
                stock_realized_pnl_ex_fee=stk_pnl,
                unrealized_mtm_ex_fee=(
                    camp_mtm_sums.get(camp.campaign_id) if view == "open_mtm" else None
                ),
                fees=opt_fees + stk_fees,
                steps=display_steps,
            )
        )
    return window_campaigns


def _append_standalone_stock_campaigns(
    window_campaigns: list[LedgerCampaignRow],
    *,
    standalone_stk_by_u: Mapping[str, list[StkRealization]],
    filtered_positions: Sequence[NormalizedPosition],
    open_stk_lots_all: Sequence[StkLot],
    latest_stk_exec_at: Mapping[_StkPosKey, str],
    in_window: Any,
    daily_pnl: dict[str, float],
    daily_fees: dict[str, float],
) -> None:
    pos_stk_map: dict[_StkPosKey, NormalizedPosition] = {
        _stk_pos_key(pos.underlying): pos for pos in filtered_positions if pos.asset_class == "STK"
    }
    gw_stk_snapshot_ts = max(
        (
            p.updated_at
            for p in filtered_positions
            if p.source == "GATEWAY_LIVE" and p.asset_class == "STK" and p.updated_at
        ),
        default="",
    )
    for u, reals in sorted(standalone_stk_by_u.items()):
        stk_pnl = sum(r.realized_pnl_ex_fee for r in reals)
        stk_fees = 0.0
        total_qty = sum(r.quantity for r in reals)
        opened_dt = min(r.open_executed_at_dt for r in reals)
        closed_dt = max(r.close_executed_at_dt for r in reals)
        for r in reals:
            stk_fees += r.close_fee_slice
            daily_pnl[r.close_executed_at[:10]] += r.realized_pnl_ex_fee
            daily_fees[r.close_executed_at[:10]] += r.close_fee_slice
            if in_window(r.open_executed_at_dt):
                stk_fees += r.open_fee_slice
                daily_fees[r.open_executed_at[:10]] += r.open_fee_slice

        u_open_lots = [lot for lot in open_stk_lots_all if lot.underlying == u]
        open_stk_qty = sum(lot.remaining_qty for lot in u_open_lots)
        stk_key = _stk_pos_key(u)
        pos_row = pos_stk_map.get(stk_key)
        latest_stk_activity_at = max(
            max((lot.executed_at for lot in u_open_lots), default=""),
            latest_stk_exec_at.get(stk_key, ""),
        )
        if (
            pos_row is not None
            and pos_row.source == "GATEWAY_LIVE"
            and pos_row.updated_at >= latest_stk_activity_at
        ):
            open_stk_qty = abs(pos_row.position)
        elif pos_row is None and gw_stk_snapshot_ts and latest_stk_activity_at < gw_stk_snapshot_ts:
            open_stk_qty = 0.0
        curr_sum = f"{u} {open_stk_qty:g} shs" if open_stk_qty > _EPS else "Closed"
        window_campaigns.append(
            LedgerCampaignRow(
                campaign_id=f"{u}-STK",
                underlying=u,
                strategy_type="STOCK_LOT",
                status="OPEN" if open_stk_qty > _EPS else "CLOSED",
                opened_at=format_utc_iso(opened_dt),
                last_activity_at=format_utc_iso(closed_dt),
                roll_count=0,
                initial_summary=f"{u} {total_qty:g} shs",
                current_summary=curr_sum,
                contracts_total=total_qty,
                contracts_open=open_stk_qty,
                net_premium_ex_fee=0.0,
                realized_pnl_ex_fee=0.0,
                stock_realized_pnl_ex_fee=stk_pnl,
                unrealized_mtm_ex_fee=None,
                fees=stk_fees,
                steps=_build_stock_roll_steps(reals, in_window=in_window),
            )
        )


def _build_ledger_breakdowns(
    window_campaigns: Sequence[LedgerCampaignRow], group_by: LedgerGroupBy
) -> list[LedgerBreakdownRow]:
    if group_by not in ("strategy", "ticker"):
        return []
    grouped_camps: dict[str, list[LedgerCampaignRow]] = defaultdict(list)
    for camp_row in window_campaigns:
        g_key = camp_row.strategy_type if group_by == "strategy" else camp_row.underlying
        grouped_camps[g_key].append(camp_row)

    breakdowns: list[LedgerBreakdownRow] = []
    for g_key, items in grouped_camps.items():
        closed_items = [c for c in items if c.status != "OPEN"]
        wins = sum(
            1 for c in closed_items if (c.realized_pnl_ex_fee + c.stock_realized_pnl_ex_fee) > _EPS
        )
        losses = sum(
            1 for c in closed_items if (c.realized_pnl_ex_fee + c.stock_realized_pnl_ex_fee) < -_EPS
        )
        win_rate = (100.0 * wins / len(closed_items)) if closed_items else None
        label = (
            _STRATEGY_LABELS.get(items[0].strategy_type, g_key) if group_by == "strategy" else g_key
        )
        breakdowns.append(
            LedgerBreakdownRow(
                key=g_key,
                label=label,
                trade_count=len(items),
                roll_count=sum(c.roll_count for c in items),
                win_count=wins,
                loss_count=losses,
                win_rate_pct=win_rate,
                net_premium_ex_fee=sum(c.net_premium_ex_fee for c in items),
                realized_pnl_ex_fee=sum(c.realized_pnl_ex_fee for c in items),
                stock_realized_pnl_ex_fee=sum(c.stock_realized_pnl_ex_fee for c in items),
                fees=sum(c.fees for c in items),
            )
        )
    breakdowns.sort(key=lambda b: (-(b.realized_pnl_ex_fee + b.stock_realized_pnl_ex_fee), b.key))
    return breakdowns


def _build_execution_views(
    filtered_execs: Sequence[NormalizedExecution],
    exec_attribution: Mapping[str, tuple[float, LedgerStrategyType, str | None]],
    *,
    include_stock_gain: bool,
    in_window: Any,
) -> list[LedgerExecutionView]:
    execution_views: list[LedgerExecutionView] = []
    for ex in reversed(filtered_execs):
        if not in_window(ex.executed_at_dt):
            continue
        if ex.asset_class == "STK" and not include_stock_gain:
            continue
        default_strat: LedgerStrategyType = (
            "STOCK_LOT" if ex.asset_class == "STK" else "CUSTOM_COMBO"
        )
        default_attr: tuple[float, LedgerStrategyType, str | None] = (0.0, default_strat, None)
        realized_val, strat, exec_cid = exec_attribution.get(ex.exec_id, default_attr)
        execution_views.append(
            LedgerExecutionView(
                exec_id=ex.exec_id,
                ib_order_id=ex.ib_order_id,
                executed_at=ex.executed_at,
                underlying=ex.underlying,
                asset_class=ex.asset_class,
                symbol=ex.symbol,
                expiry=ex.expiry,
                strike=ex.strike,
                right=ex.right,
                side=ex.side,
                quantity=ex.quantity,
                price=ex.price,
                proceeds_ex_fee=ex.proceeds_ex_fee,
                commission=ex.commission_base,
                realized_pnl_ex_fee=realized_val,
                open_close=ex.open_close,
                event_code=ex.event_code,
                strategy_type=strat,
                campaign_id=exec_cid,
                source=ex.source,
            )
        )
    return execution_views


def _build_ledger_chart_points(
    daily_pnl: Mapping[str, float],
    daily_premium: Mapping[str, float],
    daily_fees: Mapping[str, float],
) -> list[LedgerChartPoint]:
    all_dates = sorted(set(daily_pnl) | set(daily_premium) | set(daily_fees))
    if not all_dates:
        return []
    multi_year = len({d[:4] for d in all_dates}) > 1
    cum_pnl = 0.0
    cum_prem = 0.0
    cum_fees = 0.0
    peak_pnl = 0.0
    chart_points: list[LedgerChartPoint] = []
    for d in all_dates:
        p_pnl = daily_pnl.get(d, 0.0)
        p_prem = daily_premium.get(d, 0.0)
        p_fee = daily_fees.get(d, 0.0)
        cum_pnl += p_pnl
        cum_prem += p_prem
        cum_fees += p_fee
        peak_pnl = max(peak_pnl, cum_pnl)
        drawdown_ex_fee = min(0.0, cum_pnl - peak_pnl)
        chart_points.append(
            LedgerChartPoint(
                date=d,
                label=_format_chart_date_label(d, include_year=multi_year),
                cumulative_realized_ex_fee=cum_pnl,
                cumulative_premium_ex_fee=cum_prem,
                period_pnl_ex_fee=p_pnl,
                period_premium_ex_fee=p_prem,
                fees=p_fee,
                cumulative_fees=cum_fees,
                cumulative_after_fee=cum_pnl - cum_fees,
                drawdown_ex_fee=drawdown_ex_fee,
            )
        )
    return chart_points


def _build_ledger_kpis(
    *,
    window_campaigns: Sequence[LedgerCampaignRow],
    all_campaigns: Sequence[CampaignRecord],
    campaign_open_contracts_map: Mapping[str, float],
    open_positions_built: Sequence[LedgerOpenPositionView],
    view: LedgerView,
    chart_points: Sequence[LedgerChartPoint] = (),
) -> LedgerKPIs:
    realized_total = sum(c.realized_pnl_ex_fee for c in window_campaigns)
    stock_total = sum(c.stock_realized_pnl_ex_fee for c in window_campaigns)
    total_pnl = realized_total + stock_total
    net_premium_total = sum(c.net_premium_ex_fee for c in window_campaigns)
    fees_total = sum(c.fees for c in window_campaigns)
    roll_total = sum(c.roll_count for c in window_campaigns)

    closed_camps = [c for c in window_campaigns if c.status != "OPEN"]
    closed_count = len(closed_camps)
    closed_pnls = [c.realized_pnl_ex_fee + c.stock_realized_pnl_ex_fee for c in closed_camps]
    wins = [p for p in closed_pnls if p > _EPS]
    losses = [p for p in closed_pnls if p < -_EPS]
    win_rate_pct = (100.0 * len(wins) / closed_count) if closed_count > 0 else None

    gross_wins = sum(wins)
    gross_losses = sum(losses)
    profit_factor = round(gross_wins / abs(gross_losses), 2) if gross_losses < -_EPS else None
    avg_win_ex_fee = round(sum(wins) / len(wins), 2) if wins else None
    avg_loss_ex_fee = round(sum(losses) / len(losses), 2) if losses else None
    expectancy_ex_fee = round(sum(closed_pnls) / len(closed_pnls), 2) if closed_pnls else None
    best_campaign_pnl = round(max(closed_pnls), 2) if closed_pnls else None
    worst_campaign_pnl = round(min(closed_pnls), 2) if closed_pnls else None
    max_drawdown_ex_fee = min((pt.drawdown_ex_fee for pt in chart_points), default=0.0)
    fee_drag_pct = (
        round((fees_total / gross_wins) * 100.0, 1)
        if gross_wins > _EPS
        else (round((fees_total / abs(total_pnl)) * 100.0, 1) if abs(total_pnl) > _EPS else None)
    )

    expiring_soon_count = 0
    next_expiry: str | None = None
    next_expiry_dte: int | None = None
    avg_credit_captured_pct: float | None = None
    tp50_ready_count = 0

    if view == "open_mtm":
        open_camp_ids = {
            camp.campaign_id
            for camp in all_campaigns
            if campaign_open_contracts_map.get(camp.campaign_id, 0.0) > _EPS
        }
        unmatched_pos = sum(1 for op in open_positions_built if op.campaign_id is None)
        open_count = len(open_camp_ids) + unmatched_pos
        valid_mtms = [
            op.unrealized_pnl_ex_fee
            for op in open_positions_built
            if op.unrealized_pnl_ex_fee is not None
        ]
        unrealized_mtm: float | None = sum(valid_mtms) if valid_mtms else None

        opt_with_dte = [
            op for op in open_positions_built if op.asset_class == "OPT" and op.dte is not None
        ]
        expiring_soon_count = sum(1 for op in opt_with_dte if (op.dte or 0) <= 7)
        if opt_with_dte:
            earliest = min(opt_with_dte, key=lambda op: (op.dte or 0, op.expiry or ""))
            next_expiry = earliest.expiry
            next_expiry_dte = earliest.dte

        marked_shorts = [
            op
            for op in open_positions_built
            if op.asset_class == "OPT"
            and op.quantity < -_EPS
            and op.cost_basis_ex_fee < -_EPS
            and op.profit_captured_pct is not None
            and op.unrealized_pnl_ex_fee is not None
        ]
        short_credit_sum = sum(abs(op.cost_basis_ex_fee) for op in marked_shorts)
        short_mtm_sum = sum(
            op.unrealized_pnl_ex_fee for op in marked_shorts if op.unrealized_pnl_ex_fee is not None
        )
        avg_credit_captured_pct = (
            round((short_mtm_sum / short_credit_sum) * 100.0, 1)
            if short_credit_sum > _EPS
            else None
        )
        tp50_ready_count = sum(1 for op in marked_shorts if (op.profit_captured_pct or 0.0) >= 50.0)
    else:
        open_count = sum(1 for c in window_campaigns if c.status == "OPEN")
        unrealized_mtm = None

    return LedgerKPIs(
        realized_pnl_ex_fee=realized_total,
        stock_pnl_ex_fee=stock_total,
        total_pnl_ex_fee=total_pnl,
        net_premium_ex_fee=net_premium_total,
        fees=fees_total,
        win_rate_pct=win_rate_pct,
        closed_count=closed_count,
        open_count=open_count,
        roll_count=roll_total,
        unrealized_mtm_ex_fee=unrealized_mtm,
        profit_factor=profit_factor,
        avg_win_ex_fee=avg_win_ex_fee,
        avg_loss_ex_fee=avg_loss_ex_fee,
        expectancy_ex_fee=expectancy_ex_fee,
        max_drawdown_ex_fee=max_drawdown_ex_fee,
        best_campaign_pnl=best_campaign_pnl,
        worst_campaign_pnl=worst_campaign_pnl,
        fee_drag_pct=fee_drag_pct,
        expiring_soon_count=expiring_soon_count,
        next_expiry=next_expiry,
        next_expiry_dte=next_expiry_dte,
        avg_credit_captured_pct=avg_credit_captured_pct,
        tp50_ready_count=tp50_ready_count,
    )
