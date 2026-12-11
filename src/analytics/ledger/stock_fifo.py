"""FIFO stock lot matching, Option A assigned-lot priority, and assignment linkage."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from datetime import datetime
from typing import Literal

from src.analytics.ledger.classifier import (
    AggregatedLeg,
    NormalizedExecution,
    OptionContractKey,
)
from src.analytics.ledger.models import RollAction
from src.analytics.ledger.roll_types import (
    _EPS,
    AssignRecord,
    CampaignRecord,
    ExecutionAttribution,
    OptLot,
    StkLot,
    StkRealization,
)
from src.storage.ledger_schema import LedgerEventCode, LedgerSide


def _expected_assignment_stock_side(
    right: Literal["C", "P"],
    event_code: LedgerEventCode,
) -> LedgerSide:
    """Return assignment (`C->SLD`, `P->BOT`) or exercise (`C->BOT`, `P->SLD`) stock fill side."""
    if (right == "C" and event_code == "ASSIGNED") or (right == "P" and event_code == "EXERCISED"):
        return "SLD"
    return "BOT"


def _expected_opened_stk_direction(
    right: Literal["C", "P"],
    event_code: LedgerEventCode,
) -> Literal["LONG", "SHORT"] | None:
    if event_code not in ("ASSIGNED", "EXERCISED"):
        return None
    side = _expected_assignment_stock_side(right, event_code)
    return "LONG" if side == "BOT" else "SHORT"


def _link_open_stk_lots_to_assign(
    camp: CampaignRecord,
    assign: AssignRecord,
    stk_queues: dict[Literal["LONG", "SHORT"], deque[StkLot]],
) -> None:
    """Tag unlinked assignment/exercise-opened stock lots with their option campaign ID."""
    target_dir = _expected_opened_stk_direction(assign.right, assign.event_code)
    if target_dir is None:
        return
    queue = stk_queues[target_dir]
    if not queue:
        return

    candidates: list[tuple[tuple[int, float, float], StkLot]] = []
    for lot in queue:
        if (
            lot.open_event_code != assign.event_code
            or lot.assigned_campaign_id is not None
            or lot.remaining_qty <= _EPS
        ):
            continue
        price_diff = abs(lot.open_price - assign.strike)
        if price_diff > 0.05:
            continue
        day_gap = abs((lot.executed_at_dt - assign.executed_at_dt).total_seconds()) / 86400.0
        if day_gap > 3.5:
            continue
        same_order = 0 if (assign.ib_order_id and lot.open_ib_order_id == assign.ib_order_id) else 1
        candidates.append(((same_order, day_gap, price_diff), lot))

    candidates.sort(key=lambda item: item[0])
    rem_shares = 100.0 * assign.contracts
    for _score, lot in candidates:
        if rem_shares <= _EPS:
            break
        lot.assigned_campaign_id = camp.campaign_id
        rem_shares -= min(rem_shares, lot.remaining_qty)


def _match_stk_execution(
    ex: NormalizedExecution,
    stk_queues: dict[Literal["LONG", "SHORT"], deque[StkLot]],
    realizations: list[StkRealization],
    exec_attribution: dict[str, ExecutionAttribution],
    *,
    pre_ledger_shares: list[float],
    preferred_campaign_ids: frozenset[str] = frozenset(),
) -> None:
    """Apply FIFO stock execution (with Option A assigned-lot priority); update `stk_queues`."""
    remaining = ex.quantity
    close_dir: Literal["LONG", "SHORT"] = "LONG" if ex.side == "SLD" else "SHORT"
    open_dir: Literal["LONG", "SHORT"] = "LONG" if ex.side == "BOT" else "SHORT"
    realized_total = 0.0

    opp_queue = stk_queues[close_dir]
    has_assigned_lots = ex.event_code in ("TRADE", "EXERCISED") and any(
        lot.open_event_code in ("ASSIGNED", "EXERCISED") for lot in opp_queue
    )
    if has_assigned_lots:
        tier1 = [
            lot
            for lot in opp_queue
            if lot.open_event_code in ("ASSIGNED", "EXERCISED")
            and lot.assigned_campaign_id in preferred_campaign_ids
        ]
        tier2 = [
            lot
            for lot in opp_queue
            if lot.open_event_code in ("ASSIGNED", "EXERCISED")
            and lot.assigned_campaign_id not in preferred_campaign_ids
        ]
        tier3 = [lot for lot in opp_queue if lot.open_event_code not in ("ASSIGNED", "EXERCISED")]
        match_order = [*tier1, *tier2, *tier3]
    else:
        match_order = list(opp_queue)

    for lot in match_order:
        if remaining <= _EPS:
            break
        if lot.remaining_qty <= _EPS:
            continue
        matched = min(remaining, lot.remaining_qty)
        lot_ratio = matched / lot.initial_qty if lot.initial_qty > _EPS else 0.0
        ex_ratio = matched / ex.quantity if ex.quantity > _EPS else 0.0
        open_cash_slice = lot.open_cashflow_total * lot_ratio
        close_cash_slice = ex.proceeds_ex_fee * ex_ratio
        pnl_slice = open_cash_slice + close_cash_slice
        open_fee_slice = lot.open_fee_total * lot_ratio
        close_fee_slice = ex.commission_base * ex_ratio

        lot.remaining_qty -= matched
        lot.open_fee_remaining = max(0.0, lot.open_fee_remaining - open_fee_slice)
        remaining -= matched
        realized_total += pnl_slice

        realizations.append(
            StkRealization(
                close_exec_id=ex.exec_id,
                open_exec_id=lot.exec_id,
                underlying=ex.underlying,
                close_side=ex.side,
                quantity=matched,
                close_price=ex.price,
                realized_pnl_ex_fee=pnl_slice,
                open_fee_slice=open_fee_slice,
                close_fee_slice=close_fee_slice,
                open_executed_at=lot.executed_at,
                open_executed_at_dt=lot.executed_at_dt,
                close_executed_at=ex.executed_at,
                close_executed_at_dt=ex.executed_at_dt,
                ib_order_id=ex.ib_order_id,
                event_code=ex.event_code,
                open_price=lot.open_price,
                open_event_code=lot.open_event_code,
                open_ib_order_id=lot.open_ib_order_id,
                open_campaign_id=lot.assigned_campaign_id,
            )
        )
    if opp_queue:
        stk_queues[close_dir] = deque(lot for lot in opp_queue if lot.remaining_qty > _EPS)

    # If pre-ledger shares existed (e.g. bought >365d ago), consume them before creating a short.
    if (
        remaining > _EPS
        and ex.side == "SLD"
        and ex.open_close != "O"
        and pre_ledger_shares[0] > _EPS
    ):
        absorbed = min(remaining, pre_ledger_shares[0])
        pre_ledger_shares[0] -= absorbed
        remaining -= absorbed
        if ex.realized_pnl_ib is not None and ex.quantity > _EPS:
            ex_ratio = absorbed / ex.quantity
            close_fee_slice = ex.commission_base * ex_ratio
            ib_pnl_ex_fee = (ex.realized_pnl_ib * ex_ratio) + close_fee_slice
            close_proceeds_slice = ex.proceeds_ex_fee * ex_ratio
            implied_open_price = max(0.0, (close_proceeds_slice - ib_pnl_ex_fee) / absorbed)
            realized_total += ib_pnl_ex_fee
            realizations.append(
                StkRealization(
                    close_exec_id=ex.exec_id,
                    open_exec_id=f"PRELEDGER:{ex.exec_id}",
                    underlying=ex.underlying,
                    close_side=ex.side,
                    quantity=absorbed,
                    close_price=ex.price,
                    realized_pnl_ex_fee=ib_pnl_ex_fee,
                    open_fee_slice=0.0,
                    close_fee_slice=close_fee_slice,
                    open_executed_at=ex.executed_at,
                    open_executed_at_dt=ex.executed_at_dt,
                    close_executed_at=ex.executed_at,
                    close_executed_at_dt=ex.executed_at_dt,
                    ib_order_id=ex.ib_order_id,
                    event_code=ex.event_code,
                    open_price=implied_open_price,
                    open_event_code="PRE_LEDGER",
                    open_ib_order_id=None,
                    open_campaign_id=None,
                )
            )

    if remaining > _EPS and ex.open_close != "C":
        ratio = remaining / ex.quantity if ex.quantity > _EPS else 1.0
        stk_queues[open_dir].append(
            StkLot(
                exec_id=ex.exec_id,
                underlying=ex.underlying,
                direction=open_dir,
                initial_qty=remaining,
                remaining_qty=remaining,
                open_cashflow_total=ex.proceeds_ex_fee * ratio,
                open_fee_total=ex.commission_base * ratio,
                open_fee_remaining=ex.commission_base * ratio,
                conid=ex.conid,
                symbol=ex.symbol,
                executed_at=ex.executed_at,
                executed_at_dt=ex.executed_at_dt,
                open_price=ex.price,
                open_event_code=ex.event_code,
                open_ib_order_id=ex.ib_order_id,
            )
        )

    exec_attribution[ex.exec_id] = ExecutionAttribution(
        realized_pnl_ex_fee=realized_total,
        strategy_type="STOCK_LOT",
        campaign_id=None,
    )


def _current_net_stk_shares(
    stk_queues: dict[Literal["LONG", "SHORT"], deque[StkLot]],
    pre_ledger_shares: float,
) -> float:
    long_qty = sum(lot.remaining_qty for lot in stk_queues["LONG"])
    short_qty = sum(lot.remaining_qty for lot in stk_queues["SHORT"])
    return pre_ledger_shares + long_qty - short_qty


def _open_short_call_contracts(opt_queues: dict[OptionContractKey, deque[OptLot]]) -> float:
    total = 0.0
    for (_u, _exp, _k, right), q in opt_queues.items():
        if right == "C":
            for lot in q:
                if lot.direction == "SHORT" and lot.remaining_qty > _EPS:
                    total += lot.remaining_qty
    return total


def _link_stock_realizations_to_assignments(
    campaigns: Sequence[CampaignRecord],
    realizations: Sequence[StkRealization],
) -> None:
    """Attach FIFO stock realizations caused by option assignment/exercise to their campaign."""
    candidates: list[tuple[CampaignRecord, AssignRecord]] = [
        (camp, rec) for camp in campaigns for rec in camp.assign_events
    ]
    if not candidates or not realizations:
        return

    camp_step_orders: dict[str, set[str]] = {
        camp.campaign_id: {s.ib_order_id for s in camp.steps if s.ib_order_id} for camp in campaigns
    }

    # Pass 1: closing-side assignment/exercise (e.g. Covered Call SLD / Long Put EXERCISED).
    for real in realizations:
        best_cid: str | None = None
        best_score = float("inf")
        for camp, assign in candidates:
            if camp.underlying != real.underlying:
                continue
            expected_side = _expected_assignment_stock_side(assign.right, assign.event_code)
            if real.close_side != expected_side:
                continue
            price_diff = abs(real.close_price - assign.strike)
            if price_diff > 0.05 and real.event_code not in ("ASSIGNED", "EXERCISED"):
                continue
            day_gap = (
                abs((real.close_executed_at_dt - assign.executed_at_dt).total_seconds()) / 86400.0
            )
            if day_gap > 3.5:
                continue
            same_order_bonus = (
                -10.0 if (real.ib_order_id and real.ib_order_id == assign.ib_order_id) else 0.0
            )
            score = same_order_bonus + day_gap + price_diff
            if score < best_score:
                best_score = score
                best_cid = camp.campaign_id
        real.campaign_id = best_cid

    # Pass 2: liquidation of assignment/exercise-opened stock lots (Short Put / Bull Put Spread).
    for real in realizations:
        if real.campaign_id is not None or real.open_event_code not in ("ASSIGNED", "EXERCISED"):
            continue
        if real.open_campaign_id is not None:
            real.campaign_id = real.open_campaign_id
            continue
        open_side: LedgerSide = "BOT" if real.close_side == "SLD" else "SLD"
        best_cid = None
        best_score = float("inf")
        for camp, assign in candidates:
            if camp.underlying != real.underlying or assign.event_code != real.open_event_code:
                continue
            if _expected_assignment_stock_side(assign.right, assign.event_code) != open_side:
                continue
            price_diff = abs(real.open_price - assign.strike)
            if price_diff > 0.05:
                continue
            day_gap = (
                abs((real.open_executed_at_dt - assign.executed_at_dt).total_seconds()) / 86400.0
            )
            if day_gap > 3.5:
                continue
            same_open_order_bonus = (
                -10.0
                if (real.open_ib_order_id and real.open_ib_order_id == assign.ib_order_id)
                else 0.0
            )
            same_close_order_bonus = (
                -5.0
                if (real.ib_order_id and real.ib_order_id in camp_step_orders[camp.campaign_id])
                else 0.0
            )
            score = same_open_order_bonus + same_close_order_bonus + day_gap + price_diff
            if score < best_score:
                best_score = score
                best_cid = camp.campaign_id
        real.campaign_id = best_cid


def _preferred_campaign_ids_for_stock(
    stk_ex: NormalizedExecution,
    ep: Sequence[NormalizedExecution],
    ep_order_ids: set[str],
    opt_queues: dict[OptionContractKey, deque[OptLot]],
) -> frozenset[str]:
    same_order = bool(stk_ex.ib_order_id and stk_ex.ib_order_id in ep_order_ids)
    is_exercise = stk_ex.event_code == "EXERCISED"
    if not same_order and not is_exercise:
        return frozenset()
    cids: set[str] = set()
    for opt_ex in ep:
        if opt_ex.expiry is None or opt_ex.strike is None or opt_ex.right is None:
            continue
        order_match = same_order and opt_ex.ib_order_id == stk_ex.ib_order_id
        exercise_match = (
            is_exercise
            and opt_ex.event_code == "EXERCISED"
            and _expected_assignment_stock_side(opt_ex.right, "EXERCISED") == stk_ex.side
            and abs(opt_ex.strike - stk_ex.price) <= 0.05
        )
        if not (order_match or exercise_match):
            continue
        opt_q = opt_queues.get((opt_ex.underlying, opt_ex.expiry, opt_ex.strike, opt_ex.right))
        if not opt_q:
            continue
        expected_dir: Literal["LONG", "SHORT"] = "SHORT" if opt_ex.side == "BOT" else "LONG"
        for lot in opt_q:
            if lot.direction == expected_dir and lot.remaining_qty > _EPS and lot.campaign_id:
                cids.add(lot.campaign_id)
    return frozenset(cids)


def _record_assign_events(
    camp: CampaignRecord,
    *,
    action: RollAction,
    underlying: str,
    closed_legs: Sequence[AggregatedLeg],
    ep_max_dt: datetime,
    ep_ib_order_id: str | None,
    stk_queues: dict[Literal["LONG", "SHORT"], deque[StkLot]],
) -> None:
    if action not in ("ASSIGN", "EXERCISE"):
        return
    ev_code: LedgerEventCode = "ASSIGNED" if action == "ASSIGN" else "EXERCISED"
    for cleg in closed_legs:
        rec = AssignRecord(
            underlying=underlying,
            strike=cleg.strike,
            right=cleg.right,
            contracts=cleg.quantity,
            executed_at_dt=ep_max_dt,
            ib_order_id=ep_ib_order_id,
            event_code=ev_code,
        )
        camp.assign_events.append(rec)
        _link_open_stk_lots_to_assign(camp, rec, stk_queues)


def _advance_stock_fills_for_episode(
    stk_execs: Sequence[NormalizedExecution],
    stk_idx: int,
    *,
    ep: Sequence[NormalizedExecution],
    ep_max_dt: datetime,
    ep_order_ids: set[str],
    opt_queues: dict[OptionContractKey, deque[OptLot]],
    stk_queues: dict[Literal["LONG", "SHORT"], deque[StkLot]],
    stk_realizations: list[StkRealization],
    exec_attribution: dict[str, ExecutionAttribution],
    pre_ledger_shares: list[float],
) -> int:
    n_stk = len(stk_execs)
    while stk_idx < n_stk:
        stk_ex = stk_execs[stk_idx]
        dt_diff = (stk_ex.executed_at_dt - ep_max_dt).total_seconds()
        is_buywrite_pair = (stk_ex.side == "BOT" and 0.0 < dt_diff <= 2.0) or (
            stk_ex.ib_order_id is not None and stk_ex.ib_order_id in ep_order_ids
        )
        if dt_diff <= 0.0 or is_buywrite_pair:
            preferred_cids = _preferred_campaign_ids_for_stock(stk_ex, ep, ep_order_ids, opt_queues)
            _match_stk_execution(
                stk_ex,
                stk_queues,
                stk_realizations,
                exec_attribution,
                pre_ledger_shares=pre_ledger_shares,
                preferred_campaign_ids=preferred_cids,
            )
            stk_idx += 1
        else:
            break
    return stk_idx
