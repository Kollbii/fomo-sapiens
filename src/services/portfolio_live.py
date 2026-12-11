"""Live Portfolio Standing stream: spot-first <=90 line allocation and real-time MTM/Greeks."""

from __future__ import annotations

import asyncio
import logging
import math
import uuid
from collections import defaultdict
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Literal

from src.analytics.ledger.models import LedgerOpenPositionView
from src.analytics.portfolio import (
    CachedChainContext,
    CachedChainContractQuote,
    CachedChainInput,
    PortfolioStandingReport,
    build_portfolio_standing,
)
from src.broker.client import market_data_type_label
from src.broker.corridor import CorridorContractSpec, CorridorQuoteRow
from src.broker.ledger_sync import fetch_gateway_account_summary
from src.broker.live_legs import (
    LegLineKey,
    LiveLegQuoteService,
    LiveLegsFrame,
    LiveLegsSpec,
    LiveSpotLine,
    leg_line_key,
)
from src.core.config import DEFAULT_STREAM_INTERVAL_SEC, Settings
from src.core.exceptions import (
    InvalidRequestError,
    InvalidTickerError,
    PortfolioLiveBusyError,
    RefreshBusyError,
    SnapshotNotFoundError,
    StorageSchemaError,
)
from src.core.redaction import sanitize_client_notice
from src.core.security import TickerValidator
from src.core.time_utils import normalize_iso_expiry
from src.core.time_utils import utc_now_iso as _utc_iso
from src.services._concurrency import BlockingRunner
from src.services.portfolio import PortfolioService
from src.services.schemas.portfolio import (
    PortfolioLiveFrame,
    PortfolioLiveStopReason,
    PortfolioLiveStopResponse,
)
from src.storage.ledger_schema import AccountSummarySnapshot
from src.storage.schema import GreeksSource

logger = logging.getLogger(__name__)

PORTFOLIO_LIVE_BUSY_MESSAGE: Final = (
    "Live Portfolio Standing stream not started: another IBKR operation (chain refresh, "
    "batch load, ledger sync or Corridor snapshot) holds the market-data line budget. Retry "
    "once it finishes."
)

PORTFOLIO_LIVE_STOP_MESSAGES: Final[dict[PortfolioLiveStopReason, str]] = {
    "manual_stop": "Live Portfolio Standing stream stopped.",
    "superseded": "Live Portfolio Standing stream stopped: a newer portfolio stream started.",
    "corridor_stream": (
        "Live Portfolio Standing stream stopped: the live Wall Corridor stream started "
        "(one live feed at a time)."
    ),
    "corridor_snapshot": (
        "Live Portfolio Standing stream stopped: a Wall Corridor snapshot needs the IBKR "
        "market-data lines."
    ),
    "screener_stream": (
        "Live Portfolio Standing stream stopped: the live Best Option screener started "
        "(one live feed at a time)."
    ),
    "refresh_chain": (
        "Live Portfolio Standing stream stopped: a chain refresh needs the IBKR market-data lines."
    ),
    "batch_refresh": (
        "Live Portfolio Standing stream stopped: a batch load needs the IBKR market-data lines."
    ),
    "ledger": (
        "Live Portfolio Standing stream stopped: a Gateway ledger request needs the IBKR "
        "market-data lines."
    ),
    "ledger_sync": (
        "Live Portfolio Standing stream stopped: a Gateway ledger sync needs the IBKR "
        "market-data lines."
    ),
    "ledger_mtm": (
        "Live Portfolio Standing stream stopped: a live MTM refresh needs the IBKR "
        "market-data lines."
    ),
    "portfolio_sync": (
        "Live Portfolio Standing stream stopped: a Portfolio Standing sync needs the IBKR "
        "market-data lines."
    ),
    "shutdown": "Live Portfolio Standing stream stopped: the server is shutting down.",
}


