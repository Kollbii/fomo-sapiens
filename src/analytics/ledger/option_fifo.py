"""FIFO option lot matching, simultaneous/1-day roll stitching, and campaign step assembly."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Literal

from src.analytics.ledger.classifier import (
    AggregatedLeg,
    NormalizedExecution,
    OptionContractKey,
    aggregate_legs,
    classify_option_legs,
    format_legs_position_label,
    format_legs_strike_summary,
    format_step_summary,
    format_utc_iso,
)
from src.analytics.ledger.models import LedgerStrategyType, RollAction, RollStep
from src.analytics.ledger.roll_types import (
    _EPS,
    CampaignRecord,
    ExecutionAttribution,
    OptLot,
    StkLot,
    _are_roll_compatible,
    _campaign_open_contracts,
    _CloseSlice,
    _invert_legs_for_classification,
    _legs_from_open_lots,
    _PendingRollClose,
    compute_roll_label,
)
from src.analytics.ledger.stock_fifo import _record_assign_events


def _match_episode_option_lots(
    ep: Sequence[NormalizedExecution],
    *,
    opt_queues: dict[OptionContractKey, deque[OptLot]],
    exec_attribution: dict[str, ExecutionAttribution],
    lot_seq: int,
) -> tuple[list[_CloseSlice], list[OptLot], list[AggregatedLeg], int]:
    close_slices: list[_CloseSlice] = []
    new_open_lots: list[OptLot] = []
    new_open_legs_raw: list[AggregatedLeg] = []

    for ex in ep:
        if ex.expiry is None or ex.strike is None or ex.right is None:
            raise ValueError(f"Option execution {ex.exec_id} missing expiry/strike/right")
        ckey: OptionContractKey = (ex.underlying, ex.expiry, ex.strike, ex.right)
        q = opt_queues[ckey]
        is_lifecycle_close = ex.event_code in ("EXPIRED", "ASSIGNED", "EXERCISED")
        expected_lot_dir: Literal["LONG", "SHORT"] = "SHORT" if ex.side == "BOT" else "LONG"

        close_qty_target = 0.0
        open_qty_target = 0.0
        if is_lifecycle_close or ex.open_close == "C":
            close_qty_target = ex.quantity
        elif ex.open_close == "O":
            open_qty_target = ex.quantity
        else:
            # open_close is None (e.g. GATEWAY_LIVE): match opposite open lots first.
            avail_opp = sum(
                lot.remaining_qty
                for lot in q
                if lot.direction == expected_lot_dir and lot.remaining_qty > _EPS
            )
            close_qty_target = min(ex.quantity, avail_opp)
            open_qty_target = max(0.0, ex.quantity - close_qty_target)

        ex_realized = 0.0
        ex_campaign_id: str | None = None

        if close_qty_target > _EPS:
            rem_close = close_qty_target
            # Prefer opposite direction lots; fallback for lifecycle closes if same side.
            for target_dir in (
                (expected_lot_dir,)
                if not is_lifecycle_close
                else (expected_lot_dir, "LONG" if expected_lot_dir == "SHORT" else "SHORT")
            ):
                if rem_close <= _EPS:
                    break
                kept: deque[OptLot] = deque()
                while q:
                    lot = q.popleft()
                    if lot.direction != target_dir or rem_close <= _EPS:
                        kept.append(lot)
                        continue
                    matched = min(rem_close, lot.remaining_qty)
                    lot_ratio = matched / lot.initial_qty if lot.initial_qty > _EPS else 0.0
                    ex_ratio = matched / ex.quantity if ex.quantity > _EPS else 0.0
                    open_cash = lot.open_cashflow_total * lot_ratio
                    close_cash = ex.proceeds_ex_fee * ex_ratio
                    pnl = open_cash + close_cash
                    open_fee = lot.open_fee_total * lot_ratio
                    close_fee = ex.commission_base * ex_ratio

                    lot.remaining_qty -= matched
                    lot.open_fee_remaining = max(0.0, lot.open_fee_remaining - open_fee)
                    rem_close -= matched
                    ex_realized += pnl
                    ex_campaign_id = lot.campaign_id

                    close_slices.append(
                        _CloseSlice(
                            campaign_id=lot.campaign_id,
                            leg=AggregatedLeg(
                                underlying=ex.underlying,
                                expiry=ex.expiry,
                                strike=ex.strike,
                                right=ex.right,
                                side=ex.side,
                                quantity=matched,
                                price=ex.price,
                                cashflow_ex_fee=close_cash,
                                fees=close_fee,
                                multiplier=ex.multiplier,
                                conid=ex.conid or lot.conid,
                                symbol=ex.symbol,
                            ),
                            realized_pnl_ex_fee=pnl,
                            event_code=ex.event_code,
                            exec_id=ex.exec_id,
                        )
                    )
                    if lot.remaining_qty > _EPS:
                        kept.append(lot)
                opt_queues[ckey] = kept
                q = opt_queues[ckey]

            # Unmatched close (opened prior to history window) — do not open phantom short/long!
            if rem_close > _EPS:
                ex_ratio = rem_close / ex.quantity if ex.quantity > _EPS else 0.0
                unmatched_pnl = (
                    ex.realized_pnl_ib * ex_ratio if ex.realized_pnl_ib is not None else 0.0
                )
                ex_realized += unmatched_pnl
                close_slices.append(
                    _CloseSlice(
                        campaign_id=None,
                        leg=AggregatedLeg(
                            underlying=ex.underlying,
                            expiry=ex.expiry,
                            strike=ex.strike,
                            right=ex.right,
                            side=ex.side,
                            quantity=rem_close,
                            price=ex.price,
                            cashflow_ex_fee=ex.proceeds_ex_fee * ex_ratio,
                            fees=ex.commission_base * ex_ratio,
                            multiplier=ex.multiplier,
                            conid=ex.conid,
                            symbol=ex.symbol,
                        ),
                        realized_pnl_ex_fee=unmatched_pnl,
                        event_code=ex.event_code,
                        exec_id=ex.exec_id,
                    )
                )

        if open_qty_target > _EPS:
            lot_seq += 1
            ex_ratio = open_qty_target / ex.quantity if ex.quantity > _EPS else 1.0
            open_cash = ex.proceeds_ex_fee * ex_ratio
            open_fee = ex.commission_base * ex_ratio
            new_lot = OptLot(
                lot_id=lot_seq,
                exec_id=ex.exec_id,
                underlying=ex.underlying,
                expiry=ex.expiry,
                strike=ex.strike,
                right=ex.right,
                multiplier=ex.multiplier,
                direction="LONG" if ex.side == "BOT" else "SHORT",
                initial_qty=open_qty_target,
                remaining_qty=open_qty_target,
                open_cashflow_total=open_cash,
                open_fee_total=open_fee,
                open_fee_remaining=open_fee,
                conid=ex.conid,
                symbol=ex.symbol,
                opened_at=ex.executed_at,
                opened_at_dt=ex.executed_at_dt,
            )
            q.append(new_lot)
            new_open_lots.append(new_lot)
            new_open_legs_raw.append(
                AggregatedLeg(
                    underlying=ex.underlying,
                    expiry=ex.expiry,
                    strike=ex.strike,
                    right=ex.right,
                    side=ex.side,
                    quantity=open_qty_target,
                    price=ex.price,
                    cashflow_ex_fee=open_cash,
                    fees=open_fee,
                    multiplier=ex.multiplier,
                    conid=ex.conid,
                    symbol=ex.symbol,
                )
            )

        exec_attribution[ex.exec_id] = ExecutionAttribution(
            realized_pnl_ex_fee=ex_realized,
            strategy_type="CUSTOM_COMBO",
            campaign_id=ex_campaign_id,
        )

    return close_slices, new_open_lots, new_open_legs_raw, lot_seq


def _try_apply_simultaneous_roll(
    *,
    ep: Sequence[NormalizedExecution],
    ep_max_dt: datetime,
    ep_ib_order_id: str | None,
    slices_by_camp: dict[str | None, list[_CloseSlice]],
    open_legs: list[AggregatedLeg],
    open_strategy: LedgerStrategyType | None,
    new_open_lots: Sequence[OptLot],
    campaigns_by_id: dict[str, CampaignRecord],
    lots_by_campaign: dict[str, list[OptLot]],
    exec_attribution: dict[str, ExecutionAttribution],
) -> bool:
    linked_campaigns = [cid for cid in slices_by_camp if cid is not None]
    if not (
        len(linked_campaigns) == 1
        and None not in slices_by_camp
        and open_legs
        and open_strategy is not None
    ):
        return False
    target_cid = linked_campaigns[0]
    camp = campaigns_by_id[target_cid]
    camp_slices = slices_by_camp[target_cid]
    closed_legs = aggregate_legs([s.leg for s in camp_slices])
    same_order = ep_ib_order_id is not None and all(e.ib_order_id == ep_ib_order_id for e in ep)
    if not _are_roll_compatible(
        camp.strategy_type,
        closed_legs,
        open_strategy,
        open_legs,
        same_order=same_order,
    ):
        return False
    for lot in new_open_lots:
        lot.campaign_id = camp.campaign_id
        lots_by_campaign[camp.campaign_id].append(lot)
    for ex in ep:
        exec_attribution[ex.exec_id].campaign_id = camp.campaign_id
        exec_attribution[ex.exec_id].strategy_type = camp.strategy_type

    roll_contracts = max(leg.quantity for leg in open_legs)
    step_cash = sum(s.leg.cashflow_ex_fee for s in camp_slices) + sum(
        leg.cashflow_ex_fee for leg in open_legs
    )
    step_realized = sum(s.realized_pnl_ex_fee for s in camp_slices)
    step_fees = sum(s.leg.fees for s in camp_slices) + sum(leg.fees for leg in open_legs)
    roll_label = compute_roll_label(closed_legs, open_legs)
    summary = format_step_summary(
        "ROLL",
        open_legs,
        cashflow_ex_fee=step_cash,
        contracts=roll_contracts,
        roll_old_legs=closed_legs,
        already_aggregated=True,
    )
    exp_val = max(leg.expiry for leg in open_legs)
    ts_iso = format_utc_iso(ep_max_dt)
    camp.steps.append(
        RollStep(
            step_index=len(camp.steps) + 1,
            executed_at=ts_iso,
            action="ROLL",
            roll_label=roll_label,
            summary=summary,
            expiry=exp_val,
            strike_summary=format_legs_strike_summary(open_legs, already_aggregated=True),
            contracts=roll_contracts,
            cashflow_ex_fee=step_cash,
            realized_pnl_ex_fee=step_realized,
            fees=step_fees,
            ib_order_id=ep_ib_order_id,
        )
    )
    camp.last_activity_at = ts_iso
    camp.last_activity_at_dt = ep_max_dt
    camp.active_legs = _legs_from_open_lots(lots_by_campaign[camp.campaign_id])
    camp.current_summary = format_legs_position_label(
        camp.active_legs or open_legs, already_aggregated=True
    )
    camp.contracts_total = max(
        camp.contracts_total,
        _campaign_open_contracts(lots_by_campaign[camp.campaign_id]),
    )
    camp.terminal_event = None
    camp.last_roll_candidate_close = None
    return True


def _process_campaign_close_slice(
    cid: str | None,
    camp_slices: Sequence[_CloseSlice],
    *,
    underlying: str,
    net_shares: float,
    ep_min_dt: datetime,
    ep_max_dt: datetime,
    ep_ib_order_id: str | None,
    stk_queues: dict[Literal["LONG", "SHORT"], deque[StkLot]],
    campaigns: list[CampaignRecord],
    campaigns_by_id: dict[str, CampaignRecord],
    lots_by_campaign: dict[str, list[OptLot]],
    exec_attribution: dict[str, ExecutionAttribution],
    camp_seq: int,
) -> int:
    closed_legs = aggregate_legs([s.leg for s in camp_slices])
    step_cash = sum(s.leg.cashflow_ex_fee for s in camp_slices)
    step_realized = sum(s.realized_pnl_ex_fee for s in camp_slices)
    step_fees = sum(s.leg.fees for s in camp_slices)
    closed_contracts = max(leg.quantity for leg in closed_legs)
    event_codes = {s.event_code for s in camp_slices}

    if cid is None:
        # Pre-window orphan close: create a standalone closed campaign record.
        camp_seq += 1
        orphan_cid = f"{underlying}-{camp_seq:04d}"
        implied_open_legs = _invert_legs_for_classification(closed_legs)
        orphan_strategy = classify_option_legs(implied_open_legs, available_stk_shares=net_shares)
        action: RollAction = (
            "ASSIGN"
            if "ASSIGNED" in event_codes
            else (
                "EXPIRE"
                if "EXPIRED" in event_codes
                else ("EXERCISE" if "EXERCISED" in event_codes else "CLOSE")
            )
        )
        ts_iso = format_utc_iso(ep_max_dt)
        pos_lbl = format_legs_position_label(closed_legs, already_aggregated=True)
        step = RollStep(
            step_index=1,
            executed_at=ts_iso,
            action=action,
            summary=format_step_summary(
                action,
                closed_legs,
                cashflow_ex_fee=step_cash,
                contracts=closed_contracts,
                already_aggregated=True,
            ),
            expiry=max(leg.expiry for leg in closed_legs),
            strike_summary=format_legs_strike_summary(closed_legs, already_aggregated=True),
            contracts=closed_contracts,
            cashflow_ex_fee=step_cash,
            realized_pnl_ex_fee=step_realized,
            fees=step_fees,
            ib_order_id=ep_ib_order_id,
        )
        orphan_camp = CampaignRecord(
            campaign_id=orphan_cid,
            underlying=underlying,
            strategy_type=orphan_strategy,
            opened_at=ts_iso,
            opened_at_dt=ep_min_dt,
            last_activity_at=ts_iso,
            last_activity_at_dt=ep_max_dt,
            initial_summary=pos_lbl,
            current_summary=pos_lbl,
            contracts_total=closed_contracts,
            steps=[step],
            active_legs=[],
            terminal_event=action,
        )
        for s in camp_slices:
            exec_attribution[s.exec_id].campaign_id = orphan_cid
            exec_attribution[s.exec_id].strategy_type = orphan_strategy
        _record_assign_events(
            orphan_camp,
            action=action,
            underlying=underlying,
            closed_legs=closed_legs,
            ep_max_dt=ep_max_dt,
            ep_ib_order_id=ep_ib_order_id,
            stk_queues=stk_queues,
        )
        campaigns.append(orphan_camp)
        campaigns_by_id[orphan_cid] = orphan_camp
        return camp_seq

    camp = campaigns_by_id[cid]
    open_after = _campaign_open_contracts(lots_by_campaign[cid])
    if "ASSIGNED" in event_codes:
        action = "ASSIGN"
    elif "EXPIRED" in event_codes:
        action = "EXPIRE"
    elif "EXERCISED" in event_codes:
        action = "EXERCISE"
    else:
        action = "TRIM" if open_after > _EPS else "CLOSE"

    ts_iso = format_utc_iso(ep_max_dt)
    camp.steps.append(
        RollStep(
            step_index=len(camp.steps) + 1,
            executed_at=ts_iso,
            action=action,
            summary=format_step_summary(
                action,
                closed_legs,
                cashflow_ex_fee=step_cash,
                contracts=closed_contracts,
                already_aggregated=True,
            ),
            expiry=max(leg.expiry for leg in closed_legs),
            strike_summary=format_legs_strike_summary(closed_legs, already_aggregated=True),
            contracts=closed_contracts,
            cashflow_ex_fee=step_cash,
            realized_pnl_ex_fee=step_realized,
            fees=step_fees,
            ib_order_id=ep_ib_order_id,
        )
    )
    camp.last_activity_at = ts_iso
    camp.last_activity_at_dt = ep_max_dt
    remaining_active = _legs_from_open_lots(lots_by_campaign[cid])
    camp.active_legs = remaining_active
    if remaining_active:
        camp.current_summary = format_legs_position_label(remaining_active, already_aggregated=True)
    else:
        camp.current_summary = format_legs_position_label(closed_legs, already_aggregated=True)

    _record_assign_events(
        camp,
        action=action,
        underlying=underlying,
        closed_legs=closed_legs,
        ep_max_dt=ep_max_dt,
        ep_ib_order_id=ep_ib_order_id,
        stk_queues=stk_queues,
    )

    if open_after <= _EPS:
        camp.terminal_event = action
    if action in ("CLOSE", "TRIM") and (open_after <= _EPS or len(camp.active_legs) <= 1):
        camp.last_roll_candidate_close = _PendingRollClose(
            closed_at_dt=ep_max_dt,
            closed_legs=closed_legs,
            contracts=closed_contracts,
            cashflow=step_cash,
        )
    else:
        camp.last_roll_candidate_close = None

    for s in camp_slices:
        exec_attribution[s.exec_id].campaign_id = cid
        exec_attribution[s.exec_id].strategy_type = camp.strategy_type
    return camp_seq


def _process_episode_opens(
    *,
    underlying: str,
    open_legs: list[AggregatedLeg],
    open_strategy: LedgerStrategyType,
    new_open_lots: Sequence[OptLot],
    ep_min_dt: datetime,
    ep_max_dt: datetime,
    ep_ib_order_id: str | None,
    roll_max_gap_hours: float,
    campaigns: list[CampaignRecord],
    campaigns_by_id: dict[str, CampaignRecord],
    lots_by_campaign: dict[str, list[OptLot]],
    exec_attribution: dict[str, ExecutionAttribution],
    camp_seq: int,
) -> int:
    open_contracts = max(leg.quantity for leg in open_legs)
    open_cash = sum(leg.cashflow_ex_fee for leg in open_legs)
    open_fees = sum(leg.fees for leg in open_legs)
    ts_iso = format_utc_iso(ep_max_dt)

    # 3a. Search for 1-day roll candidate.
    best_camp: CampaignRecord | None = None
    best_score: tuple[float, float] = (float("inf"), float("inf"))
    if roll_max_gap_hours > 0.0:
        max_gap_td = timedelta(hours=roll_max_gap_hours)
        for cand in campaigns:
            pending = cand.last_roll_candidate_close
            if pending is None:
                continue
            gap_td = ep_min_dt - pending.closed_at_dt
            if gap_td < timedelta(0) or gap_td > max_gap_td:
                continue
            if not _are_roll_compatible(
                cand.strategy_type,
                pending.closed_legs,
                open_strategy,
                open_legs,
                same_order=False,
            ):
                continue
            q1, q2 = pending.contracts, open_contracts
            if min(q1, q2) <= _EPS or max(q1, q2) > 4.0 * min(q1, q2) + _EPS:
                continue
            score = (abs(q1 - q2), gap_td.total_seconds())
            if score < best_score:
                best_score = score
                best_camp = cand

    if best_camp is not None and best_camp.last_roll_candidate_close is not None:
        pending = best_camp.last_roll_candidate_close
        for lot in new_open_lots:
            lot.campaign_id = best_camp.campaign_id
            lots_by_campaign[best_camp.campaign_id].append(lot)
            exec_attribution[lot.exec_id].campaign_id = best_camp.campaign_id
            exec_attribution[lot.exec_id].strategy_type = best_camp.strategy_type

        roll_label = compute_roll_label(pending.closed_legs, open_legs)
        summary = format_step_summary(
            "ROLL",
            open_legs,
            cashflow_ex_fee=pending.cashflow + open_cash,
            contracts=open_contracts,
            roll_old_legs=pending.closed_legs,
            already_aggregated=True,
        )
        best_camp.steps.append(
            RollStep(
                step_index=len(best_camp.steps) + 1,
                executed_at=ts_iso,
                action="ROLL",
                roll_label=roll_label,
                summary=summary,
                expiry=max(leg.expiry for leg in open_legs),
                strike_summary=format_legs_strike_summary(open_legs, already_aggregated=True),
                contracts=open_contracts,
                cashflow_ex_fee=open_cash,
                realized_pnl_ex_fee=0.0,
                fees=open_fees,
                ib_order_id=ep_ib_order_id,
            )
        )
        best_camp.last_activity_at = ts_iso
        best_camp.last_activity_at_dt = ep_max_dt
        best_camp.active_legs = _legs_from_open_lots(lots_by_campaign[best_camp.campaign_id])
        best_camp.current_summary = format_legs_position_label(
            best_camp.active_legs or open_legs,
            already_aggregated=True,
        )
        best_camp.contracts_total = max(
            best_camp.contracts_total,
            _campaign_open_contracts(lots_by_campaign[best_camp.campaign_id]),
        )
        best_camp.terminal_event = None
        best_camp.last_roll_candidate_close = None
        return camp_seq

    # 3b. Check scale-in ADD on an active campaign with identical leg keys & strategy.
    open_sig = {(leg.contract_key, leg.side) for leg in open_legs}
    add_camp: CampaignRecord | None = None
    for cand in reversed(campaigns):
        if _campaign_open_contracts(lots_by_campaign[cand.campaign_id]) <= _EPS:
            continue
        if cand.strategy_type != open_strategy:
            continue
        cand_sig = {(leg.contract_key, leg.side) for leg in cand.active_legs}
        if cand_sig == open_sig:
            add_camp = cand
            break

    if add_camp is not None:
        for lot in new_open_lots:
            lot.campaign_id = add_camp.campaign_id
            lots_by_campaign[add_camp.campaign_id].append(lot)
            exec_attribution[lot.exec_id].campaign_id = add_camp.campaign_id
            exec_attribution[lot.exec_id].strategy_type = add_camp.strategy_type

        add_camp.steps.append(
            RollStep(
                step_index=len(add_camp.steps) + 1,
                executed_at=ts_iso,
                action="ADD",
                summary=format_step_summary(
                    "ADD",
                    open_legs,
                    cashflow_ex_fee=open_cash,
                    contracts=open_contracts,
                    already_aggregated=True,
                ),
                expiry=max(leg.expiry for leg in open_legs),
                strike_summary=format_legs_strike_summary(open_legs, already_aggregated=True),
                contracts=open_contracts,
                cashflow_ex_fee=open_cash,
                realized_pnl_ex_fee=0.0,
                fees=open_fees,
                ib_order_id=ep_ib_order_id,
            )
        )
        add_camp.last_activity_at = ts_iso
        add_camp.last_activity_at_dt = ep_max_dt
        add_camp.active_legs = _legs_from_open_lots(lots_by_campaign[add_camp.campaign_id])
        add_camp.current_summary = format_legs_position_label(
            add_camp.active_legs, already_aggregated=True
        )
        add_camp.contracts_total += open_contracts
        add_camp.last_roll_candidate_close = None
        return camp_seq

    # 3c. New campaign OPEN.
    camp_seq += 1
    new_cid = f"{underlying}-{camp_seq:04d}"
    pos_lbl = format_legs_position_label(open_legs, already_aggregated=True)
    for lot in new_open_lots:
        lot.campaign_id = new_cid
        lots_by_campaign[new_cid].append(lot)
        exec_attribution[lot.exec_id].campaign_id = new_cid
        exec_attribution[lot.exec_id].strategy_type = open_strategy

    new_camp = CampaignRecord(
        campaign_id=new_cid,
        underlying=underlying,
        strategy_type=open_strategy,
        opened_at=ts_iso,
        opened_at_dt=ep_min_dt,
        last_activity_at=ts_iso,
        last_activity_at_dt=ep_max_dt,
        initial_summary=pos_lbl,
        current_summary=pos_lbl,
        contracts_total=open_contracts,
        active_legs=list(open_legs),
        steps=[
            RollStep(
                step_index=1,
                executed_at=ts_iso,
                action="OPEN",
                summary=format_step_summary(
                    "OPEN",
                    open_legs,
                    cashflow_ex_fee=open_cash,
                    contracts=open_contracts,
                    already_aggregated=True,
                ),
                expiry=max(leg.expiry for leg in open_legs),
                strike_summary=format_legs_strike_summary(open_legs, already_aggregated=True),
                contracts=open_contracts,
                cashflow_ex_fee=open_cash,
                realized_pnl_ex_fee=0.0,
                fees=open_fees,
                ib_order_id=ep_ib_order_id,
            )
        ],
    )
    campaigns.append(new_camp)
    campaigns_by_id[new_cid] = new_camp
    return camp_seq
