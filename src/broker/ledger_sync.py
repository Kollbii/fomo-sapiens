"""Opt-in read-only IBKR Gateway execution/position sync and bounded mark-price refresh."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from ib_async import Contract, ExecutionFilter, Option, Stock

from src.broker.client import IBKRBrokerClient, SleepFn, poll_until
from src.broker.corridor.lines import BurstPacer
from src.broker.corridor.quotes import compute_mid
from src.broker.fetcher import PAGE_PACING_PAUSE_SEC
from src.core.exceptions import ConfigurationError, PacingViolationError
from src.core.time_utils import parse_utc_iso
from src.storage.ledger_schema import (
    AccountSummarySnapshot,
    LedgerEventCode,
    LedgerExecutionRow,
    LedgerPositionRow,
    LedgerSide,
    compute_signed_proceeds,
    normalize_expiry_yyyymmdd,
    normalize_right_optional,
    normalize_underlying,
    normalize_utc_timestamp,
    sanitize_optional_conid,
    sanitize_signed_float,
    synthesize_exec_id,
)
from src.storage.schema import INT_SENTINEL, sanitize_price

logger = logging.getLogger(__name__)

MAX_MARK_CONTRACTS = 60
MARK_PACING_CHUNK_SIZE = 20
EMPTY_MARK_FALLBACK_THRESHOLD = 0.80
_ALLOWED_SEC_TYPES: frozenset[str] = frozenset({"OPT", "STK"})


def _normalize_gateway_side(raw: Any, quantity: float) -> LedgerSide:
    text = str(raw or "").strip().upper()
    if text in {"BOT", "BUY"}:
        return "BOT"
    if text in {"SLD", "SELL"}:
        return "SLD"
    return "BOT" if quantity >= 0.0 else "SLD"


def _is_blank_commission_report(report: Any) -> bool:
    """Return True when a Gateway `CommissionReport` is missing or unpopulated."""
    if report is None:
        return True
    comm_exec_id = str(getattr(report, "execId", "") or "").strip()
    raw_comm = sanitize_signed_float(getattr(report, "commission", None))
    raw_realized = sanitize_signed_float(getattr(report, "realizedPNL", None))
    return (
        not comm_exec_id
        and (raw_comm is None or raw_comm == 0.0)
        and (raw_realized is None or raw_realized == 0.0)
    )


def _fill_to_execution_row(
    fill: Any,
    *,
    include_stock: bool,
    cached_commission_report: Any = None,
) -> LedgerExecutionRow | None:
    """Convert an `ib_async.Fill` to `LedgerExecutionRow`, discarding non-OPT/STK & accounts."""
    contract = getattr(fill, "contract", None)
    execution = getattr(fill, "execution", None)
    if contract is None or execution is None:
        return None

    sec_type = str(getattr(contract, "secType", "") or "").strip().upper()
    if sec_type not in _ALLOWED_SEC_TYPES:
        return None
    asset_class: Literal["OPT", "STK"] = "OPT" if sec_type == "OPT" else "STK"
    if asset_class == "STK" and not include_stock:
        return None

    raw_shares = sanitize_signed_float(getattr(execution, "shares", None))
    if raw_shares is None or raw_shares == 0.0:
        return None
    quantity = abs(raw_shares)
    side = _normalize_gateway_side(getattr(execution, "side", None), raw_shares)

    raw_price = sanitize_signed_float(getattr(execution, "price", None))
    price = max(0.0, raw_price) if raw_price is not None else 0.0

    raw_symbol = str(
        getattr(contract, "localSymbol", "") or getattr(contract, "symbol", "") or ""
    ).strip()
    raw_und = str(getattr(contract, "symbol", "") or raw_symbol).strip()
    if not raw_und:
        return None
    underlying = normalize_underlying(raw_und)

    if sec_type == "OPT":
        expiry = normalize_expiry_yyyymmdd(getattr(contract, "lastTradeDateOrContractMonth", None))
        strike = sanitize_signed_float(getattr(contract, "strike", None))
        right = normalize_right_optional(getattr(contract, "right", None))
        if expiry is None or strike is None or strike <= 0.0 or right is None:
            return None
        mult_val = sanitize_signed_float(getattr(contract, "multiplier", None))
        multiplier = int(mult_val) if mult_val and mult_val > 0 else 100
        symbol = raw_symbol or f"{underlying} {expiry} {strike:g} {right}"
    else:
        expiry = None
        strike = None
        right = None
        multiplier = 1
        symbol = raw_symbol or underlying

    proceeds = compute_signed_proceeds(side, quantity, price, multiplier)

    comm_report = getattr(fill, "commissionReport", None)
    if _is_blank_commission_report(comm_report) and not _is_blank_commission_report(
        cached_commission_report
    ):
        comm_report = cached_commission_report
    raw_comm = sanitize_signed_float(getattr(comm_report, "commission", None))
    commission = abs(raw_comm) if raw_comm is not None else 0.0
    realized = sanitize_signed_float(getattr(comm_report, "realizedPNL", None))
    currency = (
        str(getattr(comm_report, "currency", None) or getattr(contract, "currency", None) or "USD")
        .strip()
        .upper()
        or "USD"
    )

    raw_time = getattr(fill, "time", None) or getattr(execution, "time", None)
    if raw_time is None:
        return None
    executed_at = normalize_utc_timestamp(raw_time)

    order_id_num = int(getattr(execution, "orderId", 0) or 0)
    perm_id_num = int(getattr(execution, "permId", 0) or 0)
    ib_order_id = (
        str(order_id_num) if order_id_num > 0 else (str(perm_id_num) if perm_id_num > 0 else None)
    )

    exec_id = str(getattr(execution, "execId", "") or "").strip()
    if not exec_id:
        exec_id = synthesize_exec_id(
            event_code="TRADE",
            executed_at=executed_at,
            underlying=underlying,
            asset_class=sec_type,
            symbol=symbol,
            expiry=expiry,
            strike=strike,
            right=right,
            side=side,
            quantity=quantity,
            price=price,
            proceeds=proceeds,
            ib_order_id=ib_order_id,
        )

    return LedgerExecutionRow(
        exec_id=exec_id,
        ib_order_id=ib_order_id,
        conid=sanitize_optional_conid(getattr(contract, "conId", None)),
        underlying_conid=None,
        symbol=symbol,
        underlying=underlying,
        asset_class=asset_class,
        expiry=expiry,
        strike=strike,
        right=right,
        multiplier=multiplier,
        side=side,
        quantity=quantity,
        price=price,
        proceeds=proceeds,
        commission=commission,
        realized_pnl_ib=realized,
        open_close=None,
        event_code="TRADE",
        currency=currency,
        fx_rate_to_base=1.0,
        executed_at=executed_at,
        source="GATEWAY_LIVE",
    )


def _position_to_row(pos: Any, *, include_stock: bool, updated_at: str) -> LedgerPositionRow | None:
    """Convert an `ib_async.Position` to `LedgerPositionRow`, dropping `account` completely."""
    contract = getattr(pos, "contract", None)
    if contract is None:
        return None
    sec_type = str(getattr(contract, "secType", "") or "").strip().upper()
    if sec_type not in _ALLOWED_SEC_TYPES:
        return None
    asset_class: Literal["OPT", "STK"] = "OPT" if sec_type == "OPT" else "STK"
    if asset_class == "STK" and not include_stock:
        return None

    qty = sanitize_signed_float(getattr(pos, "position", None))
    if qty is None or qty == 0.0:
        return None

    raw_symbol = str(
        getattr(contract, "localSymbol", "") or getattr(contract, "symbol", "") or ""
    ).strip()
    raw_und = str(getattr(contract, "symbol", "") or raw_symbol).strip()
    if not raw_und:
        return None
    underlying = normalize_underlying(raw_und)

    if sec_type == "OPT":
        expiry = normalize_expiry_yyyymmdd(getattr(contract, "lastTradeDateOrContractMonth", None))
        strike = sanitize_signed_float(getattr(contract, "strike", None))
        right = normalize_right_optional(getattr(contract, "right", None))
        if expiry is None or strike is None or strike <= 0.0 or right is None:
            return None
        mult_val = sanitize_signed_float(getattr(contract, "multiplier", None))
        multiplier = int(mult_val) if mult_val and mult_val > 0 else 100
        symbol = raw_symbol or f"{underlying} {expiry} {strike:g} {right}"
    else:
        expiry = None
        strike = None
        right = None
        multiplier = 1
        symbol = raw_symbol or underlying

    raw_avg_cost = abs(sanitize_signed_float(getattr(pos, "avgCost", None)) or 0.0)
    avg_cost = raw_avg_cost / multiplier if (sec_type == "OPT" and multiplier > 0) else raw_avg_cost
    return LedgerPositionRow(
        conid=sanitize_optional_conid(getattr(contract, "conId", None)),
        symbol=symbol,
        underlying=underlying,
        asset_class=asset_class,
        expiry=expiry,
        strike=strike,
        right=right,
        multiplier=multiplier,
        position=qty,
        avg_cost=avg_cost,
        mark_price=None,
        market_value=None,
        unrealized_pnl=None,
        source="GATEWAY_LIVE",
        updated_at=updated_at,
    )


_EXPECTED_LIFECYCLE_STK_SIDE: dict[tuple[str, str], LedgerSide] = {
    ("P", "BOT"): "BOT",
    ("C", "BOT"): "SLD",
    ("C", "SLD"): "BOT",
    ("P", "SLD"): "SLD",
}


def _parse_utc_iso_dt(ts: str) -> datetime:
    text = ts.strip()
    if text.endswith("Z"):
        return parse_utc_iso(text)
    return parse_utc_iso(normalize_utc_timestamp(text))


def _tag_gateway_lifecycle_events(
    rows: Sequence[LedgerExecutionRow],
    *,
    lifecycle_opt_ids: set[str],
    include_stock: bool,
) -> list[LedgerExecutionRow]:
    """Tag Gateway `$0.00` overnight assignment/exercise/expiration bookings cleanly."""
    if not rows:
        return []
    row_list = list(rows)
    parsed_dts = [_parse_utc_iso_dt(r.executed_at) for r in row_list]
    matched_opt: set[int] = set()
    matched_stk: set[int] = set()

    opt_indices = [
        idx
        for idx, r in enumerate(row_list)
        if r.asset_class == "OPT"
        and r.event_code == "TRADE"
        and r.price <= 1e-6
        and r.commission <= 1e-6
    ]
    stk_indices = [
        idx
        for idx, r in enumerate(row_list)
        if r.asset_class == "STK" and r.event_code == "TRADE" and r.commission <= 1e-6
    ]

    for opt_idx in opt_indices:
        opt = row_list[opt_idx]
        if opt.strike is None or opt.right is None:
            continue
        expected_stk_side = _EXPECTED_LIFECYCLE_STK_SIDE.get((opt.right, opt.side))
        if expected_stk_side is None:
            continue
        expected_shares = opt.quantity * opt.multiplier
        best_stk_idx: int | None = None
        best_key: tuple[int, float] = (2, float("inf"))
        for stk_idx in stk_indices:
            if stk_idx in matched_stk:
                continue
            stk = row_list[stk_idx]
            if stk.underlying != opt.underlying or stk.side != expected_stk_side:
                continue
            if abs(stk.price - opt.strike) > 1e-4 or abs(stk.quantity - expected_shares) > 1e-4:
                continue
            same_order = bool(opt.ib_order_id and opt.ib_order_id == stk.ib_order_id)
            gap_sec = abs((parsed_dts[opt_idx] - parsed_dts[stk_idx]).total_seconds())
            if not same_order and gap_sec > 5.0:
                continue
            cand_key = (0 if same_order else 1, gap_sec)
            if cand_key < best_key:
                best_key = cand_key
                best_stk_idx = stk_idx
        if best_stk_idx is not None:
            ev: LedgerEventCode = "ASSIGNED" if opt.side == "BOT" else "EXERCISED"
            row_list[opt_idx] = opt.model_copy(update={"event_code": ev, "open_close": "C"})
            row_list[best_stk_idx] = row_list[best_stk_idx].model_copy(update={"event_code": ev})
            matched_opt.add(opt_idx)
            matched_stk.add(best_stk_idx)

    for opt_idx in opt_indices:
        if opt_idx in matched_opt:
            continue
        opt = row_list[opt_idx]
        if opt.exec_id not in lifecycle_opt_ids:
            continue
        updates: dict[str, Any] = {"open_close": "C"}
        exec_day = opt.executed_at[:10].replace("-", "")
        if opt.expiry is not None and opt.expiry > exec_day:
            updates["event_code"] = "ASSIGNED" if opt.side == "BOT" else "EXERCISED"
        elif include_stock:
            updates["event_code"] = "EXPIRED"
        row_list[opt_idx] = opt.model_copy(update=updates)

    return row_list


async def fetch_gateway_ledger(
    broker: IBKRBrokerClient,
    *,
    include_stock: bool = True,
    clock: Callable[[], datetime] | None = None,
) -> tuple[list[LedgerExecutionRow], list[LedgerPositionRow]]:
    """Opt-in read-only sync of today's OPT/STK executions and open positions via IBKR Gateway."""
    if not broker.settings.ledger.gateway_sync_enabled:
        raise ConfigurationError(
            "Gateway ledger sync is disabled; set ENABLE_GATEWAY_LEDGER_SYNC=true to opt in."
        )

    await broker.ensure_connected()

    opt_fills = list(
        await broker.run_stage(
            "reqExecutions(OPT)",
            broker.ib.reqExecutionsAsync(ExecutionFilter(secType="OPT")),
        )
        or []
    )
    stk_fills: list[Any] = []
    if include_stock:
        stk_fills = list(
            await broker.run_stage(
                "reqExecutions(STK)",
                broker.ib.reqExecutionsAsync(ExecutionFilter(secType="STK")),
            )
            or []
        )
    raw_positions = list(
        await broker.run_stage("reqPositions", broker.ib.reqPositionsAsync()) or []
    )

    raw_wrapper_fills = getattr(getattr(broker.ib, "wrapper", None), "fills", None)
    wrapper_fills: Mapping[Any, Any] = (
        raw_wrapper_fills if isinstance(raw_wrapper_fills, Mapping) else {}
    )

    executions_by_id: dict[str, LedgerExecutionRow] = {}
    lifecycle_candidate_ids: set[str] = set()
    for fill in [*opt_fills, *stk_fills]:
        execution = getattr(fill, "execution", None)
        raw_exec_id = getattr(execution, "execId", None) if execution is not None else None
        exec_id_key = str(raw_exec_id or "").strip()
        cached_fill: Any = None
        if exec_id_key:
            cached_fill = wrapper_fills.get(raw_exec_id)
            if cached_fill is None and raw_exec_id != exec_id_key:
                cached_fill = wrapper_fills.get(exec_id_key)
        cached_comm_report = (
            getattr(cached_fill, "commissionReport", None) if cached_fill is not None else None
        )
        row = _fill_to_execution_row(
            fill,
            include_stock=include_stock,
            cached_commission_report=cached_comm_report,
        )
        if row is not None:
            executions_by_id[row.exec_id] = row
            if row.asset_class == "OPT" and row.price <= 1e-6 and row.commission <= 1e-6:
                raw_last_liq = getattr(execution, "lastLiquidity", None)
                is_unset_liq = (
                    isinstance(raw_last_liq, (int, float))
                    and not isinstance(raw_last_liq, bool)
                    and raw_last_liq >= INT_SENTINEL
                )
                order_id_num = int(getattr(execution, "orderId", 0) or 0)
                fill_comm = getattr(fill, "commissionReport", None)
                if _is_blank_commission_report(fill_comm) and not _is_blank_commission_report(
                    cached_comm_report
                ):
                    fill_comm = cached_comm_report
                if is_unset_liq or (order_id_num == 0 and _is_blank_commission_report(fill_comm)):
                    lifecycle_candidate_ids.add(row.exec_id)

    tagged_rows = _tag_gateway_lifecycle_events(
        list(executions_by_id.values()),
        lifecycle_opt_ids=lifecycle_candidate_ids,
        include_stock=include_stock,
    )

    now_iso = normalize_utc_timestamp((clock or (lambda: datetime.now(UTC)))())
    positions = _convert_gateway_positions(
        raw_positions,
        include_stock=include_stock,
        updated_at=now_iso,
    )

    return tagged_rows, positions


