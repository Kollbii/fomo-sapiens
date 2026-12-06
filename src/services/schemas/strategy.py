"""Strategy Lab suggest and evaluate schemas."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.analytics.strategies import (
    PresetStrategyKind,
    StrategyEvaluationResponse,
    StrategyKind,
    StrategyLegInput,
)


class StrategySuggestRequest(BaseModel):
    """Request body for `POST /api/strategy/suggest`."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    ticker: str
    snapshot_id: str | None = None
    strategy_kind: PresetStrategyKind | None = None
    target_expiry: str | None = None
    dte_min: int | None = Field(default=None, ge=0, le=120)
    dte_max: int | None = Field(default=None, ge=1, le=120)
    days_forward: int = Field(default=0, ge=0, le=365)
    iv_shift: float = Field(default=0.0, ge=-0.80, le=2.00)
    qty_multiplier: int = Field(default=1, ge=1, le=100)
    stock_shares: int = Field(default=0, ge=0, le=10000)
    min_net_credit_dollars: float | None = Field(default=None, ge=0.0)
    min_ror_pct: float | None = Field(default=None, ge=0.0, le=1000.0)

    @model_validator(mode="after")
    def _validate_dte_bounds(self) -> StrategySuggestRequest:
        if self.dte_min is not None and self.dte_max is not None and self.dte_min > self.dte_max:
            raise ValueError("dte_min must be <= dte_max")
        return self


class StrategyEvaluateRequest(BaseModel):
    """Request body for `POST /api/strategy/evaluate`."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    ticker: str
    snapshot_id: str | None = None
    strategy_kind: StrategyKind = "BULL_PUT_SPREAD"
    target_expiry: str | None = None
    legs: list[StrategyLegInput] | None = None
    dte_min: int | None = Field(default=None, ge=0, le=120)
    dte_max: int | None = Field(default=None, ge=1, le=120)
    days_forward: int = Field(default=0, ge=0, le=365)
    iv_shift: float = Field(default=0.0, ge=-0.80, le=2.00)
    qty_multiplier: int = Field(default=1, ge=1, le=100)
    stock_shares: int = Field(default=0, ge=0, le=10000)
    min_net_credit_dollars: float | None = Field(default=None, ge=0.0)
    min_ror_pct: float | None = Field(default=None, ge=0.0, le=1000.0)

    @model_validator(mode="after")
    def _validate_dte_bounds(self) -> StrategyEvaluateRequest:
        if self.dte_min is not None and self.dte_max is not None and self.dte_min > self.dte_max:
            raise ValueError("dte_min must be <= dte_max")
        return self


class StrategySuggestResponse(BaseModel):
    """Response body for `POST /api/strategy/suggest`."""

    model_config = ConfigDict(extra="forbid")

    ticker: str
    snapshot_id: str
    evaluations: list[StrategyEvaluationResponse]
