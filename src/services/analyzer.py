"""Application service: thin composition facade over refresh, analytics, and live feeds.

Composes `RefreshCoordinator`, `ChainAnalyticsService`, `CorridorQuoteService`,
`LedgerService`, `PaperTradeService`, `WatchlistService`, `LogoService`, `ScreenerService`,
and `ScreenerLiveService`. Framework-agnostic: raises domain exceptions (`src/core/exceptions.py`).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any, Literal

import polars as pl

from src.analytics.strategies import (
    PresetStrategyKind,
    ScreenerRankBy,
    ScreenerSearchResult,
    StrategyCandidateFilters,
    StrategyEvaluationResponse,
)
from src.broker.client import IBKRBrokerClient
from src.broker.corridor import (
    CORRIDOR_MAX_CONTRACTS,
    DEFAULT_CORRIDOR_MAX_CONTRACTS,
    DEFAULT_WINDOW_STRIKES,
    CorridorLegRef,
    CorridorQuoteFrame,
    CorridorQuoteService,
)
from src.broker.fetcher import ChainFetchProgress, PagedOptionChainFetcher
from src.broker.live_legs import LiveLegQuoteService
from src.core.config import Settings, get_settings
from src.core.exceptions import InvalidRequestError, InvalidTickerError, RefreshBusyError
from src.core.redaction import sanitize_client_notice
from src.core.security import TickerValidator
from src.services._concurrency import BlockingRunner, default_blocking_runner
from src.services.chain_analytics import (
    ChainAnalyticsService,
)
from src.services.chain_analytics import (
    StrategyCandidateOutcome as StrategyCandidateOutcome,
)
from src.services.corridor import CorridorQuoteCache, make_bsm_greeks_fallback
from src.services.ledger import LedgerService
from src.services.logos import LogoService
from src.services.paper_trades import PaperTradeService
from src.services.portfolio import PortfolioService
from src.services.portfolio_live import PortfolioLiveService
from src.services.refresh_coordinator import (
    LiveFeedsStopped as LiveFeedsStopped,
)
from src.services.refresh_coordinator import (
    RefreshCoordinator,
)
from src.services.refresh_coordinator import (
    TickerRefreshOutcome as TickerRefreshOutcome,
)
from src.services.schemas import (
    ChainAnalyticsResponse,
    CorridorQuotesRequest,
    CorridorStopResponse,
    GatewayStatusResponse,
    LedgerDashboardResponse,
    LedgerImportResponse,
    LedgerMTMRefreshResponse,
    LedgerSyncResponse,
    PaperTradesLedgerSyncResponse,
    RefreshRequest,
    ScreenerLiveStopReason,
    SnapshotsListResponse,
    StrategyEvaluateRequest,
    StrategySuggestRequest,
    StrategySuggestResponse,
)
from src.services.screener import ScreenerService
from src.services.screener_live import ScreenerLiveService, screener_stop_notice
from src.services.watchlist import WatchlistService
from src.storage.csv_repository import CSVRepository
from src.storage.ledger_repository import LedgerRepository
from src.storage.logo_store import LogoStore, resolve_logo_cache_dir
from src.storage.schema import PartialReason, SpotSource
from src.storage.watchlist_store import WatchlistStore, resolve_watchlist_path

logger = logging.getLogger(__name__)


class AnalyzerService:
    """Coordinates Broker -> BSM Fallback -> CSV Storage -> Analytics payloads."""

    def __init__(
        self,
        settings: Settings | None = None,
        repo: CSVRepository | None = None,
        broker_client: IBKRBrokerClient | None = None,
        fetcher: PagedOptionChainFetcher | None = None,
        corridor: CorridorQuoteService | None = None,
        ledger_service: LedgerService | None = None,
        paper_trades: PaperTradeService | None = None,
        watchlist_service: WatchlistService | None = None,
        logo_service: LogoService | None = None,
        runner: BlockingRunner | None = None,
        portfolio_service: PortfolioService | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.runner: BlockingRunner = runner or default_blocking_runner
        self.repo = repo or CSVRepository(self.settings.storage)
        self.broker_client = broker_client or IBKRBrokerClient(self.settings)
        self.fetcher = fetcher or PagedOptionChainFetcher(
            self.broker_client,
            self.settings,
            known_conids_loader=self._load_known_option_conids,
        )
        self.validator = TickerValidator(
            watchlist=self.settings.watchlist.hardcoded_tickers,
            allow_custom=self.settings.watchlist.allow_custom_ticker,
        )
        self.corridor = corridor or CorridorQuoteService(
            self.broker_client,
            self.settings,
            clock=self.fetcher.clock,
            sleep=self.fetcher.sleep,
            greeks_fallback=make_bsm_greeks_fallback(self.settings.analytics.risk_free_rate),
        )
        ledger_repo = LedgerRepository(self.settings.ledger.ledger_dir, root=self.repo.root)
        self.ledger = ledger_service or LedgerService(
            settings=self.settings,
            repo=ledger_repo,
            broker_client=self.broker_client,
            sleep=self.fetcher.sleep,
            runner=self.runner,
            corridor_stopper=self._stop_corridor_for_ledger,
            screener_stopper=self._stop_screener_for_ledger,
            portfolio_live_stopper=self._stop_portfolio_for_ledger,
            refresh_acquire=self.acquire_refresh,
            refresh_release=self.release_refresh,
            refresh_owner_getter=lambda: self.refresh_owner,
            on_ledger_changed=self._handle_ledger_changed,
        )
        self.ledger.ensure_layout()
        self.paper_trades = paper_trades or PaperTradeService(
            self.settings,
            self.repo,
            self.fetcher,
            clock=self.fetcher.clock,
            runner=self.runner,
        )
        self.watchlist = watchlist_service or WatchlistService(
            WatchlistStore(
                resolve_watchlist_path(self.settings.storage, root=self.repo.root),
                self.settings.watchlist,
                validator=self.validator,
                clock=self.fetcher.clock,
            ),
            self.repo,
            clock=self.fetcher.clock,
        )
        self.logos = logo_service or LogoService(
            LogoStore(resolve_logo_cache_dir(self.settings.storage, root=self.repo.root))
        )
        self.corridor_cache = CorridorQuoteCache()
        self.refresh_coordinator = RefreshCoordinator(
            settings=self.settings,
            repo=self.repo,
            fetcher=self.fetcher,
            corridor=self.corridor,
            validator=self.validator,
            paper_trades=self.paper_trades,
            ledger=self.ledger,
            screener_live_getter=lambda: getattr(self, "screener_live", None),
            portfolio_live_getter=lambda: getattr(self, "portfolio_live", None),
            broker_client=self.broker_client,
            runner=self.runner,
        )
        self.chain_analytics = ChainAnalyticsService(
            settings=self.settings,
            repo=self.repo,
            validator=self.validator,
            corridor_cache=self.corridor_cache,
            ticker_capabilities=self.refresh_coordinator.ticker_capabilities,
        )
        self.screener = ScreenerService(
            self,
            self.watchlist,
            self.repo,
            settings=self.settings,
            clock=self.fetcher.clock,
            held_shares_provider=self._load_held_stock_shares,
        )
        self.live_legs = LiveLegQuoteService(
            self.broker_client,
            self.settings,
            clock=self.fetcher.clock,
            sleep=self.fetcher.sleep,
            greeks_fallback=make_bsm_greeks_fallback(self.settings.analytics.risk_free_rate),
        )
        self.screener_live = ScreenerLiveService(
            self.screener,
            self.live_legs,
            settings=self.settings,
            clock=self.fetcher.clock,
            is_busy=self.refresh_lock.locked,
            busy_error=self._busy_error,
            stop_corridor=self._stop_corridor_for_screener,
            stop_portfolio=self._stop_portfolio_for_screener,
            runner=self.runner,
        )
        self.portfolio = portfolio_service or PortfolioService(
            self.settings,
            ledger=self.ledger,
            csv_repo=self.repo,
            broker_client=self.broker_client,
            now_fn=self.fetcher.clock,
            sleep=self.fetcher.sleep,
            runner=self.runner,
            corridor_stopper=self._stop_corridor_for_ledger,
            screener_stopper=self._stop_screener_for_ledger,
            portfolio_live_stopper=self._stop_portfolio_for_sync,
            refresh_acquire=self.acquire_refresh,
            refresh_release=self.release_refresh,
            refresh_owner_getter=lambda: self.refresh_owner,
        )
        self.portfolio_live_legs = LiveLegQuoteService(
            self.broker_client,
            self.settings,
            clock=self.fetcher.clock,
            sleep=self.fetcher.sleep,
            greeks_fallback=make_bsm_greeks_fallback(self.settings.analytics.risk_free_rate),
        )
        self.portfolio_live = PortfolioLiveService(
            self.portfolio,
            self.portfolio_live_legs,
            settings=self.settings,
            clock=self.fetcher.clock,
            is_busy=self.refresh_lock.locked,
            busy_error=self._busy_error,
            stop_corridor=self._stop_corridor_for_portfolio,
            stop_screener=self._stop_screener_for_portfolio,
            runner=self.runner,
        )

    @property
    def refresh_lock(self) -> asyncio.Lock:
        return self.refresh_coordinator.refresh_lock

    @refresh_lock.setter
    def refresh_lock(self, lock: asyncio.Lock) -> None:
        self.refresh_coordinator.refresh_lock = lock

    @property
    def refresh_owner(self) -> str | None:
        return self.refresh_coordinator.refresh_owner

    @refresh_owner.setter
    def refresh_owner(self, owner: str | None) -> None:
        self.refresh_coordinator.refresh_owner = owner

    @property
    def last_corridor_stop(self) -> dict[str, Any] | None:
        return self.refresh_coordinator.last_corridor_stop

    @last_corridor_stop.setter
    def last_corridor_stop(self, value: dict[str, Any] | None) -> None:
        self.refresh_coordinator.last_corridor_stop = value

    @property
    def _ticker_capabilities(self) -> dict[str, tuple[list[float], list[float], int]]:
        return self.refresh_coordinator.ticker_capabilities

    @property
    def tracked_dir(self) -> Path:
        """Tracked paper-trade quote directory resolved strictly under `repo.root`."""
        return self.paper_trades.store.tracked_dir

    def _load_known_option_conids(self, raw_ticker: str) -> dict[tuple[str, float, str], int]:
        return self.refresh_coordinator.load_known_option_conids(raw_ticker)

    async def acquire_refresh(self, owner: str, timeout_sec: float = 0.0) -> bool:
        return await self.refresh_coordinator.acquire_refresh(owner, timeout_sec)

    def set_refresh_owner(self, owner: str) -> None:
        self.refresh_coordinator.set_refresh_owner(owner)

    def release_refresh(self) -> None:
        self.refresh_coordinator.release_refresh()

    def _busy_error(self) -> RefreshBusyError:
        return self.refresh_coordinator.busy_error()

    async def _stop_corridor_feed(self, *, reason: str, ticker: str | None = None) -> int:
        return await self.refresh_coordinator.stop_corridor_feed(reason=reason, ticker=ticker)

    def _stop_screener_feed(self, *, reason: ScreenerLiveStopReason) -> int:
        return self.refresh_coordinator.stop_screener_feed(reason=reason)

    async def _stop_live_feeds(
        self, *, reason: ScreenerLiveStopReason, ticker: str | None = None
    ) -> LiveFeedsStopped:
        return await self.refresh_coordinator.stop_live_feeds(reason=reason, ticker=ticker)

    async def _stop_corridor(
        self, *, reason: ScreenerLiveStopReason, ticker: str | None = None
    ) -> int:
        stopped = await self._stop_live_feeds(reason=reason, ticker=ticker)
        return stopped.corridor_lines

    async def _stop_corridor_for_ledger(self) -> int:
        return await self._stop_corridor_feed(reason="ledger")

    async def _stop_screener_for_ledger(self) -> int:
        return self._stop_screener_feed(reason="ledger")

    async def _stop_corridor_for_screener(self) -> int:
        return await self._stop_corridor_feed(reason="screener_stream")

    async def _stop_portfolio_for_ledger(self) -> int:
        return self.refresh_coordinator.stop_portfolio_feed(reason="ledger")

    async def _stop_portfolio_for_sync(self) -> int:
        return self.refresh_coordinator.stop_portfolio_feed(reason="portfolio_sync")

    async def _stop_portfolio_for_screener(self) -> int:
        return self.refresh_coordinator.stop_portfolio_feed(reason="screener_stream")

    async def _stop_corridor_for_portfolio(self) -> int:
        return await self._stop_corridor_feed(reason="portfolio_stream")

    async def _stop_screener_for_portfolio(self) -> int:
        return self._stop_screener_feed(reason="portfolio_stream")

    def _on_corridor_stream_register(self) -> list[str]:
        return self.refresh_coordinator.on_corridor_stream_register()

    def _handle_ledger_changed(self) -> None:
        if hasattr(self, "paper_trades"):
            self.sync_paper_trades_from_ledger()

    def _safe_sync_paper_trades_from_ledger(self, context: str) -> None:
        try:
            self.sync_paper_trades_from_ledger()
        except Exception as exc:
            logger.warning("%s ledger -> paper trade sync failed: %s", context, exc)

    def sync_paper_trades_from_ledger(self) -> PaperTradesLedgerSyncResponse:
        """Reconcile open Trade Ledger option positions into the Paper Trade registry."""
        report = self.ledger.build_full_open_report()
        return self.paper_trades.sync_from_ledger_report(report)

    def ensure_layout(self) -> None:
        """Ensure chain CSV, ledger archive, paper-trade and watchlist directories exist."""
        self.repo.ensure_layout()
        self.ledger.ensure_layout()
        self.paper_trades.ensure_layout()
        self.watchlist.ensure_layout()
        self.logos.ensure_layout()
        if hasattr(self.ledger, "repo") and self.ledger.repo.load_positions().height > 0:
            self._safe_sync_paper_trades_from_ledger("startup")

    def validate_ticker(self, raw_ticker: str) -> str:
        return self.validator.validate_selection(raw_ticker)

    def get_status(self, ticker: str | None = None) -> GatewayStatusResponse:
        ibkr = self.settings.ibkr
        wl = self.settings.watchlist
        oc = self.settings.options_chain
        corridor = self.settings.corridor
        active_md = (
            self.broker_client.get_active_market_data_type()
            if hasattr(self.broker_client, "get_active_market_data_type")
            else int(self.broker_client.current_type)
        )
        cap_sym: str | None = None
        if ticker is not None and ticker.strip():
            try:
                cap_sym = self.validate_ticker(ticker)
            except InvalidTickerError:
                cap_sym = None
        caps = self._ticker_capabilities.get(cap_sym) if cap_sym else None
        avail_steps = list(caps[0]) if caps else list(oc.allowed_strike_steps)
        avail_ranges = list(caps[1]) if caps else list(oc.allowed_range_pcts)
        ledger_status = self.ledger.get_ledger_status()
        conn_state_raw = getattr(self.broker_client, "connection_state", None)
        conn_state: Literal["connected", "timeout_reset", "connection_lost", "offline"] = (
            conn_state_raw
            if conn_state_raw in ("connected", "timeout_reset", "connection_lost", "offline")
            else ("connected" if self.broker_client.is_connected else "offline")
        )
        raw_notice = getattr(self.broker_client, "connection_notice", None)
        conn_notice = (
            (sanitize_client_notice(raw_notice) or None)
            if isinstance(raw_notice, str) and raw_notice.strip()
            else None
        )
        return GatewayStatusResponse(
            connected=self.broker_client.is_connected,
            connection_state=conn_state,
            connection_notice=conn_notice,
            host=ibkr.host,
            port=ibkr.port,
            client_id=ibkr.client_id,
            market_data_mode=ibkr.market_data_mode,
            default_market_data_type=ibkr.default_market_data_type,
            fallback_market_data_type=ibkr.fallback_market_data_type,
            active_market_data_type=active_md,
            live_subscription_missing=bool(
                getattr(self.broker_client, "live_subscription_missing", False)
            ),
            default_ticker=wl.default_ticker,
            watchlist=self.watchlist.cached_tickers(),
            allow_custom_ticker=wl.allow_custom_ticker,
            default_range_pct=oc.default_range_pct,
            allowed_range_pcts=list(oc.allowed_range_pcts),
            default_strike_step=oc.default_strike_step,
            allowed_strike_steps=list(oc.allowed_strike_steps),
            dte_min=oc.dte_min,
            dte_max=oc.dte_max,
            include_short_dte_for_backtest=oc.include_short_dte_for_backtest,
            available_strike_steps=avail_steps,
            available_range_pcts=avail_ranges,
            active_capabilities_ticker=cap_sym if caps else None,
            flex_configured=ledger_status.flex_configured,
            flex_monthly_configured=ledger_status.flex_monthly_configured,
            flex_trade_conf_configured=ledger_status.flex_trade_conf_configured,
            gateway_ledger_sync_enabled=ledger_status.gateway_sync_enabled,
            corridor_default_window_strikes=corridor.default_window_strikes,
            corridor_default_max_contracts=corridor.default_max_contracts,
            corridor_hard_max_contracts=corridor.hard_max_contracts,
        )

    def list_snapshots(self, raw_ticker: str) -> SnapshotsListResponse:
        return self.chain_analytics.list_snapshots(raw_ticker)

    def build_analytics_payload(
        self,
        df: pl.DataFrame,
        *,
        source: Literal["CACHE", "LIVE_REFRESH"],
        notices: list[str] | None = None,
        range_pct: float | None = None,
        strike_step: float | None = None,
        requested_strike_step: float | None = None,
        exchange_validated_strike_count: int | None = None,
        exchange_native_verified: bool | None = None,
        available_strike_steps: list[float] | None = None,
        available_range_pcts: list[float] | None = None,
        spot_source: SpotSource | None = None,
        quoted_contract_count: int | None = None,
        quote_coverage: float | None = None,
        prior_close_only_count: int | None = None,
        partial: bool = False,
        partial_reason: PartialReason | None = None,
    ) -> ChainAnalyticsResponse:
        return self.chain_analytics.build_analytics_payload(
            df,
            source=source,
            notices=notices,
            range_pct=range_pct,
            strike_step=strike_step,
            requested_strike_step=requested_strike_step,
            exchange_validated_strike_count=exchange_validated_strike_count,
            exchange_native_verified=exchange_native_verified,
            available_strike_steps=available_strike_steps,
            available_range_pcts=available_range_pcts,
            spot_source=spot_source,
            quoted_contract_count=quoted_contract_count,
            quote_coverage=quote_coverage,
            prior_close_only_count=prior_close_only_count,
            partial=partial,
            partial_reason=partial_reason,
        )

    def load_chain_analytics(
        self,
        raw_ticker: str,
        snapshot_id: str | None = None,
        *,
        dte_min: int | None = None,
        dte_max: int | None = None,
    ) -> ChainAnalyticsResponse:
        return self.chain_analytics.load_chain_analytics(
            raw_ticker, snapshot_id, dte_min=dte_min, dte_max=dte_max
        )

    def resolve_csv_path(self, raw_ticker: str, snapshot_id: str | None = None) -> Path:
        return self.chain_analytics.resolve_csv_path(raw_ticker, snapshot_id)

    def load_enriched_snapshot(self, raw_ticker: str, snapshot_id: str) -> pl.DataFrame:
        return self.chain_analytics.load_enriched_snapshot(raw_ticker, snapshot_id)

    async def fetch_corridor_quotes(self, payload: CorridorQuotesRequest) -> CorridorQuoteFrame:
        hard_cap = min(self.settings.corridor.hard_max_contracts, CORRIDOR_MAX_CONTRACTS)
        effective_max = min(payload.max_contracts, hard_cap)

        def _prepare_selection() -> tuple[str, str, Any]:
            sym, s_id, enriched = self.chain_analytics.load_enriched_chain(
                payload.ticker, payload.snapshot_id, apply_corridor_overlay=False
            )
            sel = self.chain_analytics.select_corridor(
                enriched,
                target_expiry=payload.target_expiry,
                window_strikes=payload.window_strikes,
                max_contracts=effective_max,
                priority_legs=payload.priority_legs,
            )
            return sym, s_id, sel

        symbol, snap_id, selection = await self.runner(_prepare_selection)
        if not await self.acquire_refresh(f"corridor:{symbol}"):
            raise self._busy_error()
        try:
            stopped = await self._stop_live_feeds(reason="corridor_snapshot", ticker=symbol)
            frame = await self.corridor.fetch_corridor_quotes(
                selection, snapshot_id=snap_id, on_frame=self.corridor_cache.record
            )
            if stopped.screener_lines > 0:
                notice = screener_stop_notice(
                    stopped.screener_lines, "before the Wall Corridor snapshot"
                )
                frame = frame.model_copy(update={"notices": [*frame.notices, notice]})
            return frame
        except ValueError as exc:
            raise InvalidRequestError(str(exc)) from exc
        finally:
            self.release_refresh()

    async def open_corridor_stream(
        self,
        raw_ticker: str,
        *,
        snapshot_id: str | None = None,
        target_expiry: str | None = None,
        window_strikes: int = DEFAULT_WINDOW_STRIKES,
        max_contracts: int = DEFAULT_CORRIDOR_MAX_CONTRACTS,
        priority_legs: Sequence[CorridorLegRef] = (),
        poll_interval_sec: float | None = None,
        is_disconnected: Callable[[], bool | Awaitable[bool]] | None = None,
        max_frames: int | None = None,
    ) -> AsyncGenerator[CorridorQuoteFrame, None]:
        if self.refresh_lock.locked():
            raise self._busy_error()
        hard_cap = min(self.settings.corridor.hard_max_contracts, CORRIDOR_MAX_CONTRACTS)
        effective_max = min(max_contracts, hard_cap)

        def _prepare_selection() -> tuple[str, Any]:
            _, s_id, enriched = self.chain_analytics.load_enriched_chain(
                raw_ticker, snapshot_id, apply_corridor_overlay=False
            )
            sel = self.chain_analytics.select_corridor(
                enriched,
                target_expiry=target_expiry,
                window_strikes=window_strikes,
                max_contracts=effective_max,
                priority_legs=priority_legs,
            )
            return s_id, sel

        snap_id, selection = await self.runner(_prepare_selection)
        await self.broker_client.ensure_connected()
        return self.corridor.stream_corridor_quotes(
            selection,
            snapshot_id=snap_id,
            poll_interval_sec=poll_interval_sec,
            is_disconnected=is_disconnected,
            max_frames=max_frames,
            on_frame=self.corridor_cache.record,
            is_busy=self.refresh_lock.locked,
            on_register=self._on_corridor_stream_register,
        )

    async def stop_corridor_streams(self) -> CorridorStopResponse:
        stopped = await self.corridor.stop_all_streams()
        if stopped > 0:
            self.last_corridor_stop = {
                "reason": "manual_stop",
                "ticker": None,
                "stopped_subscriptions": stopped,
                "stopped_at_utc": self.refresh_coordinator.utc_now_iso(),
            }
        return CorridorStopResponse(
            stopped_subscriptions=stopped,
            active_streams=self.corridor.active_stream_count,
        )

    def build_strategy_candidates(
        self,
        symbol: str,
        enriched: pl.DataFrame,
        kinds: Sequence[PresetStrategyKind],
        *,
        target_expiry: str | None = None,
        dte_min: int | None = None,
        dte_max: int | None = None,
        days_forward: int = 0,
        iv_shift: float = 0.0,
        qty_multiplier: int = 1,
        stock_shares: int = 0,
        min_net_credit_dollars: float | None = None,
        min_ror_pct: float | None = None,
    ) -> list[StrategyCandidateOutcome]:
        return self.chain_analytics.build_strategy_candidates(
            symbol,
            enriched,
            kinds,
            target_expiry=target_expiry,
            dte_min=dte_min,
            dte_max=dte_max,
            days_forward=days_forward,
            iv_shift=iv_shift,
            qty_multiplier=qty_multiplier,
            stock_shares=stock_shares,
            min_net_credit_dollars=min_net_credit_dollars,
            min_ror_pct=min_ror_pct,
        )

    def search_screener_candidates(
        self,
        symbol: str,
        enriched: pl.DataFrame,
        kinds: Sequence[PresetStrategyKind],
        *,
        dte_min: int | None = None,
        dte_max: int | None = None,
        filters: StrategyCandidateFilters | None = None,
        rank_by: ScreenerRankBy = "desk_score",
    ) -> dict[PresetStrategyKind, ScreenerSearchResult]:
        return self.chain_analytics.search_screener_candidates(
            symbol,
            enriched,
            kinds,
            dte_min=dte_min,
            dte_max=dte_max,
            filters=filters,
            rank_by=rank_by,
        )

    def _load_held_stock_shares(self) -> dict[str, float]:
        """Read-only map of held open `STK` shares per ticker from the local ledger archive."""
        try:
            pos_df = self.ledger.repo.load_positions()
        except Exception:
            return {}
        if pos_df.is_empty():
            return {}
        held: dict[str, float] = {}
        for row in pos_df.iter_rows(named=True):
            if str(row.get("asset_class") or "").upper() != "STK":
                continue
            sym = str(row.get("underlying") or "").strip().upper()
            qty = float(row.get("position") or 0.0)
            if sym and qty > 0.0:
                held[sym] = held.get(sym, 0.0) + qty
        return held

    def suggest_strategies(self, payload: StrategySuggestRequest) -> StrategySuggestResponse:
        return self.chain_analytics.suggest_strategies(
            payload, build_candidates=self.build_strategy_candidates
        )

    def evaluate_strategy(self, payload: StrategyEvaluateRequest) -> StrategyEvaluationResponse:
        return self.chain_analytics.evaluate_strategy(payload)

    def resolve_fetch_window(
        self,
        dte_min: int | None,
        dte_max: int | None,
        include_short_dte: bool | None,
    ) -> tuple[int, int, bool]:
        return self.refresh_coordinator.resolve_fetch_window(dte_min, dte_max, include_short_dte)

    async def refresh_ticker_locked(
        self,
        raw_ticker: str,
        *,
        range_pct: float,
        strike_step: float | None,
        dte_min: int | None,
        dte_max: int | None,
        include_short_dte: bool,
        progress: ChainFetchProgress | None = None,
        on_saved: Callable[[TickerRefreshOutcome], None] | None = None,
    ) -> TickerRefreshOutcome:
        return await self.refresh_coordinator.refresh_ticker_locked(
            raw_ticker,
            range_pct=range_pct,
            strike_step=strike_step,
            dte_min=dte_min,
            dte_max=dte_max,
            include_short_dte=include_short_dte,
            progress=progress,
            on_saved=on_saved,
        )

    def save_partial_ticker_locked(
        self,
        raw_ticker: str,
        progress: ChainFetchProgress,
        reason: PartialReason,
    ) -> TickerRefreshOutcome | None:
        return self.refresh_coordinator.save_partial_ticker_locked(raw_ticker, progress, reason)

    async def save_partial_ticker_locked_async(
        self,
        raw_ticker: str,
        progress: ChainFetchProgress,
        reason: PartialReason,
    ) -> TickerRefreshOutcome | None:
        if "save_partial_ticker_locked" in self.__dict__:
            return await self.refresh_coordinator.runner(
                lambda: self.save_partial_ticker_locked(raw_ticker, progress, reason)
            )
        return await self.refresh_coordinator.save_partial_ticker_locked_async(
            raw_ticker, progress, reason
        )

    async def refresh_chain(self, req: RefreshRequest) -> ChainAnalyticsResponse:
        symbol = self.validate_ticker(req.ticker)
        eff_dte_min, eff_dte_max, include_short = self.resolve_fetch_window(
            req.dte_min, req.dte_max, req.include_short_dte
        )
        disp_min = eff_dte_min if req.display_dte_min is None else int(req.display_dte_min)
        disp_max = eff_dte_max if req.display_dte_max is None else int(req.display_dte_max)
        if disp_min > disp_max:
            raise InvalidRequestError("display_dte_min must be <= display_dte_max")

        if not await self.acquire_refresh(f"refresh:{symbol}"):
            raise self._busy_error()
        try:
            notices: list[str] = []
            stopped = await self._stop_live_feeds(reason="refresh_chain", ticker=symbol)
            if stopped.corridor_lines > 0:
                notices.append(
                    f"Stopped {stopped.corridor_lines} active Wall Corridor quote stream(s) "
                    "before chain refresh to stay within IBKR's 100-line ceiling."
                )
            if stopped.screener_lines > 0:
                notices.append(screener_stop_notice(stopped.screener_lines, "before chain refresh"))
            outcome = await self.refresh_ticker_locked(
                symbol,
                range_pct=req.range_pct,
                strike_step=req.strike_step,
                dte_min=req.dte_min,
                dte_max=req.dte_max,
                include_short_dte=include_short,
            )
            notices.extend(outcome.notices)
            enriched_df = outcome.enriched
            meta = outcome.meta
            plan = outcome.plan

            def _build_refresh_payload() -> ChainAnalyticsResponse:
                display_df = enriched_df.filter(pl.col("dte").is_between(disp_min, disp_max))
                if display_df.height == 0 and enriched_df.height > 0:
                    display_df = enriched_df
                    notices.append(
                        f"No contracts in display DTE window [{disp_min}, {disp_max}]; "
                        f"showing all {enriched_df.height} archived contract(s)."
                    )
                same_slice = display_df.height == enriched_df.height
                return self.build_analytics_payload(
                    display_df,
                    source="LIVE_REFRESH",
                    notices=notices,
                    range_pct=plan.range_pct,
                    strike_step=outcome.actual_step,
                    requested_strike_step=outcome.requested_step,
                    exchange_validated_strike_count=outcome.validated_count,
                    exchange_native_verified=bool(plan.exchange_native_verified),
                    available_strike_steps=outcome.available_strike_steps,
                    available_range_pcts=outcome.available_range_pcts,
                    spot_source=meta.spot_source,
                    quoted_contract_count=meta.quoted_contract_count if same_slice else None,
                    quote_coverage=meta.quote_coverage if same_slice else None,
                    prior_close_only_count=meta.prior_close_only_count if same_slice else None,
                )

            return await self.runner(_build_refresh_payload)
        finally:
            self.release_refresh()

    def get_ledger_dashboard(
        self,
        *,
        window: str = "1M",
        ticker: str = "ALL",
        group_by: str = "campaigns",
        view: str = "realized",
        include_stock_gain: bool = False,
    ) -> LedgerDashboardResponse:
        return self.ledger.get_ledger_dashboard(
            window=window,
            ticker=ticker,
            group_by=group_by,
            view=view,
            include_stock_gain=include_stock_gain,
        )

    async def sync_ledger(
        self,
        *,
        mode: str = "auto",
        include_gateway: bool | None = None,
    ) -> LedgerSyncResponse:
        if getattr(self.ledger, "_refresh_acquire", None) is not None:
            res = await self.ledger.sync_ledger(mode=mode, include_gateway=include_gateway)
        else:
            run_gateway = self.settings.ledger.gateway_sync_enabled and include_gateway is not False
            if not run_gateway:
                res = await self.ledger.sync_ledger(mode=mode, include_gateway=include_gateway)
            else:
                if not await self.acquire_refresh("ledger:sync"):
                    raise self._busy_error()
                try:
                    await self._stop_live_feeds(reason="ledger_sync")
                    res = await self.ledger.sync_ledger(mode=mode, include_gateway=include_gateway)
                finally:
                    self.release_refresh()
        if getattr(self.ledger, "_on_ledger_changed", None) is None:
            await self.runner(lambda: self._safe_sync_paper_trades_from_ledger("sync_ledger"))
        return res

    def import_ledger_file(self, filename: str, raw_bytes: bytes) -> LedgerImportResponse:
        res = self.ledger.import_ledger_file(filename, raw_bytes)
        if getattr(self.ledger, "_on_ledger_changed", None) is None:
            self._safe_sync_paper_trades_from_ledger("import_ledger_file")
        return res

    async def refresh_open_ledger_mtm(self) -> LedgerMTMRefreshResponse:
        if getattr(self.ledger, "_refresh_acquire", None) is not None:
            return await self.ledger.refresh_open_mtm()
        if not await self.acquire_refresh("ledger:mtm"):
            raise self._busy_error()
        try:
            await self._stop_live_feeds(reason="ledger_mtm")
            return await self.ledger.refresh_open_mtm()
        finally:
            self.release_refresh()
