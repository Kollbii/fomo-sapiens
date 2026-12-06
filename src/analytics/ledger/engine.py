"""Main Trade Ledger analytics engine (Polars -> campaigns, breakdowns, chart & MTM)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import polars as pl

from src.analytics.ledger.classifier import (
    NormalizedExecution,
    NormalizedPosition,
    format_utc_iso,
)
from src.analytics.ledger.extract import (
    _EPS,
    _extract_executions,
    _extract_positions,
)
from src.analytics.ledger.extract import (
    compute_window_start as compute_window_start,
)
from src.analytics.ledger.models import (
    LedgerAnalyticsReport,
    LedgerGroupBy,
    LedgerOpenPositionView,
    LedgerStrategyType,
    LedgerView,
    LedgerWindow,
)
from src.analytics.ledger.open_positions import (
    _build_open_positions,
    _opt_pos_key,
    _OptPosKey,
    _stk_pos_key,
    _StkPosKey,
)
from src.analytics.ledger.open_positions import (
    _compute_dte as _compute_dte,
)
from src.analytics.ledger.open_positions import (
    _compute_profit_captured_pct as _compute_profit_captured_pct,
)
from src.analytics.ledger.reporting import (
    _append_standalone_stock_campaigns,
    _build_execution_views,
    _build_ledger_breakdowns,
    _build_ledger_chart_points,
    _build_ledger_kpis,
    _build_window_campaigns,
)
from src.analytics.ledger.rolls import (
    CampaignRecord,
    OptLot,
    StkLot,
    StkRealization,
    UnderlyingLedgerResult,
    build_underlying_ledger,
)
from src.storage.ledger_schema import normalize_underlying


@dataclass(frozen=True, slots=True)
class CompiledLedgerData:
    """Pre-extracted executions/positions and per-underlying FIFO roll-chains."""

    all_execs: tuple[NormalizedExecution, ...]
    all_positions: tuple[NormalizedPosition, ...]
    max_exec_dt: datetime | None
    available_tickers: tuple[str, ...]
    roll_max_gap_hours: float
    by_underlying: Mapping[str, UnderlyingLedgerResult]


def compile_ledger_data(
    executions_df: pl.DataFrame,
    positions_df: pl.DataFrame,
    *,
    roll_max_gap_hours: float = 24.0,
) -> CompiledLedgerData:
    """Extract normalized rows and pre-build per-underlying FIFO roll-chains once."""
    all_execs = tuple(_extract_executions(executions_df, datetime.max.replace(tzinfo=UTC)))
    all_positions = tuple(_extract_positions(positions_df))
    max_exec_dt = max((ex.executed_at_dt for ex in all_execs), default=None)
    available_tickers = tuple(
        sorted({ex.underlying for ex in all_execs} | {pos.underlying for pos in all_positions})
    )
    execs_by_u: dict[str, list[NormalizedExecution]] = defaultdict(list)
    for ex in all_execs:
        execs_by_u[ex.underlying].append(ex)
    pos_stk_by_u: dict[str, float] = {}
    for pos in all_positions:
        if pos.asset_class == "STK":
            pos_stk_by_u[pos.underlying] = pos_stk_by_u.get(pos.underlying, 0.0) + pos.position
    by_underlying: dict[str, UnderlyingLedgerResult] = {}
    for u, u_execs in sorted(execs_by_u.items()):
        by_underlying[u] = build_underlying_ledger(
            u,
            u_execs,
            pos_stk_by_u.get(u),
            roll_max_gap_hours=roll_max_gap_hours,
        )
    return CompiledLedgerData(
        all_execs=all_execs,
        all_positions=all_positions,
        max_exec_dt=max_exec_dt,
        available_tickers=available_tickers,
        roll_max_gap_hours=roll_max_gap_hours,
        by_underlying=by_underlying,
    )


def _resolve_ledger_inputs(
    executions_df: pl.DataFrame,
    positions_df: pl.DataFrame,
    *,
    compiled: CompiledLedgerData | None,
    roll_max_gap_hours: float,
    as_of_utc: datetime,
    ticker_norm: str,
) -> tuple[bool, list[str], list[NormalizedExecution], list[NormalizedPosition]]:
    use_compiled = (
        compiled is not None
        and abs(compiled.roll_max_gap_hours - roll_max_gap_hours) <= 1e-9
        and (compiled.max_exec_dt is None or as_of_utc >= compiled.max_exec_dt)
    )
    compiled_data = compiled if use_compiled else None
    if compiled_data is not None:
        all_execs = compiled_data.all_execs
        all_positions = compiled_data.all_positions
        available_tickers = list(compiled_data.available_tickers)
    else:
        all_execs = tuple(_extract_executions(executions_df, as_of_utc))
        all_positions = tuple(_extract_positions(positions_df))
        available_tickers = sorted(
            {ex.underlying for ex in all_execs} | {pos.underlying for pos in all_positions}
        )

    filtered_execs = (
        list(all_execs)
        if ticker_norm == "ALL"
        else [ex for ex in all_execs if ex.underlying == ticker_norm]
    )
    filtered_positions = (
        list(all_positions)
        if ticker_norm == "ALL"
        else [pos for pos in all_positions if pos.underlying == ticker_norm]
    )
    return compiled_data is not None, available_tickers, filtered_execs, filtered_positions


def _index_execs_and_positions(
    filtered_execs: Sequence[NormalizedExecution],
    filtered_positions: Sequence[NormalizedPosition],
) -> tuple[
    dict[_OptPosKey, str],
    dict[_StkPosKey, str],
    dict[str, list[NormalizedExecution]],
    dict[str, float],
    list[str],
]:
    latest_opt_exec_at: dict[_OptPosKey, str] = {}
    latest_stk_exec_at: dict[_StkPosKey, str] = {}
    execs_by_u: dict[str, list[NormalizedExecution]] = defaultdict(list)

    for ex in filtered_execs:
        execs_by_u[ex.underlying].append(ex)
        if ex.asset_class == "OPT":
            if ex.expiry is not None and ex.strike is not None and ex.right is not None:
                opt_key = _opt_pos_key(ex.underlying, ex.expiry, ex.strike, ex.right)
                prev_opt_ts = latest_opt_exec_at.get(opt_key)
                if prev_opt_ts is None or ex.executed_at > prev_opt_ts:
                    latest_opt_exec_at[opt_key] = ex.executed_at
        else:
            stk_key = _stk_pos_key(ex.underlying)
            prev_stk_ts = latest_stk_exec_at.get(stk_key)
            if prev_stk_ts is None or ex.executed_at > prev_stk_ts:
                latest_stk_exec_at[stk_key] = ex.executed_at

    pos_stk_by_u: dict[str, float] = {}
    for pos in filtered_positions:
        if pos.asset_class == "STK":
            pos_stk_by_u[pos.underlying] = pos_stk_by_u.get(pos.underlying, 0.0) + pos.position

    underlyings = sorted(set(execs_by_u) | {pos.underlying for pos in filtered_positions})
    return latest_opt_exec_at, latest_stk_exec_at, execs_by_u, pos_stk_by_u, underlyings


def _collect_underlying_ledgers(
    underlyings: Sequence[str],
    execs_by_u: Mapping[str, list[NormalizedExecution]],
    pos_stk_by_u: Mapping[str, float],
    *,
    compiled_data: CompiledLedgerData | None,
    roll_max_gap_hours: float,
) -> tuple[
    list[CampaignRecord],
    dict[str, CampaignRecord],
    list[OptLot],
    list[StkLot],
    list[StkRealization],
    dict[str, tuple[float, LedgerStrategyType, str | None]],
    dict[str, float],
]:
    all_campaigns: list[CampaignRecord] = []
    campaigns_by_id: dict[str, CampaignRecord] = {}
    open_opt_lots_all: list[OptLot] = []
    open_stk_lots_all: list[StkLot] = []
    all_stk_realizations: list[StkRealization] = []
    exec_attribution: dict[str, tuple[float, LedgerStrategyType, str | None]] = {}

    for u in underlyings:
        u_execs = execs_by_u.get(u, [])
        if not u_execs:
            continue
        if compiled_data is not None:
            res = compiled_data.by_underlying.get(u)
            if res is None:
                continue
        else:
            res = build_underlying_ledger(
                u,
                u_execs,
                pos_stk_by_u.get(u),
                roll_max_gap_hours=roll_max_gap_hours,
            )
        all_campaigns.extend(res.campaigns)
        for camp in res.campaigns:
            campaigns_by_id[camp.campaign_id] = camp
        open_opt_lots_all.extend(res.open_opt_lots)
        open_stk_lots_all.extend(res.open_stk_lots)
        all_stk_realizations.extend(res.stk_realizations)
        for eid, attr in res.exec_attribution.items():
            exec_attribution[eid] = (
                attr.realized_pnl_ex_fee,
                attr.strategy_type,
                attr.campaign_id,
            )

    open_lots_by_camp: dict[str, list[OptLot]] = defaultdict(list)
    for lot in open_opt_lots_all:
        if lot.campaign_id:
            open_lots_by_camp[lot.campaign_id].append(lot)

    campaign_open_contracts_map: dict[str, float] = {}
    for camp in all_campaigns:
        lots = open_lots_by_camp.get(camp.campaign_id, [])
        by_leg: dict[tuple[tuple[str, str, float, Literal["C", "P"]], str], float] = defaultdict(
            float
        )
        for lot in lots:
            if lot.remaining_qty > _EPS:
                by_leg[(lot.contract_key, lot.direction)] += lot.remaining_qty
        campaign_open_contracts_map[camp.campaign_id] = max(by_leg.values()) if by_leg else 0.0

    return (
        all_campaigns,
        campaigns_by_id,
        open_opt_lots_all,
        open_stk_lots_all,
        all_stk_realizations,
        exec_attribution,
        campaign_open_contracts_map,
    )


def _compute_open_mtm_summary(
    *,
    open_opt_lots_all: list[OptLot],
    open_stk_lots_all: list[StkLot],
    filtered_positions: list[NormalizedPosition],
    campaigns_by_id: dict[str, CampaignRecord],
    campaign_open_contracts_map: dict[str, float],
    include_stock_gain: bool,
    live_marks: dict[int, float] | None,
    latest_opt_exec_at: dict[_OptPosKey, str],
    latest_stk_exec_at: dict[_StkPosKey, str],
    as_of_utc: datetime,
) -> tuple[list[LedgerOpenPositionView], dict[str, float]]:
    open_positions_built = _build_open_positions(
        open_opt_lots_all=open_opt_lots_all,
        open_stk_lots_all=open_stk_lots_all,
        positions_list=filtered_positions,
        campaigns_by_id=campaigns_by_id,
        campaign_open_contracts_map=campaign_open_contracts_map,
        include_stock_gain=include_stock_gain,
        live_marks=live_marks,
        latest_opt_exec_at=latest_opt_exec_at,
        latest_stk_exec_at=latest_stk_exec_at,
        as_of_date=as_of_utc.date(),
    )
    mtm_acc: dict[str, list[float]] = defaultdict(list)
    for op in open_positions_built:
        if op.campaign_id is not None and op.unrealized_pnl_ex_fee is not None:
            mtm_acc[op.campaign_id].append(op.unrealized_pnl_ex_fee)
    camp_mtm_sums = {cid: sum(vals) for cid, vals in mtm_acc.items()}
    return open_positions_built, camp_mtm_sums


def build_ledger_report(
    executions_df: pl.DataFrame,
    positions_df: pl.DataFrame,
    *,
    window: LedgerWindow = "1M",
    ticker: str = "ALL",
    group_by: LedgerGroupBy = "campaigns",
    view: LedgerView = "realized",
    include_stock_gain: bool = False,
    roll_max_gap_hours: float = 24.0,
    live_marks: dict[int, float] | None = None,
    as_of: datetime | None = None,
    compiled: CompiledLedgerData | None = None,
) -> LedgerAnalyticsReport:
    """Run Trade Ledger classification, FIFO/roll stitching, windowing, and MTM valuation."""
    resolved_as_of = as_of if as_of is not None else datetime.now(UTC)
    as_of_utc = (
        resolved_as_of.replace(tzinfo=UTC)
        if resolved_as_of.tzinfo is None
        else resolved_as_of.astimezone(UTC)
    )
    window_start = compute_window_start(window, as_of_utc)

    raw_ticker = ticker.strip().upper()
    ticker_norm = "ALL" if raw_ticker in ("", "ALL") else normalize_underlying(raw_ticker)

    compiled_mode, available_tickers, filtered_execs, filtered_positions = _resolve_ledger_inputs(
        executions_df,
        positions_df,
        compiled=compiled,
        roll_max_gap_hours=roll_max_gap_hours,
        as_of_utc=as_of_utc,
        ticker_norm=ticker_norm,
    )
    compiled_data = compiled if compiled_mode else None

    latest_opt_exec_at, latest_stk_exec_at, execs_by_u, pos_stk_by_u, underlyings = (
        _index_execs_and_positions(filtered_execs, filtered_positions)
    )

    (
        all_campaigns,
        campaigns_by_id,
        open_opt_lots_all,
        open_stk_lots_all,
        all_stk_realizations,
        exec_attribution,
        campaign_open_contracts_map,
    ) = _collect_underlying_ledgers(
        underlyings,
        execs_by_u,
        pos_stk_by_u,
        compiled_data=compiled_data,
        roll_max_gap_hours=roll_max_gap_hours,
    )

    open_positions_built: list[LedgerOpenPositionView] = []
    camp_mtm_sums: dict[str, float] = {}
    if view == "open_mtm":
        open_positions_built, camp_mtm_sums = _compute_open_mtm_summary(
            open_opt_lots_all=open_opt_lots_all,
            open_stk_lots_all=open_stk_lots_all,
            filtered_positions=filtered_positions,
            campaigns_by_id=campaigns_by_id,
            campaign_open_contracts_map=campaign_open_contracts_map,
            include_stock_gain=include_stock_gain,
            live_marks=live_marks,
            latest_opt_exec_at=latest_opt_exec_at,
            latest_stk_exec_at=latest_stk_exec_at,
            as_of_utc=as_of_utc,
        )

    def _in_window(dt: datetime) -> bool:
        return window_start is None or (window_start <= dt <= as_of_utc)

    stk_reals_by_camp: dict[str, list[StkRealization]] = defaultdict(list)
    standalone_stk_by_u: dict[str, list[StkRealization]] = defaultdict(list)
    for real in all_stk_realizations:
        if not _in_window(real.close_executed_at_dt):
            continue
        if real.campaign_id is not None:
            stk_reals_by_camp[real.campaign_id].append(real)
        else:
            standalone_stk_by_u[real.underlying].append(real)

    daily_pnl: dict[str, float] = defaultdict(float)
    daily_premium: dict[str, float] = defaultdict(float)
    daily_fees: dict[str, float] = defaultdict(float)

    window_campaigns = _build_window_campaigns(
        all_campaigns,
        stk_reals_by_camp=stk_reals_by_camp,
        campaign_open_contracts_map=campaign_open_contracts_map,
        camp_mtm_sums=camp_mtm_sums,
        include_stock_gain=include_stock_gain,
        view=view,
        compiled_mode=compiled_mode,
        in_window=_in_window,
        daily_pnl=daily_pnl,
        daily_premium=daily_premium,
        daily_fees=daily_fees,
    )

    if include_stock_gain:
        _append_standalone_stock_campaigns(
            window_campaigns,
            standalone_stk_by_u=standalone_stk_by_u,
            filtered_positions=filtered_positions,
            open_stk_lots_all=open_stk_lots_all,
            latest_stk_exec_at=latest_stk_exec_at,
            in_window=_in_window,
            daily_pnl=daily_pnl,
            daily_fees=daily_fees,
        )

    window_campaigns.sort(key=lambda c: (c.last_activity_at, c.campaign_id), reverse=True)

    breakdowns = _build_ledger_breakdowns(window_campaigns, group_by)
    execution_views = (
        _build_execution_views(
            filtered_execs,
            exec_attribution,
            include_stock_gain=include_stock_gain,
            in_window=_in_window,
        )
        if group_by == "executions"
        else []
    )
    chart_points = _build_ledger_chart_points(daily_pnl, daily_premium, daily_fees)
    kpis = _build_ledger_kpis(
        window_campaigns=window_campaigns,
        all_campaigns=all_campaigns,
        campaign_open_contracts_map=campaign_open_contracts_map,
        open_positions_built=open_positions_built,
        view=view,
        chart_points=chart_points,
    )

    return LedgerAnalyticsReport(
        as_of=format_utc_iso(as_of_utc),
        window=window,
        window_start=format_utc_iso(window_start) if window_start else None,
        ticker=ticker_norm,
        group_by=group_by,
        view=view,
        include_stock_gain=include_stock_gain,
        available_tickers=available_tickers,
        kpis=kpis,
        campaigns=window_campaigns,
        breakdowns=breakdowns,
        executions=execution_views,
        open_positions=open_positions_built if view == "open_mtm" else [],
        chart_points=chart_points,
    )
