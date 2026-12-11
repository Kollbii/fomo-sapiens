"""Shared dataclasses, roll compatibility rules, and lot/leg conversion helpers."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Literal

from src.analytics.ledger.classifier import (
    AggregatedLeg,
    OptionContractKey,
    aggregate_legs,
    option_contract_key,
)
from src.analytics.ledger.models import LedgerStrategyType, RollAction, RollStep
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
    open_event_code: LedgerEventCode | Literal["PRE_LEDGER"] = "TRADE"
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
