"""Polars DataFrame extraction and UTC window/timestamp normalization for Trade Ledger."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any

import polars as pl

from src.analytics.ledger.classifier import (
    NormalizedExecution,
    NormalizedPosition,
    format_utc_iso,
)
from src.analytics.ledger.models import LedgerWindow
from src.core.time_utils import ensure_utc, opt_int, parse_utc_iso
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


def compute_window_start(window: LedgerWindow, as_of: datetime) -> datetime | None:
    """Compute inclusive UTC lower bound for `window`, or `None` for `ALL`."""
    as_of_utc = ensure_utc(as_of)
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
        return ensure_utc(raw)
    text = str(raw).strip()
    if text.endswith("Z") and "T" in text and len(text) >= 20:
        try:
            return parse_utc_iso(text)
        except ValueError:
            pass
    return parse_utc_iso(normalize_utc_timestamp(text))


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


def _cell(row: tuple[Any, ...], idx: int | None) -> Any:
    return row[idx] if idx is not None else None


def _normalize_execution_row(
    row: tuple[Any, ...],
    seq_index: int,
    col_idx: dict[str, int],
    as_of_utc: datetime,
) -> NormalizedExecution | None:
    dt, executed_at_iso = _parse_utc_dt_and_iso(row[col_idx["executed_at"]])
    if dt > as_of_utc:
        return None
    underlying = normalize_underlying(str(row[col_idx["underlying"]]))
    ac_raw = str(row[col_idx["asset_class"]]).strip().upper()
    asset_class: LedgerAssetClass = "STK" if ac_raw == "STK" else "OPT"
    side_raw = str(row[col_idx["side"]]).strip().upper()
    side: LedgerSide = "BOT" if side_raw in ("BOT", "BUY") else "SLD"
    qty = _finite_float(_cell(row, col_idx.get("quantity")), default=0.0) or 0.0
    if qty <= _EPS:
        return None
    price = max(0.0, _finite_float(_cell(row, col_idx.get("price")), default=0.0) or 0.0)
    mult_raw = _cell(row, col_idx.get("multiplier"))
    mult = int(mult_raw) if mult_raw is not None else (1 if asset_class == "STK" else 100)
    if mult <= 0:
        mult = 1 if asset_class == "STK" else 100
    fx = _finite_float(_cell(row, col_idx.get("fx_rate_to_base")), default=1.0)
    fx_rate = fx if fx is not None and fx > 0.0 else 1.0
    proceeds_raw = _finite_float(_cell(row, col_idx.get("proceeds")))
    if proceeds_raw is None:
        proceeds_raw = (-qty * price * mult) if side == "BOT" else (qty * price * mult)
    commission_raw = abs(_finite_float(_cell(row, col_idx.get("commission")), default=0.0) or 0.0)
    realized_ib = _finite_float(_cell(row, col_idx.get("realized_pnl_ib")))
    oc_raw = _opt_str(_cell(row, col_idx.get("open_close")))
    open_close: LedgerOpenClose | None = (
        "O" if oc_raw in ("O", "OPEN") else ("C" if oc_raw in ("C", "CLOSE") else None)
    )
    ev_raw = str(_cell(row, col_idx.get("event_code")) or "TRADE").strip().upper()
    event_code: LedgerEventCode = (
        ev_raw  # type: ignore[assignment]
        if ev_raw in ("TRADE", "EXPIRED", "ASSIGNED", "EXERCISED")
        else "TRADE"
    )
    if asset_class == "OPT":
        expiry = normalize_expiry_yyyymmdd(_cell(row, col_idx.get("expiry")))
        strike = _finite_float(_cell(row, col_idx.get("strike")))
        right = normalize_right_optional(_cell(row, col_idx.get("right")))
        if expiry is None or strike is None or right is None:
            return None
    else:
        expiry, strike, right = None, None, None

    symbol_cell = _cell(row, col_idx.get("symbol"))
    source_cell = _cell(row, col_idx.get("source"))
    return NormalizedExecution(
        exec_id=str(row[col_idx["exec_id"]]),
        ib_order_id=_opt_str(_cell(row, col_idx.get("ib_order_id"))),
        conid=_opt_int(_cell(row, col_idx.get("conid"))),
        underlying_conid=_opt_int(_cell(row, col_idx.get("underlying_conid"))),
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
        seq_index=seq_index,
    )


def _extract_executions(
    executions_df: pl.DataFrame, as_of_utc: datetime
) -> list[NormalizedExecution]:
    if executions_df.is_empty():
        return []

    sorted_df = executions_df.sort(["executed_at", "exec_id"])
    col_idx = {name: i for i, name in enumerate(sorted_df.columns)}
    rows: list[NormalizedExecution] = []
    for idx, row in enumerate(sorted_df.iter_rows()):
        norm = _normalize_execution_row(row, idx, col_idx, as_of_utc)
        if norm is not None:
            rows.append(norm)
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
