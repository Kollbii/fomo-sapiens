"""Shared schema constants and common type aliases for service contracts."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

MAX_TICKER_INPUT_CHARS = 32  # generous bound on raw input; `TickerValidator` is the authority

TickerInput = Annotated[str, Field(min_length=1, max_length=MAX_TICKER_INPUT_CHARS)]
