"""Open option/stock position MTM valuation and Gateway snapshot reconciliation."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Literal

from src.analytics.ledger.classifier import (
    AggregatedLeg,
    NormalizedPosition,
    classify_option_legs,
)
from src.analytics.ledger.extract import _EPS, _finite_float, _parse_utc_dt
from src.analytics.ledger.models import LedgerOpenPositionView, LedgerStrategyType, MarkSource
from src.analytics.ledger.rolls import CampaignRecord, OptLot, StkLot
from src.core.time_utils import opt_str as _opt_str
from src.storage.ledger_schema import LedgerAssetClass

_OptPosKey = tuple[str, str, str, float, Literal["C", "P"]]
_StkPosKey = tuple[str, str, None, None, None]


def _opt_pos_key(
    underlying: str, expiry: str, strike: float, right: Literal["C", "P"]
) -> _OptPosKey:
    return (underlying, "OPT", expiry, round(strike, 6), right)


def _stk_pos_key(underlying: str) -> _StkPosKey:
    return (underlying, "STK", None, None, None)


def _ts_ge(a: str, b: str) -> bool:
    if not a:
        return False
    if not b:
        return True
    try:
        return _parse_utc_dt(a) >= _parse_utc_dt(b)
    except ValueError:
        return a >= b


def _ts_gt(a: str, b: str) -> bool:
    if not a:
        return False
    if not b:
        return True
    try:
        return _parse_utc_dt(a) > _parse_utc_dt(b)
    except ValueError:
        return a > b


def _ts_lt(a: str, b: str) -> bool:
    if not b:
        return False
    if not a:
        return True
    try:
        return _parse_utc_dt(a) < _parse_utc_dt(b)
    except ValueError:
        return a < b


def _reconcile_position_snapshot(
    *,
    pos_row: NormalizedPosition | None,
    latest_lot_at: str,
    net_qty: float,
    cost_basis: float,
    avg_cost_price: float,
    fees: float,
    multiplier: int,
) -> tuple[float, float, float, float]:
    """Reconcile FIFO lot quantity/cost basis against a broker position snapshot."""
    if (
        pos_row is None
        or not pos_row.updated_at
        or not _ts_ge(pos_row.updated_at, latest_lot_at)
        or abs(pos_row.position - net_qty) <= _EPS
    ):
        return net_qty, cost_basis, avg_cost_price, fees
    reconciled_qty = pos_row.position
    same_dir_scale_down = pos_row.position * net_qty > 0 and abs(pos_row.position) <= abs(net_qty)
    if same_dir_scale_down and pos_row.avg_cost <= _EPS:
        scale = pos_row.position / net_qty
        reconciled_cost = cost_basis * scale
        reconciled_fees = fees * scale
        reconciled_avg = (
            abs(reconciled_cost) / (abs(reconciled_qty) * multiplier) if multiplier > 0 else 0.0
        )
        return reconciled_qty, reconciled_cost, reconciled_avg, reconciled_fees
    if pos_row.avg_cost > _EPS:
        reconciled_avg = pos_row.avg_cost
        reconciled_cost = reconciled_qty * reconciled_avg * multiplier
        reconciled_fees = (
            fees * min(1.0, abs(pos_row.position / net_qty))
            if pos_row.position * net_qty > 0 and abs(net_qty) > _EPS
            else fees
        )
        return reconciled_qty, reconciled_cost, reconciled_avg, reconciled_fees
    reconciled_avg = avg_cost_price
    reconciled_cost = reconciled_qty * reconciled_avg * multiplier
    return reconciled_qty, reconciled_cost, reconciled_avg, fees


def _should_skip_unmatched_position(
    pos_row: NormalizedPosition,
    latest_exec_ts: str | None,
) -> bool:
    """Skip unmatched position rows already seen in executions unless a newer snapshot exists."""
    if not latest_exec_ts:
        return False
    return not (bool(pos_row.updated_at) and _ts_gt(pos_row.updated_at, latest_exec_ts))


def _resolve_mark(
    conid: int | None,
    pos_row: NormalizedPosition | None,
    live_marks: dict[int, float] | None,
) -> tuple[float | None, MarkSource]:
    if live_marks is not None and conid is not None and conid in live_marks:
        live_val = _finite_float(live_marks[conid])
        if live_val is not None and live_val >= 0.0:
            return live_val, "LIVE_GATEWAY"
    if pos_row is not None and pos_row.mark_price is not None and pos_row.mark_price >= 0.0:
        return pos_row.mark_price, "FLEX_MARK"
    return None, "NONE"


def _compute_dte(expiry: str | None, as_of_date: date) -> int | None:
    if not expiry:
        return None
    text = expiry.strip()
    if len(text) == 8 and text.isdigit():
        iso = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    elif len(text) == 10 and text[4] == "-" and text[7] == "-":
        iso = text
    else:
        return None
    try:
        exp_date = date.fromisoformat(iso)
    except ValueError:
        return None
    return max(0, (exp_date - as_of_date).days)


def _compute_profit_captured_pct(
    asset_class: LedgerAssetClass,
    quantity: float,
    cost_basis_ex_fee: float,
    unrealized_pnl_ex_fee: float | None,
) -> float | None:
    if unrealized_pnl_ex_fee is None:
        return None
    if asset_class == "OPT" and quantity < -_EPS and cost_basis_ex_fee < -_EPS:
        return round((unrealized_pnl_ex_fee / abs(cost_basis_ex_fee)) * 100.0, 1)
    if cost_basis_ex_fee > _EPS:
        return round((unrealized_pnl_ex_fee / cost_basis_ex_fee) * 100.0, 1)
    return None


def _append_open_opt_lot_views(
    open_views: list[LedgerOpenPositionView],
    matched_opt_keys: set[_OptPosKey],
    *,
    open_opt_lots_all: Sequence[OptLot],
    pos_opt_map: Mapping[_OptPosKey, NormalizedPosition],
    pos_stk_map: Mapping[_StkPosKey, NormalizedPosition],
    campaigns_by_id: Mapping[str, CampaignRecord],
    gw_opt_snapshot_ts: str,
    live_marks: dict[int, float] | None,
    latest_opt_exec_at: Mapping[_OptPosKey, str] | None,
    as_of_date: date,
) -> None:
    opt_groups: dict[_OptPosKey, list[OptLot]] = defaultdict(list)
    for lot in open_opt_lots_all:
        opt_groups[_opt_pos_key(lot.underlying, lot.expiry, lot.strike, lot.right)].append(lot)

    for key, lots in sorted(opt_groups.items()):
        net_qty = sum(
            lot.remaining_qty if lot.direction == "LONG" else -lot.remaining_qty for lot in lots
        )
        if abs(net_qty) <= _EPS:
            continue
        matched_opt_keys.add(key)
        pos_row = pos_opt_map.get(key)
        latest_lot_opened_at = max(lot.opened_at for lot in lots)
        latest_opt_activity_at = max(
            latest_lot_opened_at,
            latest_opt_exec_at.get(key, "") if latest_opt_exec_at else "",
        )
        if (
            pos_row is None
            and gw_opt_snapshot_ts
            and _ts_lt(latest_opt_activity_at, gw_opt_snapshot_ts)
        ):
            continue
        first = lots[0]
        mult = first.multiplier
        conid = (pos_row.conid if pos_row is not None else None) or next(
            (lot.conid for lot in lots if lot.conid is not None), None
        )
        cost_basis = -sum(
            lot.open_cashflow_total * (lot.remaining_qty / lot.initial_qty)
            for lot in lots
            if lot.initial_qty > _EPS
        )
        avg_cost_price = abs(cost_basis) / (abs(net_qty) * mult) if mult > 0 else 0.0
        fees = sum(lot.open_fee_remaining for lot in lots)
        raw_net_qty = net_qty
        net_qty, cost_basis, avg_cost_price, fees = _reconcile_position_snapshot(
            pos_row=pos_row,
            latest_lot_at=latest_opt_activity_at,
            net_qty=net_qty,
            cost_basis=cost_basis,
            avg_cost_price=avg_cost_price,
            fees=fees,
            multiplier=mult,
        )

        direction_preserved = net_qty * raw_net_qty > 0
        camp_ids = {lot.campaign_id for lot in lots if lot.campaign_id}
        campaign_id = (
            (
                next(iter(camp_ids))
                if len(camp_ids) == 1
                else (next(iter(sorted(camp_ids))) if camp_ids else None)
            )
            if direction_preserved
            else None
        )
        if direction_preserved and campaign_id is not None and campaign_id in campaigns_by_id:
            strategy_type = campaigns_by_id[campaign_id].strategy_type
        else:
            stk_anchor = pos_stk_map.get(_stk_pos_key(first.underlying))
            avail_shares = stk_anchor.position if stk_anchor is not None else 0.0
            strategy_type = classify_option_legs(
                [
                    AggregatedLeg(
                        underlying=first.underlying,
                        expiry=first.expiry,
                        strike=first.strike,
                        right=first.right,
                        side="BOT" if net_qty > 0 else "SLD",
                        quantity=abs(net_qty),
                        price=avg_cost_price,
                        cashflow_ex_fee=-cost_basis,
                        fees=fees,
                        multiplier=mult,
                        conid=conid,
                        symbol=first.symbol,
                    )
                ],
                available_stk_shares=avail_shares,
            )

        mark_price, mark_source = _resolve_mark(conid, pos_row, live_marks)
        market_value = (net_qty * mark_price * mult) if mark_price is not None else None
        unrealized = (market_value - cost_basis) if market_value is not None else None
        pos_key = f"OPT:{first.underlying}:{first.expiry}:{first.strike:g}:{first.right}"

        open_views.append(
            LedgerOpenPositionView(
                position_key=pos_key,
                underlying=first.underlying,
                asset_class="OPT",
                strategy_type=strategy_type,
                symbol=pos_row.symbol if pos_row is not None else first.symbol,
                expiry=first.expiry,
                strike=first.strike,
                right=first.right,
                quantity=net_qty,
                avg_cost_price=avg_cost_price,
                mark_price=mark_price,
                mark_source=mark_source,
                cost_basis_ex_fee=cost_basis,
                market_value=market_value,
                unrealized_pnl_ex_fee=unrealized,
                fees=fees,
                campaign_id=campaign_id,
                conid=conid,
                opened_at=min(lot.opened_at for lot in lots),
                dte=_compute_dte(first.expiry, as_of_date),
                profit_captured_pct=_compute_profit_captured_pct(
                    "OPT", net_qty, cost_basis, unrealized
                ),
            )
        )


def _append_unmatched_opt_position_views(
    open_views: list[LedgerOpenPositionView],
    matched_opt_keys: set[_OptPosKey],
    *,
    pos_opt_map: Mapping[_OptPosKey, NormalizedPosition],
    pos_stk_map: Mapping[_StkPosKey, NormalizedPosition],
    live_marks: dict[int, float] | None,
    latest_opt_exec_at: Mapping[_OptPosKey, str] | None,
    as_of_date: date,
) -> None:
    for key, pos_row in sorted(pos_opt_map.items()):
        if key in matched_opt_keys:
            continue
        if _should_skip_unmatched_position(
            pos_row, latest_opt_exec_at.get(key) if latest_opt_exec_at else None
        ):
            continue
        if pos_row.expiry is None or pos_row.strike is None or pos_row.right is None:
            continue
        stk_anchor = pos_stk_map.get(_stk_pos_key(pos_row.underlying))
        avail_shares = stk_anchor.position if stk_anchor is not None else 0.0
        strategy_type = classify_option_legs(
            [
                AggregatedLeg(
                    underlying=pos_row.underlying,
                    expiry=pos_row.expiry,
                    strike=pos_row.strike,
                    right=pos_row.right,
                    side="BOT" if pos_row.position > 0 else "SLD",
                    quantity=abs(pos_row.position),
                    price=pos_row.avg_cost,
                    cashflow_ex_fee=-pos_row.position * pos_row.avg_cost * pos_row.multiplier,
                    fees=0.0,
                    multiplier=pos_row.multiplier,
                    conid=pos_row.conid,
                    symbol=pos_row.symbol,
                )
            ],
            available_stk_shares=avail_shares,
        )
        cost_basis = pos_row.position * pos_row.avg_cost * pos_row.multiplier
        mark_price, mark_source = _resolve_mark(pos_row.conid, pos_row, live_marks)
        market_value = (
            (pos_row.position * mark_price * pos_row.multiplier) if mark_price is not None else None
        )
        unrealized = (market_value - cost_basis) if market_value is not None else None
        pos_key = f"OPT:{pos_row.underlying}:{pos_row.expiry}:{pos_row.strike:g}:{pos_row.right}"
        open_views.append(
            LedgerOpenPositionView(
                position_key=pos_key,
                underlying=pos_row.underlying,
                asset_class="OPT",
                strategy_type=strategy_type,
                symbol=pos_row.symbol,
                expiry=pos_row.expiry,
                strike=pos_row.strike,
                right=pos_row.right,
                quantity=pos_row.position,
                avg_cost_price=pos_row.avg_cost,
                mark_price=mark_price,
                mark_source=mark_source,
                cost_basis_ex_fee=cost_basis,
                market_value=market_value,
                unrealized_pnl_ex_fee=unrealized,
                fees=0.0,
                campaign_id=None,
                conid=pos_row.conid,
                opened_at=_opt_str(pos_row.updated_at),
                dte=_compute_dte(pos_row.expiry, as_of_date),
                profit_captured_pct=_compute_profit_captured_pct(
                    "OPT", pos_row.position, cost_basis, unrealized
                ),
            )
        )


def _append_open_stk_views(
    open_views: list[LedgerOpenPositionView],
    *,
    open_stk_lots_all: Sequence[StkLot],
    pos_stk_map: Mapping[_StkPosKey, NormalizedPosition],
    campaigns_by_id: Mapping[str, CampaignRecord],
    active_cc_by_underlying: Mapping[str, str | None],
    include_standalone_open_stocks: bool,
    gw_stk_snapshot_ts: str,
    live_marks: dict[int, float] | None,
    latest_stk_exec_at: Mapping[_StkPosKey, str] | None,
) -> None:
    matched_stk_keys: set[_StkPosKey] = set()
    stk_groups: dict[_StkPosKey, list[StkLot]] = defaultdict(list)
    for stk_lot in open_stk_lots_all:
        stk_groups[_stk_pos_key(stk_lot.underlying)].append(stk_lot)

    for stk_key, stk_lots in sorted(stk_groups.items()):
        net_shares = sum(
            sl.remaining_qty if sl.direction == "LONG" else -sl.remaining_qty for sl in stk_lots
        )
        if abs(net_shares) <= _EPS:
            continue
        matched_stk_keys.add(stk_key)
        first_stk = stk_lots[0]
        pos_row = pos_stk_map.get(stk_key)
        latest_stk_lot_at = max(sl.executed_at for sl in stk_lots)
        latest_stk_activity_at = max(
            latest_stk_lot_at,
            latest_stk_exec_at.get(stk_key, "") if latest_stk_exec_at else "",
        )
        if (
            pos_row is None
            and gw_stk_snapshot_ts
            and _ts_lt(latest_stk_activity_at, gw_stk_snapshot_ts)
        ):
            continue
        conid = (pos_row.conid if pos_row is not None else None) or next(
            (sl.conid for sl in stk_lots if sl.conid is not None), None
        )
        cost_basis = -sum(
            sl.open_cashflow_total * (sl.remaining_qty / sl.initial_qty)
            for sl in stk_lots
            if sl.initial_qty > _EPS
        )
        avg_cost_price = abs(cost_basis) / abs(net_shares)
        fees = sum(sl.open_fee_remaining for sl in stk_lots)
        net_shares, cost_basis, avg_cost_price, fees = _reconcile_position_snapshot(
            pos_row=pos_row,
            latest_lot_at=latest_stk_activity_at,
            net_qty=net_shares,
            cost_basis=cost_basis,
            avg_cost_price=avg_cost_price,
            fees=fees,
            multiplier=1,
        )
        has_active_cc = first_stk.underlying in active_cc_by_underlying
        cc_cid = active_cc_by_underlying.get(first_stk.underlying)
        assigned_cids = sorted(
            {sl.assigned_campaign_id for sl in stk_lots if sl.assigned_campaign_id}
        )
        has_assigned_lot = bool(assigned_cids) or any(
            sl.open_event_code in ("ASSIGNED", "EXERCISED") for sl in stk_lots
        )
        if has_active_cc and net_shares >= 100.0 - _EPS:
            stk_strategy: LedgerStrategyType = "COVERED_CALL"
            stk_cid: str | None = cc_cid
            is_option_linked = True
        elif has_assigned_lot:
            stk_cid = assigned_cids[0] if assigned_cids else None
            stk_strategy = (
                campaigns_by_id[stk_cid].strategy_type
                if (stk_cid and stk_cid in campaigns_by_id)
                else "STOCK_LOT"
            )
            is_option_linked = True
        else:
            stk_strategy = "STOCK_LOT"
            stk_cid = None
            is_option_linked = False
        if not include_standalone_open_stocks and not is_option_linked:
            continue
        mark_price, mark_source = _resolve_mark(conid, pos_row, live_marks)
        market_value = (net_shares * mark_price) if mark_price is not None else None
        unrealized = (market_value - cost_basis) if market_value is not None else None

        open_views.append(
            LedgerOpenPositionView(
                position_key=f"STK:{first_stk.underlying}",
                underlying=first_stk.underlying,
                asset_class="STK",
                strategy_type=stk_strategy,
                symbol=pos_row.symbol if pos_row is not None else first_stk.symbol,
                expiry=None,
                strike=None,
                right=None,
                quantity=net_shares,
                avg_cost_price=avg_cost_price,
                mark_price=mark_price,
                mark_source=mark_source,
                cost_basis_ex_fee=cost_basis,
                market_value=market_value,
                unrealized_pnl_ex_fee=unrealized,
                fees=fees,
                campaign_id=stk_cid,
                conid=conid,
                opened_at=min(sl.executed_at for sl in stk_lots),
                dte=None,
                profit_captured_pct=_compute_profit_captured_pct(
                    "STK", net_shares, cost_basis, unrealized
                ),
            )
        )

    for stk_key, pos_row in sorted(pos_stk_map.items()):
        if stk_key in matched_stk_keys:
            continue
        if _should_skip_unmatched_position(
            pos_row, latest_stk_exec_at.get(stk_key) if latest_stk_exec_at else None
        ):
            continue
        has_active_cc = pos_row.underlying in active_cc_by_underlying
        cc_cid = active_cc_by_underlying.get(pos_row.underlying)
        is_option_linked = has_active_cc and pos_row.position >= 100.0 - _EPS
        if not include_standalone_open_stocks and not is_option_linked:
            continue
        pos_stk_strategy: LedgerStrategyType = "COVERED_CALL" if is_option_linked else "STOCK_LOT"
        cost_basis = pos_row.position * pos_row.avg_cost * pos_row.multiplier
        mark_price, mark_source = _resolve_mark(pos_row.conid, pos_row, live_marks)
        market_value = (
            (pos_row.position * mark_price * pos_row.multiplier) if mark_price is not None else None
        )
        unrealized = (market_value - cost_basis) if market_value is not None else None
        open_views.append(
            LedgerOpenPositionView(
                position_key=f"STK:{pos_row.underlying}",
                underlying=pos_row.underlying,
                asset_class="STK",
                strategy_type=pos_stk_strategy,
                symbol=pos_row.symbol,
                expiry=None,
                strike=None,
                right=None,
                quantity=pos_row.position,
                avg_cost_price=pos_row.avg_cost,
                mark_price=mark_price,
                mark_source=mark_source,
                cost_basis_ex_fee=cost_basis,
                market_value=market_value,
                unrealized_pnl_ex_fee=unrealized,
                fees=0.0,
                campaign_id=cc_cid if pos_stk_strategy == "COVERED_CALL" else None,
                conid=pos_row.conid,
                opened_at=_opt_str(pos_row.updated_at),
                dte=None,
                profit_captured_pct=_compute_profit_captured_pct(
                    "STK", pos_row.position, cost_basis, unrealized
                ),
            )
        )


def _build_open_positions(
    *,
    open_opt_lots_all: list[OptLot],
    open_stk_lots_all: list[StkLot],
    positions_list: list[NormalizedPosition],
    campaigns_by_id: dict[str, CampaignRecord],
    campaign_open_contracts_map: dict[str, float],
    include_stock_gain: bool,
    include_standalone_open_stocks: bool = False,
    live_marks: dict[int, float] | None,
    latest_opt_exec_at: dict[_OptPosKey, str] | None = None,
    latest_stk_exec_at: dict[_StkPosKey, str] | None = None,
    as_of_date: date | None = None,
) -> list[LedgerOpenPositionView]:
    resolved_as_of_date = as_of_date if as_of_date is not None else datetime.now(UTC).date()
    pos_opt_map: dict[_OptPosKey, NormalizedPosition] = {}
    pos_stk_map: dict[_StkPosKey, NormalizedPosition] = {}
    for pos in positions_list:
        if pos.asset_class == "OPT":
            if pos.expiry is None or pos.strike is None or pos.right is None:
                continue
            pos_opt_map[_opt_pos_key(pos.underlying, pos.expiry, pos.strike, pos.right)] = pos
        else:
            pos_stk_map[_stk_pos_key(pos.underlying)] = pos

    gw_opt_snapshot_ts = max(
        (
            p.updated_at
            for p in positions_list
            if p.source == "GATEWAY_LIVE" and p.asset_class == "OPT" and p.updated_at
        ),
        default="",
    )
    gw_stk_snapshot_ts = max(
        (
            p.updated_at
            for p in positions_list
            if p.source == "GATEWAY_LIVE" and p.asset_class == "STK" and p.updated_at
        ),
        default="",
    )

    active_cc_by_underlying: dict[str, str | None] = {}
    for camp in campaigns_by_id.values():
        if (
            camp.strategy_type == "COVERED_CALL"
            and campaign_open_contracts_map.get(camp.campaign_id, 0.0) > _EPS
            and camp.underlying not in active_cc_by_underlying
        ):
            active_cc_by_underlying[camp.underlying] = camp.campaign_id

    open_views: list[LedgerOpenPositionView] = []
    matched_opt_keys: set[_OptPosKey] = set()

    _append_open_opt_lot_views(
        open_views,
        matched_opt_keys,
        open_opt_lots_all=open_opt_lots_all,
        pos_opt_map=pos_opt_map,
        pos_stk_map=pos_stk_map,
        campaigns_by_id=campaigns_by_id,
        gw_opt_snapshot_ts=gw_opt_snapshot_ts,
        live_marks=live_marks,
        latest_opt_exec_at=latest_opt_exec_at,
        as_of_date=resolved_as_of_date,
    )
    _append_unmatched_opt_position_views(
        open_views,
        matched_opt_keys,
        pos_opt_map=pos_opt_map,
        pos_stk_map=pos_stk_map,
        live_marks=live_marks,
        latest_opt_exec_at=latest_opt_exec_at,
        as_of_date=resolved_as_of_date,
    )
    for opt_view in open_views:
        if (
            opt_view.asset_class == "OPT"
            and opt_view.strategy_type == "COVERED_CALL"
            and opt_view.underlying not in active_cc_by_underlying
        ):
            active_cc_by_underlying[opt_view.underlying] = opt_view.campaign_id
    if include_stock_gain:
        _append_open_stk_views(
            open_views,
            open_stk_lots_all=open_stk_lots_all,
            pos_stk_map=pos_stk_map,
            campaigns_by_id=campaigns_by_id,
            active_cc_by_underlying=active_cc_by_underlying,
            include_standalone_open_stocks=include_standalone_open_stocks,
            gw_stk_snapshot_ts=gw_stk_snapshot_ts,
            live_marks=live_marks,
            latest_stk_exec_at=latest_stk_exec_at,
        )

    open_views.sort(key=lambda p: (p.underlying, p.asset_class, p.expiry or "", p.strike or 0.0))
    return open_views