def _convert_gateway_positions(
    raw_positions: Sequence[Any],
    *,
    include_stock: bool,
    updated_at: str,
) -> list[LedgerPositionRow]:
    positions: list[LedgerPositionRow] = []
    for pos in raw_positions:
        prow = _position_to_row(pos, include_stock=include_stock, updated_at=updated_at)
        if prow is not None:
            positions.append(prow)
    return positions


async def fetch_gateway_positions(
    broker: IBKRBrokerClient,
    *,
    include_stock: bool = True,
    clock: Callable[[], datetime] | None = None,
) -> list[LedgerPositionRow]:
    """Opt-in read-only sync of open OPT/STK positions via IBKR Gateway (account IDs stripped)."""
    if not broker.settings.ledger.gateway_sync_enabled:
        raise ConfigurationError(
            "Gateway ledger sync is disabled; set ENABLE_GATEWAY_LEDGER_SYNC=true to opt in."
        )

    await broker.ensure_connected()
    raw_positions = list(
        await broker.run_stage("reqPositions", broker.ib.reqPositionsAsync()) or []
    )
    now_iso = normalize_utc_timestamp((clock or (lambda: datetime.now(UTC)))())
    return _convert_gateway_positions(
        raw_positions,
        include_stock=include_stock,
        updated_at=now_iso,
    )


