"""Strategy Lab request/response models and strategy kind literals."""

from __future__ import annotations

from typing import Literal

import numpy as np
import numpy.typing as npt
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.storage.schema import OptionRight

FloatArray = npt.NDArray[np.float64]

StrategyKind = Literal[
    "BULL_PUT_SPREAD",
    "BULL_CALL_SPREAD",
    "DIAGONAL_SPREAD",
    "IRON_CONDOR",
    "BEAR_CALL_SPREAD",
    "BEAR_PUT_SPREAD",
    "SHORT_PUT",
    "COVERED_CALL",
    "CUSTOM",
]

PresetStrategyKind = Literal[
    "BULL_PUT_SPREAD",
    "BULL_CALL_SPREAD",
    "DIAGONAL_SPREAD",
    "IRON_CONDOR",
    "BEAR_CALL_SPREAD",
    "BEAR_PUT_SPREAD",
    "SHORT_PUT",
    "COVERED_CALL",
]

ScreenerRankBy = Literal[
    "desk_score",
    "annualized_ror",
    "ev_risk",
    "ror",
    "pop",
    "theta_risk",
]

LegSide = Literal["BUY", "SELL"]

# Autobuild / screener order (Strategy Lab suggest evaluates presets in this order).
PRESET_STRATEGIES: tuple[PresetStrategyKind, ...] = (
    "BULL_PUT_SPREAD",
    "BULL_CALL_SPREAD",
    "DIAGONAL_SPREAD",
    "IRON_CONDOR",
    "BEAR_CALL_SPREAD",
    "BEAR_PUT_SPREAD",
    "SHORT_PUT",
    "COVERED_CALL",
)

# Why `repick_strategy_legs` kept the current legs (`None` on the result when it adjusted).
RepickKeepReason = Literal[
    "NO_BETTER_CANDIDATE",
    "BETTER_CANDIDATE_FILTERED",
    "NO_ALTERNATIVE_IN_WINDOW",
    "CURRENT_ROR_UNAVAILABLE",
]


class StrategyLegInput(BaseModel):
    """User- or builder-supplied specification for one option leg."""

    model_config = ConfigDict(extra="forbid")

    side: LegSide
    right: OptionRight
    expiry: str
    strike: float = Field(gt=0.0)
    qty: int = Field(default=1, ge=1, le=100)
    selection_reason: str | None = None


class EvaluatedLeg(BaseModel):
    """Option leg enriched with orderbook quotes, Greeks, and selection rationale."""

    model_config = ConfigDict(extra="forbid")

    side: LegSide
    right: OptionRight
    expiry: str
    dte: int
    strike: float
    qty: int
    bid: float | None
    ask: float | None
    mid: float
    natural_fill: float
    spread_pct: float | None
    iv: float | None
    delta: float | None
    gamma: float | None
    theta: float | None
    vega: float | None
    open_interest: int | None
    volume: int | None
    option_conid: int | None
    selection_reason: str | None = None


class StrategyPricing(BaseModel):
    """Execution cost/credit breakdown across Mid and Natural market fills."""

    model_config = ConfigDict(extra="forbid")

    is_credit: bool
    net_mid_per_share: float
    net_natural_per_share: float
    mid_cash_total: float
    natural_cash_total: float
    slippage_dollars: float
    slippage_pct: float | None
    limit_ladder: list[float]


class StrategyRiskMetrics(BaseModel):
    """Risk/reward bounds, breakevens, POP, EV/risk, and 1-sigma expected move envelope.

    `max_profit` and `max_loss` are non-negative dollar magnitudes for the whole position
    (leg qty x `qty_multiplier` x 100) read off the short-expiry P&L curve: a loss is reported as
    a positive `max_loss`, never as a negative number. `return_on_risk_pct` is
    `max_profit / max_loss x 100`; `expected_return_on_risk_pct` (EV/risk) is
    `(POP x max_profit - (1 - POP) x max_loss) / max_loss x 100` with POP as a fraction;
    `nearest_breakeven_distance_pct` is `min |BE - spot| / spot x 100`. The two newest fields
    default to `None` so payloads built before they existed stay valid.
    """

    model_config = ConfigDict(extra="forbid")

    max_profit: float
    max_loss: float
    max_loss_unbounded: bool
    return_on_risk_pct: float | None
    breakevens: list[float]
    prob_of_profit_pct: float | None
    expected_move_1sigma_pct: float | None
    expected_move_1sigma_low: float | None
    expected_move_1sigma_high: float | None
    expected_return_on_risk_pct: float | None = None
    nearest_breakeven_distance_pct: float | None = None
    annualized_ror_pct: float | None = None
    natural_ror_pct: float | None = None
    credit_to_width_pct: float | None = None
    theta_to_risk_pct: float | None = None
    spread_width_dollars: float | None = None
    outside_1sigma: bool | None = None


