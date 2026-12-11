"""Best Option screener and live screener stream schemas."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from src.analytics.strategies import (
    ChainVolContext,
    DeskScoreBreakdown,
    EvaluatedLeg,
    PositionGreeks,
    PresetStrategyKind,
    RepickKeepReason,
    ScreenerRankBy,
    StrategyPricing,
    StrategyRiskMetrics,
)

ScreenerMode = Literal["selected", "best", "all"]
ScreenerRowStatus = Literal["ok", "filtered", "not_buildable", "no_data"]
ScreenerFilterName = Literal[
    "min_net_credit_dollars",
    "min_ror_pct",
    "min_pop_pct",
    "max_spread_width_dollars",
    "max_risk_dollars",
    "min_credit_to_width_pct",
    "min_annualized_ror_pct",
    "short_delta_min",
    "short_delta_max",
    "max_slippage_pct",
    "min_leg_open_interest",
    "min_leg_volume",
    "require_positive_natural",
    "require_outside_1sigma",
]


class ScreenerRunRequest(BaseModel):
    """Request body of a Best Option screener run over the watchlist (cached CSVs, no IBKR)."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    mode: ScreenerMode = "best"
    strategy_kind: PresetStrategyKind | None = None
    rank_by: ScreenerRankBy = "desk_score"
    dte_min: int | None = Field(default=None, ge=0, le=120)
    dte_max: int | None = Field(default=None, ge=1, le=120)
    min_net_credit_dollars: float | None = Field(default=None, ge=0.0)
    min_ror_pct: float | None = Field(default=None, ge=0.0, le=1000.0)
    min_pop_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    max_spread_width_dollars: float | None = Field(default=None, ge=0.0)
    max_risk_dollars: float | None = Field(default=None, ge=0.0)
    min_credit_to_width_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    min_annualized_ror_pct: float | None = Field(default=None, ge=0.0)
    short_delta_min: float | None = Field(default=None, ge=0.0, le=1.0)
    short_delta_max: float | None = Field(default=None, ge=0.0, le=1.0)
    max_slippage_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    min_leg_open_interest: int | None = Field(default=None, ge=0)
    min_leg_volume: int | None = Field(default=None, ge=0)
    require_positive_natural: bool = False
    require_outside_1sigma: bool = False

    @model_validator(mode="after")
    def _validate_mode_and_dte(self) -> ScreenerRunRequest:
        if self.dte_min is not None and self.dte_max is not None and self.dte_min > self.dte_max:
            raise ValueError("dte_min must be <= dte_max")
        if self.mode == "selected" and self.strategy_kind is None:
            raise ValueError("strategy_kind is required when mode is 'selected'")
        if (
            self.short_delta_min is not None
            and self.short_delta_max is not None
            and self.short_delta_min > self.short_delta_max
        ):
            raise ValueError("short_delta_min must be <= short_delta_max")
        return self


class ScreenerParams(BaseModel):
    """Effective screener inputs echoed by `ScreenerRunResponse` (after normalization)."""

    model_config = ConfigDict(extra="forbid")

    mode: ScreenerMode
    strategy_kind: PresetStrategyKind | None = None
    rank_by: ScreenerRankBy = "desk_score"
    dte_min: int
    dte_max: int
    min_net_credit_dollars: float | None = None
    min_ror_pct: float | None = None
    min_pop_pct: float | None = None
    max_spread_width_dollars: float | None = None
    max_risk_dollars: float | None = None
    min_credit_to_width_pct: float | None = None
    min_annualized_ror_pct: float | None = None
    short_delta_min: float | None = None
    short_delta_max: float | None = None
    max_slippage_pct: float | None = None
    min_leg_open_interest: int | None = None
    min_leg_volume: int | None = None
    require_positive_natural: bool = False
    require_outside_1sigma: bool = False
    qty_multiplier: int = 1
    days_forward: int = 0
    iv_shift: float = 0.0


class ScreenerRow(BaseModel):
    """One screener row: a passing Autobuild candidate or a per-ticker status row."""

    model_config = ConfigDict(extra="forbid")

    row_id: str
    ticker: str
    status: ScreenerRowStatus
    status_reason: str | None = None
    failed_filters: list[ScreenerFilterName] = Field(default_factory=list)
    skip_reason: str | None = None
    strategy_kind: PresetStrategyKind | None = None
    snapshot_id: str | None = None
    snapshot_ts_utc: str | None = None
    is_today_et: bool = False
    market_data_type: int | None = None
    underlying_price: float | None = None
    short_expiry: str | None = None
    short_dte: int | None = None
    long_expiry: str | None = None
    long_dte: int | None = None
    legs: list[EvaluatedLeg] = Field(default_factory=list)
    legs_label: str | None = None
    pricing: StrategyPricing | None = None
    risk: StrategyRiskMetrics | None = None
    net_greeks: PositionGreeks | None = None
    min_leg_open_interest: int | None = None
    min_leg_volume: int | None = None
    desk_score: DeskScoreBreakdown | None = None
    vol_context: ChainVolContext | None = None
    stock_shares: int = 0
    held_shares: float = 0.0
    rationale: list[str] = Field(default_factory=list)
    primary_call_wall: float | None = None
    primary_put_wall: float | None = None