_ADDITIVE_ACCOUNT_TAGS: dict[str, str] = {
    "NetLiquidation": "net_liquidation",
    "TotalCashValue": "total_cash_value",
    "SettledCash": "settled_cash",
    "AccruedCash": "accrued_cash",
    "BuyingPower": "buying_power",
    "EquityWithLoanValue": "equity_with_loan",
    "GrossPositionValue": "gross_position_value",
    "InitMarginReq": "init_margin_req",
    "MaintMarginReq": "maint_margin_req",
    "AvailableFunds": "available_funds",
    "ExcessLiquidity": "excess_liquidity",
    "LookAheadInitMarginReq": "look_ahead_init_margin",
    "LookAheadMaintMarginReq": "look_ahead_maint_margin",
    "LookAheadExcessLiquidity": "look_ahead_excess_liquidity",
    "RegTEquity": "reg_t_equity",
    "RegTMargin": "reg_t_margin",
    "SMA": "sma",
}


def _pick_tag_value(
    entries: Sequence[tuple[str, str]],
    primary_currency: str,
) -> str | None:
    """Pick the first entry matching `primary_currency`, else the first non-empty entry."""
    for currency, value in entries:
        if currency == primary_currency:
            return value
    return entries[0][1] if entries else None


async def _fetch_gateway_daily_pnl_for_accounts(
    broker: IBKRBrokerClient,
    account_codes: Sequence[str],
    *,
    timeout_sec: float = 1.5,
    poll_interval_sec: float = 0.15,
    sleep: SleepFn = asyncio.sleep,
) -> tuple[float | None, float | None, float | None]:
    """Read-only bounded `reqPnL`/`cancelPnL` sum across accounts (zero account IDs retained)."""
    codes = [c for c in account_codes if c and c.upper() != "ALL"]
    req_fn = getattr(broker.ib, "reqPnL", None)
    cancel_fn = getattr(broker.ib, "cancelPnL", None)
    if not codes or not callable(req_fn) or not callable(cancel_fn):
        return None, None, None

    subscribed: list[tuple[str, Any]] = []
    stage = f"gateway pnl snapshot ({len(codes)} account(s))"
    try:
        with broker.link_watch() as link_since:
            for code in codes:
                broker.ensure_still_connected(stage=stage)
                broker.ensure_link_alive(since=link_since, stage=stage)
                pnl_obj = req_fn(code, "")
                subscribed.append((code, pnl_obj))

            def _ready() -> bool:
                return broker.link_lost_since(link_since) or all(
                    sanitize_signed_float(getattr(obj, "dailyPnL", None)) is not None
                    for _, obj in subscribed
                )

            await poll_until(_ready, timeout_sec, poll_interval_sec, sleep)
            broker.ensure_still_connected(stage=stage)
            broker.ensure_link_alive(since=link_since, stage=stage)
    except (AttributeError, NotImplementedError, TypeError):
        return None, None, None
    except Exception as exc:
        # Daily PnL is optional; never log raw exception strings that may contain account IDs.
        logger.debug("Gateway reqPnL unavailable (%s).", type(exc).__name__)
        return None, None, None
    finally:
        for code, _ in subscribed:
            try:
                cancel_fn(code, "")
            except Exception:  # pragma: no cover - defensive cleanup
                logger.warning("Gateway cancelPnL failed for an ephemeral account subscription.")

    def _sum_attr(attr: str) -> float | None:
        vals: list[float] = []
        for _, obj in subscribed:
            val = sanitize_signed_float(getattr(obj, attr, None))
            if val is not None:
                vals.append(val)
        return round(sum(vals), 4) if vals else None

    return (
        _sum_attr("dailyPnL"),
        _sum_attr("unrealizedPnL"),
        _sum_attr("realizedPnL"),
    )


