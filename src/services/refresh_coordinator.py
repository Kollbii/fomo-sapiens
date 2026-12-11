"""Refresh lock arbitration, live-feed teardown, and locked IBKR snapshot persistence."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

import polars as pl

from src.analytics.bsm_fallback import BSMFallbackEngine
from src.broker.client import IBKRBrokerClient
from src.broker.contracts import ChainPlan
from src.broker.corridor import CorridorQuoteService
from src.broker.fetcher import (
    ChainFetchProgress,
    ExactContractSpec,
    FetchResult,
    PagedOptionChainFetcher,
)
from src.core.config import Settings
from src.core.exceptions import (
    InvalidRequestError,
    InvalidTickerError,
    RefreshBusyError,
    SnapshotNotFoundError,
    StorageSchemaError,
)
from src.core.security import TickerValidator
from src.core.time_utils import ensure_utc, normalize_iso_expiry, today_et_iso, utc_now_iso
from src.services._concurrency import BlockingRunner, default_blocking_runner
from src.services.ledger import LedgerService
from src.services.paper_trades import PaperTradeService
from src.services.schemas import PortfolioLiveStopReason, ScreenerLiveStopReason
from src.services.screener_live import ScreenerLiveService

if TYPE_CHECKING:
    from src.services.portfolio_live import PortfolioLiveService
from src.storage.csv_repository import CSVRepository
from src.storage.schema import (
    OPTION_CHAIN_POLARS_SCHEMA,
    PartialReason,
    SnapshotMeta,
    infer_chain_step_and_range,
)

logger = logging.getLogger(__name__)
_CONID_SEED_MAX_AGE = timedelta(days=7)


class TickerRefreshOutcome:
    """Result of one locked per-ticker refresh (fetch -> enrich -> save -> paper-trade quote)."""

    __slots__ = (
        "actual_step",
        "available_range_pcts",
        "available_strike_steps",
        "enriched",
        "latest_updated",
        "meta",
        "notices",
        "partial_reason",
        "plan",
        "requested_step",
        "symbol",
        "validated_count",
    )

    def __init__(
        self,
        *,
        symbol: str,
        enriched: pl.DataFrame,
        meta: SnapshotMeta,
        plan: ChainPlan,
        actual_step: float,
        requested_step: float,
        available_strike_steps: list[float],
        available_range_pcts: list[float],
        validated_count: int,
        notices: list[str],
        partial_reason: PartialReason | None = None,
        latest_updated: bool = True,
    ) -> None:
        self.symbol = symbol
        self.enriched = enriched
        self.meta = meta
        self.plan = plan
        self.actual_step = actual_step
        self.requested_step = requested_step
        self.available_strike_steps = available_strike_steps
        self.available_range_pcts = available_range_pcts
        self.validated_count = validated_count
        self.notices = notices
        self.partial_reason = partial_reason
        self.latest_updated = latest_updated

    @property
    def partial(self) -> bool:
        return self.partial_reason is not None


class LiveFeedsStopped:
    """IBKR lines freed per live feed before a `refresh_lock` operation."""

    __slots__ = ("corridor_lines", "portfolio_lines", "screener_lines")

    def __init__(
        self,
        *,
        corridor_lines: int = 0,
        screener_lines: int = 0,
        portfolio_lines: int = 0,
    ) -> None:
        self.corridor_lines = corridor_lines
        self.screener_lines = screener_lines
        self.portfolio_lines = portfolio_lines


_SCREENER_TO_PORTFOLIO_STOP_REASON: dict[ScreenerLiveStopReason, PortfolioLiveStopReason] = {
    "manual_stop": "manual_stop",
    "superseded": "superseded",
    "corridor_stream": "corridor_stream",
    "corridor_snapshot": "corridor_snapshot",
    "portfolio_stream": "superseded",
    "portfolio_sync": "portfolio_sync",
    "refresh_chain": "refresh_chain",
    "batch_refresh": "batch_refresh",
    "ledger": "ledger",
    "ledger_sync": "ledger_sync",
    "ledger_mtm": "ledger_mtm",
    "shutdown": "shutdown",
}


class RefreshCoordinator:
    """Owns IBKR refresh-lock arbitration, live-feed teardown, and locked chain persistence."""

    def __init__(
        self,
        *,
        settings: Settings,
        repo: CSVRepository,
        fetcher: PagedOptionChainFetcher,
        corridor: CorridorQuoteService,
        validator: TickerValidator,
        paper_trades: PaperTradeService,
        ledger: LedgerService,
        screener_live_getter: Callable[[], ScreenerLiveService | None],
        portfolio_live_getter: Callable[[], PortfolioLiveService | None] | None = None,
        broker_client: IBKRBrokerClient | None = None,
        runner: BlockingRunner | None = None,
    ) -> None:
        self.settings = settings
        self.repo = repo
        self.fetcher = fetcher
        self.corridor = corridor
        self.validator = validator
        self.paper_trades = paper_trades
        self.ledger = ledger
        self._screener_live_getter = screener_live_getter
        self._portfolio_live_getter = portfolio_live_getter
        self.broker_client = broker_client
        self.runner: BlockingRunner = runner or default_blocking_runner
        self.refresh_lock = asyncio.Lock()
        self.refresh_owner: str | None = None
        self.last_corridor_stop: dict[str, Any] | None = None
        self.ticker_capabilities: dict[str, tuple[list[float], list[float], int]] = {}

    def utc_now_iso(self) -> str:
        return utc_now_iso(self.fetcher.clock())

    def load_known_option_conids(self, raw_ticker: str) -> dict[tuple[str, float, str], int]:
        """Seed `(expiry_YYYYMMDD, strike, right) -> option_conid` from fresh latest CSV."""
        try:
            symbol = TickerValidator.validate(raw_ticker)
            df = self.repo.load_latest(symbol)
        except (InvalidTickerError, SnapshotNotFoundError, StorageSchemaError, OSError):
            return {}
        if df.height == 0:
            return {}
        raw_ts = df["snapshot_ts_utc"][0]
        if not isinstance(raw_ts, str) or not raw_ts:
            return {}
        try:
            snap_ts = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        except ValueError:
            return {}
        snap_utc = ensure_utc(snap_ts)
        now_utc = ensure_utc(self.fetcher.clock())
        if (now_utc - snap_utc) > _CONID_SEED_MAX_AGE:
            return {}

        known: dict[tuple[str, float, str], int] = {}
        for row_sym, raw_exp, raw_strike, raw_right, raw_conid in df.select(
            ["underlying", "expiry", "strike", "right", "option_conid"]
        ).iter_rows():
            if str(row_sym or "").upper() != symbol:
                continue
            if raw_conid is None or int(raw_conid) <= 0:
                continue
            exp_clean = str(raw_exp or "").strip().replace("-", "")[:8]
            if len(exp_clean) != 8 or not exp_clean.isdigit():
                continue
            right_u = str(raw_right or "").strip().upper()
            if right_u not in ("C", "P"):
                continue
            if raw_strike is None:
                continue
            strike_k = round(float(raw_strike), 6)
            if strike_k <= 0.0:
                continue
            known[(exp_clean, strike_k, right_u)] = int(raw_conid)
        return known

    async def acquire_refresh(self, owner: str, timeout_sec: float = 0.0) -> bool:
        """Acquire the IBKR 100-line budget lock; waits up to `timeout_sec` when `> 0`."""
        if not self.refresh_lock.locked():
            await self.refresh_lock.acquire()
            self.refresh_owner = owner
            return True
        if timeout_sec <= 0.0:
            return False
        try:
            await asyncio.wait_for(self.refresh_lock.acquire(), timeout=timeout_sec)
        except TimeoutError:
            return False
        self.refresh_owner = owner
        return True

    def set_refresh_owner(self, owner: str) -> None:
        """Relabel the current lock holder (batch progress); no-op when the lock is free."""
        if self.refresh_lock.locked():
            self.refresh_owner = owner

    def release_refresh(self) -> None:
        """Release the IBKR refresh lock if currently held."""
        self.refresh_owner = None
        if self.refresh_lock.locked():
            self.refresh_lock.release()

    def busy_error(self) -> RefreshBusyError:
        holder = self.refresh_owner or "another operation"
        return RefreshBusyError(
            f"Another IBKR refresh ({holder}) is currently in progress; retry shortly.",
            owner=holder,
            retry_after_sec=10,
        )

    async def stop_corridor_feed(self, *, reason: str, ticker: str | None = None) -> int:
        if self.corridor.active_stream_count <= 0:
            return 0
        stopped = await self.corridor.stop_all_streams()
        self.last_corridor_stop = {
            "reason": reason,
            "ticker": ticker,
            "stopped_subscriptions": stopped,
            "stopped_at_utc": self.utc_now_iso(),
        }
        return stopped

    def stop_screener_feed(self, *, reason: ScreenerLiveStopReason) -> int:
        screener_live = self._screener_live_getter()
        if screener_live is None:
            return 0
        return screener_live.stop_now(reason=reason)

    def stop_portfolio_feed(self, *, reason: PortfolioLiveStopReason) -> int:
        portfolio_live = (
            self._portfolio_live_getter() if self._portfolio_live_getter is not None else None
        )
        if portfolio_live is None:
            return 0
        return portfolio_live.stop_now(reason=reason)

    async def stop_live_feeds(
        self, *, reason: ScreenerLiveStopReason, ticker: str | None = None
    ) -> LiveFeedsStopped:
        """Stop EVERY live feed (Corridor + screener + portfolio) before `refresh_lock`."""
        corridor_lines = 0
        screener_lines = 0
        portfolio_lines = 0
        try:
            corridor_lines = await self.stop_corridor_feed(reason=reason, ticker=ticker)
        finally:
            try:
                screener_lines = self.stop_screener_feed(reason=reason)
            finally:
                portfolio_lines = self.stop_portfolio_feed(
                    reason=_SCREENER_TO_PORTFOLIO_STOP_REASON[reason]
                )
        return LiveFeedsStopped(
            corridor_lines=corridor_lines,
            screener_lines=screener_lines,
            portfolio_lines=portfolio_lines,
        )

    def on_corridor_stream_register(self) -> list[str]:
        """The Corridor stream claims the single live feed: stop screener and portfolio feeds."""
        stopped_screener = self.stop_screener_feed(reason="corridor_stream")
        stopped_portfolio = self.stop_portfolio_feed(reason="corridor_stream")
        notices: list[str] = []
        if stopped_screener > 0:
            notices.append(
                f"Stopped the live Best Option screener stream ({stopped_screener} line(s)): "
                "one live feed at a time."
            )
        if stopped_portfolio > 0:
            notices.append(
                f"Stopped the live Portfolio Standing stream ({stopped_portfolio} line(s)): "
                "one live feed at a time."
            )
        return notices

    def resolve_fetch_window(
        self,
        dte_min: int | None,
        dte_max: int | None,
        include_short_dte: bool | None,
    ) -> tuple[int, int, bool]:
        """Effective `(dte_min, dte_max, include_short_dte)` after config defaults; validates."""
        oc = self.settings.options_chain
        eff_dte_min = oc.dte_min if dte_min is None else int(dte_min)
        eff_dte_max = oc.dte_max if dte_max is None else int(dte_max)
        if eff_dte_min > eff_dte_max:
            raise InvalidRequestError("dte_min must be <= dte_max")
        include_short = (
            oc.include_short_dte_for_backtest
            if include_short_dte is None
            else bool(include_short_dte)
        )
        return eff_dte_min, eff_dte_max, include_short

    def historical_spot_envelope(
        self, symbol: str, market_date_iso: str
    ) -> tuple[float, float] | None:
        """Return `(min_spot, max_spot)` from non-partial archives with active expiries."""
        try:
            snaps = self.repo.list_snapshots(symbol)
        except Exception as exc:
            logger.debug("historical spot envelope lookup skipped for %s: %s", symbol, exc)
            return None
        spots: list[float] = []
        for meta in snaps:
            spot_val = meta.underlying_price
            if meta.is_partial or spot_val <= 0 or not math.isfinite(spot_val):
                continue
            if meta.expirations:
                if not any(str(exp) >= market_date_iso for exp in meta.expirations):
                    continue
            elif meta.market_date < market_date_iso:
                continue
            spots.append(float(meta.underlying_price))
        if not spots:
            return None
        return (min(spots), max(spots))

    @staticmethod
    def quoted_contract_keys_from_df(df: pl.DataFrame) -> set[tuple[str, float, str]]:
        """Extract `(expiry, round(strike, 4), right)` keys that already carry usable quotes."""
        if df.is_empty():
            return set()
        keys: set[tuple[str, float, str]] = set()
        for expiry, strike, right, bid, ask, mid, last_px, mark_px in df.select(
            ["expiry", "strike", "right", "bid", "ask", "mid", "last", "mark_price"]
        ).iter_rows():
            has_px = any(
                px is not None and math.isfinite(float(px)) and float(px) > 0.0
                for px in (bid, ask, mid, last_px, mark_px)
            )
            if not has_px:
                continue
            exp_s = str(expiry or "").strip()
            right_u = str(right or "").strip().upper()
            if exp_s and strike is not None and right_u in ("C", "P"):
                keys.add((exp_s, round(float(strike), 4), right_u))
        return keys

    def collect_unexpired_ledger_specs(
        self,
        symbol: str,
        market_date_iso: str,
        *,
        exclude_keys: set[tuple[str, float, str]] | None = None,
    ) -> list[ExactContractSpec]:
        """Collect unexpired Trade Ledger OPT contracts (open, closed, or assigned) for `symbol`."""
        ledger_repo = getattr(self.ledger, "repo", None)
        if ledger_repo is None:
            return []
        excluded = exclude_keys or set()
        spec_map: dict[tuple[str, float, str], ExactContractSpec] = {}
        try:
            frames = (
                ledger_repo.load_executions(),
                ledger_repo.load_positions(),
            )
        except (StorageSchemaError, OSError, ValueError) as exc:
            logger.warning("ledger leg scan skipped for %s refresh: %s", symbol, exc)
            return []

        for df in frames:
            if df.is_empty():
                continue
            filtered = df.filter(
                (pl.col("underlying") == symbol) & (pl.col("asset_class") == "OPT")
            )
            if filtered.is_empty():
                continue
            for raw_exp, raw_strike, raw_right, raw_conid in filtered.select(
                ["expiry", "strike", "right", "conid"]
            ).iter_rows():
                iso_exp = normalize_iso_expiry(raw_exp)
                if iso_exp is None or iso_exp < market_date_iso:
                    continue
                if raw_strike is None:
                    continue
                strike_f = float(raw_strike)
                if not math.isfinite(strike_f) or strike_f <= 0.0:
                    continue
                right_u = str(raw_right or "").strip().upper()
                if right_u not in ("C", "P"):
                    continue
                literal_right: Literal["C", "P"] = "C" if right_u == "C" else "P"
                conid = int(raw_conid) if raw_conid is not None and int(raw_conid) > 0 else 0
                spec = ExactContractSpec(
                    option_conid=conid,
                    expiry=iso_exp,
                    strike=strike_f,
                    right=literal_right,
                )
                key = spec.key()
                if key in excluded:
                    continue
                prev = spec_map.get(key)
                if prev is None or (prev.option_conid <= 0 and spec.option_conid > 0):
                    spec_map[key] = spec
        return list(spec_map.values())

    def _require_refresh_lock(self, caller: str) -> None:
        if not self.refresh_lock.locked():
            raise RuntimeError(f"{caller}() requires refresh_lock to be held")

    def save_fetch_result(
        self,
        symbol: str,
        fetch_res: FetchResult,
        *,
        partial_reason: PartialReason | None,
    ) -> TickerRefreshOutcome:
        """BSM-enrich a fetch result and archive it (complete or partial) as a Mode 1 snapshot."""
        oc = self.settings.options_chain
        notices: list[str] = []
        raw_df = pl.DataFrame(
            [r.model_dump() for r in fetch_res.rows],
            schema=OPTION_CHAIN_POLARS_SCHEMA,
        )
        enriched_df = BSMFallbackEngine.enrich_missing_greeks(
            raw_df, risk_free_rate=self.settings.analytics.risk_free_rate
        )
        inferred_step, _ = infer_chain_step_and_range(enriched_df)
        plan = fetch_res.plan
        plan_step = plan.strikes.effective_step
        actual_step = (
            inferred_step
            if (inferred_step is not None and inferred_step > plan_step + 1e-6)
            else plan_step
        )
        req_step = plan.strikes.requested_step
        notices.extend(fetch_res.notices)
        if actual_step > plan_step + 1e-6:
            notices.append(
                f"IBKR strikes for {symbol} spaced at ${actual_step:g} (requested ${req_step:g})."
            )
        avail_steps = (
            list(plan.available_strike_steps)
            if plan.available_strike_steps
            else list(oc.allowed_strike_steps)
        )
        avail_ranges = (
            list(plan.available_range_pcts)
            if plan.available_range_pcts
            else list(oc.allowed_range_pcts)
        )
        validated_count = (
            int(plan.exchange_validated_strike_count)
            if plan.exchange_validated_strike_count > 0
            else len({float(r.strike) for r in fetch_res.rows})
        )
        if partial_reason is None:
            self.ticker_capabilities[symbol] = (avail_steps, avail_ranges, validated_count)
        saved = self.repo.save_snapshot_result(
            symbol,
            enriched_df.to_dicts(),
            range_pct=plan.range_pct,
            strike_step=actual_step,
            requested_strike_step=req_step,
            spot_source=plan.underlying.spot_source,
            partial_reason=partial_reason,
        )
        if partial_reason is not None and not saved.latest_updated:
            notices.append(
                f"Partial snapshot {saved.meta.snapshot_id} archived; the latest cache for "
                f"{symbol} still holds the previous complete snapshot."
            )
        return TickerRefreshOutcome(
            symbol=symbol,
            enriched=enriched_df,
            meta=saved.meta,
            plan=plan,
            actual_step=actual_step,
            requested_step=req_step,
            available_strike_steps=avail_steps,
            available_range_pcts=avail_ranges,
            validated_count=validated_count,
            notices=notices,
            partial_reason=partial_reason,
            latest_updated=saved.latest_updated,
        )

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
        """Fetch -> BSM enrich -> save Mode 1 snapshot -> quote paper trades for ONE ticker."""
        self._require_refresh_lock("refresh_ticker_locked")
        symbol = self.validator.validate_selection(raw_ticker)
        market_date_iso = today_et_iso(self.fetcher.clock())
        spot_envelope = await self.runner(
            lambda: self.historical_spot_envelope(symbol, market_date_iso)
        )
        fetch_res = await self.fetcher.fetch_option_chain(
            symbol,
            range_pct=range_pct,
            strike_step=strike_step,
            dte_min=dte_min,
            dte_max=dte_max,
            include_short_dte=include_short_dte,
            spot_envelope=spot_envelope,
            progress=progress,
        )
        outcome = await self.runner(
            lambda: self.save_fetch_result(symbol, fetch_res, partial_reason=None)
        )
        if on_saved is not None:
            on_saved(outcome)

        def _collect_extra_specs() -> tuple[set[tuple[str, float, str]], list[ExactContractSpec]]:
            quoted = self.quoted_contract_keys_from_df(outcome.enriched)
            specs = self.collect_unexpired_ledger_specs(
                symbol, market_date_iso, exclude_keys=quoted
            )
            return quoted, specs

        already_quoted, ledger_specs = await self.runner(_collect_extra_specs)
        _, quote_notices = await self.paper_trades.quote_active_trades_for_refresh(
            symbol,
            underlying_conid=outcome.plan.underlying.conid,
            extra_specs=ledger_specs,
            already_quoted_keys=already_quoted,
        )
        outcome.notices.extend(quote_notices)
        return outcome

    def save_partial_ticker_locked(
        self,
        raw_ticker: str,
        progress: ChainFetchProgress,
        reason: PartialReason,
    ) -> TickerRefreshOutcome | None:
        """Archive the finished pages of an interrupted ticker refresh as a partial snapshot."""
        self._require_refresh_lock("save_partial_ticker_locked")
        symbol = self.validator.validate_selection(raw_ticker)
        fetch_res = self.fetcher.build_partial_result(progress)
        if fetch_res is None:
            return None
        if fetch_res.plan.underlying.symbol != symbol:
            raise RuntimeError("partial fetch progress belongs to another ticker")
        return self.save_fetch_result(symbol, fetch_res, partial_reason=reason)

    async def save_partial_ticker_locked_async(
        self,
        raw_ticker: str,
        progress: ChainFetchProgress,
        reason: PartialReason,
    ) -> TickerRefreshOutcome | None:
        """Async wrapper running `save_partial_ticker_locked` off the event loop."""
        return await self.runner(
            lambda: self.save_partial_ticker_locked(raw_ticker, progress, reason)
        )
