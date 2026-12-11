"""Portfolio standing orchestration and opt-in Gateway account & position sync."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any, Literal

import polars as pl

from src.analytics.portfolio import (
    CachedChainContext,
    CachedChainContractQuote,
    CachedChainInput,
    build_portfolio_standing,
)
from src.analytics.term_greeks import build_multi_dte_profiles
from src.analytics.walls import compute_walls
from src.broker.client import IBKRBrokerClient, SleepFn
from src.broker.ledger_sync import (
    MAX_MARK_CONTRACTS,
    fetch_gateway_account_summary,
    fetch_gateway_positions,
    refresh_open_position_quotes,
)
from src.core.config import Settings, get_settings
from src.core.exceptions import (
    ConfigurationError,
    InvalidTickerError,
    RefreshBusyError,
    SnapshotNotFoundError,
    StorageSchemaError,
)
from src.core.security import TickerValidator
from src.core.time_utils import utc_now_iso
from src.services._concurrency import BlockingRunner, default_blocking_runner
from src.services.ledger import (
    CorridorStopper,
    LedgerService,
    RefreshAcquireFn,
    RefreshReleaseFn,
)
from src.services.schemas.portfolio import (
    PortfolioStandingResponse,
    PortfolioSyncResponse,
)
from src.storage.csv_repository import CSVRepository


def _finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _opt_non_neg_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num_f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num_f) or num_f < 0:
        return None
    return int(num_f)


def _resolve_contract_mark(row: Mapping[str, Any]) -> float | None:
    bid = _finite_float(row.get("bid"))
    ask = _finite_float(row.get("ask"))
    mid = _finite_float(row.get("mid"))
    if mid is None and bid is not None and ask is not None:
        mid = (bid + ask) / 2.0
    for candidate in (
        mid,
        _finite_float(row.get("last")),
        _finite_float(row.get("close")),
        _finite_float(row.get("mark_price")),
    ):
        if candidate is not None and candidate > 0.0:
            return candidate
    return None


def _build_cached_chain_input(
    symbol: str,
    df: pl.DataFrame,
    *,
    top_walls_count: int,
    default_market_data_type: int,
) -> CachedChainInput:
    first = df.row(0, named=True)
    raw_spot = _finite_float(first.get("underlying_price"))
    spot_price = raw_spot if raw_spot is not None and raw_spot > 0.0 else None
    snapshot_ts_utc = (
        str(first["snapshot_ts_utc"]) if first.get("snapshot_ts_utc") is not None else None
    )
    market_date = str(first["market_date"]) if first.get("market_date") is not None else None

    walls = compute_walls(df, top_n=top_walls_count)
    profiles = build_multi_dte_profiles(df, default_market_data_type=default_market_data_type)
    atm_iv = next(
        (
            float(exp.atm_iv)
            for exp in profiles.expiries
            if exp.atm_iv is not None and math.isfinite(exp.atm_iv)
        ),
        None,
    )

    call_wall = walls.aggregate_primary_call_wall
    put_wall = walls.aggregate_primary_put_wall
    context = CachedChainContext(
        underlying=symbol,
        spot_price=spot_price,
        snapshot_ts_utc=snapshot_ts_utc,
        market_date=market_date,
        atm_iv=atm_iv,
        primary_call_wall_strike=call_wall.strike if call_wall is not None else None,
        primary_call_wall_oi=call_wall.open_interest if call_wall is not None else None,
        primary_put_wall_strike=put_wall.strike if put_wall is not None else None,
        primary_put_wall_oi=put_wall.open_interest if put_wall is not None else None,
        expiry_count=len(profiles.expiries),
    )

    contracts: dict[tuple[str, float, Literal["C", "P"]], CachedChainContractQuote] = {}
    for row in df.iter_rows(named=True):
        expiry = str(row.get("expiry") or "").strip()
        strike = _finite_float(row.get("strike"))
        right_raw = str(row.get("right") or "").strip().upper()
        if not expiry or strike is None or right_raw not in ("C", "P"):
            continue
        right: Literal["C", "P"] = "C" if right_raw == "C" else "P"
        key = (expiry, round(strike, 6), right)
        contracts[key] = CachedChainContractQuote(
            expiry=expiry,
            strike=strike,
            right=right,
            bid=_finite_float(row.get("bid")),
            ask=_finite_float(row.get("ask")),
            mark=_resolve_contract_mark(row),
            close=_finite_float(row.get("close")),
            iv=_finite_float(row.get("iv")),
            delta=_finite_float(row.get("delta")),
            gamma=_finite_float(row.get("gamma")),
            theta=_finite_float(row.get("theta")),
            vega=_finite_float(row.get("vega")),
            open_interest=_opt_non_neg_int(row.get("open_interest")),
            volume=_opt_non_neg_int(row.get("volume")),
        )

    return CachedChainInput(context=context, contracts=contracts)


class PortfolioService:
    """Builds cached portfolio standing and orchestrates opt-in Gateway account sync."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        ledger: LedgerService,
        csv_repo: CSVRepository,
        broker_client: IBKRBrokerClient,
        now_fn: Callable[[], datetime] | None = None,
        sleep: SleepFn = asyncio.sleep,
        runner: BlockingRunner | None = None,
        corridor_stopper: CorridorStopper | None = None,
        screener_stopper: CorridorStopper | None = None,
        portfolio_live_stopper: CorridorStopper | None = None,
        refresh_acquire: RefreshAcquireFn | None = None,
        refresh_release: RefreshReleaseFn | None = None,
        refresh_owner_getter: Callable[[], str | None] | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.ledger = ledger
        self.csv_repo = csv_repo
        self.broker_client = broker_client
        self.now_fn = now_fn or (lambda: datetime.now(UTC))
        self.sleep = sleep
        self.runner: BlockingRunner = runner or default_blocking_runner
        self.corridor_stopper = corridor_stopper
        self.screener_stopper = screener_stopper
        self.portfolio_live_stopper = portfolio_live_stopper
        self._refresh_acquire = refresh_acquire
        self._refresh_release = refresh_release
        self._refresh_owner_getter = refresh_owner_getter

    def _load_cached_chain_inputs(self, underlyings: Iterable[str]) -> dict[str, CachedChainInput]:
        out: dict[str, CachedChainInput] = {}
        seen_raw: set[str] = set()
        for raw_sym in underlyings:
            raw_key = str(raw_sym).strip().upper()
            if not raw_key or raw_key in seen_raw:
                continue
            seen_raw.add(raw_key)
            try:
                symbol = TickerValidator.validate(raw_key)
            except InvalidTickerError:
                continue
            if symbol in out:
                continue
            try:
                df = self.csv_repo.load_latest(symbol)
            except (SnapshotNotFoundError, StorageSchemaError, OSError):
                continue
            if df.height == 0:
                continue
            out[symbol] = _build_cached_chain_input(
                symbol,
                df,
                top_walls_count=self.settings.analytics.top_walls_count,
                default_market_data_type=self.settings.ibkr.default_market_data_type,
            )
        return out

    def get_portfolio_standing(self) -> PortfolioStandingResponse:
        """Build pure portfolio standing from persisted ledger, account summary, and cached CSVs."""
        open_report = self.ledger.build_full_open_report()
        account = self.ledger.repo.load_account_summary()
        sync_state = self.ledger.repo.load_sync_state()
        cached = self._load_cached_chain_inputs(
            pos.underlying for pos in open_report.open_positions
        )
        report = build_portfolio_standing(
            open_report.open_positions,
            account=account,
            cached_chains=cached,
            prior_closes=dict(self.ledger._live_prior_closes),
            risk_free_rate=self.settings.analytics.risk_free_rate,
            as_of=self.now_fn(),
        )
        return PortfolioStandingResponse(
            report=report,
            gateway_sync_enabled=self.settings.ledger.gateway_sync_enabled,
            last_account_sync_at=sync_state.get("last_account_sync_at"),
            last_positions_sync_at=sync_state.get("last_sync_at"),
        )

    async def _acquire_ib_lock(self, owner: str) -> bool:
        if self._refresh_acquire is None:
            return False
        if not await self._refresh_acquire(owner, 0.0):
            holder = (
                self._refresh_owner_getter() if self._refresh_owner_getter is not None else None
            ) or "another operation"
            raise RefreshBusyError(
                f"Another IBKR refresh ({holder}) is currently in progress; retry shortly.",
                owner=holder,
                retry_after_sec=10,
            )
        return True

    async def sync_account_standing(self, *, refresh_marks: bool = True) -> PortfolioSyncResponse:
        """Opt-in read-only sync of Gateway account standing, open positions, and live marks."""
        cfg = self.settings.ledger
        if not cfg.gateway_sync_enabled:
            raise ConfigurationError(
                "Gateway ledger sync is disabled; set ENABLE_GATEWAY_LEDGER_SYNC=true to opt in."
            )

        acquired = await self._acquire_ib_lock("portfolio:sync")
        notices: list[str] = []
        try:
            if self.corridor_stopper is not None:
                stopped_lines = await self.corridor_stopper()
                if stopped_lines > 0:
                    notices.append(
                        f"Stopped {stopped_lines} active Wall Corridor subscription(s) "
                        "before portfolio standing sync."
                    )
            if self.screener_stopper is not None:
                screener_lines = await self.screener_stopper()
                if screener_lines > 0:
                    notices.append(
                        f"Stopped the live Best Option screener stream ({screener_lines} "
                        "line(s)) before portfolio standing sync."
                    )
            if self.portfolio_live_stopper is not None:
                portfolio_lines = await self.portfolio_live_stopper()
                if portfolio_lines > 0:
                    notices.append(
                        f"Stopped the live Portfolio Standing stream ({portfolio_lines} "
                        "line(s)) before portfolio standing sync."
                    )

            acct = await fetch_gateway_account_summary(
                self.broker_client,
                clock=self.now_fn,
                include_daily_pnl=True,
                sleep=self.sleep,
            )
            if acct is None:
                notices.append(
                    "Gateway account summary returned no monetary fields; "
                    "existing account standing preserved."
                )

            gw_positions = await fetch_gateway_positions(
                self.broker_client,
                include_stock=cfg.gateway_include_stock,
                clock=self.now_fn,
            )
            synced_at = utc_now_iso(self.now_fn())
            op_count, final_positions = await self.runner(
                lambda: self.ledger.reconcile_gateway_positions(
                    gw_positions,
                    synced_at=synced_at,
                    account_snapshot=acct,
                )
            )

            marks_refreshed = 0
            if refresh_marks and final_positions:
                eligible_conids = {
                    pos.conid for pos in final_positions if pos.conid is not None and pos.conid > 0
                }
                if len(eligible_conids) > MAX_MARK_CONTRACTS:
                    notices.append(f"Capped live MTM refresh to {MAX_MARK_CONTRACTS} contracts.")
                quotes = await refresh_open_position_quotes(
                    self.broker_client, final_positions, sleep=self.sleep
                )
                for conid, (mark, prior_close) in quotes.items():
                    self.ledger._live_marks[conid] = mark
                    if prior_close is not None:
                        self.ledger._live_prior_closes[conid] = prior_close
                marks_refreshed = len(quotes)
        finally:
            if acquired and self._refresh_release is not None:
                self._refresh_release()

        standing = await self.runner(self.get_portfolio_standing)
        return PortfolioSyncResponse(
            report=standing.report,
            positions_count=op_count,
            marks_refreshed=marks_refreshed,
            account_synced=acct is not None,
            synced_at=synced_at,
            notices=notices,
        )
