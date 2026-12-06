"""Trading-calendar entry cadence checks and TP/SL/DTE/expiry exit rule evaluation."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Final

from src.analytics.backtest.models import BacktestConfig, EvaluatedStepData, ExitReason
from src.storage.backtest_store import DailyChainBar

DENOM_EPS: Final = 1e-9


@dataclass
class CadenceState:
    """Mutable cadence cursor updated strictly on past/current bars."""

    triggered_weeks: set[tuple[int, int]] = field(default_factory=set)
    last_attempt_bar_idx: int | None = None


@dataclass(frozen=True)
class ExitDecision:
    """Result of evaluating exit criteria for one open trade on the current bar."""

    should_exit: bool
    reason: ExitReason | None = None
    unresolved: bool = False
    flags: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def should_attempt_entry(
    bar: DailyChainBar,
    bar_idx: int,
    config: BacktestConfig,
    open_count: int,
    state: CadenceState,
) -> bool:
    """Evaluate whether `entry_cadence` triggers an entry attempt on `bar`."""
    if open_count >= config.max_open_trades:
        return False

    if config.entry_cadence == "WHEN_FLAT":
        return open_count == 0

    if config.entry_cadence == "EVERY_N_DAYS":
        if state.last_attempt_bar_idx is None:
            return True
        return (bar_idx - state.last_attempt_bar_idx) >= config.entry_every_n_days

    bar_day = date.fromisoformat(bar.market_date)
    iso_year, iso_week, _ = bar_day.isocalendar()
    week_key = (iso_year, iso_week)
    if week_key in state.triggered_weeks:
        return False

    target = date.fromisocalendar(iso_year, iso_week, config.entry_weekday + 1)
    return bar_day >= target


def record_entry_attempt(bar: DailyChainBar, bar_idx: int, state: CadenceState) -> None:
    """Update cadence state once an entry attempt executes on `bar`."""
    bar_day = date.fromisoformat(bar.market_date)
    iso_year, iso_week, _ = bar_day.isocalendar()
    state.triggered_weeks.add((iso_year, iso_week))
    state.last_attempt_bar_idx = bar_idx


def resolve_tp_sl_thresholds(
    config: BacktestConfig,
    *,
    entry_basis_dollars: float,
    max_loss_dollars: float | None,
    max_loss_unbounded: bool,
) -> tuple[float | None, float | None, float | None, list[str], list[str]]:
    """Return `(denom, profit_target_dollars, stop_loss_dollars, skip_flags, skip_notes)`."""
    if config.tp_sl_basis == "CREDIT_DEBIT_PCT":
        if entry_basis_dollars <= DENOM_EPS:
            return (
                None,
                None,
                None,
                ["ZERO_ENTRY_BASIS"],
                ["TP/SL skipped: entry basis is zero under CREDIT_DEBIT_PCT."],
            )
        denom = entry_basis_dollars
    else:
        if max_loss_unbounded or max_loss_dollars is None or max_loss_dollars <= DENOM_EPS:
            return (
                None,
                None,
                None,
                ["MAX_RISK_UNBOUNDED_SKIP_TPSL"],
                ["TP/SL skipped: max loss is unbounded or zero under MAX_RISK_PCT."],
            )
        denom = max_loss_dollars

    tp_dollars = (
        round(denom * (config.profit_target_pct / 100.0), 2)
        if config.profit_target_pct is not None
        else None
    )
    sl_dollars = (
        -round(denom * (config.stop_loss_pct / 100.0), 2)
        if config.stop_loss_pct is not None
        else None
    )
    return denom, tp_dollars, sl_dollars, [], []


def evaluate_exit_rule(
    step: EvaluatedStepData,
    config: BacktestConfig,
    *,
    entry_cash_mid_dollars: float,
    entry_basis_dollars: float,
    max_loss_dollars: float | None,
    max_loss_unbounded: bool,
) -> ExitDecision:
    """Evaluate `EXPIRY_SETTLED`, `EXIT_DTE`, `PROFIT_TARGET`, and `STOP_LOSS` in priority order."""
    if step.any_leg_settled:
        if step.settlement_blocked or step.active_close_value_dollars is None:
            return ExitDecision(
                should_exit=True,
                reason="EXPIRY_SETTLED",
                unresolved=True,
                notes=[
                    "Trade kept UNRESOLVED at expiry due to missing non-CLOSE spot or leg price."
                ],
            )
        return ExitDecision(should_exit=True, reason="EXPIRY_SETTLED", unresolved=False)

    if step.active_close_value_dollars is None:
        flags = (
            ["EXIT_SKIPPED_MISSING_PRICE"]
            if (config.exit_dte is not None and step.dte_min_leg <= config.exit_dte)
            else []
        )
        return ExitDecision(should_exit=False, flags=flags)

    if config.exit_dte is not None and step.dte_min_leg <= config.exit_dte:
        return ExitDecision(should_exit=True, reason="EXIT_DTE")

    gross_pnl = entry_cash_mid_dollars + step.active_close_value_dollars
    denom, _tp_dollars, _sl_dollars, skip_flags, skip_notes = resolve_tp_sl_thresholds(
        config,
        entry_basis_dollars=entry_basis_dollars,
        max_loss_dollars=max_loss_dollars,
        max_loss_unbounded=max_loss_unbounded,
    )
    if denom is None:
        return ExitDecision(should_exit=False, flags=skip_flags, notes=skip_notes)

    if (
        config.profit_target_pct is not None
        and (gross_pnl / denom) * 100.0 >= config.profit_target_pct
    ):
        return ExitDecision(should_exit=True, reason="PROFIT_TARGET")
    if config.stop_loss_pct is not None and (-gross_pnl / denom) * 100.0 >= config.stop_loss_pct:
        return ExitDecision(should_exit=True, reason="STOP_LOSS")
    return ExitDecision(should_exit=False)
