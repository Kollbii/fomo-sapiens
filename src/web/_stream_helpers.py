"""Shared FastAPI route utilities: thread offload and SSE stream response helpers."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Callable
from typing import Any, Final, ParamSpec, TypeVar

from fastapi.responses import StreamingResponse

_P = ParamSpec("_P")
_T = TypeVar("_T")

SSE_HEARTBEAT_INTERVAL_SEC: Final[float] = 5.0

SSE_RESPONSE_HEADERS: Final[dict[str, str]] = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


async def in_thread(fn: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs) -> _T:
    """Offload blocking disk/CSV/analytics service work off the asyncio event loop."""
    return await asyncio.to_thread(fn, *args, **kwargs)


class ClosingStreamingResponse(StreamingResponse):
    """`StreamingResponse` that always closes its body generator (frees IBKR lines on cancel)."""

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            aclose = getattr(self.body_iterator, "aclose", None)
            if aclose is not None:
                await aclose()


def format_sse_event(event: str, payload: dict[str, Any]) -> str:
    """Serialize one named SSE event frame using compact JSON."""
    return f"event: {event}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"


def format_sse_error(code: str, status: int, message: str) -> str:
    """Serialize a standard SSE `error` event frame."""
    return format_sse_event("error", {"error_code": code, "status": status, "message": message})


async def _next_sse_chunk(it: AsyncIterator[str]) -> str:
    return await anext(it)


async def iter_with_sse_heartbeats(
    stream: AsyncIterator[str],
    *,
    heartbeat_sec: float = SSE_HEARTBEAT_INTERVAL_SEC,
) -> AsyncIterator[str]:
    """Yield SSE chunks from `stream`, emitting `: heartbeat\\n\\n` while idle."""
    it = stream.__aiter__()
    if heartbeat_sec <= 0.0:
        try:
            async for chunk in it:
                yield chunk
        finally:
            aclose = getattr(it, "aclose", None)
            if aclose is not None:
                await aclose()
        return

    pending: asyncio.Task[str] | None = None
    try:
        pending = asyncio.create_task(_next_sse_chunk(it))
        while True:
            done, _ = await asyncio.wait({pending}, timeout=heartbeat_sec)
            if not done:
                yield ": heartbeat\n\n"
                continue
            try:
                chunk = pending.result()
            except StopAsyncIteration:
                pending = None
                break
            yield chunk
            pending = asyncio.create_task(_next_sse_chunk(it))
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                await pending
        aclose = getattr(it, "aclose", None)
        if aclose is not None:
            await aclose()


def build_sse_response(stream: AsyncIterator[str]) -> ClosingStreamingResponse:
    """Wrap an async SSE event generator with disconnect-safe generator teardown."""
    return ClosingStreamingResponse(
        stream,
        media_type="text/event-stream",
        headers=SSE_RESPONSE_HEADERS,
    )