def _group_raw_account_entries(
    raw_vals: Sequence[Any],
) -> tuple[dict[str, int], dict[int, dict[str, list[tuple[str, str]]]], str | None]:
    # Assign ephemeral in-memory integer keys for distinct accounts; never log/store/return IDs.
    acct_index_map: dict[str, int] = {}
    per_acct_entries: dict[int, dict[str, list[tuple[str, str]]]] = {}
    primary_currency: str | None = None

    for item in raw_vals:
        tag = str(getattr(item, "tag", "") or "").strip()
        if not tag or tag.startswith("$LEDGER"):
            continue
        currency = str(getattr(item, "currency", "") or "").strip().upper()
        if currency == "BASE":
            continue
        raw_val = str(getattr(item, "value", "") or "").strip()
        acct_raw = str(getattr(item, "account", "") or "").strip()
        acct_idx = acct_index_map.setdefault(acct_raw, len(acct_index_map))
        if tag == "NetLiquidation" and primary_currency is None and currency:
            primary_currency = currency
        per_acct_entries.setdefault(acct_idx, {}).setdefault(tag, []).append((currency, raw_val))
    return acct_index_map, per_acct_entries, primary_currency


async def fetch_gateway_account_summary(
    broker: IBKRBrokerClient,
    *,
    clock: Callable[[], datetime] | None = None,
    include_daily_pnl: bool = True,
    pnl_timeout_sec: float = 1.5,
    sleep: SleepFn = asyncio.sleep,
) -> AccountSummarySnapshot | None:
    """Opt-in read-only Gateway account standing (`accountSummaryAsync`, zero account IDs)."""
    if not broker.settings.ledger.gateway_sync_enabled:
        raise ConfigurationError(
            "Gateway ledger sync is disabled; set ENABLE_GATEWAY_LEDGER_SYNC=true to opt in."
        )

    await broker.ensure_connected()
    raw_vals = list(await broker.run_stage("accountSummary", broker.ib.accountSummaryAsync()) or [])
    if not raw_vals:
        return None

    acct_index_map, per_acct_entries, primary_currency = _group_raw_account_entries(raw_vals)
    if not per_acct_entries:
        return None

    resolved_currency = primary_currency or "USD"
    monetary_totals: dict[str, float] = {}
    monetary_accts: set[int] = set()
    account_types: set[str] = set()
    cushions: list[float] = []
    leverages: list[float] = []
    day_trades_vals: list[int] = []

    for acct_idx, tag_map in per_acct_entries.items():
        acct_has_monetary = False
        for tag, field_name in _ADDITIVE_ACCOUNT_TAGS.items():
            entries = tag_map.get(tag)
            if not entries:
                continue
            picked = _pick_tag_value(entries, resolved_currency)
            num = sanitize_signed_float(picked)
            if num is None:
                continue
            acct_has_monetary = True
            monetary_totals[field_name] = round(monetary_totals.get(field_name, 0.0) + num, 10)
        if acct_has_monetary:
            monetary_accts.add(acct_idx)

        acct_type_entries = tag_map.get("AccountType")
        if acct_type_entries:
            picked_type = _pick_tag_value(acct_type_entries, resolved_currency)
            if picked_type:
                account_types.add(picked_type)

        cushion_entries = tag_map.get("Cushion")
        if cushion_entries:
            c_val = sanitize_signed_float(_pick_tag_value(cushion_entries, resolved_currency))
            if c_val is not None:
                cushions.append(c_val)

        lev_entries = tag_map.get("Leverage")
        if lev_entries:
            l_val = sanitize_signed_float(_pick_tag_value(lev_entries, resolved_currency))
            if l_val is not None:
                leverages.append(l_val)

        dt_entries = tag_map.get("DayTradesRemaining")
        if dt_entries:
            dt_num = sanitize_signed_float(_pick_tag_value(dt_entries, resolved_currency))
            if dt_num is not None and 0 <= int(dt_num) < INT_SENTINEL:
                day_trades_vals.append(int(dt_num))

    if not monetary_totals:
        return None

    account_count = max(1, len(monetary_accts))
    net_liq = monetary_totals.get("net_liquidation")
    excess_liq = monetary_totals.get("excess_liquidity")
    gross_pos = monetary_totals.get("gross_position_value")

    if account_count == 1:
        cushion = (
            cushions[0]
            if cushions
            else (
                (excess_liq / net_liq)
                if (excess_liq is not None and net_liq is not None and net_liq > 0.0)
                else None
            )
        )
        leverage = (
            leverages[0]
            if leverages
            else (
                (gross_pos / net_liq)
                if (gross_pos is not None and net_liq is not None and net_liq > 0.0)
                else None
            )
        )
    else:
        cushion = (
            (excess_liq / net_liq)
            if (excess_liq is not None and net_liq is not None and net_liq > 0.0)
            else None
        )
        leverage = (
            (gross_pos / net_liq)
            if (gross_pos is not None and net_liq is not None and net_liq > 0.0)
            else None
        )

    account_type: str | None = None
    if len(account_types) == 1:
        account_type = next(iter(account_types))
    elif len(account_types) > 1:
        account_type = ", ".join(sorted(account_types))

    day_trades_remaining = min(day_trades_vals) if day_trades_vals else None
    daily_pnl: float | None = None
    unrealized_pnl: float | None = None
    realized_pnl: float | None = None
    if include_daily_pnl:
        daily_pnl, unrealized_pnl, realized_pnl = await _fetch_gateway_daily_pnl_for_accounts(
            broker,
            list(acct_index_map.keys()),
            timeout_sec=pnl_timeout_sec,
            sleep=sleep,
        )
    now_iso = normalize_utc_timestamp((clock or (lambda: datetime.now(UTC)))())

    return AccountSummarySnapshot(
        source="GATEWAY_LIVE",
        currency=resolved_currency,
        account_type=account_type,
        account_count=account_count,
        cushion=cushion,
        leverage=leverage,
        daily_pnl=daily_pnl,
        unrealized_pnl=unrealized_pnl,
        realized_pnl=realized_pnl,
        day_trades_remaining=day_trades_remaining,
        updated_at=now_iso,
        **monetary_totals,
    )


