"""Shared streaming helpers for bounded IBKR market-data services (`corridor` and `live_legs`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from src.broker.client import IBKRBrokerClient
from src.broker.corridor.models import CorridorQuoteRow
from src.broker.fetcher import DELAYED_GENERIC_TICKS, LIVE_OPRA_GENERIC_TICKS


def generic_ticks_for_client(client: IBKRBrokerClient) -> str:
    """Return IBKR `reqMktData` generic-tick string for the client's active feed mode."""
    if client.mode == "LIVE" and not client.live_subscription_missing:
        return LIVE_OPRA_GENERIC_TICKS
    return DELAYED_GENERIC_TICKS


def raise_if_stream_busy(
    is_busy: Callable[[], bool] | None,
    exc_factory: Callable[[], Exception],
) -> None:
    """Raise ``exc_factory()`` immediately when ``is_busy`` reports active contention."""
    if is_busy is not None and is_busy():
        raise exc_factory()


def quote_signature(row: CorridorQuoteRow, *, include_extended: bool = False) -> tuple[Any, ...]:
    """Return a comparable tuple of quote fields for change detection."""
    base: tuple[Any, ...] = (
        row.bid,
        row.ask,
        row.mid,
        row.last,
        row.volume,
        row.open_interest,
        row.iv,
        row.delta,
    )
    if not include_extended:
        return base
    return base + (row.close, row.gamma, row.theta, row.vega, row.greeks_source)