class ScreenerStatusCounts(BaseModel):
    """Row counts per status."""

    model_config = ConfigDict(extra="forbid")

    ok: int = 0
    filtered: int = 0
    not_buildable: int = 0
    no_data: int = 0


class ScreenerRunResponse(BaseModel):
    """Best Option screener result."""

    model_config = ConfigDict(extra="forbid")

    mode: ScreenerMode
    params: ScreenerParams
    generated_at_utc: str
    today_et: str
    tickers: list[str]
    rows: list[ScreenerRow]
    counts: ScreenerStatusCounts
    notices: list[str] = Field(default_factory=list)


SCREENER_LIVE_MAX_ROWS = 120
ScreenerRowId = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]
ScreenerLiveStatus = Literal["live", "not_live_budget", "no_quotes"]
ScreenerLiveStopReason = Literal[
    "manual_stop",
    "superseded",
    "corridor_stream",
    "corridor_snapshot",
    "portfolio_stream",
    "portfolio_sync",
    "refresh_chain",
    "batch_refresh",
    "ledger",
    "ledger_sync",
    "ledger_mtm",
    "shutdown",
]


class ScreenerLiveRequest(ScreenerRunRequest):
    """Opens a live screener stream: the screener run inputs plus the client's row order."""

    row_ids: list[ScreenerRowId] = Field(default_factory=list, max_length=SCREENER_LIVE_MAX_ROWS)

    def run_request(self) -> ScreenerRunRequest:
        """The screener run inputs (without `row_ids`)."""
        return ScreenerRunRequest.model_validate(self.model_dump(exclude={"row_ids"}))


class ScreenerLiveReallocateRequest(BaseModel):
    """Re-allocates the line budget of a running stream to `row_ids` (new sort / filter order)."""

    model_config = ConfigDict(extra="forbid")

    stream_id: str = Field(min_length=1, max_length=64)
    row_ids: list[ScreenerRowId] = Field(default_factory=list, max_length=SCREENER_LIVE_MAX_ROWS)


class ScreenerLiveRowAllocation(BaseModel):
    """Planned live status of one requested `ok` row."""

    model_config = ConfigDict(extra="forbid")

    row_id: str
    ticker: str
    live_status: ScreenerLiveStatus


class ScreenerLiveReallocateResponse(BaseModel):
    """Result of a re-allocation; frames switch to it at `version`."""

    model_config = ConfigDict(extra="forbid")

    stream_id: str
    version: int
    lines_planned: int
    lines_budget: int
    option_lines_budget: int
    rows: list[ScreenerLiveRowAllocation]
    notices: list[str] = Field(default_factory=list)


class ScreenerLiveRow(BaseModel):
    """Live state of one requested `ok` screener row inside a frame."""

    model_config = ConfigDict(extra="forbid")

    row_id: str
    ticker: str
    strategy_kind: PresetStrategyKind
    live_status: ScreenerLiveStatus
    adjusted: bool = False
    keep_reason: RepickKeepReason | None = None
    passes_filters: bool | None = None
    underlying_price: float | None = None
    legs: list[EvaluatedLeg] = Field(default_factory=list)
    legs_label: str | None = None
    pricing: StrategyPricing | None = None
    risk: StrategyRiskMetrics | None = None
    net_greeks: PositionGreeks | None = None
    min_leg_open_interest: int | None = None
    min_leg_volume: int | None = None
    desk_score: DeskScoreBreakdown | None = None
    stock_shares: int = 0


class ScreenerLiveFrame(BaseModel):
    """One live screener frame (about every second); display-only, never persisted."""

    model_config = ConfigDict(extra="forbid")

    stream_id: str
    sequence: int
    version: int
    updated_ts_utc: str
    market_data_type: int
    market_data_type_label: str
    lines_used: int
    lines_budget: int
    option_lines_budget: int
    rows: list[ScreenerLiveRow] = Field(default_factory=list)
    notices: list[str] = Field(default_factory=list)
    stopped: bool = False
    stop_reason: ScreenerLiveStopReason | None = None


class ScreenerLiveStopResponse(BaseModel):
    """Response of a live screener stop (mirrors `CorridorStopResponse`)."""

    model_config = ConfigDict(extra="forbid")

    stopped_subscriptions: int
    active_streams: int
