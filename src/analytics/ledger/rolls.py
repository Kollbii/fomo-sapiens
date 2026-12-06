"""FIFO lot accounting, 1-day roll-chain stitching, and Covered Call share pairing."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Sequence
from typing import Literal

from src.analytics.ledger.classifier import (
    NormalizedExecution,
    OptionContractKey,
    aggregate_legs,
    classify_option_legs,
    cluster_option_episodes,
    compute_initial_stk_shares,
)
from src.analytics.ledger.models import CampaignStatus, LedgerStrategyType
from src.analytics.ledger.option_fifo import (
    _match_episode_option_lots,
    _process_campaign_close_slice,
    _process_episode_opens,
    _try_apply_simultaneous_roll,
)
from src.analytics.ledger.roll_types import (
    _EPS,
    _CloseSlice,
)
from src.analytics.ledger.roll_types import (
    AssignRecord as AssignRecord,
)
from src.analytics.ledger.roll_types import (
    CampaignRecord as CampaignRecord,
)
from src.analytics.ledger.roll_types import (
    ExecutionAttribution as ExecutionAttribution,
)
from src.analytics.ledger.roll_types import (
    OptLot as OptLot,
)
from src.analytics.ledger.roll_types import (
    StkLot as StkLot,
)
from src.analytics.ledger.roll_types import (
    StkRealization as StkRealization,
)
from src.analytics.ledger.roll_types import (
    UnderlyingLedgerResult as UnderlyingLedgerResult,
)
from src.analytics.ledger.roll_types import (
    compute_roll_label as compute_roll_label,
)
from src.analytics.ledger.stock_fifo import (
    _advance_stock_fills_for_episode,
    _current_net_stk_shares,
    _link_stock_realizations_to_assignments,
    _match_stk_execution,
    _open_short_call_contracts,
)


def build_underlying_ledger(
    underlying: str,
    execs: Sequence[NormalizedExecution],
    pos_stk_shares: float | None,
    *,
    roll_max_gap_hours: float = 24.0,
) -> UnderlyingLedgerResult:
    """Reconstruct campaigns, rolls, FIFO option/stock lots, and attributions for one ticker."""
    stk_execs = sorted(
        (ex for ex in execs if ex.asset_class == "STK"),
        key=lambda ex: (
            ex.executed_at_dt,
            0 if ex.open_close == "O" else 1,
            ex.seq_index,
        ),
    )
    opt_execs = sorted(
        (ex for ex in execs if ex.asset_class == "OPT"),
        key=lambda ex: (
            ex.executed_at_dt,
            0 if ex.open_close == "O" else 1,
            ex.seq_index,
        ),
    )

    pre_ledger_shares = [compute_initial_stk_shares(stk_execs, pos_stk_shares)]
    stk_queues: dict[Literal["LONG", "SHORT"], deque[StkLot]] = {
        "LONG": deque(),
        "SHORT": deque(),
    }
    stk_realizations: list[StkRealization] = []
    exec_attribution: dict[str, ExecutionAttribution] = {}

    opt_episodes = cluster_option_episodes(opt_execs)
    opt_queues: dict[OptionContractKey, deque[OptLot]] = defaultdict(deque)
    lots_by_campaign: dict[str, list[OptLot]] = defaultdict(list)
    campaigns: list[CampaignRecord] = []
    campaigns_by_id: dict[str, CampaignRecord] = {}

    lot_seq = 0
    camp_seq = 0
    stk_idx = 0
    n_stk = len(stk_execs)

    for ep in opt_episodes:
        ep_min_dt = min(e.executed_at_dt for e in ep)
        ep_max_dt = max(e.executed_at_dt for e in ep)
        ep_order_ids = {e.ib_order_id for e in ep if e.ib_order_id}
        ep_ib_order_id = next(iter(ep_order_ids)) if len(ep_order_ids) == 1 else None

        stk_idx = _advance_stock_fills_for_episode(
            stk_execs,
            stk_idx,
            ep=ep,
            ep_max_dt=ep_max_dt,
            ep_order_ids=ep_order_ids,
            opt_queues=opt_queues,
            stk_queues=stk_queues,
            stk_realizations=stk_realizations,
            exec_attribution=exec_attribution,
            pre_ledger_shares=pre_ledger_shares,
        )

        close_slices, new_open_lots, new_open_legs_raw, lot_seq = _match_episode_option_lots(
            ep,
            opt_queues=opt_queues,
            exec_attribution=exec_attribution,
            lot_seq=lot_seq,
        )

        # Compute available uncovered shares AFTER closes, BEFORE classifying new opens.
        net_shares = _current_net_stk_shares(stk_queues, pre_ledger_shares[0])
        already_covered_calls = _open_short_call_contracts(opt_queues)
        new_short_call_qty = sum(
            lot.remaining_qty
            for lot in new_open_lots
            if lot.right == "C" and lot.direction == "SHORT"
        )
        other_short_calls = max(0.0, already_covered_calls - new_short_call_qty)
        available_shares = net_shares - 100.0 * other_short_calls

        open_legs = aggregate_legs(new_open_legs_raw)
        open_strategy: LedgerStrategyType | None = (
            classify_option_legs(
                open_legs, available_stk_shares=available_shares, already_aggregated=True
            )
            if open_legs
            else None
        )

        slices_by_camp: dict[str | None, list[_CloseSlice]] = defaultdict(list)
        for sl in close_slices:
            slices_by_camp[sl.campaign_id].append(sl)

        # Pattern 1: Simultaneous ROLL (1 campaign closed + new legs opened in same episode).
        if _try_apply_simultaneous_roll(
            ep=ep,
            ep_max_dt=ep_max_dt,
            ep_ib_order_id=ep_ib_order_id,
            slices_by_camp=slices_by_camp,
            open_legs=open_legs,
            open_strategy=open_strategy,
            new_open_lots=new_open_lots,
            campaigns_by_id=campaigns_by_id,
            lots_by_campaign=lots_by_campaign,
            exec_attribution=exec_attribution,
        ):
            continue

        # Pattern 2: process close slices per campaign.
        for cid, camp_slices in slices_by_camp.items():
            camp_seq = _process_campaign_close_slice(
                cid,
                camp_slices,
                underlying=underlying,
                net_shares=net_shares,
                ep_min_dt=ep_min_dt,
                ep_max_dt=ep_max_dt,
                ep_ib_order_id=ep_ib_order_id,
                stk_queues=stk_queues,
                campaigns=campaigns,
                campaigns_by_id=campaigns_by_id,
                lots_by_campaign=lots_by_campaign,
                exec_attribution=exec_attribution,
                camp_seq=camp_seq,
            )

        # Pattern 3: Handle remaining `open_legs` (1-day Roll Stitch, Scale-In ADD, or New OPEN).
        if open_legs and open_strategy is not None:
            camp_seq = _process_episode_opens(
                underlying=underlying,
                open_legs=open_legs,
                open_strategy=open_strategy,
                new_open_lots=new_open_lots,
                ep_min_dt=ep_min_dt,
                ep_max_dt=ep_max_dt,
                ep_ib_order_id=ep_ib_order_id,
                roll_max_gap_hours=roll_max_gap_hours,
                campaigns=campaigns,
                campaigns_by_id=campaigns_by_id,
                lots_by_campaign=lots_by_campaign,
                exec_attribution=exec_attribution,
                camp_seq=camp_seq,
            )

    # Flush remaining stock fills occurring after the last option episode.
    while stk_idx < n_stk:
        _match_stk_execution(
            stk_execs[stk_idx],
            stk_queues,
            stk_realizations,
            exec_attribution,
            pre_ledger_shares=pre_ledger_shares,
        )
        stk_idx += 1

    _link_stock_realizations_to_assignments(campaigns, stk_realizations)

    open_opt_lots = [lot for q in opt_queues.values() for lot in q if lot.remaining_qty > _EPS]
    open_stk_lots = [lot for q in stk_queues.values() for lot in q if lot.remaining_qty > _EPS]
    return UnderlyingLedgerResult(
        campaigns=campaigns,
        open_opt_lots=open_opt_lots,
        open_stk_lots=open_stk_lots,
        stk_realizations=stk_realizations,
        exec_attribution=exec_attribution,
    )


def resolve_campaign_status(
    campaign: CampaignRecord,
    contracts_open: float,
) -> CampaignStatus:
    """Resolve current `CampaignStatus` from remaining contracts and terminal step."""
    if contracts_open > _EPS:
        return "OPEN"
    if campaign.terminal_event == "ASSIGN":
        return "ASSIGNED"
    if campaign.terminal_event == "EXPIRE":
        return "EXPIRED"
    return "CLOSED"