@dataclass(frozen=True)
class _PortfolioAllocation:
    spec: LiveLegsSpec
    open_positions: tuple[LedgerOpenPositionView, ...]
    cached_chains: Mapping[str, CachedChainInput]
    subscribed_position_keys: tuple[str, ...]
    overflow_position_keys: tuple[str, ...]
    opt_key_by_position: Mapping[str, LegLineKey]
    conid_by_opt_key: Mapping[LegLineKey, int]
    notices: tuple[str, ...] = ()


@dataclass
class _PortfolioStream:
    stream_id: str
    interval_sec: float
    allocation: _PortfolioAllocation
    market_data_type: int
    stop_reason: PortfolioLiveStopReason | None = None
    started: bool = False
    closed: bool = False
    prev_sigs: dict[str, Any] = field(default_factory=dict)
    last_pnl_fetch_at: datetime | None = None
    cached_pnl: tuple[float | None, float | None, float | None] = (None, None, None)

    def is_stopped(self) -> bool:
        return self.stop_reason is not None

    def current_spec(self) -> LiveLegsSpec:
        return self.allocation.spec


class PortfolioLiveStream:
    """Lazy async iterator of `PortfolioLiveFrame`s; `aclose()` cancels 100% of IBKR lines."""

    def __init__(
        self,
        stream_id: str,
        frames: AsyncGenerator[PortfolioLiveFrame, None],
        *,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        self.stream_id = stream_id
        self._frames = frames
        self._on_close = on_close

    def __aiter__(self) -> PortfolioLiveStream:
        return self

    async def __anext__(self) -> PortfolioLiveFrame:
        return await self._frames.__anext__()

    async def aclose(self) -> None:
        try:
            await self._frames.aclose()
        finally:
            if self._on_close is not None:
                self._on_close()


def _cached_quote_for_leg(
    cached: CachedChainInput | None,
    iso_exp: str,
    strike: float,
    right: Literal["C", "P"],
) -> CachedChainContractQuote | None:
    if cached is None:
        return None
    strike_k = round(float(strike), 6)
    quote = cached.contracts.get((iso_exp, strike_k, right))
    if quote is not None:
        return quote
    return cached.contracts.get((iso_exp.replace("-", ""), strike_k, right))


def _quote_mark(q: CorridorQuoteRow) -> float | None:
    for candidate in (q.mid, q.last, q.close):
        if candidate is not None and math.isfinite(candidate) and candidate > 0.0:
            return float(candidate)
    return None


def _compute_changed_keys(prev_sigs: dict[str, Any], report: PortfolioStandingReport) -> list[str]:
    current: dict[str, Any] = {}
    for group in report.groups:
        if group.spot_price is not None and math.isfinite(group.spot_price):
            current[f"spot:{group.underlying}"] = round(group.spot_price, 4)
        for leg in group.legs:
            current[f"leg:{leg.position_key}"] = (
                round(leg.mark_price, 4) if leg.mark_price is not None else None,
                round(leg.unrealized_pnl_ex_fee, 2)
                if leg.unrealized_pnl_ex_fee is not None
                else None,
                round(leg.delta, 4) if leg.delta is not None else None,
            )

    if report.account is not None:
        acct = report.account
        if acct.net_liquidation is not None:
            current["kpi:nav"] = round(acct.net_liquidation, 2)
        if acct.total_cash_value is not None:
            current["kpi:cash"] = round(acct.total_cash_value, 2)
        if acct.buying_power is not None:
            current["kpi:bp"] = round(acct.buying_power, 2)
        if acct.maint_margin_req is not None:
            current["kpi:margin"] = round(acct.maint_margin_req, 2)
    if report.health.cushion_pct is not None:
        current["kpi:cushion"] = round(report.health.cushion_pct, 2)
    if report.health.total_unrealized_pnl is not None:
        current["kpi:unrealized_pnl"] = round(report.health.total_unrealized_pnl, 2)
    if report.health.total_daily_pnl is not None:
        current["kpi:daily_pnl"] = round(report.health.total_daily_pnl, 2)

    changed = [key for key, sig in current.items() if prev_sigs.get(key) != sig]
    prev_sigs.clear()
    prev_sigs.update(current)
    return changed


class PortfolioLiveService:
    """Bounded live portfolio quote + account standing stream (display-only, zero disk writes)."""

    def __init__(
        self,
        portfolio: PortfolioService,
        quotes: LiveLegQuoteService,
        *,
        settings: Settings,
        clock: Callable[[], datetime],
        is_busy: Callable[[], bool],
        busy_error: Callable[[], RefreshBusyError],
        stop_corridor: Callable[[], Awaitable[int]],
        stop_screener: Callable[[], Awaitable[int]],
        runner: BlockingRunner | None = None,
        interval_sec: float = float(DEFAULT_STREAM_INTERVAL_SEC),
    ) -> None:
        self.portfolio = portfolio
        self.quotes = quotes
        self.settings = settings
        self.clock = clock
        self.runner: BlockingRunner = runner or asyncio.to_thread
        self.interval_sec = float(interval_sec)
        self._is_busy = is_busy
        self._busy_error = busy_error
        self._stop_corridor = stop_corridor
        self._stop_screener = stop_screener
        self._streams: dict[str, _PortfolioStream] = {}
        self.last_stop: dict[str, Any] | None = None

    @property
    def active_stream_count(self) -> int:
        return self.quotes.active_stream_count

    @property
    def lines_budget(self) -> int:
        return self.quotes.lines_budget

    @property
    def option_lines_budget(self) -> int:
        return self.quotes.option_lines_budget

    # ------------------------------------------------------------------ allocation
    def _cached_underlying_conids(self, symbols: Sequence[str]) -> dict[str, int]:
        out: dict[str, int] = {}
        for symbol in symbols:
            try:
                df = self.portfolio.csv_repo.load_latest(symbol)
            except (SnapshotNotFoundError, StorageSchemaError, OSError):
                continue
            if df.height > 0 and "underlying_conid" in df.columns:
                raw_conid = df["underlying_conid"][0]
                if raw_conid is not None and int(raw_conid) > 0:
                    out[symbol] = int(raw_conid)
        return out

    def _build_portfolio_spec(self) -> _PortfolioAllocation:
        open_report = self.portfolio.ledger.build_full_open_report()
        positions = tuple(open_report.open_positions)
        cached_chains = self.portfolio._load_cached_chain_inputs(
            pos.underlying for pos in positions
        )
        budget = self.lines_budget
        option_budget = self.option_lines_budget

        stk_conids: dict[str, int] = {}
        stk_ref_prices: dict[str, float] = {}
        cost_by_und: dict[str, float] = defaultdict(float)
        valid_positions: list[tuple[str, LedgerOpenPositionView]] = []
        overflow_keys: list[str] = []

        for pos in positions:
            try:
                symbol = TickerValidator.validate(pos.underlying)
            except InvalidTickerError:
                overflow_keys.append(pos.position_key)
                continue
            valid_positions.append((symbol, pos))
            cost_by_und[symbol] += abs(pos.cost_basis_ex_fee)
            if pos.asset_class == "STK":
                if pos.conid is not None and pos.conid > 0:
                    stk_conids[symbol] = int(pos.conid)
                if pos.mark_price is not None and pos.mark_price > 0.0:
                    stk_ref_prices[symbol] = float(pos.mark_price)

        ranked_symbols = sorted(
            cost_by_und,
            key=lambda sym: (-cost_by_und[sym], sym),
        )
        selected_symbols = ranked_symbols[:budget]
        selected_set = set(selected_symbols)

        missing_conid_syms = [sym for sym in selected_symbols if sym not in stk_conids]
        chain_conids = self._cached_underlying_conids(missing_conid_syms)

        spots: list[LiveSpotLine] = []
        for sym in selected_symbols:
            conid = stk_conids.get(sym, chain_conids.get(sym, 0))
            cached = cached_chains.get(sym)
            ref_px = stk_ref_prices.get(
                sym,
                float(cached.context.spot_price)
                if cached is not None and cached.context.spot_price is not None
                else 0.0,
            )
            spots.append(
                LiveSpotLine(
                    symbol=sym,
                    underlying_conid=conid,
                    reference_price=ref_px,
                )
            )

        remaining_opt_budget = min(option_budget, max(0, budget - len(spots)))
        subscribed_keys: list[str] = []
        opt_candidates: list[tuple[str, LedgerOpenPositionView]] = []
        for symbol, pos in valid_positions:
            if symbol not in selected_set:
                overflow_keys.append(pos.position_key)
                continue
            if pos.asset_class == "STK":
                subscribed_keys.append(pos.position_key)
            else:
                opt_candidates.append((symbol, pos))

        opt_candidates.sort(
            key=lambda item: (
                item[1].dte if item[1].dte is not None else 99999,
                -abs(item[1].cost_basis_ex_fee),
                item[0],
                item[1].expiry or "",
                float(item[1].strike or 0.0),
                item[1].right or "",
            )
        )

        opt_specs: dict[LegLineKey, CorridorContractSpec] = {}
        opt_key_by_position: dict[str, LegLineKey] = {}
        conid_by_opt_key: dict[LegLineKey, int] = {}

        for symbol, pos in opt_candidates:
            iso_exp = normalize_iso_expiry(pos.expiry)
            if (
                iso_exp is None
                or pos.strike is None
                or pos.strike <= 0.0
                or pos.right not in ("C", "P")
            ):
                overflow_keys.append(pos.position_key)
                continue
            right: Literal["C", "P"] = "C" if pos.right == "C" else "P"
            strike_val = float(pos.strike)
            key = leg_line_key(symbol, iso_exp, strike_val, right)
            if key in opt_specs:
                subscribed_keys.append(pos.position_key)
                opt_key_by_position[pos.position_key] = key
                continue
            if len(opt_specs) >= remaining_opt_budget:
                overflow_keys.append(pos.position_key)
                continue

            quote = _cached_quote_for_leg(cached_chains.get(symbol), iso_exp, strike_val, right)
            has_cached_greeks = quote is not None and quote.delta is not None
            greeks_source: GreeksSource = "BSM_FALLBACK" if has_cached_greeks else "NONE"
            conid = int(pos.conid) if pos.conid is not None and pos.conid > 0 else 0
            opt_specs[key] = CorridorContractSpec(
                option_conid=conid,
                symbol=symbol,
                expiry=iso_exp,
                ib_expiry=iso_exp.replace("-", ""),
                dte=max(0, int(pos.dte)) if pos.dte is not None else 0,
                strike=strike_val,
                right=right,
                zone="STRATEGY_LEG",
                is_put_wall=False,
                is_call_wall=False,
                is_strategy_leg=True,
                cached_bid=quote.bid if quote is not None else None,
                cached_ask=quote.ask if quote is not None else None,
                cached_mid=(
                    quote.mark if quote is not None and quote.mark is not None else pos.mark_price
                ),
                cached_last=None,
                cached_close=None,
                cached_volume=quote.volume if quote is not None else None,
                cached_open_interest=quote.open_interest if quote is not None else None,
                cached_iv=quote.iv if quote is not None else None,
                cached_delta=quote.delta if quote is not None else None,
                cached_gamma=quote.gamma if quote is not None else None,
                cached_theta=quote.theta if quote is not None else None,
                cached_vega=quote.vega if quote is not None else None,
                cached_greeks_source=greeks_source,
            )
            subscribed_keys.append(pos.position_key)
            opt_key_by_position[pos.position_key] = key
            if conid > 0:
                conid_by_opt_key[key] = conid

        notices: list[str] = []
        if overflow_keys:
            notices.append(
                f"{len(overflow_keys)} open position(s) exceed the {budget}-line IBKR streaming "
                "budget and use persisted/cached marks."
            )

        spec = LiveLegsSpec(
            version=0,
            options=tuple(opt_specs.values()),
            spots=tuple(spots),
        )
        return _PortfolioAllocation(
            spec=spec,
            open_positions=positions,
            cached_chains=cached_chains,
            subscribed_position_keys=tuple(subscribed_keys),
            overflow_position_keys=tuple(overflow_keys),
            opt_key_by_position=opt_key_by_position,
            conid_by_opt_key=conid_by_opt_key,
            notices=tuple(notices),
        )

    # ------------------------------------------------------------------ public API
    async def open_live_stream(
        self,
        *,
        interval_sec: float | None = None,
        is_disconnected: Callable[[], bool | Awaitable[bool]] | None = None,
        max_frames: int | None = None,
    ) -> PortfolioLiveStream:
        """Validate, allocate <=90 spot-first lines, connect, and return a lazy stream."""
        eff_interval = self.interval_sec if interval_sec is None else float(interval_sec)
        if not 1.0 <= eff_interval <= 60.0:
            raise InvalidRequestError(
                f"interval_sec must be between 1.0 and 60.0 s (got {eff_interval!r})"
            )
        if max_frames is not None and max_frames < 1:
            raise InvalidRequestError("max_frames must be >= 1")
        if self._is_busy():
            raise PortfolioLiveBusyError(PORTFOLIO_LIVE_BUSY_MESSAGE)

        allocation = await self.runner(self._build_portfolio_spec)
        await self.quotes.client.ensure_connected()
        if self._is_busy():
            raise PortfolioLiveBusyError(PORTFOLIO_LIVE_BUSY_MESSAGE)

        stream = _PortfolioStream(
            stream_id=f"portfolio-{uuid.uuid4().hex[:12]}",
            interval_sec=eff_interval,
            allocation=allocation,
            market_data_type=self.quotes.client.get_active_market_data_type(),
        )
        for other in list(self._streams.values()):
            if not other.started:
                other.stop_reason = other.stop_reason or "superseded"
                del self._streams[other.stream_id]
        self._streams[stream.stream_id] = stream
        logger.info(
            "live portfolio %s opened: %d subscribed, %d overflow, %d planned line(s)",
            stream.stream_id,
            len(allocation.subscribed_position_keys),
            len(allocation.overflow_position_keys),
            allocation.spec.line_count,
        )
        return PortfolioLiveStream(
            stream.stream_id,
            self._frames(stream, is_disconnected=is_disconnected, max_frames=max_frames),
            on_close=lambda: self._forget(stream),
        )

    async def stop_live_streams(
        self, *, reason: PortfolioLiveStopReason = "manual_stop"
    ) -> PortfolioLiveStopResponse:
        """Stop every active portfolio stream and release 100% of IBKR market-data lines."""
        stopped = self.stop_now(reason=reason)
        return PortfolioLiveStopResponse(
            stopped_subscriptions=stopped,
            stopped_at_utc=_utc_iso(self.clock()),
            reason=reason,
        )

    def stop_now(self, *, reason: PortfolioLiveStopReason) -> int:
        """Synchronously stop every live portfolio stream and cancel 100% of its lines."""
        marked = 0
        for stream in self._streams.values():
            if stream.stop_reason is None:
                stream.stop_reason = reason
                marked += 1
        self._streams.clear()
        lines = self.quotes.stop_all_now()
        if lines > 0 or marked > 0:
            self.last_stop = {
                "reason": reason,
                "stopped_subscriptions": lines,
                "stopped_at_utc": _utc_iso(self.clock()),
            }
        return lines

    # ------------------------------------------------------------------ streaming
    async def _frames(
        self,
        stream: _PortfolioStream,
        *,
        is_disconnected: Callable[[], bool | Awaitable[bool]] | None,
        max_frames: int | None,
    ) -> AsyncGenerator[PortfolioLiveFrame, None]:
        legs_stream = self.quotes.stream_live_legs(
            stream.current_spec,
            session_id=stream.stream_id,
            interval_sec=stream.interval_sec,
            is_disconnected=is_disconnected,
            is_busy=self._is_busy,
            busy_exc_factory=lambda: PortfolioLiveBusyError(PORTFOLIO_LIVE_BUSY_MESSAGE),
            on_register=lambda: self._on_register(stream),
        )
        sequence = 0
        try:
            if self._is_busy():
                raise PortfolioLiveBusyError(PORTFOLIO_LIVE_BUSY_MESSAGE)
            if not stream.is_stopped():
                async for legs_frame in legs_stream:
                    frame = await self._live_frame(stream, legs_frame, sequence + 1)
                    if stream.is_stopped():
                        break
                    sequence += 1
                    yield frame
                    if max_frames is not None and sequence >= max_frames:
                        return
            if stream.is_stopped():
                yield self._stopped_frame(stream, sequence + 1)
        finally:
            stream.closed = True
            try:
                await legs_stream.aclose()
            finally:
                self._forget(stream)

    def _forget(self, stream: _PortfolioStream) -> None:
        stream.closed = True
        if self._streams.get(stream.stream_id) is stream:
            del self._streams[stream.stream_id]

    async def _on_register(self, stream: _PortfolioStream) -> list[str]:
        if stream.stop_reason is not None:
            self.quotes.stop_session(stream.stream_id)
            return []
        if self._is_busy():
            return []
        stream.started = True
        for other in self._streams.values():
            if other is not stream and other.stop_reason is None:
                other.stop_reason = "superseded"
        stopped_corridor = await self._stop_corridor()
        stopped_screener = await self._stop_screener()
        notices: list[str] = []
        if stopped_corridor > 0:
            notices.append(
                f"Stopped the live Wall Corridor stream ({stopped_corridor} line(s)): "
                "one live feed at a time."
            )
        if stopped_screener > 0:
            notices.append(
                f"Stopped the live Best Option screener stream ({stopped_screener} line(s)): "
                "one live feed at a time."
            )
        return notices

    def _overlay_memory(
        self,
        stream: _PortfolioStream,
        legs_frame: LiveLegsFrame,
    ) -> tuple[
        list[LedgerOpenPositionView],
        dict[str, CachedChainInput],
        dict[int, float],
        dict[str, float],
    ]:
        alloc = stream.allocation
        live_marks_by_key: dict[LegLineKey, float] = {}
        live_quotes_by_key: dict[LegLineKey, CorridorQuoteRow] = {}
        live_prior_closes: dict[int, float] = dict(self.portfolio.ledger._live_prior_closes)
        live_spot_closes: dict[str, float] = {
            sym: float(close_px)
            for sym, close_px in legs_frame.spot_closes.items()
            if math.isfinite(close_px) and close_px > 0.0
        }
        for key in legs_frame.live_keys:
            q_row = legs_frame.quotes[key]
            live_quotes_by_key[key] = q_row
            mark = _quote_mark(q_row)
            if mark is not None:
                live_marks_by_key[key] = mark
                conid = q_row.option_conid or alloc.conid_by_opt_key.get(key, 0)
                if conid > 0:
                    self.portfolio.ledger._live_marks[conid] = mark
        for key, q_row in legs_frame.quotes.items():
            if q_row.close is not None and math.isfinite(q_row.close) and q_row.close > 0.0:
                conid = q_row.option_conid or alloc.conid_by_opt_key.get(key, 0)
                if conid > 0:
                    live_prior_closes[conid] = float(q_row.close)
                    self.portfolio.ledger._live_prior_closes[conid] = float(q_row.close)

        overlaid_positions: list[LedgerOpenPositionView] = []
        for pos in alloc.open_positions:
            if pos.asset_class == "STK":
                spot_close = live_spot_closes.get(pos.underlying)
                if spot_close is not None and pos.conid is not None and pos.conid > 0:
                    live_prior_closes[pos.conid] = spot_close
                    self.portfolio.ledger._live_prior_closes[pos.conid] = spot_close
                live_spot = legs_frame.spots.get(pos.underlying)
                if live_spot is not None and live_spot > 0.0:
                    if pos.conid is not None and pos.conid > 0:
                        self.portfolio.ledger._live_marks[pos.conid] = float(live_spot)
                    mv = pos.quantity * float(live_spot)
                    overlaid_positions.append(
                        pos.model_copy(
                            update={
                                "mark_price": float(live_spot),
                                "mark_source": "LIVE_GATEWAY",
                                "market_value": mv,
                                "unrealized_pnl_ex_fee": mv - pos.cost_basis_ex_fee,
                            }
                        )
                    )
                    continue
            else:
                opt_key = alloc.opt_key_by_position.get(pos.position_key)
                if opt_key is not None and opt_key in live_marks_by_key:
                    live_mark = live_marks_by_key[opt_key]
                    if pos.conid is not None and pos.conid > 0:
                        self.portfolio.ledger._live_marks[pos.conid] = live_mark
                    overlaid_positions.append(
                        pos.model_copy(
                            update={
                                "mark_price": live_mark,
                                "mark_source": "LIVE_GATEWAY",
                                "market_value": None,
                                "unrealized_pnl_ex_fee": None,
                            }
                        )
                    )
                    continue
            overlaid_positions.append(pos)

        overlaid_chains: dict[str, CachedChainInput] = {}
        for sym, cached in alloc.cached_chains.items():
            overlaid_chains[sym] = CachedChainInput(
                context=cached.context.model_copy(),
                contracts=dict(cached.contracts),
            )

        for sym, spot_px in legs_frame.spots.items():
            if spot_px <= 0.0:
                continue
            spot_close = live_spot_closes.get(sym)
            if sym in overlaid_chains:
                existing = overlaid_chains[sym]
                overlaid_chains[sym] = CachedChainInput(
                    context=existing.context.model_copy(
                        update={
                            "spot_price": float(spot_px),
                            "prior_close": (
                                spot_close
                                if spot_close is not None
                                else existing.context.prior_close
                            ),
                            "snapshot_ts_utc": legs_frame.updated_ts_utc,
                        }
                    ),
                    contracts=dict(existing.contracts),
                )
            else:
                overlaid_chains[sym] = CachedChainInput(
                    context=CachedChainContext(
                        underlying=sym,
                        spot_price=float(spot_px),
                        prior_close=spot_close,
                        snapshot_ts_utc=legs_frame.updated_ts_utc,
                    ),
                    contracts={},
                )

        for key, q_row in live_quotes_by_key.items():
            sym, iso_exp, strike_k, right_str = key
            right_lit: Literal["C", "P"] = "C" if right_str == "C" else "P"
            chain = overlaid_chains.get(sym)
            if chain is None:
                chain = CachedChainInput(
                    context=CachedChainContext(
                        underlying=sym,
                        snapshot_ts_utc=legs_frame.updated_ts_utc,
                    ),
                    contracts={},
                )
                overlaid_chains[sym] = chain
            chain.contracts[(iso_exp, strike_k, right_lit)] = CachedChainContractQuote(
                expiry=iso_exp,
                strike=strike_k,
                right=right_lit,
                bid=q_row.bid,
                ask=q_row.ask,
                mark=_quote_mark(q_row),
                close=q_row.close,
                iv=q_row.iv,
                delta=q_row.delta,
                gamma=q_row.gamma,
                theta=q_row.theta,
                vega=q_row.vega,
                open_interest=q_row.open_interest,
                volume=q_row.volume,
            )

        return overlaid_positions, overlaid_chains, live_prior_closes, live_spot_closes

    async def _resolve_tick_account(
        self, stream: _PortfolioStream, *, sequence: int, notices: list[str]
    ) -> tuple[AccountSummarySnapshot | None, bool]:
        if not self.settings.ledger.gateway_sync_enabled:
            if sequence == 1:
                notices.append(
                    "Account margin metrics use persisted snapshot "
                    "(ENABLE_GATEWAY_LEDGER_SYNC=false); quotes and spots are live."
                )
            account = await self.runner(self.portfolio.ledger.repo.load_account_summary)
            return account, False

        now = self.clock()
        include_daily_pnl = (
            stream.last_pnl_fetch_at is None
            or (now - stream.last_pnl_fetch_at).total_seconds() >= 10.0
        )
        try:
            acct = await fetch_gateway_account_summary(
                self.portfolio.broker_client,
                clock=self.clock,
                include_daily_pnl=include_daily_pnl,
                sleep=self.quotes.sleep,
            )
            if acct is not None:
                if include_daily_pnl:
                    stream.last_pnl_fetch_at = now
                    if (
                        acct.daily_pnl is not None
                        or acct.unrealized_pnl is not None
                        or acct.realized_pnl is not None
                    ):
                        stream.cached_pnl = (
                            acct.daily_pnl,
                            acct.unrealized_pnl,
                            acct.realized_pnl,
                        )
                    else:
                        stream.cached_pnl = (None, None, None)
                elif acct.daily_pnl is None and stream.cached_pnl != (None, None, None):
                    c_daily, c_unrl, c_real = stream.cached_pnl
                    acct = acct.model_copy(
                        update={
                            "daily_pnl": c_daily,
                            "unrealized_pnl": c_unrl,
                            "realized_pnl": c_real,
                        }
                    )
                return acct, True
            if sequence == 1:
                notices.append(
                    "Gateway account summary returned no monetary fields; "
                    "using persisted account snapshot."
                )
        except Exception as exc:
            safe_msg = sanitize_client_notice(str(exc)) or type(exc).__name__
            logger.warning("live portfolio: accountSummaryAsync failed: %s", safe_msg)
            if sequence == 1:
                notices.append(
                    f"Gateway account summary unavailable ({safe_msg}); "
                    "using persisted account snapshot."
                )

        fallback_acct = await self.runner(self.portfolio.ledger.repo.load_account_summary)
        return fallback_acct, False

    async def _live_frame(
        self,
        stream: _PortfolioStream,
        legs_frame: LiveLegsFrame,
        sequence: int,
    ) -> PortfolioLiveFrame:
        stream.market_data_type = legs_frame.market_data_type
        notices = list(legs_frame.notices)
        if sequence == 1:
            notices.extend(stream.allocation.notices)

        overlaid_positions, overlaid_chains, live_prior_closes, live_spot_closes = (
            self._overlay_memory(stream, legs_frame)
        )
        account, account_live = await self._resolve_tick_account(
            stream, sequence=sequence, notices=notices
        )

        rfr = self.settings.analytics.risk_free_rate
        report = await self.runner(
            lambda: build_portfolio_standing(
                overlaid_positions,
                account=account,
                cached_chains=overlaid_chains,
                prior_closes=live_prior_closes,
                spot_closes=live_spot_closes,
                risk_free_rate=rfr,
                as_of=self.clock(),
            )
        )
        changed_keys = _compute_changed_keys(stream.prev_sigs, report)
        return PortfolioLiveFrame(
            stream_id=stream.stream_id,
            sequence=sequence,
            updated_ts_utc=legs_frame.updated_ts_utc,
            interval_sec=stream.interval_sec,
            market_data_type=legs_frame.market_data_type,
            market_data_label=market_data_type_label(legs_frame.market_data_type),
            lines_used=legs_frame.lines_used,
            lines_budget=legs_frame.lines_budget,
            option_lines_budget=legs_frame.option_lines_budget,
            subscribed_position_keys=list(stream.allocation.subscribed_position_keys),
            overflow_position_keys=list(stream.allocation.overflow_position_keys),
            changed_keys=changed_keys,
            account_live=account_live,
            report=report,
            notices=notices,
        )

    def _stopped_frame(self, stream: _PortfolioStream, sequence: int) -> PortfolioLiveFrame:
        reason: PortfolioLiveStopReason = stream.stop_reason or "manual_stop"
        stop_msg = PORTFOLIO_LIVE_STOP_MESSAGES[reason]
        return PortfolioLiveFrame(
            stream_id=stream.stream_id,
            sequence=sequence,
            updated_ts_utc=_utc_iso(self.clock()),
            interval_sec=stream.interval_sec,
            market_data_type=stream.market_data_type,
            market_data_label=market_data_type_label(stream.market_data_type),
            lines_used=0,
            lines_budget=self.quotes.lines_budget,
            option_lines_budget=self.quotes.option_lines_budget,
            subscribed_position_keys=list(stream.allocation.subscribed_position_keys),
            overflow_position_keys=list(stream.allocation.overflow_position_keys),
            changed_keys=[],
            account_live=False,
            stopped=True,
            stop_reason=reason,
            stop_message=stop_msg,
            report=None,
            notices=[stop_msg],
        )
