"""Wall Corridor request and stop-response schemas."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from src.broker.corridor import (
    CORRIDOR_MAX_CONTRACTS,
    DEFAULT_CORRIDOR_MAX_CONTRACTS,
    DEFAULT_WINDOW_STRIKES,
    CorridorLegRef,
)


class CorridorQuotesRequest(BaseModel):
    """Request body for `POST /api/corridor/quotes`."""

    model_config = ConfigDict(extra="forbid")

    ticker: str
    snapshot_id: str | None = None
    target_expiry: str | None = None
    window_strikes: int = Field(default=DEFAULT_WINDOW_STRIKES, ge=1, le=15)
    max_contracts: int = Field(
        default=DEFAULT_CORRIDOR_MAX_CONTRACTS, ge=1, le=CORRIDOR_MAX_CONTRACTS
    )
    priority_legs: list[CorridorLegRef] = Field(default_factory=list)


class CorridorStopResponse(BaseModel):
    """Response body for `POST /api/corridor/stop`."""

    model_config = ConfigDict(extra="forbid")

    stopped_subscriptions: int
    active_streams: int
