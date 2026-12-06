"""FIFO lot accounting, 1-day roll-chain stitching, and Covered Call share pairing."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Literal

from src.analytics.ledger.classifier import (
    AggregatedLeg,
    NormalizedExecution,
    OptionContractKey,
    aggregate_legs,
    classify_option_legs,
    cluster_option_episodes,
    compute_initial_stk_shares,
    format_legs_position_label,
    format_legs_strike_summary,
    format_step_summary,
    format_utc_iso,
    option_contract_key,
)
from src.analytics.ledger.models import CampaignStatus, LedgerStrategyType, RollAction, RollStep
from src.storage.ledger_schema import LedgerEventCode, LedgerSide

_EPS = 1e-6

_ROLL_COMPATIBLE_FAMILIES: dict[LedgerStrategyType, frozenset[LedgerStrategyType]] = {
    "COVERED_CALL": frozenset({"COVERED_CALL", "NAKED_CALL"}),
    "NAKED_CALL": frozenset({"COVERED_CALL", "NAKED_CALL"}),
    "CALENDAR_SPREAD": frozenset({"CALENDAR_SPREAD", "DIAGONAL_SPREAD"}),
    "DIAGONAL_SPREAD": frozenset({"CALENDAR_SPREAD", "DIAGONAL_SPREAD"}),
}


@dataclass(slots=True)
class OptLot:
    """Open FIFO option lot."""

    lot_id: int
    exec_id: str
    underlying: str
    expiry: str
    strike: float
    right: Literal["C", "P"]
    multiplier: int
    direction: Literal["LONG", "SHORT"]
    initial_qty: float
    remaining_qty: float
    open_cashflow_total: float
    open_fee_total: float
    open_fee_remaining: float
    conid: int | None
    symbol: str
    opened_at: str
    opened_at_dt: datetime
    campaign_id: str = ""

    @property
    def contract_key(self) -> OptionContractKey:
        """Return canonical contract tuple `(underlying, expiry, strike, right)`."""
        return option_contract_key(self)


@dataclass(slots=True)
class StkLot:
    """Open FIFO stock lot."""

    exec_id: str
    underlying: str
    direction: Literal["LONG", "SHORT"]
    initial_qty: float
    remaining_qty: float
    open_cashflow_total: float
    open_fee_total: float
    open_fee_remaining: float
    conid: int | None
    symbol: str
    executed_at: str
    executed_at_dt: datetime
    open_price: float = 0.0
    open_event_code: LedgerEventCode = "TRADE"
    open_ib_order_id: str | None = None
    assigned_campaign_id: str | None = None


@dataclass(slots=True)
class StkRealization:
    """Realized stock P&L slice from closing a FIFO `StkLot`."""

    close_exec_id: str
    open_exec_id: str
    underlying: str
    close_side: LedgerSide
    quantity: float
    close_price: float
    realized_pnl_ex_fee: float
    open_fee_slice: float
    close_fee_slice: float
    open_executed_at: str
    open_executed_at_dt: datetime
    close_executed_at: str
    close_executed_at_dt: datetime
    ib_order_id: str | None
    event_code: LedgerEventCode
    campaign_id: str | None = None
    open_price: float = 0.0
    open_event_code: LedgerEventCode = "TRADE"
    open_ib_order_id: str | None = None
    open_campaign_id: str | None = None


@dataclass(slots=True)
class _CloseSlice:
    campaign_id: str | None
    leg: AggregatedLeg
    realized_pnl_ex_fee: float
    event_code: LedgerEventCode
    exec_id: str


@dataclass(slots=True)
class _PendingRollClose:
    closed_at_dt: datetime
    closed_legs: list[AggregatedLeg]
    contracts: float
    cashflow: float


@dataclass(slots=True)
class AssignRecord:
    """Assignment or exercise event metadata used for stock-gain linkage."""

    underlying: str
    strike: float
    right: Literal["C", "P"]
    contracts: float
    executed_at_dt: datetime
    ib_order_id: str | None
    event_code: LedgerEventCode


@dataclass(slots=True)
class CampaignRecord:
    """Full chronological campaign state before window attribution."""

    campaign_id: str
    underlying: str
    strategy_type: LedgerStrategyType
    opened_at: str
    opened_at_dt: datetime
    last_activity_at: str
    last_activity_at_dt: datetime
    initial_summary: str
    current_summary: str
    contracts_total: float
    steps: list[RollStep] = field(default_factory=list)
    active_legs: list[AggregatedLeg] = field(default_factory=list)
    terminal_event: RollAction | None = None
    last_roll_candidate_close: _PendingRollClose | None = None
    assign_events: list[AssignRecord] = field(default_factory=list)


@dataclass(slots=True)
class ExecutionAttribution:
    """Per-execution FIFO realized P&L and campaign/strategy attribution."""

    realized_pnl_ex_fee: float = 0.0
    strategy_type: LedgerStrategyType = "STOCK_LOT"
    campaign_id: str | None = None


@dataclass(slots=True)
class UnderlyingLedgerResult:
    """Complete reconstructed ledger state for one underlying symbol."""

    campaigns: list[CampaignRecord]
    open_opt_lots: list[OptLot]
    open_stk_lots: list[StkLot]
    stk_realizations: list[StkRealization]
    exec_attribution: dict[str, ExecutionAttribution]


def compute_roll_label(
    closed_legs: Sequence[AggregatedLeg],
    opened_legs: Sequence[AggregatedLeg],
) -> str:
    """Compute descriptive roll label (`Roll Up & Out`, `Roll Down & Out`, etc.)."""
    if not closed_legs or not opened_legs:
        return "Roll"

    old_avg_strike = sum(leg.strike for leg in closed_legs) / len(closed_legs)
    new_avg_strike = sum(leg.strike for leg in opened_legs) / len(opened_legs)
    strike_diff = new_avg_strike - old_avg_strike

    old_exp = max(leg.expiry for leg in closed_legs)
    new_exp = max(leg.expiry for leg in opened_legs)

    strike_dir = "Up" if strike_diff > _EPS else ("Down" if strike_diff < -_EPS else "")
    exp_dir = "Out" if new_exp > old_exp else ("In" if new_exp < old_exp else "")

    if strike_dir and exp_dir:
        return f"Roll {strike_dir} & {exp_dir}"
    if strike_dir:
        return f"Roll {strike_dir}"
    if exp_dir:
        return f"Roll {exp_dir}"
    return "Roll"


def _is_direction_flip(
    closed_legs: Sequence[AggregatedLeg],
    opened_legs: Sequence[AggregatedLeg],
) -> bool:
    """Return True when the close and open hit the exact same contract in opposite sides."""
    if len(closed_legs) != 1 or len(opened_legs) != 1:
        return False
    c, o = closed_legs[0], opened_legs[0]
    return c.contract_key == o.contract_key and c.side == o.side


def _are_roll_compatible(
    campaign_strategy: LedgerStrategyType,
    closed_legs: Sequence[AggregatedLeg],
    opened_strategy: LedgerStrategyType,
    opened_legs: Sequence[AggregatedLeg],
    *,
    same_order: bool,
) -> bool:
    if _is_direction_flip(closed_legs, opened_legs):
        return False
    if same_order:
        return True
    allowed = _ROLL_COMPATIBLE_FAMILIES.get(campaign_strategy, frozenset({campaign_strategy}))
    if opened_strategy not in allowed:
        return False
    closed_rights = {leg.right for leg in closed_legs}
    opened_rights = {leg.right for leg in opened_legs}
    return closed_rights == opened_rights


def _campaign_open_contracts(lots: Sequence[OptLot]) -> float:
    if not lots:
        return 0.0
    by_leg: dict[tuple[OptionContractKey, str], float] = defaultdict(float)
    for lot in lots:
        if lot.remaining_qty > _EPS:
            by_leg[(lot.contract_key, lot.direction)] += lot.remaining_qty
    if not by_leg:
        return 0.0
    return max(by_leg.values())


def _legs_from_open_lots(lots: Sequence[OptLot]) -> list[AggregatedLeg]:
    raw = [
        AggregatedLeg(
            underlying=lot.underlying,
            expiry=lot.expiry,
            strike=lot.strike,
            right=lot.right,
            side="SLD" if lot.direction == "SHORT" else "BOT",
            quantity=lot.remaining_qty,
            price=(
                abs(lot.open_cashflow_total) / (lot.initial_qty * lot.multiplier)
                if lot.initial_qty > _EPS and lot.multiplier > 0
                else 0.0
            ),
            cashflow_ex_fee=lot.open_cashflow_total * (lot.remaining_qty / lot.initial_qty)
            if lot.initial_qty > _EPS
            else 0.0,
            fees=lot.open_fee_remaining,
            multiplier=lot.multiplier,
            conid=lot.conid,
            symbol=lot.symbol,
        )
        for lot in lots
        if lot.remaining_qty > _EPS
    ]
    return aggregate_legs(raw)


def _invert_legs_for_classification(legs: Sequence[AggregatedLeg]) -> list[AggregatedLeg]:
    """Invert closing leg sides and cashflows to implied opening direction for classification."""
    inverted: list[AggregatedLeg] = []
    for leg in legs:
        open_side: LedgerSide = "SLD" if leg.side == "BOT" else "BOT"
        inverted.append(replace(leg, side=open_side, cashflow_ex_fee=-leg.cashflow_ex_fee))
    return inverted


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