def _contract_for_mark(pos: LedgerPositionRow) -> Contract | None:
    if pos.conid is None or pos.conid <= 0:
        return None
    if pos.asset_class == "OPT":
        if pos.expiry is None or pos.strike is None or pos.strike <= 0.0 or pos.right is None:
            return None
        return Option(
            conId=pos.conid,
            symbol=pos.underlying,
            lastTradeDateOrContractMonth=pos.expiry,
            strike=pos.strike,
            right=pos.right,
            exchange="SMART",
            multiplier=str(pos.multiplier or 100),
            currency="USD",
        )
    return Stock(
        conId=pos.conid,
        symbol=pos.underlying,
        exchange="SMART",
        currency="USD",
    )


def _extract_ticker_prior_close(ticker: Any) -> float | None:
    return sanitize_price(getattr(ticker, "close", None)) or sanitize_price(
        getattr(ticker, "delayedClose", None)
    )


def _extract_ticker_mark(ticker: Any) -> float | None:
    bid = sanitize_price(getattr(ticker, "bid", None)) or sanitize_price(
        getattr(ticker, "delayedBid", None)
    )
    ask = sanitize_price(getattr(ticker, "ask", None)) or sanitize_price(
        getattr(ticker, "delayedAsk", None)
    )
    last = sanitize_price(getattr(ticker, "last", None)) or sanitize_price(
        getattr(ticker, "delayedLast", None)
    )
    close = _extract_ticker_prior_close(ticker)
    return compute_mid(bid, ask, last, close)


