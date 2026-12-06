"""Watchlist and batch-refresh schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.core.config import WATCHLIST_MAX_SIZE_LIMIT
from src.services.schemas.common import TickerInput

BatchState = Literal["running", "cancelling", "completed", "cancelled", "aborted"]
BatchTickerState = Literal["queued", "running", "done", "failed", "cancelled", "not_started"]


class WatchlistEntry(BaseModel):
    """One watchlist row with archive freshness (from the snapshot index, no IBKR call)."""

    model_config = ConfigDict(extra="forbid")

    ticker: str
    latest_snapshot_id: str | None = None
    latest_snapshot_utc: str | None = None
    is_today_et: bool = False


class WatchlistResponse(BaseModel):
    """Response for `GET /api/watchlist` and the watchlist add / remove routes."""

    model_config = ConfigDict(extra="forbid")

    tickers: list[str]
    entries: list[WatchlistEntry]
    count: int
    max_size: int
    is_full: bool
    allow_custom: bool
    writable: bool
    notice: str | None = None
    today_et: str
    ticker: str | None = None
    changed: bool = False


class WatchlistTickerRequest(BaseModel):
    """Request body for `POST /api/watchlist/tickers`."""

    model_config = ConfigDict(extra="forbid")

    ticker: TickerInput


class BatchRefreshRequest(BaseModel):
    """Request body for `POST /api/refresh/batch` (`strike_step` is always Auto for batches)."""

    model_config = ConfigDict(extra="forbid")

    tickers: list[TickerInput] = Field(min_length=1, max_length=WATCHLIST_MAX_SIZE_LIMIT)
    range_pct: float = Field(default=0.20, gt=0.0, le=1.0)
    dte_min: int | None = Field(default=None, ge=0, le=120)
    dte_max: int | None = Field(default=None, ge=1, le=120)
    include_short_dte: bool | None = None

    @model_validator(mode="after")
    def _validate_dte_bounds(self) -> BatchRefreshRequest:
        if self.dte_min is not None and self.dte_max is not None and self.dte_min > self.dte_max:
            raise ValueError("dte_min must be <= dte_max")
        return self


class BatchTickerResult(BaseModel):
    """Per-ticker progress of a batch refresh; `error` is always a sanitized message."""

    model_config = ConfigDict(extra="forbid")

    ticker: str
    state: BatchTickerState
    partial: bool = False
    snapshot_id: str | None = None
    contract_count: int | None = None
    error_code: str | None = None
    error: str | None = None
    duration_sec: float | None = None
    notices: list[str] = Field(default_factory=list)


class BatchRefreshStatus(BaseModel):
    """Status of the running or most recent batch refresh (in memory only)."""

    model_config = ConfigDict(extra="forbid")

    batch_id: str
    state: BatchState
    total: int
    done_count: int
    failed_count: int
    cancelled_count: int
    not_started_count: int = 0
    current_ticker: str | None = None
    started_at_utc: str
    finished_at_utc: str | None = None
    notices: list[str] = Field(default_factory=list)
    items: list[BatchTickerResult]
