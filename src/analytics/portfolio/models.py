"""Pydantic v2 models for pure portfolio standing & account health analytics."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.analytics.ledger.models import LedgerStrategyType, MarkSource
from src.storage.ledger_schema import AccountSummarySnapshot, LedgerAssetClass

SpotSourceKind = Literal["OPEN_STK", "CACHED_CHAIN", "NONE"]
GreeksSourceKind = Literal["CACHED_CHAIN", "BSM_LOCAL", "NONE"]
MoneynessKind = Literal["ITM", "ATM", "OTM"]
CushionTier = Literal["HEALTHY", "WATCH", "CRITICAL", "UNKNOWN"]
DailyPnlSource = Literal["IBKR_PNL", "OPEN_POSITIONS", "NONE"]


class CachedChainContractQuote(BaseModel):
    """Single contract quote extracted from a locally cached option chain snapshot."""

    model_config = ConfigDict(extra="forbid")

    expiry: str
    strike: float
    right: Literal["C", "P"]
    bid: float | None = None
    ask: float | None = None
    mark: float | None = None
    close: float | None = None
    iv: float | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    open_interest: int | None = None
    volume: int | None = None


class CachedChainContext(BaseModel):
    """Summary metadata and structural levels from a locally cached option chain snapshot."""

    model_config = ConfigDict(extra="forbid")

    underlying: str
    spot_price: float | None = None
    prior_close: float | None = None
    snapshot_ts_utc: str | None = None
    market_date: str | None = None
    atm_iv: float | None = None
    primary_call_wall_strike: float | None = None
    primary_call_wall_oi: int | None = None
    primary_put_wall_strike: float | None = None
    primary_put_wall_oi: int | None = None
    expiry_count: int = 0


class CachedChainInput(BaseModel):
    """Cached option chain context and contract lookup table for one underlying."""

    model_config = ConfigDict(extra="forbid")

    context: CachedChainContext
    contracts: dict[tuple[str, float, Literal["C", "P"]], CachedChainContractQuote] = Field(
        default_factory=dict
    )

    @field_validator("contracts")
    @classmethod
    def _normalize_contract_keys(
        cls,
        value: dict[tuple[str, float, Literal["C", "P"]], CachedChainContractQuote],
    ) -> dict[tuple[str, float, Literal["C", "P"]], CachedChainContractQuote]:
        return {
            (exp.strip(), round(float(strike), 6), right): quote
            for (exp, strike, right), quote in value.items()
        }


class PortfolioLegView(BaseModel):
    """Single open stock or option leg enriched with moneyness, intrinsic/extrinsic, and Greeks."""

    model_config = ConfigDict(extra="forbid")

    position_key: str
    conid: int | None = None
    symbol: str
    underlying: str
    asset_class: LedgerAssetClass
    strategy_type: LedgerStrategyType
    expiry: str | None = None
    strike: float | None = None
    right: Literal["C", "P"] | None = None
    multiplier: int = 100
    quantity: float
    dte: int | None = None
    opened_at: str | None = None
    campaign_id: str | None = None
    avg_cost_price: float
    mark_price: float | None = None
    mark_source: MarkSource
    prior_close: float | None = None
    daily_change: float | None = None
    daily_change_pct: float | None = None
    daily_pnl: float | None = None
    daily_pnl_pct: float | None = None
    cost_basis_ex_fee: float
    market_value: float | None = None
    unrealized_pnl_ex_fee: float | None = None
    unrealized_pnl_pct: float | None = None
    fees: float = 0.0
    net_liq_pct: float | None = None
    moneyness: MoneynessKind | None = None
    itm_otm_pct: float | None = None
    intrinsic_value: float | None = None
    extrinsic_value: float | None = None
    extrinsic_total: float | None = None
    iv: float | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    position_delta_shares: float | None = None
    position_theta_daily: float | None = None
    greeks_source: GreeksSourceKind = "NONE"


class PortfolioUnderlyingGroup(BaseModel):
    """Aggregated standing, exposures, and risk flags for one underlying ticker."""

    model_config = ConfigDict(extra="forbid")

    underlying: str
    spot_price: float | None = None
    spot_source: SpotSourceKind = "NONE"
    spot_as_of: str | None = None
    spot_prior_close: float | None = None
    spot_change: float | None = None
    spot_change_pct: float | None = None
    stock_shares: float = 0.0
    stock_avg_cost: float | None = None
    stock_market_value: float | None = None
    stock_unrealized_pnl: float | None = None
    option_contracts_net: float = 0.0
    short_calls: float = 0.0
    short_puts: float = 0.0
    long_calls: float = 0.0
    long_puts: float = 0.0
    option_market_value: float | None = None
    option_unrealized_pnl: float | None = None
    total_market_value: float | None = None
    total_unrealized_pnl: float | None = None
    total_unrealized_pnl_pct: float | None = None
    total_daily_pnl: float | None = None
    total_daily_pnl_pct: float | None = None
    net_liq_pct: float | None = None
    net_delta_shares: float | None = None
    net_theta_daily: float | None = None
    nearest_dte: int | None = None
    strategy_tags: list[str] = Field(default_factory=list)
    has_itm_short_option: bool = False
    has_near_dte_option: bool = False
    has_cached_chain: bool = False
    cached_chain_summary: CachedChainContext | None = None
    legs: list[PortfolioLegView] = Field(default_factory=list)


class AccountHealthMetrics(BaseModel):
    """Portfolio-wide margin, liquidity, Greek exposure, and concentration metrics."""

    model_config = ConfigDict(extra="forbid")

    margin_utilization_pct: float | None = None
    init_margin_pct: float | None = None
    cushion_pct: float | None = None
    cushion_tier: CushionTier = "UNKNOWN"
    cash_pct_of_nav: float | None = None
    total_stock_mv: float = 0.0
    total_option_mv: float = 0.0
    total_unrealized_pnl: float | None = None
    total_unrealized_pnl_pct: float | None = None
    total_daily_pnl: float | None = None
    total_daily_pnl_pct: float | None = None
    daily_pnl_source: DailyPnlSource = "NONE"
    portfolio_net_delta_dollars: float | None = None
    portfolio_net_theta_daily: float | None = None
    itm_short_count: int = 0
    near_dte_count: int = 0
    top_concentration_ticker: str | None = None
    top_concentration_pct: float | None = None


class PortfolioStandingReport(BaseModel):
    """Complete pure portfolio standing report combining account health and ticker groups."""

    model_config = ConfigDict(extra="forbid")

    as_of_utc: str
    account: AccountSummarySnapshot | None = None
    health: AccountHealthMetrics
    groups: list[PortfolioUnderlyingGroup] = Field(default_factory=list)
    position_count: int = 0
    underlying_count: int = 0
    warnings: list[str] = Field(default_factory=list)
