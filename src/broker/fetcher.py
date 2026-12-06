"""Paged option chain qualification and market-data collection (`<= 80` contracts/page)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Literal

from ib_async import Option, Stock

from src.broker.client import (
    QUALIFY_CHUNK_SIZE,
    IBKRBrokerClient,
    SleepFn,
    market_data_type_label,
    poll_until,
)
from src.broker.contracts import ChainPlan, ContractDiscoveryService, market_date_for
from src.broker.parser import (
    SnapshotContext,
    TickerParser,
    has_live_opra_data,
    has_usable_quote,
)
from src.core.config import Settings
from src.core.exceptions import OptionChainFetchError, PacingViolationError
from src.core.security import TickerValidator
from src.storage.csv_repository import make_snapshot_id
from src.storage.schema import OptionContractRow, SpotSource, sanitize_price

logger = logging.getLogger(__name__)

DELAYED_GENERIC_TICKS = "100,101,106"
LIVE_OPRA_GENERIC_TICKS = "100,101,104,106"
EMPTY_QUOTE_FALLBACK_THRESHOLD = 0.80
PACING_COOLDOWN_SEC = 1.0
# ib_async sends at most 45 messages per 1 s window (`Client.MaxRequests`) and queues the rest.
# Requests and cancels go out in bursts of 20 with a 0.55 s pause before each burst, so any
# 1 s window holds at most 2 bursts (40 messages) and nothing waits in the ib_async queue.
PAGE_PACING_CHUNK_SIZE = 20
PAGE_PACING_PAUSE_SEC = 0.55


@dataclass(frozen=True)
class FetchResult:
    """Result of a full 5-stage option chain refresh for one ticker."""

    snapshot_id: str
    snapshot_ts_utc: str
    market_date: str
    market_data_type: int
    plan: ChainPlan
    rows: list[OptionContractRow]
    pages_fetched: int
    elapsed_ms: float
    notices: tuple[str, ...] = ()
    page_quote_counts: tuple[int, ...] = ()
    primary_contract_count: int | None = None
    short_dte_contract_count: int = 0
    short_dte_range: tuple[int, int] | None = None
    #: True only for `build_partial_result()` output (finished pages of an interrupted fetch).
    partial: bool = False


def _row_quote_score(row: OptionContractRow) -> int:
    """Rank quote richness so deduplication keeps better-quoted rows."""
    if row.bid is not None and row.ask is not None:
        return 3
    if row.bid is not None or row.ask is not None or row.last is not None:
        return 2
    if row.close is not None:
        return 1
    return 0


def _merge_and_dedupe_rows(
    pass1_rows: Sequence[OptionContractRow],
    pass2_rows: Sequence[OptionContractRow],
) -> list[OptionContractRow]:
    """Deduplicate merged Pass 1 + Pass 2 rows by `(expiry, round(strike, 4), right)`."""
    best: dict[tuple[str, float, str], tuple[tuple[int, int], OptionContractRow]] = {}
    for is_pass1, batch in ((1, pass1_rows), (0, pass2_rows)):
        for row in batch:
            key = (row.expiry, round(row.strike, 4), row.right)
            rank = (_row_quote_score(row), is_pass1)
            existing = best.get(key)
            if existing is None or rank > existing[0]:
                best[key] = (rank, row)
    return sorted(
        (pair[1] for pair in best.values()),
        key=lambda r: (r.expiry, r.strike, r.right),
    )


PageCallback = Callable[[Sequence[Any], Sequence[Any]], None]
ConIdCacheKey = tuple[str, str, str, str, float, str]
KnownConidsLoader = Callable[[str], Mapping[tuple[str, float, str], int]]


@dataclass(frozen=True)
class _FinishedPage:
    """One page whose poll completed and whose lines were all cancelled."""

    contracts: tuple[Any, ...]
    tickers: tuple[Any, ...]


class ChainFetchProgress:
    """Caller-owned collector that `fetch_option_chain` fills while it works.

    It holds the Pass 1 plan as soon as it exists (range / strike step / spot-source
    metadata) and every FINISHED page of Pass 1 and Pass 2: a page is recorded only after its
    poll completed and `_cancel_paced` sent 100% of its `cancelMktData` calls, so the page in
    flight when the fetch is interrupted is never included. Rows are parsed from the frozen
    tickers of those finished pages and merged/deduplicated exactly like the normal result,
    so after a successful fetch `rows(result_context)` equals `FetchResult.rows`. A collector
    is reset at the start of every `fetch_option_chain` call that receives it.
    """

    def __init__(self) -> None:
        self.plan: ChainPlan | None = None
        self.short_plan: ChainPlan | None = None
        self.short_dte_range: tuple[int, int] | None = None
        self.context: SnapshotContext | None = None
        self.notices: list[str] = []
        self.completed = False
        self._pages: dict[int, list[_FinishedPage]] = {1: [], 2: []}

    def reset(self) -> None:
        """Forget everything collected by a previous fetch."""
        self.plan = None
        self.short_plan = None
        self.short_dte_range = None
        self.context = None
        self.notices = []
        self.completed = False
        self._pages = {1: [], 2: []}

    @property
    def pages_finished(self) -> int:
        return len(self._pages[1]) + len(self._pages[2])

    @property
    def contracts_finished(self) -> int:
        return sum(len(pg.contracts) for pages in self._pages.values() for pg in pages)

    def page_quote_counts(self) -> tuple[int, ...]:
        """Real-quote count per finished page (Pass 1 pages first)."""
        return tuple(
            sum(1 for tk in pg.tickers if has_real_quote(tk))
            for pass_no in (1, 2)
            for pg in self._pages[pass_no]
        )

    def record_page(
        self, pass_no: Literal[1, 2], contracts: Sequence[Any], tickers: Sequence[Any]
    ) -> None:
        """Record one finished page (`contracts[i]` <-> `tickers[i]`)."""
        if len(contracts) != len(tickers):
            raise ValueError("finished page must pair every contract with its ticker")
        self._pages[pass_no].append(_FinishedPage(tuple(contracts), tuple(tickers)))

    def discard_short_pass(self) -> None:
        """Drop Pass 2 (it was skipped as non-fatal, so the normal result omits it)."""
        self._pages[2] = []
        self.short_plan = None
        self.short_dte_range = None

    def pass_rows(
        self, pass_no: Literal[1, 2], context: SnapshotContext
    ) -> list[OptionContractRow]:
        """Parse the finished pages of one pass in fetch order."""
        plan = self.plan if pass_no == 1 else self.short_plan
        if plan is None:
            return []
        dte_map = {m.ib_expiry: m.dte for m in plan.expirations}
        out: list[OptionContractRow] = []
        for pg in self._pages[pass_no]:
            for contract, tk in zip(pg.contracts, pg.tickers, strict=True):
                ib_exp = str(getattr(contract, "lastTradeDateOrContractMonth", ""))[:8]
                out.append(
                    TickerParser.parse_ticker(
                        tk, contract=contract, context=context, dte=dte_map.get(ib_exp)
                    )
                )
        return out

    def rows(self, context: SnapshotContext) -> list[OptionContractRow]:
        """Finished-page rows merged exactly like `fetch_option_chain` merges its result."""
        rows1 = self.pass_rows(1, context)
        rows2 = self.pass_rows(2, context)
        return _merge_and_dedupe_rows(rows1, rows2) if rows2 else rows1


@dataclass(frozen=True)
class ExactContractSpec:
    """One specific option contract to quote (no chain discovery)."""

    option_conid: int
    expiry: str  # ISO YYYY-MM-DD
    strike: float
    right: Literal["C", "P"]

    def key(self) -> tuple[str, float, str]:
        return (self.expiry, round(self.strike, 4), self.right)


@dataclass(frozen=True)
class ExactQuoteResult:
    """Quotes for specific contracts: rows in the normal 27-column schema plus the spot."""

    snapshot_id: str
    snapshot_ts_utc: str
    market_date: str
    market_data_type: int
    underlying_price: float
    spot_source: SpotSource
    rows: tuple[OptionContractRow, ...]
    missing: tuple[ExactContractSpec, ...]
    notices: tuple[str, ...] = ()


def _contract_key(contract: Any) -> tuple[str, float, str]:
    raw = str(getattr(contract, "lastTradeDateOrContractMonth", ""))[:8]
    iso = f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}" if len(raw) == 8 else raw
    return (iso, round(float(getattr(contract, "strike", 0.0)), 4), str(contract.right))


def paginate_contracts(
    contracts: Sequence[Any],
    max_per_page: int = 80,
    max_pages: int | None = 5,
) -> list[list[Any]]:
    """Split `contracts` into pages of `<= max_per_page`, enforcing the page/contract ceiling."""
    if max_per_page < 1:
        raise ValueError("max_per_page must be >= 1")
    if max_pages is not None and max_pages < 1:
        raise ValueError("max_pages must be >= 1")
    if max_pages is not None and len(contracts) > max_per_page * max_pages:
        raise PacingViolationError(
            f"Contract count {len(contracts)} exceeds hard ceiling "
            f"{max_per_page * max_pages} ({max_pages} pages x {max_per_page}/page)"
        )
    return [list(contracts[i : i + max_per_page]) for i in range(0, len(contracts), max_per_page)]


def empty_quote_ratio(tickers: Sequence[Any]) -> float:
    """Fraction of tickers on a page lacking any usable `bid`, `ask`, `last`, or `close`."""
    if not tickers:
        return 0.0
    empty = sum(1 for t in tickers if not has_usable_quote(t))
    return empty / len(tickers)


def has_real_quote(ticker: Any) -> bool:
    """True when a ticker has a live or delayed bid or ask (not solely prior session `close`)."""
    return any(
        sanitize_price(getattr(ticker, attr, None)) is not None
        for attr in ("bid", "ask", "delayedBid", "delayedAsk")
    )


def empty_real_quote_ratio(tickers: Sequence[Any]) -> float:
    """Fraction of tickers on a page lacking a current live or delayed `bid`/`ask`."""
    if not tickers:
        return 0.0
    empty = sum(1 for t in tickers if not has_real_quote(t))
    return empty / len(tickers)


def _is_qualified_contract(item: Any) -> bool:
    return (
        item is not None and not isinstance(item, list) and int(getattr(item, "conId", 0) or 0) > 0
    )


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
        self._known_conids_loader = known_conids_loader
        self._conid_cache: dict[ConIdCacheKey, int] = {}
        self._seeded_symbols: set[str] = set()
        self._stale_seed_symbols: set[str] = set()
        self._precached_contract_ids: set[int] = set()
        self.active_cooldown_sec: float = self.settings.options_chain.inter_page_cooldown_sec
        self._notices: list[str] = []

    def _ensure_symbol_seeded(self, symbol: str) -> None:
        """Lazy-seed standard option conIds once per symbol from `known_conids_loader`."""
        sym = symbol.upper()
        if (
            self._known_conids_loader is None
            or sym in self._seeded_symbols
            or sym in self._stale_seed_symbols
        ):
            return
        self._seeded_symbols.add(sym)
        try:
            loaded = self._known_conids_loader(sym)
        except Exception:
            logger.warning("known_conids_loader failed for %s; ignoring seed", sym, exc_info=True)
            return
        seeded = 0
        for (raw_exp, raw_strike, raw_right), raw_conid in loaded.items():
            exp = str(raw_exp or "").strip().replace("-", "")[:8]
            right_u = str(raw_right or "").strip().upper()
            try:
                strike_k = round(float(raw_strike), 6)
                conid = int(raw_conid)
            except (TypeError, ValueError):
                continue
            if (
                len(exp) == 8
                and exp.isdigit()
                and strike_k > 0.0
                and right_u in ("C", "P")
                and conid > 0
            ):
                key: ConIdCacheKey = (sym, sym, "100", exp, strike_k, right_u)
                if key not in self._conid_cache:
                    self._conid_cache[key] = conid
                    seeded += 1
        if seeded > 0:
            logger.debug("seeded %d known option conId(s) for %s", seeded, sym)

    def _lookup_cached_conid(
        self,
        symbol: str,
        trading_class: str,
        multiplier: str,
        ib_expiry: str,
        strike: float,
        right: str,
    ) -> int | None:
        """Look up a known `conId`, seeding from disk only for standard OPT chains."""
        sym = symbol.upper()
        mult = str(multiplier or "100")
        tc = str(trading_class or "")
        exp = str(ib_expiry or "").strip()[:8]
        strike_k = round(float(strike), 6)
        right_u = str(right or "").upper()
        is_standard = mult == "100" and (not tc or tc == sym)
        if is_standard:
            self._ensure_symbol_seeded(sym)
        conid = self._conid_cache.get((sym, tc, mult, exp, strike_k, right_u))
        if conid is None and is_standard:
            alt_tc = sym if not tc else ""
            conid = self._conid_cache.get((sym, alt_tc, "100", exp, strike_k, right_u))
        return conid if conid is not None and conid > 0 else None

    def _store_qualified_conid(self, contract: Any) -> None:
        """Record a qualified option contract's `conId` in the in-memory session cache."""
        conid = int(getattr(contract, "conId", 0) or 0)
        if conid <= 0:
            return
        if str(getattr(contract, "secType", "OPT") or "OPT").upper() != "OPT":
            return
        sym = str(getattr(contract, "symbol", "") or "").upper()
        tc = str(getattr(contract, "tradingClass", "") or "")
        mult = str(getattr(contract, "multiplier", "100") or "100")
        exp = str(getattr(contract, "lastTradeDateOrContractMonth", "") or "").strip()[:8]
        right_u = str(getattr(contract, "right", "") or "").upper()
        raw_strike = getattr(contract, "strike", 0.0) or 0.0
        try:
            strike_k = round(float(raw_strike), 6)
        except (TypeError, ValueError):
            return
        if (
            not sym
            or len(exp) != 8
            or not exp.isdigit()
            or strike_k <= 0.0
            or right_u not in ("C", "P")
        ):
            return
        self._conid_cache[(sym, tc, mult, exp, strike_k, right_u)] = conid

    def _invalidate_symbol_conid_cache(self, symbol: str) -> None:
        """Drop all cached `conId`s for `symbol` and mark its disk seed stale for the session."""
        sym = symbol.upper()
        self._stale_seed_symbols.add(sym)
        self._seeded_symbols.add(sym)
        for key in [k for k in self._conid_cache if k[0] == sym]:
            del self._conid_cache[key]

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
        cached_conid = self._lookup_cached_conid(
            symbol, trading_class, multiplier, ib_expiry, strike, right
        )
        opt = Option(
            conId=cached_conid or 0,
            symbol=symbol,
            lastTradeDateOrContractMonth=ib_expiry,
            strike=strike,
            right=right,
            exchange=exchange,
            multiplier=multiplier,
            currency="USD",
            tradingClass=trading_class,
        )
        if cached_conid is not None:
            self._precached_contract_ids.add(id(opt))
        return opt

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

    async def _collect_page_once(
        self,
        page_contracts: Sequence[Any],
        *,
        generic_tick_list: str,
        ready_predicate: Callable[[Any], bool],
    ) -> list[Any]:
        """Subscribe a single page, poll until `ready_predicate` or timeout, and always cancel."""
        if len(page_contracts) > self.max_contracts_per_page:
            raise PacingViolationError(
                f"Page size {len(page_contracts)} exceeds max_contracts_per_page "
                f"({self.max_contracts_per_page})"
            )
        oc = self.settings.options_chain
        ib = self.client.ib
        stage = f"market-data collection ({len(page_contracts)} contracts)"
        since = self.client.link_checkpoint()
        subscribed: list[Any] = []
        tickers: list[Any] = []
        try:
            for idx, contract in enumerate(page_contracts):
                if idx % PAGE_PACING_CHUNK_SIZE == 0:
                    await self.sleep(PAGE_PACING_PAUSE_SEC)
                    # Upstream lost: open no further lines (the finally still cancels all).
                    self.client.ensure_link_alive(stage=stage, since=since)
                ticker = ib.reqMktData(
                    contract,
                    genericTickList=generic_tick_list,
                    snapshot=False,
                    regulatorySnapshot=False,
                )
                subscribed.append(contract)
                tickers.append(ticker)

            # The poll window starts only after the last request of the page was sent. An
            # upstream-loss notice ends the (bounded) wait at once and fails the page below.
            await poll_until(
                lambda: (
                    self.client.link_lost_since(since) or all(ready_predicate(t) for t in tickers)
                ),
                oc.page_collect_timeout_sec,
                oc.page_poll_interval_sec,
                self.sleep,
            )
            self.client.ensure_still_connected(stage=stage)
            self.client.ensure_link_alive(stage=stage, since=since)
            return tickers
        except Exception as exc:
            self.client.handle_stage_error(exc, stage=stage)
            raise
        finally:
            await self._cancel_paced(subscribed)

    async def _cancel_paced(self, subscribed: Sequence[Any]) -> None:
        """Cancel every subscription in paced bursts; never skips a cancel.

        If a pause is interrupted, the remaining cancels are sent without pauses. A
        `CancelledError` (or other `BaseException`) is re-raised after all cancels are sent.
        """
        ib = self.client.ib
        pacing = True
        deferred: BaseException | None = None
        for idx, contract in enumerate(subscribed):
            if pacing and idx % PAGE_PACING_CHUNK_SIZE == 0:
                try:
                    await self.sleep(PAGE_PACING_PAUSE_SEC)
                except Exception:
                    pacing = False
                except BaseException as exc:  # e.g. asyncio.CancelledError
                    pacing = False
                    deferred = exc
            try:
                ib.cancelMktData(contract)
            except Exception:  # pragma: no cover - defensive
                logger.exception("cancelMktData failed for %s", contract)
        if deferred is not None:
            raise deferred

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
        """Collect one page with pacing retry, live->delayed downgrade, and empty-quote fallback."""
        tickers = await self._collect_page_once(
            page_contracts,
            generic_tick_list=generic_tick_list,
            ready_predicate=initial_ready,
        )

        if check_live_downgrade and self.client.live_subscription_missing:
            sub_notice = self.client.consume_subscription_fallback_notice()
            if sub_notice and sub_notice not in self._notices:
                self._notices.append(sub_notice)
            return await self._fetch_page_delayed(
                page_contracts,
                allow_fallback=allow_fallback,
                stop_on_contract_not_found=stop_on_contract_not_found,
            )

        if stop_on_contract_not_found and self.client.contract_not_found_count > 0:
            return tickers

        if self.client.consume_pacing_warning():
            self.active_cooldown_sec = max(self.active_cooldown_sec, PACING_COOLDOWN_SEC)
            await self.sleep(self.active_cooldown_sec)
            tickers = await self._collect_page_once(
                page_contracts,
                generic_tick_list=generic_tick_list,
                ready_predicate=initial_ready,
            )
            if stop_on_contract_not_found and self.client.contract_not_found_count > 0:
                return tickers

        if (
            allow_fallback
            and self.client.can_fallback()
            and empty_real_quote_ratio(tickers) > EMPTY_QUOTE_FALLBACK_THRESHOLD
        ):
            prev_type = self.client.current_type
            new_type = self.client.switch_to_fallback_data_type()
            notice = (
                f"Over 80% of Type {prev_type} ({market_data_type_label(prev_type)}) contracts "
                f"had no bid/ask; switched to MarketDataType({new_type}) "
                f"{market_data_type_label(new_type)}"
            )
            self._notices.append(notice)
            logger.info(notice)
            tickers = await self._collect_page_once(
                page_contracts,
                generic_tick_list=generic_tick_list,
                ready_predicate=has_real_quote,
            )

        self.client.observe_tickers_market_data_type(tickers)
        return tickers

    async def _fetch_page_delayed(
        self,
        page_contracts: Sequence[Any],
        *,
        allow_fallback: bool = True,
        stop_on_contract_not_found: bool = False,
    ) -> list[Any]:
        """Collect one page (`<= 80` contracts) under Delayed market data cascade (`3 -> 4`)."""
        return await self._collect_page_with_fallback(
            page_contracts,
            generic_tick_list=DELAYED_GENERIC_TICKS,
            initial_ready=has_real_quote,
            allow_fallback=allow_fallback,
            check_live_downgrade=False,
            stop_on_contract_not_found=stop_on_contract_not_found,
        )

    async def _fetch_page_live_opra(
        self,
        page_contracts: Sequence[Any],
        *,
        allow_fallback: bool = True,
        stop_on_contract_not_found: bool = False,
    ) -> list[Any]:
        """Collect one page (`<= 80` contracts) in Live mode (`1 -> 2` or `10089/354 -> 3`)."""
        return await self._collect_page_with_fallback(
            page_contracts,
            generic_tick_list=LIVE_OPRA_GENERIC_TICKS,
            initial_ready=has_live_opra_data,
            allow_fallback=allow_fallback,
            check_live_downgrade=True,
            stop_on_contract_not_found=stop_on_contract_not_found,
        )

    async def _heal_stale_precached_pages(
        self, tail_pages: Sequence[Sequence[Any]]
    ) -> list[list[Any]]:
        """Clear stale cached `conId`s after Error 200 and re-qualify unverified contracts."""
        remaining = [c for page in tail_pages for c in page]
        symbols = sorted(
            {
                str(getattr(c, "symbol", "") or "").upper()
                for c in remaining
                if id(c) in self._precached_contract_ids and getattr(c, "symbol", None)
            }
        )
        for sym in symbols:
            self._invalidate_symbol_conid_cache(sym)
        for c in remaining:
            if id(c) in self._precached_contract_ids:
                c.conId = 0
                self._precached_contract_ids.discard(id(c))

        label = ", ".join(symbols) if symbols else "option chain"
        notice = (
            f"Cached option conId(s) for {label} returned IBKR Error 200; "
            "cleared cached conIds and re-qualifying contracts."
        )
        self._notices.append(notice)
        logger.warning(notice)

        clean_remaining = await self.qualify_option_contracts(remaining)
        for c in clean_remaining:
            self._store_qualified_conid(c)
        return self.partition_pages(clean_remaining)

    async def fetch_pages(
        self,
        contracts: Sequence[Any],
        *,
        on_page: PageCallback | None = None,
    ) -> tuple[list[Any], int]:
        """Partition `contracts` into `<= 80`-contract pages and collect all tickers.

        `on_page(page_contracts, page_tickers)` runs after each page FINISHED (its poll done
        and every line cancelled); it never sees the page in flight.
        """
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
        """Execute the full 5-stage pipeline (and optional sequential short-DTE pass).

        `progress` (optional, caller-owned) is reset and then filled as work completes: the
        Pass 1 plan and every finished page. When the fetch is interrupted (cancel, request
        time-out, Gateway connection loss) the exception still propagates and the caller may
        turn the finished pages into a partial result via `build_partial_result(progress)`.
        Every IBKR await in this call is bounded and fails fast on upstream loss.
        """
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
        """Build a `partial=True` result from the FINISHED pages of an interrupted fetch.

        Returns `None` when no plan exists or no page finished. The page in flight was never
        recorded. Rows reuse the Pass 1 snapshot context when Pass 1 completed (so Pass 2 rows
        match), otherwise a context stamped now. Pure: issues no IBKR request.
        """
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
        active_md_type = ctx.market_data_type
        snapshot_id = ctx.snapshot_id
        snapshot_ts_utc = ctx.snapshot_ts_utc
        market_date_str = ctx.market_date

        rows1 = prog.pass_rows(1, ctx)

        page_size = self.max_contracts_per_page
        page_quote_counts1 = tuple(
            sum(1 for tk in tickers[i : i + page_size] if has_real_quote(tk))
            for i in range(0, len(tickers), page_size)
        )

        # Sequential Pass 2 for [short_dte_min, min(short_dte_max, eff_dte_min - 1)] after Pass 1
        # has completed 100% of its cancelMktData calls inside _collect_page_once's finally:.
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
            active_md_type,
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
            snapshot_id,
        )

        notices = (*plan.notices, *self._notices)
        return FetchResult(
            snapshot_id=snapshot_id,
            snapshot_ts_utc=snapshot_ts_utc,
            market_date=market_date_str,
            market_data_type=active_md_type,
            plan=plan,
            rows=rows,
            pages_fetched=total_pages,
            elapsed_ms=elapsed_ms,
            notices=notices,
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
        """Quote specific contracts only (tracked trade legs); never requests a chain.

        Read-only: `reqMktData` / `cancelMktData` through the same paced pages as a chain
        refresh, plus `qualifyContractsAsync` only for contracts lacking a known `conId`.
        Duplicate legs are deduplicated by `(expiry, strike, right)`. Expired contracts are
        not requested and are returned in `missing`.
        """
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
