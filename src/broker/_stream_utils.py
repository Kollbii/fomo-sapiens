"""Shared streaming helpers for bounded IBKR market-data services (`corridor` and `live_legs`)."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from typing import Any

from src.broker.client import IBKRBrokerClient, SleepFn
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


async def sleep_responsive(
    duration_sec: float,
    *,
    sleep: SleepFn,
    is_stopped: Callable[[], bool],
    is_disconnected: Callable[[], bool | Awaitable[bool]] | None = None,
    slice_sec: float = 1.0,
) -> bool:
    """Sleep up to ``duration_sec`` in <= ``slice_sec`` slices, exiting early on stop/disconnect."""
    if slice_sec <= 0.0:
        raise ValueError(f"slice_sec must be > 0 (got {slice_sec!r})")

    async def _still_alive() -> bool:
        if is_stopped():
            return False
        if is_disconnected is not None:
            res = is_disconnected()
            if inspect.isawaitable(res):
                res = await res
            if bool(res):
                return False
        return True

    if duration_sec <= 0.0:
        return await _still_alive()
    if duration_sec <= slice_sec:
        await sleep(duration_sec)
        return await _still_alive()

    remaining = float(duration_sec)
    while remaining > 1e-9:
        step = min(slice_sec, remaining)
        await sleep(step)
        if not await _still_alive():
            return False
        remaining = max(0.0, remaining - step)
    return True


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
    return (*base, row.close, row.gamma, row.theta, row.vega, row.greeks_source)
