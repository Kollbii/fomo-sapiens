"""Application service for the Hybrid IBKR Options Trade Ledger."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from src.analytics.ledger import (
    CompiledLedgerData,
    LedgerAnalyticsReport,
    LedgerGroupBy,
    LedgerView,
    LedgerWindow,
    build_ledger_report,
    compile_ledger_data,
)
from src.broker.client import IBKRBrokerClient, SleepFn
from src.broker.flex import (
    FlexQuerySource,
    FlexWebServiceClient,
    parse_activity_csv,
    parse_activity_csv_account_summary,
    parse_flex_xml,
    parse_flex_xml_account_summary,
    select_flex_query_ids,
)
from src.broker.ledger_sync import (
    MAX_MARK_CONTRACTS,
    fetch_gateway_account_summary,
    fetch_gateway_ledger,
    refresh_open_option_marks,
)
from src.core.config import Settings, get_settings
from src.core.exceptions import (
    ConfigurationError,
    GatewayConnectionError,
    InvalidRequestError,
    RefreshBusyError,
)
from src.core.redaction import sanitize_client_notice
from src.core.security import TickerValidator
from src.core.time_utils import ensure_utc, utc_now_iso
from src.services._concurrency import BlockingRunner, default_blocking_runner
from src.services.schemas import (
    MAX_LEDGER_IMPORT_BYTES,
    LedgerDashboardResponse,
    LedgerImportResponse,
    LedgerMTMRefreshResponse,
    LedgerStatusSummary,
    LedgerSyncMode,
    LedgerSyncResponse,
)
from src.storage.ledger_repository import LedgerRepository
from src.storage.ledger_schema import (
    AccountSummarySnapshot,
    LedgerExecutionRow,
    LedgerPositionRow,
)

logger = logging.getLogger(__name__)

MAX_IMPORT_BYTES = MAX_LEDGER_IMPORT_BYTES

_VALID_WINDOWS: dict[str, LedgerWindow] = {
    "1W": "1W",
    "1M": "1M",
    "3M": "3M",
    "YTD": "YTD",
    "1Y": "1Y",
    "ALL": "ALL",
}
_VALID_GROUP_BYS: dict[str, LedgerGroupBy] = {
    "campaigns": "campaigns",
    "strategy": "strategy",
    "ticker": "ticker",
    "executions": "executions",
}
_VALID_VIEWS: dict[str, LedgerView] = {
    "realized": "realized",
    "open_mtm": "open_mtm",
}
_VALID_SYNC_MODES: dict[str, LedgerSyncMode] = {
    "auto": "auto",
    "monthly": "monthly",
    "full": "full",
}


def _position_merge_key(pos: LedgerPositionRow) -> tuple[str, str, str, float, str]:
    strike_key = round(pos.strike, 6) if pos.strike is not None else 0.0
    return (
        pos.underlying,
        pos.asset_class,
        pos.expiry or "",
        strike_key,
        pos.right or "",
    )


def _merge_positions(
    flex_positions: list[LedgerPositionRow] | None,
    gw_positions: Sequence[LedgerPositionRow],
    *,
    gateway_synced: bool,
    existing_positions: Sequence[LedgerPositionRow] | None = None,
    include_stock: bool = True,
) -> list[LedgerPositionRow] | None:
    """Reconcile live Gateway open positions with Flex/persisted fallback marks."""
    if not gateway_synced:
        return list(flex_positions) if flex_positions is not None else None

    fallback_by_key: dict[tuple[str, str, str, float, str], LedgerPositionRow] = {}
    if existing_positions:
        for pos in existing_positions:
            fallback_by_key[_position_merge_key(pos)] = pos
    if flex_positions:
        for pos in flex_positions:
            fallback_by_key[_position_merge_key(pos)] = pos

    merged: dict[tuple[str, str, str, float, str], LedgerPositionRow] = {}
    if not include_stock:
        stk_source = flex_positions if flex_positions is not None else (existing_positions or ())
        for pos in stk_source:
            if pos.asset_class == "STK":
                merged[_position_merge_key(pos)] = pos

    for g_pos in gw_positions:
        key = _position_merge_key(g_pos)
        existing = fallback_by_key.get(key)
        if existing is not None and g_pos.mark_price is None and existing.mark_price is not None:
            same_qty = abs(g_pos.position - existing.position) < 1e-6
            g_pos = g_pos.model_copy(
                update={
                    "mark_price": existing.mark_price,
                    "market_value": existing.market_value if same_qty else None,
                    "unrealized_pnl": existing.unrealized_pnl if same_qty else None,
                }
            )
        merged[key] = g_pos

    return list(merged.values())


def _has_valid_mark_spec(pos: LedgerPositionRow) -> bool:
    if pos.conid is None or pos.conid <= 0:
        return False
    if pos.asset_class == "OPT":
        return (
            pos.expiry is not None
            and pos.strike is not None
            and pos.strike > 0.0
            and pos.right in ("C", "P")
        )
    return bool(pos.underlying)


CorridorStopper = Callable[[], Awaitable[int]]
RefreshAcquireFn = Callable[[str, float], Awaitable[bool]]
RefreshReleaseFn = Callable[[], None]


def _make_flex_parser_job(
    raw_bytes: bytes, source: FlexQuerySource
) -> Callable[
    [], tuple[list[LedgerExecutionRow], list[LedgerPositionRow], AccountSummarySnapshot | None]
]:
    def _parse() -> tuple[
        list[LedgerExecutionRow], list[LedgerPositionRow], AccountSummarySnapshot | None
    ]:
        if raw_bytes.lstrip().startswith(b"<"):
            execs, positions = parse_flex_xml(raw_bytes, default_source=source)
            acct = parse_flex_xml_account_summary(raw_bytes, default_source="FLEX_NAV")
            return execs, positions, acct
        execs, positions = parse_activity_csv(raw_bytes, default_source=source)
        acct = parse_activity_csv_account_summary(raw_bytes)
        return execs, positions, acct

    return _parse


class LedgerService:
    """Coordinates Flex Web sync, manual XML/CSV import, Gateway sync, MTM, and analytics."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        repo: LedgerRepository | None = None,
        broker_client: IBKRBrokerClient | None = None,
        flex_client: FlexWebServiceClient | None = None,
        now_fn: Callable[[], datetime] | None = None,
        sleep: SleepFn = asyncio.sleep,
        runner: BlockingRunner | None = None,
        corridor_stopper: CorridorStopper | None = None,
        screener_stopper: CorridorStopper | None = None,
        portfolio_live_stopper: CorridorStopper | None = None,
        refresh_acquire: RefreshAcquireFn | None = None,
        refresh_release: RefreshReleaseFn | None = None,
        refresh_owner_getter: Callable[[], str | None] | None = None,
        on_ledger_changed: Callable[[], Any] | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.repo = repo or LedgerRepository(self.settings.ledger.ledger_dir)
        self.broker_client = broker_client or IBKRBrokerClient(self.settings)
        self.sleep = sleep
        self.runner: BlockingRunner = runner or default_blocking_runner
        self.flex_client = flex_client or FlexWebServiceClient(
            token=self.settings.ledger.flex_token,
            sleep=sleep,
        )
        self.now_fn = now_fn or (lambda: datetime.now(UTC))
        self.corridor_stopper = corridor_stopper
        # Live Best Option screener stream stop (lines freed), run right after the Corridor's.
        self.screener_stopper = screener_stopper
        self.portfolio_live_stopper = portfolio_live_stopper
        self._refresh_acquire = refresh_acquire
        self._refresh_release = refresh_release
        self._refresh_owner_getter = refresh_owner_getter
        self._on_ledger_changed = on_ledger_changed
        self._live_marks: dict[int, float] = {}
        self._live_prior_closes: dict[int, float] = {}
        self._write_lock = threading.RLock()
        self._compiled_lock = threading.RLock()
        self._compiled_cache_key: (
            tuple[tuple[int, int, int, int] | None, tuple[int, int, int, int] | None, float] | None
        ) = None
        self._compiled_cache_data: CompiledLedgerData | None = None

    def _load_compiled(self, as_of: datetime) -> tuple[Any, Any, CompiledLedgerData | None]:
        as_of_utc = ensure_utc(as_of)
        gap = self.settings.ledger.roll_max_gap_hours
        token = self.repo.cache_token()
        cache_key = (token[0], token[1], gap)
        with self._compiled_lock:
            compiled = (
                self._compiled_cache_data
                if cache_key == self._compiled_cache_key and self._compiled_cache_data is not None
                else None
            )
        executions_df = self.repo.load_executions()
        positions_df = self.repo.load_positions()
        if compiled is None:
            fresh = compile_ledger_data(executions_df, positions_df, roll_max_gap_hours=gap)
            if self.repo.cache_token() == token:
                with self._compiled_lock:
                    self._compiled_cache_key = cache_key
                    self._compiled_cache_data = fresh
            compiled = fresh
        usable = (
            compiled if compiled.max_exec_dt is None or as_of_utc >= compiled.max_exec_dt else None
        )
        return executions_df, positions_df, usable

    def _notify_ledger_changed(self) -> None:
        if self._on_ledger_changed is None:
            return
        try:
            self._on_ledger_changed()
        except Exception as exc:
            logger.warning("on_ledger_changed callback failed: %s", exc)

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

    def _utc_now_iso(self) -> str:
        return utc_now_iso(self.now_fn())

    def ensure_layout(self) -> None:
        """Create `data/ledger/` and `imports/` directories idempotently."""
        self.repo.ensure_layout()

    def _maybe_persist_account_summary(self, candidate: AccountSummarySnapshot | None) -> bool:
        """Persist `candidate` account summary while preserving `GATEWAY_LIVE` precedence."""
        if candidate is None:
            return False
        with self._write_lock:
            if candidate.source == "GATEWAY_LIVE":
                self.repo.save_account_summary(candidate)
                return True
            existing = self.repo.load_account_summary()
            if existing is not None:
                if existing.source == "GATEWAY_LIVE":
                    return False
                if existing.updated_at > candidate.updated_at:
                    return False
            self.repo.save_account_summary(candidate)
            return True

    def _persist_sync_state_locked(
        self,
        *,
        last_sync_at: str,
        last_sync_mode: str,
        acct_summary: AccountSummarySnapshot | None,
    ) -> dict[str, Any]:
        acct_persisted = self._maybe_persist_account_summary(acct_summary)
        if acct_persisted and acct_summary is not None:
            return self.repo.save_sync_state(
                last_sync_at=last_sync_at,
                last_sync_mode=last_sync_mode,
                last_account_sync_at=acct_summary.updated_at,
                account_summary_source=acct_summary.source,
            )
        return self.repo.save_sync_state(
            last_sync_at=last_sync_at,
            last_sync_mode=last_sync_mode,
        )

    def reconcile_gateway_positions(
        self,
        gw_positions: Sequence[LedgerPositionRow],
        *,
        synced_at: str,
        account_snapshot: AccountSummarySnapshot | None = None,
    ) -> tuple[int, list[LedgerPositionRow]]:
        """Reconcile & persist Gateway open positions and optional account summary."""
        with self._write_lock:
            existing_pos_df = self.repo.load_positions()
            existing_positions = [
                LedgerPositionRow.model_validate(r) for r in existing_pos_df.to_dicts()
            ]
            final_positions = (
                _merge_positions(
                    None,
                    gw_positions,
                    gateway_synced=True,
                    existing_positions=existing_positions,
                    include_stock=self.settings.ledger.gateway_include_stock,
                )
                or []
            )
            op_count = self.repo.replace_positions(final_positions)
            self._persist_sync_state_locked(
                last_sync_at=synced_at,
                last_sync_mode="gateway",
                acct_summary=account_snapshot,
            )
            self._notify_ledger_changed()
            return op_count, final_positions

    def get_ledger_status(self) -> LedgerStatusSummary:
        """Return safe non-secret configuration and sync status flags."""
        cfg = self.settings.ledger
        state = self.repo.load_sync_state()
        has_any_query = bool(
            cfg.flex_activity_query_id or cfg.flex_monthly_query_id or cfg.flex_trade_conf_query_id
        )
        rec_raw = str(state.get("recommended_incremental_mode", "full")).lower()
        recommended: Literal["monthly", "full"] = "monthly" if rec_raw == "monthly" else "full"
        return LedgerStatusSummary(
            flex_configured=bool(cfg.flex_token and has_any_query),
            flex_monthly_configured=bool(cfg.flex_monthly_query_id),
            flex_trade_conf_configured=bool(cfg.flex_trade_conf_query_id),
            gateway_sync_enabled=cfg.gateway_sync_enabled,
            recommended_sync_mode=recommended,
            last_synced_at=state.get("last_sync_at"),
            last_sync_mode=state.get("last_sync_mode"),
            execution_count=int(state.get("total_executions", 0)),
            open_position_count=int(state.get("open_positions_count", 0)),
        )

    def get_ledger_dashboard(
        self,
        *,
        window: str = "1M",
        ticker: str = "ALL",
        group_by: str = "campaigns",
        view: str = "realized",
        include_stock_gain: bool = False,
    ) -> LedgerDashboardResponse:
        """Validate filter controls, run pure ledger analytics, and attach sync status."""
        win_norm = _VALID_WINDOWS.get(window.strip().upper())
        if win_norm is None:
            raise InvalidRequestError(
                f"Invalid ledger window {window!r}; expected one of {sorted(_VALID_WINDOWS)}"
            )
        gb_norm = _VALID_GROUP_BYS.get(group_by.strip().lower())
        if gb_norm is None:
            raise InvalidRequestError(
                f"Invalid group_by {group_by!r}; expected one of {sorted(_VALID_GROUP_BYS)}"
            )
        view_norm = _VALID_VIEWS.get(view.strip().lower())
        if view_norm is None:
            raise InvalidRequestError(
                f"Invalid ledger view {view!r}; expected one of {sorted(_VALID_VIEWS)}"
            )

        raw_ticker = ticker.strip().upper()
        ticker_norm = "ALL" if raw_ticker in ("", "ALL") else TickerValidator.validate(raw_ticker)

        as_of = self.now_fn()
        executions_df, positions_df, compiled = self._load_compiled(as_of)
        report = build_ledger_report(
            executions_df,
            positions_df,
            window=win_norm,
            ticker=ticker_norm,
            group_by=gb_norm,
            view=view_norm,
            include_stock_gain=include_stock_gain,
            roll_max_gap_hours=self.settings.ledger.roll_max_gap_hours,
            live_marks=dict(self._live_marks),
            as_of=as_of,
            compiled=compiled,
        )
        return LedgerDashboardResponse(report=report, status=self.get_ledger_status())

    def build_full_open_report(self) -> LedgerAnalyticsReport:
        """Build an unfiltered `open_mtm` report across all tickers and campaigns."""
        as_of = self.now_fn()
        executions_df, positions_df, compiled = self._load_compiled(as_of)
        return build_ledger_report(
            executions_df,
            positions_df,
            window="ALL",
            ticker="ALL",
            group_by="campaigns",
            view="open_mtm",
            include_stock_gain=True,
            include_standalone_open_stocks=True,
            roll_max_gap_hours=self.settings.ledger.roll_max_gap_hours,
            live_marks=dict(self._live_marks) if self._live_marks else None,
            as_of=as_of,
            compiled=compiled,
        )

    async def _sync_gateway_part(
        self,
        *,
        include_stock: bool,
        can_run_flex: bool,
        notices: list[str],
    ) -> tuple[
        list[LedgerExecutionRow],
        list[LedgerPositionRow],
        AccountSummarySnapshot | None,
        bool,
        str | None,
    ]:
        gw_execs: list[LedgerExecutionRow] = []
        gw_positions: list[LedgerPositionRow] = []
        gw_acct_summary: AccountSummarySnapshot | None = None
        gateway_synced = False
        gateway_note: str | None = None

        acquired = await self._acquire_ib_lock("ledger:sync")
        try:
            if self.corridor_stopper is not None:
                stopped_lines = await self.corridor_stopper()
                if stopped_lines > 0:
                    notices.append(
                        f"Stopped {stopped_lines} active Wall Corridor subscription(s) "
                        "before Gateway ledger sync."
                    )
            if self.screener_stopper is not None:
                screener_lines = await self.screener_stopper()
                if screener_lines > 0:
                    notices.append(
                        f"Stopped the live Best Option screener stream ({screener_lines} "
                        "line(s)) before Gateway ledger sync."
                    )
            if self.portfolio_live_stopper is not None:
                portfolio_lines = await self.portfolio_live_stopper()
                if portfolio_lines > 0:
                    notices.append(
                        f"Stopped the live Portfolio Standing stream ({portfolio_lines} "
                        "line(s)) before Gateway ledger sync."
                    )
            try:
                gw_execs, gw_positions = await fetch_gateway_ledger(
                    self.broker_client,
                    include_stock=include_stock,
                    clock=self.now_fn,
                )
                gateway_synced = True
                gateway_note = (
                    f"Gateway synced {len(gw_execs)} fills and {len(gw_positions)} positions."
                )
                try:
                    gw_acct_summary = await fetch_gateway_account_summary(
                        self.broker_client, clock=self.now_fn
                    )
                    if gw_acct_summary is None:
                        notices.append(
                            "Gateway account summary returned no monetary fields; "
                            "existing account standing preserved."
                        )
                except Exception as acct_exc:
                    safe_msg = sanitize_client_notice(str(acct_exc)) or type(acct_exc).__name__
                    logger.warning(
                        "Gateway account summary fetch failed after fills/positions: %s",
                        safe_msg,
                    )
                    notices.append(
                        f"Gateway account summary unavailable ({safe_msg}); "
                        "fills and positions saved."
                    )
            except GatewayConnectionError as exc:
                if not can_run_flex:
                    raise
                gateway_note = f"Gateway offline ({exc}); Flex results preserved."
                notices.append(gateway_note)
        finally:
            if acquired and self._refresh_release is not None:
                self._refresh_release()

        return gw_execs, gw_positions, gw_acct_summary, gateway_synced, gateway_note

    async def sync_ledger(
        self,
        *,
        mode: str = "auto",
        include_gateway: bool | None = None,
    ) -> LedgerSyncResponse:
        """Sync trades/positions from IBKR Flex Web Service and/or opt-in Gateway."""
        resolved_mode = _VALID_SYNC_MODES.get(mode.strip().lower())
        if resolved_mode is None:
            raise InvalidRequestError(
                f"Invalid sync mode {mode!r}; expected one of {sorted(_VALID_SYNC_MODES)}"
            )

        cfg = self.settings.ledger
        if resolved_mode == "monthly" and not cfg.flex_monthly_query_id:
            raise ConfigurationError(
                "IBKR_FLEX_MONTHLY_QUERY_ID is not configured; configure "
                "IBKR_FLEX_MONTHLY_QUERY_ID for incremental monthly sync or use 'full' (365d) mode."
            )
        if include_gateway is True and not cfg.gateway_sync_enabled:
            raise ConfigurationError(
                "Gateway ledger sync is disabled; set ENABLE_GATEWAY_LEDGER_SYNC=true to opt in."
            )

        has_any_query = bool(
            cfg.flex_activity_query_id or cfg.flex_monthly_query_id or cfg.flex_trade_conf_query_id
        )
        can_run_flex = bool(cfg.flex_token and has_any_query)
        run_gateway = cfg.gateway_sync_enabled and include_gateway is not False

        if not can_run_flex and not run_gateway:
            raise ConfigurationError(
                "Ledger sync is not configured: set IBKR_FLEX_TOKEN + "
                "IBKR_FLEX_ACTIVITY_QUERY_ID, or opt in via ENABLE_GATEWAY_LEDGER_SYNC=true."
            )

        queries_run: list[str] = []
        notices: list[str] = []
        flex_execs: list[LedgerExecutionRow] = []
        flex_positions: list[LedgerPositionRow] | None = None
        flex_acct_summary: AccountSummarySnapshot | None = None
        flex_primary_label = ""
        gw_execs: list[LedgerExecutionRow] = []
        gw_positions: list[LedgerPositionRow] = []
        gw_acct_summary: AccountSummarySnapshot | None = None
        gateway_synced = False
        gateway_note: str | None = None

        if can_run_flex:
            has_history = await self.runner(self.repo.has_existing_history)
            query_plan = select_flex_query_ids(
                cfg, mode=resolved_mode, has_existing_history=has_history
            )
            for query_id, source in query_plan:
                raw_bytes = await self.flex_client.fetch_statement(query_id, token=cfg.flex_token)
                q_execs, q_positions, q_acct = await self.runner(
                    _make_flex_parser_job(raw_bytes, source)
                )
                queries_run.append(f"{source}:{query_id}")
                flex_execs.extend(q_execs)
                if source in ("FLEX_ACTIVITY_365", "FLEX_MONTHLY"):
                    flex_positions = list(q_positions)
                    flex_primary_label = "monthly" if source == "FLEX_MONTHLY" else "full"
                elif q_positions and flex_positions is None:
                    flex_positions = list(q_positions)
                if q_acct is not None and (
                    flex_acct_summary is None or q_acct.updated_at >= flex_acct_summary.updated_at
                ):
                    flex_acct_summary = q_acct
            if not flex_primary_label and queries_run:
                flex_primary_label = "trade_conf"

        if run_gateway:
            (
                gw_execs,
                gw_positions,
                gw_acct_summary,
                gateway_synced,
                gateway_note,
            ) = await self._sync_gateway_part(
                include_stock=cfg.gateway_include_stock,
                can_run_flex=can_run_flex,
                notices=notices,
            )

        # Upsert Flex first, then Gateway so Gateway fills never overwrite settled Flex rows
        # and intra-run Flex+Gateway duplicates settle cleanly without double-counting.
        combined_execs = [*flex_execs, *gw_execs]

        if can_run_flex and gateway_synced:
            mode_used = f"{flex_primary_label}+gateway"
        elif can_run_flex:
            mode_used = flex_primary_label
        else:
            mode_used = "gateway"

        synced_at = self._utc_now_iso()
        chosen_acct_summary = gw_acct_summary if gw_acct_summary is not None else flex_acct_summary

        def _merge_and_replace_positions() -> int:
            existing_pos_df = self.repo.load_positions()
            existing_positions = [
                LedgerPositionRow.model_validate(r) for r in existing_pos_df.to_dicts()
            ]
            final_positions = _merge_positions(
                flex_positions,
                gw_positions,
                gateway_synced=gateway_synced,
                existing_positions=existing_positions,
                include_stock=cfg.gateway_include_stock,
            )
            if final_positions is not None:
                return self.repo.replace_positions(final_positions)
            return existing_pos_df.height

        def _persist_sync() -> tuple[int, int, int, dict[str, Any]]:
            with self._write_lock:
                ins, upd = self.repo.upsert_executions(combined_execs)
                op_count = _merge_and_replace_positions()
                st = self._persist_sync_state_locked(
                    last_sync_at=synced_at,
                    last_sync_mode=mode_used,
                    acct_summary=chosen_acct_summary,
                )
                self._notify_ledger_changed()
                return ins, upd, op_count, st

        inserted, updated, open_count, sync_state = await self.runner(_persist_sync)
        total_executions = int(sync_state["total_executions"])

        return LedgerSyncResponse(
            mode_used=mode_used,
            queries_run=queries_run,
            gateway_synced=gateway_synced,
            gateway_note=gateway_note,
            executions_inserted=inserted,
            executions_updated=updated,
            total_executions=total_executions,
            open_positions_count=open_count,
            synced_at=synced_at,
            notices=notices,
        )

    def import_ledger_file(self, filename: str, raw_bytes: bytes) -> LedgerImportResponse:
        """Import a manual IBKR Flex XML, Flex CSV, or Activity Statement CSV upload."""
        stripped_input = (filename or "").strip()
        raw_name = stripped_input.replace("\\", "/").rsplit("/", 1)[-1].strip()
        if stripped_input and not raw_name:
            raise InvalidRequestError("Unsupported ledger file extension; expected .xml or .csv")
        safe_name = raw_name or "import.csv"
        if Path(safe_name).suffix.lower() not in {".xml", ".csv"}:
            raise InvalidRequestError("Unsupported ledger file extension; expected .xml or .csv")
        if not raw_bytes or not raw_bytes.strip():
            raise InvalidRequestError("Uploaded ledger file is empty.")
        if len(raw_bytes) > MAX_IMPORT_BYTES:
            raise InvalidRequestError("Uploaded ledger file exceeds 20 MB limit.")

        is_xml = raw_bytes.lstrip().startswith(b"<") or safe_name.lower().endswith(".xml")
        file_format: Literal["XML", "CSV"]
        try:
            if is_xml:
                file_format = "XML"
                execs, positions = parse_flex_xml(raw_bytes, default_source="FLEX_IMPORT")
                imported_acct_summary = parse_flex_xml_account_summary(
                    raw_bytes, default_source="FLEX_NAV"
                )
            else:
                file_format = "CSV"
                execs, positions = parse_activity_csv(raw_bytes, default_source="FLEX_IMPORT")
                imported_acct_summary = parse_activity_csv_account_summary(raw_bytes)
        except UnicodeDecodeError as exc:
            raise InvalidRequestError("Uploaded ledger file is not valid UTF-8 text.") from exc

        notices: list[str] = []
        if not execs and not positions and imported_acct_summary is None:
            notices.append(f"No OPT or STK trades/positions found in {safe_name}.")

        with self._write_lock:
            inserted, updated = self.repo.upsert_executions(execs)
            positions_imported = 0
            if positions:
                positions_imported = self.repo.replace_positions(positions)

            sync_state = self._persist_sync_state_locked(
                last_sync_at=self._utc_now_iso(),
                last_sync_mode=f"import:{file_format.lower()}",
                acct_summary=imported_acct_summary,
            )
            self._notify_ledger_changed()
        total_executions = int(sync_state["total_executions"])
        return LedgerImportResponse(
            filename=safe_name,
            file_format=file_format,
            executions_inserted=inserted,
            executions_updated=updated,
            open_positions_imported=positions_imported,
            total_executions=total_executions,
            notices=notices,
        )

    async def refresh_open_mtm(self) -> LedgerMTMRefreshResponse:
        """Refresh live mark prices for open ledger positions (read-only, in-memory only)."""

        def _load_validated_positions() -> list[LedgerPositionRow]:
            positions_df = self.repo.load_positions()
            if positions_df.is_empty():
                return []
            return [LedgerPositionRow.model_validate(r) for r in positions_df.to_dicts()]

        pos_models = await self.runner(_load_validated_positions)
        if not pos_models:
            return LedgerMTMRefreshResponse(
                refreshed_count=0,
                skipped_count=0,
                marks_by_conid={},
                updated_at=self._utc_now_iso(),
                notices=["No open positions available to refresh."],
            )
        all_valid_conids: list[int] = []
        seen: set[int] = set()
        for pos in pos_models:
            if _has_valid_mark_spec(pos) and pos.conid is not None and pos.conid not in seen:
                seen.add(pos.conid)
                all_valid_conids.append(pos.conid)

        eligible_conids = all_valid_conids[:MAX_MARK_CONTRACTS]
        skipped_count = max(0, len(pos_models) - len(eligible_conids))
        notices: list[str] = []
        if len(all_valid_conids) > MAX_MARK_CONTRACTS:
            notices.append(f"Capped live MTM refresh to {MAX_MARK_CONTRACTS} contracts.")
        if not eligible_conids:
            notices.append("No open positions with valid IBKR conId available for mark refresh.")
            return LedgerMTMRefreshResponse(
                refreshed_count=0,
                skipped_count=skipped_count,
                marks_by_conid={},
                updated_at=self._utc_now_iso(),
                notices=notices,
            )

        acquired = await self._acquire_ib_lock("ledger:mtm")
        try:
            if self.corridor_stopper is not None:
                stopped_lines = await self.corridor_stopper()
                if stopped_lines > 0:
                    notices.append(
                        f"Stopped {stopped_lines} active Wall Corridor subscription(s) before "
                        "live MTM refresh to stay under IBKR's 100-line market data ceiling."
                    )
            if self.screener_stopper is not None:
                screener_lines = await self.screener_stopper()
                if screener_lines > 0:
                    notices.append(
                        f"Stopped the live Best Option screener stream ({screener_lines} "
                        "line(s)) before live MTM refresh to stay under IBKR's 100-line market "
                        "data ceiling."
                    )
            if self.portfolio_live_stopper is not None:
                portfolio_lines = await self.portfolio_live_stopper()
                if portfolio_lines > 0:
                    notices.append(
                        f"Stopped the live Portfolio Standing stream ({portfolio_lines} "
                        "line(s)) before live MTM refresh to stay under IBKR's 100-line market "
                        "data ceiling."
                    )
            prior_closes: dict[int, float] = {}
            try:
                marks = await refresh_open_option_marks(
                    self.broker_client,
                    pos_models,
                    sleep=self.sleep,
                    prior_closes_out=prior_closes,
                )
            except TypeError:
                marks = await refresh_open_option_marks(
                    self.broker_client,
                    pos_models,
                    sleep=self.sleep,
                )
        finally:
            if acquired and self._refresh_release is not None:
                self._refresh_release()
        self._live_marks.update(marks)
        self._live_prior_closes.update(prior_closes)
        unquoted = len(eligible_conids) - len(marks)
        if unquoted > 0:
            notices.append(f"{unquoted} contract(s) did not return a live/delayed quote.")

        return LedgerMTMRefreshResponse(
            refreshed_count=len(marks),
            skipped_count=skipped_count,
            marks_by_conid=marks,
            updated_at=self._utc_now_iso(),
            notices=notices,
        )