async def refresh_open_position_quotes(
    broker: IBKRBrokerClient,
    positions: Sequence[LedgerPositionRow],
    *,
    max_contracts: int = MAX_MARK_CONTRACTS,
    collect_timeout_sec: float = 2.0,
    poll_interval_sec: float = 0.25,
    sleep: SleepFn = asyncio.sleep,
) -> dict[int, tuple[float, float | None]]:
    """Read-only bounded mark & prior-close refresh (`<= 60` contracts, `cancelMktData` cleanup)."""
    if max_contracts < 1 or max_contracts > MAX_MARK_CONTRACTS:
        raise PacingViolationError(
            f"max_contracts must be between 1 and {MAX_MARK_CONTRACTS}, got {max_contracts}"
        )

    contract_pairs: list[tuple[int, Contract]] = []
    seen_conids: set[int] = set()
    for pos in positions:
        if pos.conid is None or pos.conid <= 0 or pos.conid in seen_conids:
            continue
        contract = _contract_for_mark(pos)
        if contract is None:
            continue
        seen_conids.add(pos.conid)
        contract_pairs.append((pos.conid, contract))
        if len(contract_pairs) >= max_contracts:
            break

    if not contract_pairs:
        return {}

    await broker.ensure_connected()
    broker.reset_market_data_type()

    async def _collect_once() -> list[tuple[int, Any]]:
        ib = broker.ib
        subscribed: list[Contract] = []
        tickers: list[tuple[int, Any]] = []
        stage = f"ledger mark refresh ({len(contract_pairs)} contracts)"
        with broker.link_watch() as link_since:
            sub_pacer = BurstPacer(sleep, chunk_size=MARK_PACING_CHUNK_SIZE)
            try:
                for conid, contract in contract_pairs:
                    broker.ensure_still_connected(stage=stage)
                    broker.ensure_link_alive(since=link_since, stage=stage)
                    if sub_pacer.pause_due():
                        await sleep(PAGE_PACING_PAUSE_SEC)
                        broker.ensure_still_connected(stage=stage)
                        broker.ensure_link_alive(since=link_since, stage=stage)
                    tk = ib.reqMktData(contract, "", False, False)
                    subscribed.append(contract)
                    tickers.append((conid, tk))
                    sub_pacer.sent += 1

                await poll_until(
                    lambda: (
                        broker.link_lost_since(link_since)
                        or all(_extract_ticker_mark(tk) is not None for _, tk in tickers)
                    ),
                    collect_timeout_sec,
                    poll_interval_sec,
                    sleep,
                )
                broker.ensure_still_connected(stage=stage)
                broker.ensure_link_alive(since=link_since, stage=stage)
                return tickers
            except Exception as exc:
                broker.handle_stage_error(exc, stage=stage)
                raise
            finally:
                cancel_pacer = BurstPacer(sleep, chunk_size=MARK_PACING_CHUNK_SIZE)
                pending_cancel_exc: BaseException | None = None
                for contract in subscribed:
                    if pending_cancel_exc is None and cancel_pacer.pause_due():
                        try:
                            await sleep(PAGE_PACING_PAUSE_SEC)
                        except BaseException as cancel_exc:
                            pending_cancel_exc = cancel_exc
                    try:
                        ib.cancelMktData(contract)
                    except Exception:  # pragma: no cover - defensive cleanup
                        logger.exception("cancelMktData failed for conId=%s", contract.conId)
                    cancel_pacer.sent += 1
                if pending_cancel_exc is not None:
                    raise pending_cancel_exc

    tickers = await _collect_once()
    if broker.live_subscription_missing:
        broker.consume_subscription_fallback_notice()
        tickers = await _collect_once()
    if broker.can_fallback():
        empty_count = sum(1 for _, tk in tickers if _extract_ticker_mark(tk) is None)
        if empty_count / len(tickers) > EMPTY_MARK_FALLBACK_THRESHOLD:
            broker.switch_to_fallback_data_type()
            tickers = await _collect_once()

    broker.observe_tickers_market_data_type([tk for _, tk in tickers])

    quotes: dict[int, tuple[float, float | None]] = {}
    for conid, tk in tickers:
        mark = _extract_ticker_mark(tk)
        if mark is None:
            continue
        prior_close = _extract_ticker_prior_close(tk)
        quotes[conid] = (
            round(mark, 4),
            round(prior_close, 4) if prior_close is not None else None,
        )
    return quotes


async def refresh_open_option_marks(
    broker: IBKRBrokerClient,
    positions: Sequence[LedgerPositionRow],
    *,
    max_contracts: int = MAX_MARK_CONTRACTS,
    collect_timeout_sec: float = 2.0,
    poll_interval_sec: float = 0.25,
    sleep: SleepFn = asyncio.sleep,
    prior_closes_out: dict[int, float] | None = None,
) -> dict[int, float]:
    """Read-only bounded mark-price refresh (`<= 60` contracts, `cancelMktData` in `finally:`)."""
    quotes = await refresh_open_position_quotes(
        broker,
        positions,
        max_contracts=max_contracts,
        collect_timeout_sec=collect_timeout_sec,
        poll_interval_sec=poll_interval_sec,
        sleep=sleep,
    )
    if prior_closes_out is not None:
        for conid, (_, prior_close) in quotes.items():
            if prior_close is not None:
                prior_closes_out[conid] = prior_close
    return {conid: mark for conid, (mark, _) in quotes.items()}
