"""Shared models, pacing constants, and quote-quality helpers for `PagedOptionChainFetcher`."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from src.broker.contracts import ChainPlan
from src.broker.parser import SnapshotContext, TickerParser, has_usable_quote
from src.core.exceptions import PacingViolationError
from src.storage.schema import OptionContractRow, SpotSource, sanitize_price

DELAYED_GENERIC_TICKS = "100,101,106"
LIVE_OPRA_GENERIC_TICKS = "100,101,104,106"
EMPTY_QUOTE_FALLBACK_THRESHOLD = 0.80
PACING_COOLDOWN_SEC = 1.0
# ib_async sends at most 45 messages per 1 s window (`Client.MaxRequests`) and queues the rest.
# Requests and cancels go out in bursts of 20 with a 0.55 s pause before each burst, so any
# 1 s window holds at most 2 bursts (40 messages) and nothing waits in the ib_async queue.
PAGE_PACING_CHUNK_SIZE = 20
PAGE_PACING_PAUSE_SEC = 0.55

PageCallback = Callable[[Sequence[Any], Sequence[Any]], None]
ConIdCacheKey = tuple[str, str, str, str, float, str]
KnownConidsLoader = Callable[[str], Mapping[tuple[str, float, str], int]]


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


@dataclass(frozen=True)
class _FinishedPage:
    """One page whose poll completed and whose lines were all cancelled."""

    contracts: tuple[Any, ...]
    tickers: tuple[Any, ...]


class ChainFetchProgress:
    """Caller-owned collector that `fetch_option_chain` fills while it works.

    It holds the Pass 1 plan as soon as it exists (range / strike step / spot-source
    metadata) and every FINISHED page of Pass 1 and Pass 2: a page is recorded only after its
    poll completed and `cancel_paced` sent 100% of its `cancelMktData` calls, so the page in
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
