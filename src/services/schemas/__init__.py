"""Request/response models of the service layer (also the public HTTP API contract).

`src/web/` imports every model it serves from here, including the broker/analytics models
re-exported below, so the web layer never depends on lower layers directly.
"""

from __future__ import annotations

from src.analytics.backtest import (
    BacktestConfig as BacktestConfig,
)
from src.analytics.backtest import (
    BacktestLegMark as BacktestLegMark,
)
from src.analytics.backtest import (
    BacktestMode as BacktestMode,
)
from src.analytics.backtest import (
    BacktestRobustnessResult as BacktestRobustnessResult,
)
from src.analytics.backtest import (
    BacktestSimulationResult as BacktestSimulationResult,
)
from src.analytics.backtest import (
    BacktestStrategyKind as BacktestStrategyKind,
)
from src.analytics.backtest import (
    BacktestTradeRecord as BacktestTradeRecord,
)
from src.analytics.backtest import (
    CcItmMode as CcItmMode,
)
from src.analytics.backtest import (
    CcStrikeFloorMode as CcStrikeFloorMode,
)
from src.analytics.backtest import (
    ClosePriceMode as ClosePriceMode,
)
from src.analytics.backtest import (
    EntryCadence as EntryCadence,
)
from src.analytics.backtest import (
    EquityCurvePoint as EquityCurvePoint,
)
from src.analytics.backtest import (
    ExitReason as ExitReason,
)
from src.analytics.backtest import (
    LegMarkStatus as LegMarkStatus,
)
from src.analytics.backtest import (
    LegPriceSource as LegPriceSource,
)
from src.analytics.backtest import (
    LegQuoteSource as LegQuoteSource,
)
from src.analytics.backtest import (
    PortfolioSummary as PortfolioSummary,
)
from src.analytics.backtest import (
    PriceBasis as PriceBasis,
)
from src.analytics.backtest import (
    RobustnessConfig as RobustnessConfig,
)
from src.analytics.backtest import (
    RobustnessSection as RobustnessSection,
)
from src.analytics.backtest import (
    RollCreditMode as RollCreditMode,
)
from src.analytics.backtest import (
    StepStatus as StepStatus,
)
from src.analytics.backtest import (
    StockStopMode as StockStopMode,
)
from src.analytics.backtest import (
    StrikeSelectionMode as StrikeSelectionMode,
)
from src.analytics.backtest import (
    TpSlBasis as TpSlBasis,
)
from src.analytics.backtest import (
    TradeDailyStep as TradeDailyStep,
)
from src.analytics.backtest import (
    TradeStatus as TradeStatus,
)
from src.analytics.backtest import (
    WheelPhase as WheelPhase,
)
from src.analytics.ledger import (
    LedgerAnalyticsReport as LedgerAnalyticsReport,
)
from src.analytics.ledger import (
    LedgerBreakdownRow as LedgerBreakdownRow,
)
from src.analytics.ledger import (
    LedgerCampaignRow as LedgerCampaignRow,
)
from src.analytics.ledger import (
    LedgerChartPoint as LedgerChartPoint,
)
from src.analytics.ledger import (
    LedgerExecutionView as LedgerExecutionView,
)
from src.analytics.ledger import (
    LedgerGroupBy as LedgerGroupBy,
)
from src.analytics.ledger import (
    LedgerKPIs as LedgerKPIs,
)
from src.analytics.ledger import (
    LedgerOpenPositionView as LedgerOpenPositionView,
)
from src.analytics.ledger import (
    LedgerStrategyType as LedgerStrategyType,
)
from src.analytics.ledger import (
    LedgerView as LedgerView,
)
from src.analytics.ledger import (
    LedgerWindow as LedgerWindow,
)
from src.analytics.ledger import (
    RollStep as RollStep,
)
from src.analytics.strategies import (
    EvaluatedLeg as EvaluatedLeg,
)
from src.analytics.strategies import (
    PositionGreeks as PositionGreeks,
)
from src.analytics.strategies import (
    RepickKeepReason as RepickKeepReason,
)
from src.analytics.strategies import (
    StrategyEvaluationResponse as StrategyEvaluationResponse,
)
from src.analytics.strategies import (
    StrategyPricing as StrategyPricing,
)
from src.analytics.strategies import (
    StrategyRiskMetrics as StrategyRiskMetrics,
)
from src.broker.corridor import (
    CorridorLegRef as CorridorLegRef,
)
from src.broker.corridor import (
    CorridorQuoteFrame as CorridorQuoteFrame,
)
from src.services.schemas.backtest import (
    BacktestEntriesResponse,
    BacktestEntry,
    BacktestRobustnessRequest,
    BacktestRobustnessResponse,
    BacktestRunRequest,
    BacktestRunResponse,
    BacktestSingleTradeSource,
    PaperTradesLedgerSyncResponse,
    PaperTradesListResponse,
    RegisterPaperTradeRequest,
)
from src.services.schemas.chain import (
    ChainAnalyticsResponse,
    ChainMetadataPayload,
    GatewayStatusResponse,
    RefreshRequest,
    SnapshotsListResponse,
    SystemStatusResponse,
)
from src.services.schemas.common import MAX_TICKER_INPUT_CHARS, TickerInput
from src.services.schemas.corridor import CorridorQuotesRequest, CorridorStopResponse
from src.services.schemas.ledger import (
    MAX_LEDGER_IMPORT_BYTES,
    LedgerDashboardResponse,
    LedgerImportResponse,
    LedgerMTMRefreshResponse,
    LedgerStatusSummary,
    LedgerSyncMode,
    LedgerSyncRequest,
    LedgerSyncResponse,
)
from src.services.schemas.portfolio import (
    PortfolioLiveFrame,
    PortfolioLiveStopReason,
    PortfolioLiveStopResponse,
    PortfolioStandingResponse,
    PortfolioSyncRequest,
    PortfolioSyncResponse,
)
from src.services.schemas.screener import (
    SCREENER_LIVE_MAX_ROWS,
    ScreenerFilterName,
    ScreenerLiveFrame,
    ScreenerLiveReallocateRequest,
    ScreenerLiveReallocateResponse,
    ScreenerLiveRequest,
    ScreenerLiveRow,
    ScreenerLiveRowAllocation,
    ScreenerLiveStatus,
    ScreenerLiveStopReason,
    ScreenerLiveStopResponse,
    ScreenerMode,
    ScreenerParams,
    ScreenerRow,
    ScreenerRowId,
    ScreenerRowStatus,
    ScreenerRunRequest,
    ScreenerRunResponse,
    ScreenerStatusCounts,
)
from src.services.schemas.strategy import (
    StrategyEvaluateRequest,
    StrategySuggestRequest,
    StrategySuggestResponse,
)
from src.services.schemas.watchlist import (
    BatchRefreshRequest,
    BatchRefreshStatus,
    BatchState,
    BatchTickerResult,
    BatchTickerState,
    WatchlistEntry,
    WatchlistResponse,
    WatchlistTickerRequest,
)
from src.storage.paper_trade_store import (
    MAX_PAPER_TRADE_LEGS as MAX_PAPER_TRADE_LEGS,
)
from src.storage.paper_trade_store import (
    PaperQuoteRecord as PaperQuoteRecord,
)
from src.storage.paper_trade_store import (
    PaperTrade as PaperTrade,
)
from src.storage.paper_trade_store import (
    PaperTradeLeg as PaperTradeLeg,
)
from src.storage.paper_trade_store import (
    PaperTradeStatus as PaperTradeStatus,
)

