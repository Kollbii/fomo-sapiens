"""Backtest, robustness audit, and paper-trade schemas."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.analytics.backtest import (
    BacktestConfig,
    BacktestMode,
    BacktestRobustnessResult,
    BacktestSimulationResult,
    RobustnessConfig,
    RobustnessSection,
)
from src.analytics.strategies import StrategyKind, StrategyLegInput
from src.services.schemas.common import TickerInput
from src.storage.paper_trade_store import MAX_PAPER_TRADE_LEGS, PaperTrade
from src.storage.schema import SpotSource

BacktestSingleTradeSource = Literal["LEGS", "AUTO_BUILD", "PAPER_TRADE"]


class BacktestEntry(BaseModel):
    """One archived snapshot formatted as a candidate backtest entry bar."""

    model_config = ConfigDict(extra="forbid")

    snapshot_id: str
    ts_utc: str
    ts_et: str
    ts_poland: str
    contract_count: int
    expirations: list[str]
    quote_coverage: float | None = None
    spot_source: SpotSource | None = None
    market_data_type: int
    usable: bool
    quality_reasons: list[str] = Field(default_factory=list)


class BacktestEntriesResponse(BaseModel):
    """Response body for `GET /api/backtest/entries/{ticker}`."""

    model_config = ConfigDict(extra="forbid")

    ticker: str
    entries: list[BacktestEntry]


class PaperTradesListResponse(BaseModel):
    """Response body for `GET /api/paper-trades`."""

    model_config = ConfigDict(extra="forbid")

    active_count: int
    max_active_trades: int
    trades: list[PaperTrade]


class PaperTradesLedgerSyncResponse(BaseModel):
    """Response body for syncing Trade Ledger open positions into Paper Trades."""

    model_config = ConfigDict(extra="forbid")

    created_count: int
    updated_count: int
    closed_count: int
    active_ledger_count: int
    active_count: int
    trades: list[PaperTrade]


class RegisterPaperTradeRequest(BaseModel):
    """Request body for `POST /api/paper-trades`."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    ticker: str
    snapshot_id: str
    strategy_kind: StrategyKind = "CUSTOM"
    legs: list[StrategyLegInput] = Field(min_length=1, max_length=MAX_PAPER_TRADE_LEGS)
    qty: int = Field(default=1, ge=1, le=100)


class BacktestRunRequest(BaseModel):
    """Request body for `POST /api/backtest/run` (supports nested or flat `BacktestConfig`)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    mode: BacktestMode = "SYSTEMATIC"
    ticker: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    source: BacktestSingleTradeSource | None = None
    entry_snapshot_id: str | None = None
    end_snapshot_id: str | None = None
    legs: list[StrategyLegInput] | None = Field(
        default=None, min_length=1, max_length=MAX_PAPER_TRADE_LEGS
    )
    paper_trade_id: str | None = None
    config: BacktestConfig = Field(default_factory=BacktestConfig)

    @model_validator(mode="before")
    @classmethod
    def _fold_flat_config(cls, data: Any) -> Any:
        """Accept either nested `config={...}` or flat `BacktestConfig` keys at top level."""
        if not isinstance(data, Mapping):
            return data
        raw = dict(data)
        config_keys = BacktestConfig.model_fields
        request_keys = cls.model_fields
        flat_cfg = {
            key: raw.pop(key) for key in list(raw) if key in config_keys and key not in request_keys
        }
        if not flat_cfg:
            return raw
        existing = raw.get("config")
        if existing is None:
            raw["config"] = flat_cfg
        elif isinstance(existing, BacktestConfig):
            merged = existing.model_dump()
            merged.update(flat_cfg)
            raw["config"] = merged
        elif isinstance(existing, Mapping):
            merged = dict(existing)
            merged.update(flat_cfg)
            raw["config"] = merged
        return raw

    @model_validator(mode="after")
    def _validate_date_bounds(self) -> BacktestRunRequest:
        if (
            self.start_date is not None
            and self.end_date is not None
            and self.start_date > self.end_date
        ):
            raise ValueError(
                f"start_date ({self.start_date.isoformat()}) must be <= "
                f"end_date ({self.end_date.isoformat()})"
            )
        return self


class BacktestRunResponse(BaseModel):
    """Response body for `POST /api/backtest/run`."""

    model_config = ConfigDict(extra="forbid")

    mode: BacktestMode
    source: str | None = None
    paper_trade_id: str | None = None
    simulation: BacktestSimulationResult
    matching_paper_trade: PaperTrade | None = None
    history_snapshot_count: int
    daily_bar_count: int
    warnings: list[str] = Field(default_factory=list)


def _default_robustness_sections() -> list[RobustnessSection]:
    return ["COHORTS", "SENSITIVITY", "WALK_FORWARD", "MONTE_CARLO"]


class BacktestRobustnessRequest(BaseModel):
    """Request body for `POST /api/backtest/robustness`."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    ticker: TickerInput
    start_date: date | None = None
    end_date: date | None = None
    config: BacktestConfig = Field(default_factory=BacktestConfig)
    sections: list[RobustnessSection] = Field(
        default_factory=_default_robustness_sections,
        min_length=1,
        max_length=4,
    )
    robustness_config: RobustnessConfig = Field(default_factory=RobustnessConfig)

    @model_validator(mode="after")
    def _validate_request(self) -> BacktestRobustnessRequest:
        if (
            self.start_date is not None
            and self.end_date is not None
            and self.start_date > self.end_date
        ):
            raise ValueError(
                f"start_date ({self.start_date.isoformat()}) must be <= "
                f"end_date ({self.end_date.isoformat()})"
            )
        deduped = list(dict.fromkeys(self.sections))
        if not deduped:
            raise ValueError("sections must contain at least one section.")
        self.sections = deduped
        return self


class BacktestRobustnessResponse(BaseModel):
    """Response body for `POST /api/backtest/robustness`."""

    model_config = ConfigDict(extra="forbid")

    result: BacktestRobustnessResult
    history_snapshot_count: int
    daily_bar_count: int
    cache_hit: bool
    warnings: list[str] = Field(default_factory=list)
