"""Shared test builders for Trade Ledger unit tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import polars as pl

from src.analytics.ledger import AggregatedLeg
from src.storage.ledger_schema import (
    LEDGER_EXECUTION_COLUMNS,
    LEDGER_EXECUTION_POLARS_SCHEMA,
    LEDGER_POSITION_COLUMNS,
    LEDGER_POSITION_POLARS_SCHEMA,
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