__all__ = [
    "MAX_LEDGER_IMPORT_BYTES",
    "MAX_PAPER_TRADE_LEGS",
    "MAX_TICKER_INPUT_CHARS",
    "SCREENER_LIVE_MAX_ROWS",
    "BacktestConfig",
    "BacktestEntriesResponse",
    "BacktestEntry",
    "BacktestLegMark",
    "BacktestMode",
    "BacktestRobustnessRequest",
    "BacktestRobustnessResponse",
    "BacktestRobustnessResult",
    "BacktestRunRequest",
    "BacktestRunResponse",
    "BacktestSimulationResult",
    "BacktestSingleTradeSource",
    "BacktestStrategyKind",
    "BacktestTradeRecord",
    "BatchRefreshRequest",
    "BatchRefreshStatus",
    "BatchState",
    "BatchTickerResult",
    "BatchTickerState",
    "CcItmMode",
    "CcStrikeFloorMode",
    "ChainAnalyticsResponse",
    "ChainMetadataPayload",
    "ClosePriceMode",
    "CorridorLegRef",
    "CorridorQuoteFrame",
    "CorridorQuotesRequest",
    "CorridorStopResponse",
    "EntryCadence",
    "EquityCurvePoint",
    "EvaluatedLeg",
    "ExitReason",
    "GatewayStatusResponse",
    "LedgerAnalyticsReport",
    "LedgerBreakdownRow",
    "LedgerCampaignRow",
    "LedgerChartPoint",
    "LedgerDashboardResponse",
    "LedgerExecutionView",
    "LedgerGroupBy",
    "LedgerImportResponse",
    "LedgerKPIs",
    "LedgerMTMRefreshResponse",
    "LedgerOpenPositionView",
    "LedgerStatusSummary",
    "LedgerStrategyType",
    "LedgerSyncMode",
    "LedgerSyncRequest",
    "LedgerSyncResponse",
    "LedgerView",
    "LedgerWindow",
    "LegMarkStatus",
    "LegPriceSource",
    "LegQuoteSource",
    "PaperQuoteRecord",
    "PaperTrade",
    "PaperTradeLeg",
    "PaperTradeStatus",
    "PaperTradesLedgerSyncResponse",
    "PaperTradesListResponse",
    "PortfolioLiveFrame",
    "PortfolioLiveStopReason",
    "PortfolioLiveStopResponse",
    "PortfolioStandingResponse",
    "PortfolioSummary",
    "PortfolioSyncRequest",
    "PortfolioSyncResponse",
    "PositionGreeks",
    "PriceBasis",
    "RefreshRequest",
    "RegisterPaperTradeRequest",
    "RepickKeepReason",
    "RobustnessConfig",
    "RobustnessSection",
    "RollCreditMode",
    "RollStep",
    "ScreenerFilterName",
    "ScreenerLiveFrame",
    "ScreenerLiveReallocateRequest",
    "ScreenerLiveReallocateResponse",
    "ScreenerLiveRequest",
    "ScreenerLiveRow",
    "ScreenerLiveRowAllocation",
    "ScreenerLiveStatus",
    "ScreenerLiveStopReason",
    "ScreenerLiveStopResponse",
    "ScreenerMode",
    "ScreenerParams",
    "ScreenerRow",
    "ScreenerRowId",
    "ScreenerRowStatus",
    "ScreenerRunRequest",
    "ScreenerRunResponse",
    "ScreenerStatusCounts",
    "SnapshotsListResponse",
    "StepStatus",
    "StockStopMode",
    "StrategyEvaluateRequest",
    "StrategyEvaluationResponse",
    "StrategyPricing",
    "StrategyRiskMetrics",
    "StrategySuggestRequest",
    "StrategySuggestResponse",
    "StrikeSelectionMode",
    "SystemStatusResponse",
    "TickerInput",
    "TpSlBasis",
    "TradeDailyStep",
    "TradeStatus",
    "WatchlistEntry",
    "WatchlistResponse",
    "WatchlistTickerRequest",
    "WheelPhase",
]
