"""Paged option chain qualification and market-data collection (`<= 80` contracts/page)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from typing import Any

from ib_async import Option, Stock

from src.broker._conid_cache import OptionConidCache
from src.broker._fetcher_models import (
    DELAYED_GENERIC_TICKS as DELAYED_GENERIC_TICKS,
)
from src.broker._fetcher_models import (
    EMPTY_QUOTE_FALLBACK_THRESHOLD as EMPTY_QUOTE_FALLBACK_THRESHOLD,
)
from src.broker._fetcher_models import (
    LIVE_OPRA_GENERIC_TICKS as LIVE_OPRA_GENERIC_TICKS,
)
from src.broker._fetcher_models import (
    PACING_COOLDOWN_SEC as PACING_COOLDOWN_SEC,
)
from src.broker._fetcher_models import (
    PAGE_PACING_CHUNK_SIZE as PAGE_PACING_CHUNK_SIZE,
)
from src.broker._fetcher_models import (
    PAGE_PACING_PAUSE_SEC as PAGE_PACING_PAUSE_SEC,
)
from src.broker._fetcher_models import (
    ChainFetchProgress as ChainFetchProgress,
)
from src.broker._fetcher_models import (
    ConIdCacheKey as ConIdCacheKey,
)
from src.broker._fetcher_models import (
    ExactContractSpec as ExactContractSpec,
)
from src.broker._fetcher_models import (
    ExactQuoteResult as ExactQuoteResult,
)
from src.broker._fetcher_models import (
    FetchResult as FetchResult,
)
from src.broker._fetcher_models import (
    KnownConidsLoader as KnownConidsLoader,
)
from src.broker._fetcher_models import (
    PageCallback as PageCallback,
)
from src.broker._fetcher_models import (
    _contract_key as _contract_key,
)
from src.broker._fetcher_models import (
    _FinishedPage as _FinishedPage,
)
from src.broker._fetcher_models import (
    _is_qualified_contract as _is_qualified_contract,
)
from src.broker._fetcher_models import (
    _merge_and_dedupe_rows as _merge_and_dedupe_rows,
)
from src.broker._fetcher_models import (
    _row_quote_score as _row_quote_score,
)
from src.broker._fetcher_models import (
    empty_quote_ratio as empty_quote_ratio,
)
from src.broker._fetcher_models import (
    empty_real_quote_ratio as empty_real_quote_ratio,
)
from src.broker._fetcher_models import (
    has_real_quote as has_real_quote,
)
from src.broker._fetcher_models import (
    paginate_contracts as paginate_contracts,
)
from src.broker._page_collector import (
    cancel_paced,
    collect_page_once,
    collect_page_with_fallback,
    fetch_page_delayed,
    fetch_page_live_opra,
    heal_stale_precached_pages,
)
from src.broker.client import QUALIFY_CHUNK_SIZE, IBKRBrokerClient, SleepFn
from src.broker.contracts import ChainPlan, ContractDiscoveryService, market_date_for
from src.broker.parser import SnapshotContext, TickerParser
from src.core.config import Settings
from src.core.exceptions import OptionChainFetchError, PacingViolationError
from src.core.security import TickerValidator
from src.storage.csv_repository import make_snapshot_id
from src.storage.schema import OptionContractRow

logger = logging.getLogger(__name__)


class PagedOptionChainFetcher:
    """Downloads option chain market data in bounded pages (`<= 80` contracts/page)."""

    def __init__(
        self,
        client: IBKRBrokerClient,
        settings: Settings | None = None,
        discovery: ContractDiscoveryService | None = None,
        clock: Callable[[], datetime] | None = None,
        sleep: SleepFn = asyncio.sleep,
        known_conids_loader: KnownConidsLoader | None = None,
    ) -> None:
        self.client = client
        self.settings = settings or client.settings
        self.clock = clock or (lambda: datetime.now(UTC))
        self.sleep = sleep
        self.discovery = discovery or ContractDiscoveryService(
            client, self.settings, clock=self.clock, sleep=self.sleep
        )
        self._conid_cache_mgr = OptionConidCache(known_conids_loader)
        self._precached_contract_ids = self._conid_cache_mgr.precached_contract_ids
        self.active_cooldown_sec: float = self.settings.options_chain.inter_page_cooldown_sec
        self._notices: list[str] = []

    @property
    def _known_conids_loader(self) -> KnownConidsLoader | None:
        return self._conid_cache_mgr._known_conids_loader

    def _set_active_cooldown(self, cooldown: float) -> None:
        self.active_cooldown_sec = cooldown

    # Thin conId-cache delegates preserved for caller/test compatibility
    def _ensure_symbol_seeded(self, symbol: str) -> None:
        self._conid_cache_mgr._ensure_symbol_seeded(symbol)

    def _lookup_cached_conid(
        self,
        symbol: str,
        trading_class: str,
        multiplier: str,
        ib_expiry: str,
        strike: float,
        right: str,
    ) -> int | None:
        return self._conid_cache_mgr.lookup(
            symbol, trading_class, multiplier, ib_expiry, strike, right
        )

    def _store_qualified_conid(self, contract: Any) -> None:
        self._conid_cache_mgr.store(contract)

    def _invalidate_symbol_conid_cache(self, symbol: str) -> None:
        self._conid_cache_mgr.invalidate_symbol(symbol)

    def _build_option_candidate(
        self,
        *,
        symbol: str,
        trading_class: str,
        multiplier: str,
        exchange: str,
        ib_expiry: str,
        strike: float,
        right: str,
    ) -> Option:
        return self._conid_cache_mgr.build_option_candidate(
            symbol=symbol,
            trading_class=trading_class,
            multiplier=multiplier,
            exchange=exchange,
            ib_expiry=ib_expiry,
            strike=strike,
            right=right,
        )

    @property
    def max_contracts_per_page(self) -> int:
        return self.settings.options_chain.max_contracts_per_page

    @property
    def max_pages_per_refresh(self) -> int:
        return self.settings.options_chain.max_pages_per_refresh

    def build_candidate_contracts(self, plan: ChainPlan) -> list[Option]:
        """Build exchange-verified `(expiry, strike, right)` candidate `Option` contracts."""
        symbol = plan.underlying.symbol.upper()
        candidates: list[Option] = []
        if plan.expiration_specs:
            for spec in plan.expiration_specs:
                for strike in spec.strikes:
                    for right in ("C", "P"):
                        if spec.exact_strikes_verified:
                            prequalified = spec.qualified_contracts.get((round(strike, 6), right))
                            if prequalified is not None:
                                candidates.append(prequalified)
                            continue
                        candidates.append(
                            self._build_option_candidate(
                                symbol=symbol,
                                trading_class=spec.trading_class,
                                multiplier=spec.multiplier,
                                exchange=plan.exchange,
                                ib_expiry=spec.match.ib_expiry,
                                strike=strike,
                                right=right,
                            )
                        )
            return candidates

        for exp in plan.expirations:
            for strike in plan.strikes.strikes:
                for right in ("C", "P"):
                    candidates.append(
                        self._build_option_candidate(
                            symbol=symbol,
                            trading_class=plan.trading_class,
                            multiplier=plan.multiplier,
                            exchange=plan.exchange,
                            ib_expiry=exp.ib_expiry,
                            strike=strike,
                            right=right,
                        )
                    )
        return candidates

    def partition_pages(self, contracts: Sequence[Any]) -> list[list[Any]]:
        """Partition `contracts` into pages of `<= max_contracts_per_page` (`80`)."""
        return paginate_contracts(
            contracts,
            max_per_page=self.max_contracts_per_page,
            max_pages=self.max_pages_per_refresh,
        )

    async def qualify_option_contracts(self, candidates: Sequence[Any]) -> list[Any]:
        """Qualify un-qualified `Option` contracts in bounded micro-batches."""
        if not candidates:
            raise OptionChainFetchError("No candidate option contracts to qualify")

        qualified_by_idx: dict[int, Any] = {}
        unqualified_items: list[tuple[int, Any]] = []
        for idx, candidate in enumerate(candidates):
            if int(getattr(candidate, "conId", 0) or 0) > 0:
                qualified_by_idx[idx] = candidate
            else:
                unqualified_items.append((idx, candidate))

        extra_qualified: list[Any] = []
        if unqualified_items:
            raw_batch = [contract for _, contract in unqualified_items]
            res = await self.client.qualify_contracts(
                raw_batch,
                stage_prefix="contract qualification",
                chunk_size=min(QUALIFY_CHUNK_SIZE, self.max_contracts_per_page),
                sleep=self.sleep,
            )
            if len(res) == len(unqualified_items):
                for (orig_idx, _), item in zip(unqualified_items, res, strict=True):
                    if _is_qualified_contract(item):
                        self._store_qualified_conid(item)
                        qualified_by_idx[orig_idx] = item
            else:
                for item in res:
                    if _is_qualified_contract(item):
                        self._store_qualified_conid(item)
                        extra_qualified.append(item)

        qualified = [
            qualified_by_idx[idx] for idx in range(len(candidates)) if idx in qualified_by_idx
        ]
        qualified.extend(extra_qualified)
        if not qualified:
            raise OptionChainFetchError("IBKR failed to qualify any option contracts in chain")
        dropped = len(candidates) - len(qualified)
        if dropped > 0:
            drop_msg = (
                f"Filtered out {dropped} unqualified contract(s) rejected by IBKR security "
                f"definition lookup; continuing with {len(qualified)} verified contract(s)."
            )
            self._notices.append(drop_msg)
            logger.warning(drop_msg)
        return qualified

    # Thin page-collector delegates preserved for caller/test compatibility
    async def _collect_page_once(
        self,
        page_contracts: Sequence[Any],
        *,
        generic_tick_list: str,
        ready_predicate: Callable[[Any], bool],
    ) -> list[Any]:
        return await collect_page_once(
            self.client,
            self.settings,
            page_contracts,
            generic_tick_list=generic_tick_list,
            ready_predicate=ready_predicate,
            sleep=self.sleep,
        )

    async def _cancel_paced(self, subscribed: Sequence[Any]) -> None:
        await cancel_paced(self.client.ib, subscribed, sleep=self.sleep)

    async def _collect_page_with_fallback(
        self,
        page_contracts: Sequence[Any],
        *,
        generic_tick_list: str,
        initial_ready: Callable[[Any], bool],
        allow_fallback: bool = True,
        check_live_downgrade: bool = False,
        stop_on_contract_not_found: bool = False,
    ) -> list[Any]:
        return await collect_page_with_fallback(
            self.client,
            self.settings,
            page_contracts,
            generic_tick_list=generic_tick_list,
            initial_ready=initial_ready,
            notices=self._notices,
            active_cooldown_sec=self.active_cooldown_sec,
            on_cooldown_escalated=self._set_active_cooldown,
            sleep=self.sleep,
            allow_fallback=allow_fallback,
            check_live_downgrade=check_live_downgrade,
            stop_on_contract_not_found=stop_on_contract_not_found,
        )

    async def _fetch_page_delayed(
        self,
        page_contracts: Sequence[Any],
        *,
        allow_fallback: bool = True,
        stop_on_contract_not_found: bool = False,
    ) -> list[Any]:
        return await fetch_page_delayed(
            self.client,
            self.settings,
            page_contracts,
            notices=self._notices,
            active_cooldown_sec=self.active_cooldown_sec,
            on_cooldown_escalated=self._set_active_cooldown,
            sleep=self.sleep,
            allow_fallback=allow_fallback,
            stop_on_contract_not_found=stop_on_contract_not_found,
        )

    async def _fetch_page_live_opra(
        self,
        page_contracts: Sequence[Any],
        *,
        allow_fallback: bool = True,
        stop_on_contract_not_found: bool = False,
    ) -> list[Any]:
        return await fetch_page_live_opra(
            self.client,
            self.settings,
            page_contracts,
            notices=self._notices,
            active_cooldown_sec=self.active_cooldown_sec,
            on_cooldown_escalated=self._set_active_cooldown,
            sleep=self.sleep,
            allow_fallback=allow_fallback,
            stop_on_contract_not_found=stop_on_contract_not_found,
        )

    async def _heal_stale_precached_pages(
        self, tail_pages: Sequence[Sequence[Any]]
    ) -> list[list[Any]]:
        return await heal_stale_precached_pages(
            tail_pages,
            conid_cache=self._conid_cache_mgr,
            notices=self._notices,
            qualify_contracts=self.qualify_option_contracts,
            partition_pages=self.partition_pages,
        )

    async def fetch_pages(
        self,
        contracts: Sequence[Any],
        *,
        on_page: PageCallback | None = None,
    ) -> tuple[list[Any], int]:
        """Partition `contracts` into `<= 80`-contract pages and collect all tickers."""
        pages = self.partition_pages(contracts)
        self.active_cooldown_sec = self.settings.options_chain.inter_page_cooldown_sec
        all_tickers: list[Any] = []
        self.client.reset_contract_not_found()

        idx = 0
        while idx < len(pages):
            page = pages[idx]
            has_precached = any(id(c) in self._precached_contract_ids for c in page)
            use_live = self.client.mode == "LIVE" and not self.client.live_subscription_missing
            if use_live:
                page_tickers = await self._fetch_page_live_opra(
                    page,
                    allow_fallback=(idx == 0),
                    stop_on_contract_not_found=has_precached,
                )
            else:
                page_tickers = await self._fetch_page_delayed(
                    page,
                    allow_fallback=(idx == 0),
                    stop_on_contract_not_found=has_precached,
                )

            err200_count = self.client.consume_contract_not_found()
            if err200_count > 0 and has_precached:
                healed_tail = await self._heal_stale_precached_pages(pages[idx:])
                pages = [*pages[:idx], *healed_tail]
                if idx >= len(pages):
                    break
                self.client.reset_contract_not_found()
                continue

            for c in page:
                self._precached_contract_ids.discard(id(c))

            all_tickers.extend(page_tickers)
            if on_page is not None:
                on_page(page, page_tickers)

            if self.client.consume_pacing_warning():
                self.active_cooldown_sec = max(self.active_cooldown_sec, PACING_COOLDOWN_SEC)

            if idx + 1 < len(pages) and self.active_cooldown_sec > 0:
                await self.sleep(self.active_cooldown_sec)
            idx += 1

        return all_tickers, len(pages)

    async def fetch_option_chain(
        self,
        ticker: str,
        range_pct: float | None = None,
        strike_step: float | None = None,
        dte_min: int | None = None,
        dte_max: int | None = None,
        *,
        include_short_dte: bool = False,
        short_dte_min: int | None = None,
        short_dte_max: int | None = None,
        spot_envelope: tuple[float, float] | None = None,
        progress: ChainFetchProgress | None = None,
    ) -> FetchResult:
        """Execute the full 5-stage pipeline (and optional sequential short-DTE pass)."""
        t0 = time.perf_counter()
        self._notices = []
        prog = progress if progress is not None else ChainFetchProgress()
        prog.reset()
        prog.notices = self._notices
        oc = self.settings.options_chain
        eff_dte_min = oc.dte_min if dte_min is None else int(dte_min)
        eff_dte_max = oc.dte_max if dte_max is None else int(dte_max)
        eff_short_min = oc.short_dte_min if short_dte_min is None else int(short_dte_min)
        eff_short_max = oc.short_dte_max if short_dte_max is None else int(short_dte_max)
        if eff_short_min > eff_short_max:
            raise OptionChainFetchError(
                f"Invalid short DTE bounds: {eff_short_min} > {eff_short_max} for {ticker}"
            )

        self._precached_contract_ids.clear()
        await self.client.ensure_connected()
        self.client.reset_market_data_type()
        try:
            with self.client.link_watch():
                return await self._fetch_option_chain_watched(
                    ticker,
                    range_pct=range_pct,
                    strike_step=strike_step,
                    eff_dte_min=eff_dte_min,
                    eff_dte_max=eff_dte_max,
                    include_short_dte=include_short_dte,
                    eff_short_min=eff_short_min,
                    eff_short_max=eff_short_max,
                    spot_envelope=spot_envelope,
                    prog=prog,
                    t0=t0,
                )
        finally:
            self._precached_contract_ids.clear()

    def _snapshot_context(self, plan: ChainPlan) -> SnapshotContext:
        """Snapshot-level metadata stamped on every row (timestamp = now)."""
        now_utc = self.clock().astimezone(UTC)
        return SnapshotContext(
            snapshot_id=make_snapshot_id(plan.underlying.symbol, now_utc),
            snapshot_ts_utc=now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            market_date=plan.market_date.isoformat(),
            market_data_type=self.client.get_active_market_data_type(),
            underlying=plan.underlying.symbol,
            underlying_conid=plan.underlying.conid,
            underlying_price=plan.underlying.spot,
        )

    def build_partial_result(self, progress: ChainFetchProgress) -> FetchResult | None:
        """Build a `partial=True` result from the FINISHED pages of an interrupted fetch."""
        plan = progress.plan
        if plan is None or progress.contracts_finished == 0:
            return None
        ctx = progress.context if progress.context is not None else self._snapshot_context(plan)
        rows1 = progress.pass_rows(1, ctx)
        rows2 = progress.pass_rows(2, ctx)
        rows = _merge_and_dedupe_rows(rows1, rows2) if rows2 else rows1
        if not rows:
            return None
        pages = progress.pages_finished
        notice = (
            f"Partial snapshot: kept {len(rows)} contract(s) from {pages} finished page(s); "
            "the page in flight was dropped."
        )
        logger.info("partial_capture ticker=%s %s", plan.underlying.symbol, notice)
        return FetchResult(
            snapshot_id=ctx.snapshot_id,
            snapshot_ts_utc=ctx.snapshot_ts_utc,
            market_date=ctx.market_date,
            market_data_type=ctx.market_data_type,
            plan=plan,
            rows=rows,
            pages_fetched=pages,
            elapsed_ms=0.0,
            notices=(*plan.notices, *progress.notices, notice),
            page_quote_counts=progress.page_quote_counts(),
            primary_contract_count=len(rows1),
            short_dte_contract_count=len(rows2),
            short_dte_range=progress.short_dte_range if rows2 else None,
            partial=True,
        )

    async def _fetch_option_chain_watched(
        self,
        ticker: str,
        *,
        range_pct: float | None,
        strike_step: float | None,
        eff_dte_min: int,
        eff_dte_max: int,
        include_short_dte: bool,
        eff_short_min: int,
        eff_short_max: int,
        spot_envelope: tuple[float, float] | None = None,
        prog: ChainFetchProgress,
        t0: float,
    ) -> FetchResult:
        """Body of `fetch_option_chain` inside one `link_watch()` scope."""
        plan = await self.discovery.build_plan(
            ticker,
            range_pct=range_pct,
            strike_step=strike_step,
            dte_min=eff_dte_min,
            dte_max=eff_dte_max,
            spot_envelope=spot_envelope,
        )
        prog.plan = plan
        candidates = self.build_candidate_contracts(plan)
        qualified = await self.qualify_option_contracts(candidates)
        tickers, pages_fetched = await self.fetch_pages(
            qualified, on_page=lambda pc, pt: prog.record_page(1, pc, pt)
        )

        sub_notice = self.client.consume_subscription_fallback_notice()
        if sub_notice and sub_notice not in self._notices:
            self._notices.append(sub_notice)
        ctx = self._snapshot_context(plan)
        prog.context = ctx
        rows1 = prog.pass_rows(1, ctx)

        page_size = self.max_contracts_per_page
        page_quote_counts1 = tuple(
            sum(1 for tk in tickers[i : i + page_size] if has_real_quote(tk))
            for i in range(0, len(tickers), page_size)
        )

        # Sequential Pass 2 for [short_dte_min, min(short_dte_max, eff_dte_min - 1)] after Pass 1
        # has completed 100% of its cancelMktData calls inside collect_page_once's finally:.
        pass2_min = eff_short_min
        pass2_max = min(eff_short_max, eff_dte_min - 1)
        rows2: list[OptionContractRow] = []
        pages2 = 0
        page_quote_counts2: tuple[int, ...] = ()
        short_range_used: tuple[int, int] | None = None
        all_dtes_matched = [m.dte for m in plan.expirations]

        if include_short_dte and pass2_min <= pass2_max:
            try:
                plan2 = await self.discovery.build_plan(
                    ticker,
                    range_pct=range_pct,
                    strike_step=strike_step,
                    dte_min=pass2_min,
                    dte_max=pass2_max,
                    underlying_info=plan.underlying,
                    smart_chains=plan.smart_chains or None,
                    market_date=plan.market_date,
                    spot_envelope=spot_envelope,
                )
                prog.short_plan = plan2
                prog.short_dte_range = (pass2_min, pass2_max)
                candidates2 = self.build_candidate_contracts(plan2)
                qualified2 = await self.qualify_option_contracts(candidates2)
                if self.active_cooldown_sec > 0:
                    await self.sleep(self.active_cooldown_sec)
                tickers2, pages2 = await self.fetch_pages(
                    qualified2, on_page=lambda pc, pt: prog.record_page(2, pc, pt)
                )

                sub_notice2 = self.client.consume_subscription_fallback_notice()
                if sub_notice2 and sub_notice2 not in self._notices:
                    self._notices.append(sub_notice2)

                rows2 = prog.pass_rows(2, ctx)
                page_quote_counts2 = tuple(
                    sum(1 for tk in tickers2[i : i + page_size] if has_real_quote(tk))
                    for i in range(0, len(tickers2), page_size)
                )
                short_range_used = (pass2_min, pass2_max)
                all_dtes_matched = sorted({*all_dtes_matched, *(m.dte for m in plan2.expirations)})
                for notice2 in plan2.notices:
                    tagged = f"[Backtest {pass2_min}\u2013{pass2_max}d] {notice2}"
                    if tagged not in self._notices:
                        self._notices.append(tagged)
            except OptionChainFetchError as exc:
                prog.discard_short_pass()
                skip_msg = f"Backtest short-DTE [{pass2_min}, {pass2_max}] sync skipped: {exc}"
                self._notices.append(skip_msg)
                logger.info("%s", skip_msg)

        rows = prog.rows(ctx)
        if rows2:
            self._notices.append(
                f"Synced {eff_dte_min}\u2013{eff_dte_max}d ({len(rows1)} contracts) + "
                f"{pass2_min}\u2013{pass2_max}d for Backtest ({len(rows2)} contracts) -> "
                f"{len(rows)} total archived"
            )
        prog.completed = True

        total_pages = pages_fetched + pages2
        page_quote_counts = (*page_quote_counts1, *page_quote_counts2)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        source_counts = dict(Counter(r.greeks_source for r in rows))
        logger.info(
            "refresh_summary ticker=%s market_data_type=%d spot_price=%.4f "
            "dtes_matched=%s range_pct=%.4f strike_step=%.4f total_contracts=%d "
            "pages_fetched=%d page_quote_counts=%s spot_source=%s elapsed_ms=%.2f "
            "greeks_source_counts=%s snapshot_id=%s",
            plan.underlying.symbol,
            ctx.market_data_type,
            plan.underlying.spot,
            all_dtes_matched,
            plan.range_pct,
            plan.strikes.effective_step,
            len(rows),
            total_pages,
            list(page_quote_counts),
            plan.underlying.spot_source,
            elapsed_ms,
            source_counts,
            ctx.snapshot_id,
        )

        return FetchResult(
            snapshot_id=ctx.snapshot_id,
            snapshot_ts_utc=ctx.snapshot_ts_utc,
            market_date=ctx.market_date,
            market_data_type=ctx.market_data_type,
            plan=plan,
            rows=rows,
            pages_fetched=total_pages,
            elapsed_ms=elapsed_ms,
            notices=(*plan.notices, *self._notices),
            page_quote_counts=page_quote_counts,
            primary_contract_count=len(rows1),
            short_dte_contract_count=len(rows2),
            short_dte_range=short_range_used,
        )

    async def fetch_exact_contracts(
        self,
        ticker: str,
        specs: Sequence[ExactContractSpec],
        underlying_conid: int = 0,
    ) -> ExactQuoteResult:
        """Quote specific contracts only (tracked trade legs); never requests a chain."""
        symbol = TickerValidator.validate(ticker)
        if not specs:
            raise OptionChainFetchError(f"No contracts to quote for {symbol}")
        deduped: dict[tuple[str, float, str], ExactContractSpec] = {}
        for spec in specs:
            key = spec.key()
            existing = deduped.get(key)
            if existing is None or (existing.option_conid <= 0 and spec.option_conid > 0):
                deduped[key] = spec
        unique_specs = tuple(deduped.values())

        cap = self.max_contracts_per_page * self.max_pages_per_refresh
        if len(unique_specs) > cap:
            raise PacingViolationError(
                f"{len(unique_specs)} tracked contracts for {symbol} exceed the {cap}-contract cap"
            )
        self._notices = []
        await self.client.ensure_connected()
        self.client.reset_market_data_type()
        with self.client.link_watch():
            return await self._fetch_exact_watched(symbol, unique_specs, underlying_conid)

    async def _fetch_exact_watched(
        self,
        symbol: str,
        unique_specs: Sequence[ExactContractSpec],
        underlying_conid: int,
    ) -> ExactQuoteResult:
        """Body of `fetch_exact_contracts` inside one `link_watch()` scope."""
        if underlying_conid > 0:
            stock: Any = Stock(
                conId=underlying_conid, symbol=symbol, exchange="SMART", currency="USD"
            )
        else:
            stock = await self.discovery.qualify_underlying(symbol)
        spot, spot_source = await self.discovery.resolve_spot_with_source(stock)

        market_day = market_date_for(self.clock())
        missing: list[ExactContractSpec] = []
        active_specs: list[ExactContractSpec] = []
        candidates: list[Option] = []
        for spec in unique_specs:
            expiry = date.fromisoformat(spec.expiry)
            if expiry < market_day:
                missing.append(spec)
                continue
            active_specs.append(spec)
            candidates.append(
                Option(
                    conId=spec.option_conid if spec.option_conid > 0 else 0,
                    symbol=symbol,
                    lastTradeDateOrContractMonth=expiry.strftime("%Y%m%d"),
                    strike=spec.strike,
                    right=spec.right,
                    exchange="SMART",
                    multiplier="100",
                    currency="USD",
                )
            )
        if not candidates:
            raise OptionChainFetchError(f"Every requested {symbol} contract has expired")
        qualified = await self.qualify_option_contracts(candidates)
        found = {_contract_key(c) for c in qualified}
        missing.extend(spec for spec in active_specs if spec.key() not in found)
        tickers, _pages = await self.fetch_pages(qualified)

        sub_notice = self.client.consume_subscription_fallback_notice()
        if sub_notice and sub_notice not in self._notices:
            self._notices.append(sub_notice)
        md_type = self.client.get_active_market_data_type()
        now_utc = self.clock().astimezone(UTC)
        ctx = SnapshotContext(
            snapshot_id=make_snapshot_id(symbol, now_utc),
            snapshot_ts_utc=now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            market_date=market_day.isoformat(),
            market_data_type=md_type,
            underlying=symbol,
            underlying_conid=int(getattr(stock, "conId", 0) or underlying_conid),
            underlying_price=spot,
        )
        rows = tuple(
            TickerParser.parse_ticker(
                tk,
                contract=contract,
                context=ctx,
                dte=(date.fromisoformat(_contract_key(contract)[0]) - market_day).days,
            )
            for contract, tk in zip(qualified, tickers, strict=True)
        )
        logger.info(
            "exact_quotes ticker=%s contracts=%d missing=%d market_data_type=%d spot=%.4f "
            "spot_source=%s snapshot_id=%s",
            symbol,
            len(rows),
            len(missing),
            md_type,
            spot,
            spot_source,
            ctx.snapshot_id,
        )
        return ExactQuoteResult(
            snapshot_id=ctx.snapshot_id,
            snapshot_ts_utc=ctx.snapshot_ts_utc,
            market_date=ctx.market_date,
            market_data_type=md_type,
            underlying_price=spot,
            spot_source=spot_source,
            rows=rows,
            missing=tuple(missing),
            notices=tuple(self._notices),
        )
