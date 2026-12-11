"""Request and response schemas for the Portfolio Standing & Account Sync service."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.analytics.portfolio import PortfolioStandingReport

PortfolioLiveStopReason = Literal[
    "manual_stop",
    "superseded",
    "corridor_stream",
    "corridor_snapshot",
    "screener_stream",
    "refresh_chain",
    "batch_refresh",
    "ledger",
    "ledger_sync",
    "ledger_mtm",
    "portfolio_sync",
    "shutdown",
]


class PortfolioSyncRequest(BaseModel):
    """Request body for `POST /api/portfolio/sync`."""

    model_config = ConfigDict(extra="forbid")

    refresh_marks: bool = True


class PortfolioStandingResponse(BaseModel):
    """Response body for `GET /api/portfolio/standing`."""

    model_config = ConfigDict(extra="forbid")

    report: PortfolioStandingReport
    gateway_sync_enabled: bool
    last_account_sync_at: str | None = None
    last_positions_sync_at: str | None = None


class PortfolioSyncResponse(BaseModel):
    """Response body for `POST /api/portfolio/sync`."""

    model_config = ConfigDict(extra="forbid")

    report: PortfolioStandingReport
    positions_count: int
    marks_refreshed: int
    account_synced: bool
    synced_at: str
    notices: list[str] = Field(default_factory=list)


class PortfolioLiveFrame(BaseModel):
    """One live portfolio standing frame (display-only; never written to disk)."""

    model_config = ConfigDict(extra="forbid")

    stream_id: str
    sequence: int
    updated_ts_utc: str
    interval_sec: float
    market_data_type: int
    market_data_label: str
    lines_used: int
    lines_budget: int
    option_lines_budget: int
    subscribed_position_keys: list[str] = Field(default_factory=list)
    overflow_position_keys: list[str] = Field(default_factory=list)
    changed_keys: list[str] = Field(default_factory=list)
    account_live: bool = False
    stopped: bool = False
    stop_reason: PortfolioLiveStopReason | None = None
    stop_message: str | None = None
    report: PortfolioStandingReport | None = None
    notices: list[str] = Field(default_factory=list)


class PortfolioLiveStopResponse(BaseModel):
    """Response body for stopping the live portfolio standing stream."""

    model_config = ConfigDict(extra="forbid")

    stopped_subscriptions: int
    stopped_at_utc: str
    reason: PortfolioLiveStopReason
