"""Shared async-to-blocking concurrency typing helpers for the services layer."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Protocol, TypeVar

_T = TypeVar("_T")


class BlockingRunner(Protocol):
    """Runs a blocking zero-argument callable off the event loop (e.g. `asyncio.to_thread`)."""

    def __call__(self, func: Callable[[], _T], /) -> Awaitable[_T]: ...


async def default_blocking_runner(func: Callable[[], _T], /) -> _T:
    """Offload `func` via `asyncio.to_thread` when a loop is running, else run inline."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return func()
    return await asyncio.to_thread(func)
