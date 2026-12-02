"""Main Trade Ledger analytics engine (Polars -> campaigns, breakdowns, chart & MTM)."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

import polars as pl

from src.analytics.ledger.classifier import (
    AggregatedLeg,
    NormalizedExecution,
    NormalizedPosition,
    classify_option_legs,
    format_expiry_short,
    format_strike,
    format_utc_iso,
)
from src.analytics.ledger.models import (
    LedgerAnalyticsReport,
    LedgerBreakdownRow,
    LedgerCampaignRow,
    LedgerChartPoint,
    LedgerExecutionView,
    LedgerGroupBy,
    LedgerKPIs,
    LedgerOpenPositionView,
    LedgerStrategyType,
    LedgerView,
    LedgerWindow,
    MarkSource,
    RollStep,
)
from src.analytics.ledger.rolls import (
    CampaignRecord,
    OptLot,
    StkLot,
    StkRealization,
    UnderlyingLedgerResult,
    build_underlying_ledger,
    resolve_campaign_status,
)
from src.core.time_utils import opt_int
from src.core.time_utils import opt_str as _opt_str
from src.storage.ledger_schema import (
    LedgerAssetClass,
    LedgerEventCode,
    LedgerOpenClose,
    LedgerSide,
    normalize_expiry_yyyymmdd,
    normalize_right_optional,
    normalize_underlying,
    normalize_utc_timestamp,
)

_EPS = 1e-6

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


def compute_window_start(window: LedgerWindow, as_of: datetime) -> datetime | None:
    """Compute inclusive UTC lower bound for `window`, or `None` for `ALL`."""
    as_of_utc = as_of.replace(tzinfo=UTC) if as_of.tzinfo is None else as_of.astimezone(UTC)
    if window == "1W":
        return as_of_utc - timedelta(days=7)
    if window == "1M":
        return as_of_utc - timedelta(days=30)
    if window == "3M":
        return as_of_utc - timedelta(days=90)
    if window == "YTD":
        return datetime(as_of_utc.year, 1, 1, 0, 0, 0, tzinfo=UTC)
    if window == "1Y":
        return as_of_utc - timedelta(days=365)
    return None


def _parse_utc_dt(raw: Any) -> datetime:
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=UTC) if raw.tzinfo is None else raw.astimezone(UTC)
    text = str(raw).strip()
    if text.endswith("Z") and "T" in text and len(text) >= 20:
        try:
            return datetime.fromisoformat(text[:-1] + "+00:00").astimezone(UTC)
        except ValueError:
            pass
    iso = normalize_utc_timestamp(text)
    return datetime.fromisoformat(iso[:-1] + "+00:00").astimezone(UTC)


def _finite_float(value: Any, *, default: float | None = None) -> float | None:
    if value is None:
        return default
    num = float(value)
    return num if math.isfinite(num) else default


def _opt_int(value: Any) -> int | None:
    num = opt_int(value)
    return num if num is not None and num > 0 else None


def _parse_utc_dt_and_iso(raw: Any) -> tuple[datetime, str]:
    if isinstance(raw, str):
        text = raw.strip()
        if (
            len(text) == 20
            and text[4] == "-"
            and text[7] == "-"
            and text[10] == "T"
            and text[13] == ":"
            and text[16] == ":"
            and text[19] == "Z"
            and text.isascii()
        ):
            try:
                dt = datetime(
                    int(text[0:4]),
                    int(text[5:7]),
                    int(text[8:10]),
                    int(text[11:13]),
                    int(text[14:16]),
                    int(text[17:19]),
                    tzinfo=UTC,
                )
                return dt, text
            except ValueError:
                pass
    dt = _parse_utc_dt(raw)
    return dt, format_utc_iso(dt)


def _extract_executions(
    executions_df: pl.DataFrame, as_of_utc: datetime
) -> list[NormalizedExecution]:
    if executions_df.is_empty():
        return []

    sorted_df = executions_df.sort(["executed_at", "exec_id"])
    col_idx = {name: i for i, name in enumerate(sorted_df.columns)}
    i_exec_id = col_idx["exec_id"]
    i_executed_at = col_idx["executed_at"]
    i_underlying = col_idx["underlying"]
    i_asset_class = col_idx["asset_class"]
    i_side = col_idx["side"]
    i_qty = col_idx.get("quantity")
    i_price = col_idx.get("price")
    i_mult = col_idx.get("multiplier")
    i_fx = col_idx.get("fx_rate_to_base")
    i_proceeds = col_idx.get("proceeds")
    i_comm = col_idx.get("commission")
    i_realized_ib = col_idx.get("realized_pnl_ib")
    i_oc = col_idx.get("open_close")
    i_ev = col_idx.get("event_code")
    i_expiry = col_idx.get("expiry")
    i_strike = col_idx.get("strike")
    i_right = col_idx.get("right")
    i_ib_order_id = col_idx.get("ib_order_id")
    i_conid = col_idx.get("conid")
    i_underlying_conid = col_idx.get("underlying_conid")
    i_symbol = col_idx.get("symbol")
    i_source = col_idx.get("source")

    rows: list[NormalizedExecution] = []
    for idx, row in enumerate(sorted_df.iter_rows()):
        dt, executed_at_iso = _parse_utc_dt_and_iso(row[i_executed_at])
        if dt > as_of_utc:
            continue
        underlying = normalize_underlying(str(row[i_underlying]))
        ac_raw = str(row[i_asset_class]).strip().upper()
        asset_class: LedgerAssetClass = "STK" if ac_raw == "STK" else "OPT"
        side_raw = str(row[i_side]).strip().upper()
        side: LedgerSide = "BOT" if side_raw in ("BOT", "BUY") else "SLD"
        qty = _finite_float(row[i_qty] if i_qty is not None else None, default=0.0) or 0.0
        if qty <= _EPS:
            continue
        price = max(
            0.0, _finite_float(row[i_price] if i_price is not None else None, default=0.0) or 0.0
        )
        mult_raw = row[i_mult] if i_mult is not None else None
        mult = int(mult_raw) if mult_raw is not None else (1 if asset_class == "STK" else 100)
        if mult <= 0:
            mult = 1 if asset_class == "STK" else 100
        fx = _finite_float(row[i_fx] if i_fx is not None else None, default=1.0)
        fx_rate = fx if fx is not None and fx > 0.0 else 1.0
        proceeds_raw = _finite_float(row[i_proceeds] if i_proceeds is not None else None)
        if proceeds_raw is None:
            proceeds_raw = (-qty * price * mult) if side == "BOT" else (qty * price * mult)
        commission_raw = abs(
            _finite_float(row[i_comm] if i_comm is not None else None, default=0.0) or 0.0
        )
        realized_ib = _finite_float(row[i_realized_ib] if i_realized_ib is not None else None)
        oc_raw = _opt_str(row[i_oc] if i_oc is not None else None)
        open_close: LedgerOpenClose | None = (
            "O" if oc_raw in ("O", "OPEN") else ("C" if oc_raw in ("C", "CLOSE") else None)
        )
        ev_cell = row[i_ev] if i_ev is not None else None
        ev_raw = str(ev_cell or "TRADE").strip().upper()
        event_code: LedgerEventCode = (
            ev_raw  # type: ignore[assignment]
            if ev_raw in ("TRADE", "EXPIRED", "ASSIGNED", "EXERCISED")
            else "TRADE"
        )
        expiry = (
            normalize_expiry_yyyymmdd(row[i_expiry] if i_expiry is not None else None)
            if asset_class == "OPT"
            else None
        )
        strike = (
            _finite_float(row[i_strike] if i_strike is not None else None)
            if asset_class == "OPT"
            else None
        )
        right = (
            normalize_right_optional(row[i_right] if i_right is not None else None)
            if asset_class == "OPT"
            else None
        )
        if asset_class == "OPT" and (expiry is None or strike is None or right is None):
            continue

        symbol_cell = row[i_symbol] if i_symbol is not None else None
        source_cell = row[i_source] if i_source is not None else None
        rows.append(
            NormalizedExecution(
                exec_id=str(row[i_exec_id]),
                ib_order_id=_opt_str(row[i_ib_order_id] if i_ib_order_id is not None else None),
                conid=_opt_int(row[i_conid] if i_conid is not None else None),
                underlying_conid=_opt_int(
                    row[i_underlying_conid] if i_underlying_conid is not None else None
                ),
                symbol=str(symbol_cell or underlying),
                underlying=underlying,
                asset_class=asset_class,
                expiry=expiry,
                strike=strike,
                right=right,
                multiplier=mult,
                side=side,
                quantity=qty,
                price=price,
                proceeds_ex_fee=proceeds_raw * fx_rate,
                commission_base=commission_raw * fx_rate,
                realized_pnl_ib=(realized_ib * fx_rate) if realized_ib is not None else None,
                open_close=open_close,
                event_code=event_code,
                executed_at=executed_at_iso,
                executed_at_dt=dt,
                source=str(source_cell or "FLEX_IMPORT"),
                seq_index=idx,
            )
        )
    return rows


def _extract_positions(positions_df: pl.DataFrame) -> list[NormalizedPosition]:
    if positions_df.is_empty():
        return []

    rows: list[NormalizedPosition] = []
    for row in positions_df.iter_rows(named=True):
        pos_qty = _finite_float(row.get("position"), default=0.0) or 0.0
        if abs(pos_qty) <= _EPS:
            continue
        underlying = normalize_underlying(str(row["underlying"]))
        ac_raw = str(row["asset_class"]).strip().upper()
        asset_class: LedgerAssetClass = "STK" if ac_raw == "STK" else "OPT"
        mult_raw = row.get("multiplier")
        mult = int(mult_raw) if mult_raw is not None else (1 if asset_class == "STK" else 100)
        if mult <= 0:
            mult = 1 if asset_class == "STK" else 100
        expiry = normalize_expiry_yyyymmdd(row.get("expiry")) if asset_class == "OPT" else None
        strike = _finite_float(row.get("strike")) if asset_class == "OPT" else None
        right = normalize_right_optional(row.get("right")) if asset_class == "OPT" else None
        if asset_class == "OPT" and (expiry is None or strike is None or right is None):
            continue
        mark_raw = _finite_float(row.get("mark_price"))
        mark_price = mark_raw if mark_raw is not None and mark_raw >= 0.0 else None

        rows.append(
            NormalizedPosition(
                conid=_opt_int(row.get("conid")),
                symbol=str(row.get("symbol") or underlying),
                underlying=underlying,
                asset_class=asset_class,
                expiry=expiry,
                strike=strike,
                right=right,
                multiplier=mult,
                position=pos_qty,
                avg_cost=abs(_finite_float(row.get("avg_cost"), default=0.0) or 0.0),
                mark_price=mark_price,
                market_value=_finite_float(row.get("market_value")),
                unrealized_pnl=_finite_float(row.get("unrealized_pnl")),
                source=str(row.get("source") or "FLEX_IMPORT"),
                updated_at=str(row.get("updated_at") or ""),
            )
        )
    return rows


_OptPosKey = tuple[str, str, str, float, Literal["C", "P"]]
_StkPosKey = tuple[str, str, None, None, None]


def _opt_pos_key(
    underlying: str, expiry: str, strike: float, right: Literal["C", "P"]
) -> _OptPosKey:
    return (underlying, "OPT", expiry, round(strike, 6), right)


def _stk_pos_key(underlying: str) -> _StkPosKey:
    return (underlying, "STK", None, None, None)


def _reconcile_gateway_position(
    *,
    pos_row: NormalizedPosition | None,
    latest_lot_at: str,
    net_qty: float,
    cost_basis: float,
    avg_cost_price: float,
    fees: float,
    multiplier: int,
) -> tuple[float, float, float, float]:
    """Reconcile FIFO lot quantity/cost basis against a newer `GATEWAY_LIVE` snapshot."""
    if (
        pos_row is None
        or pos_row.source != "GATEWAY_LIVE"
        or pos_row.updated_at < latest_lot_at
        or abs(pos_row.position - net_qty) <= _EPS
    ):
        return net_qty, cost_basis, avg_cost_price, fees
    if pos_row.position * net_qty > 0 and abs(pos_row.position) <= abs(net_qty):
        scale = pos_row.position / net_qty
        reconciled_cost = cost_basis * scale
        reconciled_fees = fees * scale
        reconciled_qty = pos_row.position
        reconciled_avg = (
            abs(reconciled_cost) / (abs(reconciled_qty) * multiplier) if multiplier > 0 else 0.0
        )
        return reconciled_qty, reconciled_cost, reconciled_avg, reconciled_fees
    reconciled_qty = pos_row.position
    reconciled_avg = pos_row.avg_cost if pos_row.avg_cost > 0 else avg_cost_price
    reconciled_cost = reconciled_qty * reconciled_avg * multiplier
    return reconciled_qty, reconciled_cost, reconciled_avg, fees


def _should_skip_unmatched_position(
    pos_row: NormalizedPosition,
    latest_exec_ts: str | None,
) -> bool:
    """Skip unmatched position rows already seen in executions unless a newer Gateway row exists."""
    if latest_exec_ts is None:
        return False
    return not (pos_row.source == "GATEWAY_LIVE" and pos_row.updated_at > latest_exec_ts)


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
        fmt = "%Y%m%d"
    elif len(text) == 10 and text[4] == "-" and text[7] == "-":
        fmt = "%Y-%m-%d"
    else:
        return None
    try:
        exp_date = datetime.strptime(text, fmt).date()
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
        if pos_row is None and gw_opt_snapshot_ts and latest_opt_activity_at < gw_opt_snapshot_ts:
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
        net_qty, cost_basis, avg_cost_price, fees = _reconcile_gateway_position(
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
        assert (
            pos_row.expiry is not None and pos_row.strike is not None and pos_row.right is not None
        )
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
    active_cc_by_underlying: Mapping[str, str],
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
        if pos_row is None and gw_stk_snapshot_ts and latest_stk_activity_at < gw_stk_snapshot_ts:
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
        net_shares, cost_basis, avg_cost_price, fees = _reconcile_gateway_position(
            pos_row=pos_row,
            latest_lot_at=latest_stk_activity_at,
            net_qty=net_shares,
            cost_basis=cost_basis,
            avg_cost_price=avg_cost_price,
            fees=fees,
            multiplier=1,
        )
        cc_cid = active_cc_by_underlying.get(first_stk.underlying)
        stk_strategy: LedgerStrategyType = (
            "COVERED_CALL" if (cc_cid is not None and net_shares >= 100.0 - _EPS) else "STOCK_LOT"
        )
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
                campaign_id=cc_cid if stk_strategy == "COVERED_CALL" else None,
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
        cc_cid = active_cc_by_underlying.get(pos_row.underlying)
        pos_stk_strategy: LedgerStrategyType = (
            "COVERED_CALL"
            if (cc_cid is not None and pos_row.position >= 100.0 - _EPS)
            else "STOCK_LOT"
        )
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
            assert pos.expiry is not None and pos.strike is not None and pos.right is not None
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

    active_cc_by_underlying: dict[str, str] = {}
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
    if include_stock_gain:
        _append_open_stk_views(
            open_views,
            open_stk_lots_all=open_stk_lots_all,
            pos_stk_map=pos_stk_map,
            active_cc_by_underlying=active_cc_by_underlying,
            gw_stk_snapshot_ts=gw_stk_snapshot_ts,
            live_marks=live_marks,
            latest_stk_exec_at=latest_stk_exec_at,
        )

    open_views.sort(key=lambda p: (p.underlying, p.asset_class, p.expiry or "", p.strike or 0.0))
    return open_views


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


@dataclass(frozen=True, slots=True)
class CompiledLedgerData:
    """Pre-extracted executions/positions and per-underlying FIFO roll-chains."""

    all_execs: tuple[NormalizedExecution, ...]
    all_positions: tuple[NormalizedPosition, ...]
    max_exec_dt: datetime | None
    available_tickers: tuple[str, ...]
    roll_max_gap_hours: float
    by_underlying: Mapping[str, UnderlyingLedgerResult]


def compile_ledger_data(
    executions_df: pl.DataFrame,
    positions_df: pl.DataFrame,
    *,
    roll_max_gap_hours: float = 24.0,
) -> CompiledLedgerData:
    """Extract normalized rows and pre-build per-underlying FIFO roll-chains once."""
    all_execs = tuple(_extract_executions(executions_df, datetime.max.replace(tzinfo=UTC)))
    all_positions = tuple(_extract_positions(positions_df))
    max_exec_dt = max((ex.executed_at_dt for ex in all_execs), default=None)
    available_tickers = tuple(
        sorted({ex.underlying for ex in all_execs} | {pos.underlying for pos in all_positions})
    )
    execs_by_u: dict[str, list[NormalizedExecution]] = defaultdict(list)
    for ex in all_execs:
        execs_by_u[ex.underlying].append(ex)
    pos_stk_by_u: dict[str, float] = {}
    for pos in all_positions:
        if pos.asset_class == "STK":
            pos_stk_by_u[pos.underlying] = pos_stk_by_u.get(pos.underlying, 0.0) + pos.position
    by_underlying: dict[str, UnderlyingLedgerResult] = {}
    for u, u_execs in sorted(execs_by_u.items()):
        by_underlying[u] = build_underlying_ledger(
            u,
            u_execs,
            pos_stk_by_u.get(u),
            roll_max_gap_hours=roll_max_gap_hours,
        )
    return CompiledLedgerData(
        all_execs=all_execs,
        all_positions=all_positions,
        max_exec_dt=max_exec_dt,
        available_tickers=available_tickers,
        roll_max_gap_hours=roll_max_gap_hours,
        by_underlying=by_underlying,
    )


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


def build_ledger_report(
    executions_df: pl.DataFrame,
    positions_df: pl.DataFrame,
    *,
    window: LedgerWindow = "1M",
    ticker: str = "ALL",
    group_by: LedgerGroupBy = "campaigns",
    view: LedgerView = "realized",
    include_stock_gain: bool = False,
    roll_max_gap_hours: float = 24.0,
    live_marks: dict[int, float] | None = None,
    as_of: datetime | None = None,
    compiled: CompiledLedgerData | None = None,
) -> LedgerAnalyticsReport:
    """Run Trade Ledger classification, FIFO/roll stitching, windowing, and MTM valuation."""
    resolved_as_of = as_of if as_of is not None else datetime.now(UTC)
    as_of_utc = (
        resolved_as_of.replace(tzinfo=UTC)
        if resolved_as_of.tzinfo is None
        else resolved_as_of.astimezone(UTC)
    )
    window_start = compute_window_start(window, as_of_utc)

    raw_ticker = ticker.strip().upper()
    ticker_norm = "ALL" if raw_ticker in ("", "ALL") else normalize_underlying(raw_ticker)

    use_compiled = (
        compiled is not None
        and abs(compiled.roll_max_gap_hours - roll_max_gap_hours) <= 1e-9
        and (compiled.max_exec_dt is None or as_of_utc >= compiled.max_exec_dt)
    )
    compiled_data = compiled if use_compiled else None
    if compiled_data is not None:
        all_execs = compiled_data.all_execs
        all_positions = compiled_data.all_positions
        available_tickers = list(compiled_data.available_tickers)
    else:
        all_execs = tuple(_extract_executions(executions_df, as_of_utc))
        all_positions = tuple(_extract_positions(positions_df))
        available_tickers = sorted(
            {ex.underlying for ex in all_execs} | {pos.underlying for pos in all_positions}
        )

    filtered_execs = (
        list(all_execs)
        if ticker_norm == "ALL"
        else [ex for ex in all_execs if ex.underlying == ticker_norm]
    )
    filtered_positions = (
        list(all_positions)
        if ticker_norm == "ALL"
        else [pos for pos in all_positions if pos.underlying == ticker_norm]
    )

    latest_opt_exec_at: dict[_OptPosKey, str] = {}
    latest_stk_exec_at: dict[_StkPosKey, str] = {}
    for ex in filtered_execs:
        if ex.asset_class == "OPT":
            if ex.expiry is not None and ex.strike is not None and ex.right is not None:
                opt_key = _opt_pos_key(ex.underlying, ex.expiry, ex.strike, ex.right)
                prev_opt_ts = latest_opt_exec_at.get(opt_key)
                if prev_opt_ts is None or ex.executed_at > prev_opt_ts:
                    latest_opt_exec_at[opt_key] = ex.executed_at
        else:
            stk_key = _stk_pos_key(ex.underlying)
            prev_stk_ts = latest_stk_exec_at.get(stk_key)
            if prev_stk_ts is None or ex.executed_at > prev_stk_ts:
                latest_stk_exec_at[stk_key] = ex.executed_at

    execs_by_u: dict[str, list[NormalizedExecution]] = defaultdict(list)
    for ex in filtered_execs:
        execs_by_u[ex.underlying].append(ex)

    pos_stk_by_u: dict[str, float] = {}
    for pos in filtered_positions:
        if pos.asset_class == "STK":
            pos_stk_by_u[pos.underlying] = pos_stk_by_u.get(pos.underlying, 0.0) + pos.position

    underlyings = sorted(set(execs_by_u) | {pos.underlying for pos in filtered_positions})

    all_campaigns: list[CampaignRecord] = []
    campaigns_by_id: dict[str, CampaignRecord] = {}
    open_opt_lots_all: list[OptLot] = []
    open_stk_lots_all: list[StkLot] = []
    all_stk_realizations: list[StkRealization] = []
    exec_attribution: dict[str, tuple[float, LedgerStrategyType, str | None]] = {}

    for u in underlyings:
        u_execs = execs_by_u.get(u, [])
        if not u_execs:
            continue
        if compiled_data is not None:
            res = compiled_data.by_underlying.get(u)
            if res is None:
                continue
        else:
            u_pos_stk = pos_stk_by_u.get(u)
            res = build_underlying_ledger(
                u,
                u_execs,
                u_pos_stk,
                roll_max_gap_hours=roll_max_gap_hours,
            )
        all_campaigns.extend(res.campaigns)
        for camp in res.campaigns:
            campaigns_by_id[camp.campaign_id] = camp
        open_opt_lots_all.extend(res.open_opt_lots)
        open_stk_lots_all.extend(res.open_stk_lots)
        all_stk_realizations.extend(res.stk_realizations)
        for eid, attr in res.exec_attribution.items():
            exec_attribution[eid] = (
                attr.realized_pnl_ex_fee,
                attr.strategy_type,
                attr.campaign_id,
            )

    open_lots_by_camp: dict[str, list[OptLot]] = defaultdict(list)
    for lot in open_opt_lots_all:
        if lot.campaign_id:
            open_lots_by_camp[lot.campaign_id].append(lot)

    campaign_open_contracts_map: dict[str, float] = {}
    for camp in all_campaigns:
        lots = open_lots_by_camp.get(camp.campaign_id, [])
        by_leg: dict[tuple[tuple[str, str, float, Literal["C", "P"]], str], float] = defaultdict(
            float
        )
        for lot in lots:
            if lot.remaining_qty > _EPS:
                by_leg[(lot.contract_key, lot.direction)] += lot.remaining_qty
        campaign_open_contracts_map[camp.campaign_id] = max(by_leg.values()) if by_leg else 0.0

    open_positions_built: list[LedgerOpenPositionView] = []
    camp_mtm_sums: dict[str, float] = {}
    if view == "open_mtm":
        open_positions_built = _build_open_positions(
            open_opt_lots_all=open_opt_lots_all,
            open_stk_lots_all=open_stk_lots_all,
            positions_list=filtered_positions,
            campaigns_by_id=campaigns_by_id,
            campaign_open_contracts_map=campaign_open_contracts_map,
            include_stock_gain=include_stock_gain,
            live_marks=live_marks,
            latest_opt_exec_at=latest_opt_exec_at,
            latest_stk_exec_at=latest_stk_exec_at,
            as_of_date=as_of_utc.date(),
        )
        mtm_acc: dict[str, list[float]] = defaultdict(list)
        for op in open_positions_built:
            if op.campaign_id is not None and op.unrealized_pnl_ex_fee is not None:
                mtm_acc[op.campaign_id].append(op.unrealized_pnl_ex_fee)
        for cid, vals in mtm_acc.items():
            camp_mtm_sums[cid] = sum(vals)

    def _in_window(dt: datetime) -> bool:
        return window_start is None or (window_start <= dt <= as_of_utc)

    stk_reals_by_camp: dict[str, list[StkRealization]] = defaultdict(list)
    standalone_stk_by_u: dict[str, list[StkRealization]] = defaultdict(list)
    for real in all_stk_realizations:
        if not _in_window(real.close_executed_at_dt):
            continue
        if real.campaign_id is not None:
            stk_reals_by_camp[real.campaign_id].append(real)
        else:
            standalone_stk_by_u[real.underlying].append(real)

    daily_pnl: dict[str, float] = defaultdict(float)
    daily_premium: dict[str, float] = defaultdict(float)
    daily_fees: dict[str, float] = defaultdict(float)

    window_campaigns = _build_window_campaigns(
        all_campaigns,
        stk_reals_by_camp=stk_reals_by_camp,
        campaign_open_contracts_map=campaign_open_contracts_map,
        camp_mtm_sums=camp_mtm_sums,
        include_stock_gain=include_stock_gain,
        view=view,
        compiled_mode=compiled_data is not None,
        in_window=_in_window,
        daily_pnl=daily_pnl,
        daily_premium=daily_premium,
        daily_fees=daily_fees,
    )

    if include_stock_gain:
        _append_standalone_stock_campaigns(
            window_campaigns,
            standalone_stk_by_u=standalone_stk_by_u,
            filtered_positions=filtered_positions,
            open_stk_lots_all=open_stk_lots_all,
            latest_stk_exec_at=latest_stk_exec_at,
            in_window=_in_window,
            daily_pnl=daily_pnl,
            daily_fees=daily_fees,
        )

    window_campaigns.sort(key=lambda c: (c.last_activity_at, c.campaign_id), reverse=True)

    breakdowns = _build_ledger_breakdowns(window_campaigns, group_by)
    execution_views = (
        _build_execution_views(
            filtered_execs,
            exec_attribution,
            include_stock_gain=include_stock_gain,
            in_window=_in_window,
        )
        if group_by == "executions"
        else []
    )
    chart_points = _build_ledger_chart_points(daily_pnl, daily_premium, daily_fees)
    kpis = _build_ledger_kpis(
        window_campaigns=window_campaigns,
        all_campaigns=all_campaigns,
        campaign_open_contracts_map=campaign_open_contracts_map,
        open_positions_built=open_positions_built,
        view=view,
        chart_points=chart_points,
    )

    return LedgerAnalyticsReport(
        as_of=format_utc_iso(as_of_utc),
        window=window,
        window_start=format_utc_iso(window_start) if window_start else None,
        ticker=ticker_norm,
        group_by=group_by,
        view=view,
        include_stock_gain=include_stock_gain,
        available_tickers=available_tickers,
        kpis=kpis,
        campaigns=window_campaigns,
        breakdowns=breakdowns,
        executions=execution_views,
        open_positions=open_positions_built if view == "open_mtm" else [],
        chart_points=chart_points,
    )