class ChainVolContext(BaseModel):
    """Cached volatility surface summary at the strategy expiry."""

    model_config = ConfigDict(extra="forbid")

    atm_iv_pct: float | None = None
    skew_25d_pct: float | None = None
    iv_term_slope_pct: float | None = None


class DeskScoreBreakdown(BaseModel):
    """Transparent 0–100 composite quality score and sub-component weights."""

    model_config = ConfigDict(extra="forbid")

    total: float
    ev_score: float
    yield_score: float
    pop_score: float
    liquidity_score: float
    cushion_score: float


class PositionGreeks(BaseModel):
    """Net position Greeks across all legs (dollar/share equivalent, qty x 100)."""

    model_config = ConfigDict(extra="forbid")

    delta_shares: float
    gamma_shares: float
    theta_daily_dollars: float
    vega_per_1pct_dollars: float


class StrategyPayoffSeries(BaseModel):
    """One P&L curve over `price_grid` at a specific elapsed-day / IV state."""

    model_config = ConfigDict(extra="forbid")

    label: str
    days_elapsed: int
    iv_shift: float
    pnl_values: list[float]


class StrategyEvaluationResponse(BaseModel):
    """Complete strategy valuation, risk envelope, and multi-horizon Plotly curves."""

    model_config = ConfigDict(extra="forbid")

    underlying: str
    underlying_price: float
    strategy_kind: StrategyKind
    short_expiry: str
    short_dte: int
    long_expiry: str
    long_dte: int
    days_forward: int
    iv_shift: float
    qty_multiplier: int
    stock_shares: int = 0
    risk_free_rate: float
    primary_call_wall: float | None
    primary_put_wall: float | None
    legs: list[EvaluatedLeg]
    pricing: StrategyPricing
    risk: StrategyRiskMetrics
    net_greeks: PositionGreeks
    price_grid: list[float]
    curves: list[StrategyPayoffSeries]
    rationale: list[str]


class StrategyCandidateFilters(BaseModel):
    """Entry floors & ceilings checked against an evaluated candidate's reported metrics.

    Each numeric floor/ceiling is off when `None` (or `0.0` for floor fields and positive caps):
    - `min_net_credit_dollars`: per-unit Mid net credit `pricing.mid_cash_total / qty_multiplier`.
    - `min_ror_pct` / `min_pop_pct` / `min_annualized_ror_pct` / `min_credit_to_width_pct`:
      per-metric minimum thresholds.
    - `max_spread_width_dollars`: max per-wing strike width (`risk.spread_width_dollars`).
    - `max_risk_dollars`: max 1-unit `risk.max_loss / qty_multiplier` collateral.
    - `short_delta_min` / `short_delta_max`: bounds on every short leg's `abs(delta)`.
    - `max_slippage_pct`: upper bound on `pricing.slippage_pct`.
    - `min_leg_open_interest` / `min_leg_volume`: minimum liquidity on every leg.
    - `require_positive_natural`: credit strategies must still yield a net credit at natural fill.
    - `require_outside_1sigma`: nearest break-even must lie outside the 1-sigma expected move.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    min_net_credit_dollars: float | None = Field(default=None, ge=0.0)
    min_ror_pct: float | None = Field(default=None, ge=0.0)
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
    def _validate_delta_bounds(self) -> StrategyCandidateFilters:
        if (
            self.short_delta_min is not None
            and self.short_delta_max is not None
            and self.short_delta_min > self.short_delta_max
        ):
            raise ValueError("short_delta_min must be <= short_delta_max")
        return self


class StrategyRepickResult(BaseModel):
    """Outcome of one live re-pick: the legs to show now plus their metrics-only evaluation.

    `adjusted` is `True` only when this call replaced `current_legs` with a strictly higher-RoR
    neighbour that passes the filters; otherwise `keep_reason` says why the current legs stayed.
    `candidates_evaluated` counts priced, structurally valid alternatives (current excluded).
    """

    model_config = ConfigDict(extra="forbid")

    strategy_kind: PresetStrategyKind
    underlying: str
    underlying_price: float
    adjusted: bool
    keep_reason: RepickKeepReason | None
    current_passes_filters: bool
    candidates_evaluated: int
    legs: list[StrategyLegInput]
    evaluated_legs: list[EvaluatedLeg]
    pricing: StrategyPricing
    risk: StrategyRiskMetrics
    net_greeks: PositionGreeks
