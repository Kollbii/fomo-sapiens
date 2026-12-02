"""Cached option-chain analytics, DTE scoping, and Strategy Lab orchestration."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import polars as pl
from pydantic import ValidationError

from src.analytics.anomalies import scan_anomalies
from src.analytics.bsm_fallback import BSMFallbackEngine
from src.analytics.strategies import (
    PRESET_STRATEGIES,
    ChainVolContext,
    PresetStrategyKind,
    ScreenerRankBy,
    ScreenerSearchResult,
    StrategyCandidateFilters,
    StrategyEvaluationResponse,
    StrategyFilterError,
    search_best_strategy_candidate,
)
from src.analytics.strategies import evaluate_strategy as evaluate_strategy_engine
from src.analytics.strategies.chain import prepare_rows
from src.analytics.strategies.engine import PopGrid
from src.analytics.term_greeks import build_multi_dte_profiles
from src.analytics.walls import compute_walls
from src.broker.corridor import CorridorLegRef, CorridorSelection, select_wall_corridor
from src.core.config import Settings
from src.core.exceptions import InvalidRequestError, SnapshotNotFoundError
from src.core.security import TickerValidator
from src.services.corridor import CorridorQuoteCache, wall_anchors_from_report
from src.services.error_messages import GENERIC_ERROR_MESSAGE, describe_error
from src.services.schemas import (
    ChainAnalyticsResponse,
    ChainMetadataPayload,
    SnapshotsListResponse,
    StrategyEvaluateRequest,
    StrategySuggestRequest,
    StrategySuggestResponse,
)
from src.storage.csv_repository import CSVRepository
from src.storage.quality import measure_quote_quality
from src.storage.schema import PartialReason, SpotSource, infer_chain_step_and_range


@dataclass(frozen=True, slots=True)
class StrategyCandidateOutcome:
    """One preset's Strategy Lab Autobuild result: an `evaluation`, or the engine's `error`."""

    kind: PresetStrategyKind
    evaluation: StrategyEvaluationResponse | None = None
    error: ValueError | None = None

    def __post_init__(self) -> None:
        if (self.evaluation is None) == (self.error is None):
            raise ValueError("StrategyCandidateOutcome needs exactly one of evaluation / error")

    @property
    def skip_reason(self) -> str | None:
        """Builder code of a `StrategyFilterError` (e.g. `BELOW_MIN_ROR`), else `None`."""
        return self.error.skip_reason if isinstance(self.error, StrategyFilterError) else None

    @property
    def reason(self) -> str | None:
        """Client-safe single-line error text: the wording Strategy Lab's 422 shows for it."""
        if self.error is None:
            return None
        if isinstance(self.error, ValidationError):
            return GENERIC_ERROR_MESSAGE
        return describe_error(InvalidRequestError(str(self.error))).message


class ChainAnalyticsService:
    """Pure-cache snapshot loader, analytics assembler, and Strategy Lab orchestrator."""

    def __init__(
        self,
        *,
        settings: Settings,
        repo: CSVRepository,
        validator: TickerValidator,
        corridor_cache: CorridorQuoteCache,
        ticker_capabilities: dict[str, tuple[list[float], list[float], int]],
    ) -> None:
        self.settings = settings
        self.repo = repo
        self.validator = validator
        self.corridor_cache = corridor_cache
        self.ticker_capabilities = ticker_capabilities

    def list_snapshots(self, raw_ticker: str) -> SnapshotsListResponse:
        symbol = self.validator.validate_selection(raw_ticker)
        snaps = self.repo.list_snapshots(symbol)
        latest_id = self.repo.latest_cache_snapshot_id(symbol)
        if latest_id is None and snaps:
            latest_id = next((m for m in snaps if not m.is_partial), snaps[0]).snapshot_id
        return SnapshotsListResponse(
            ticker=symbol,
            latest_snapshot_id=latest_id,
            snapshots=snaps,
        )

    def enrich_if_needed(self, df: pl.DataFrame) -> pl.DataFrame:
        needs_bsm = (
            df.filter((pl.col("greeks_source") == "NONE") | pl.col("iv").is_null()).height > 0
        )
        if not needs_bsm:
            return df
        return BSMFallbackEngine.enrich_missing_greeks(
            df, risk_free_rate=self.settings.analytics.risk_free_rate
        )

    def build_analytics_payload(
        self,
        df: pl.DataFrame,
        *,
        source: Literal["CACHE", "LIVE_REFRESH"],
        notices: list[str] | None = None,
        range_pct: float | None = None,
        strike_step: float | None = None,
        requested_strike_step: float | None = None,
        exchange_validated_strike_count: int | None = None,
        exchange_native_verified: bool | None = None,
        available_strike_steps: list[float] | None = None,
        available_range_pcts: list[float] | None = None,
        spot_source: SpotSource | None = None,
        quoted_contract_count: int | None = None,
        quote_coverage: float | None = None,
        prior_close_only_count: int | None = None,
        partial: bool = False,
        partial_reason: PartialReason | None = None,
    ) -> ChainAnalyticsResponse:
        enriched = self.enrich_if_needed(df)
        first = enriched.row(0, named=True)
        source_counts = dict(Counter(str(s) for s in enriched["greeks_source"].to_list()))
        expirations = sorted(str(e) for e in enriched["expiry"].unique().to_list())
        dtes = sorted(int(d) for d in enriched["dte"].unique().to_list())

        inferred_step, inferred_range = infer_chain_step_and_range(enriched)
        resolved_range = range_pct if range_pct is not None else inferred_range
        resolved_step: float | None
        if inferred_step is not None and (
            strike_step is None or inferred_step > strike_step + 1e-6
        ):
            resolved_step = inferred_step
        else:
            resolved_step = strike_step if strike_step is not None else inferred_step
        resolved_requested_step = (
            requested_strike_step if requested_strike_step is not None else strike_step
        )

        underlying_sym = str(first["underlying"])
        caps = self.ticker_capabilities.get(underlying_sym)
        oc = self.settings.options_chain
        resolved_avail_steps = (
            list(available_strike_steps)
            if available_strike_steps is not None
            else (list(caps[0]) if caps else list(oc.allowed_strike_steps))
        )
        resolved_avail_ranges = (
            list(available_range_pcts)
            if available_range_pcts is not None
            else (list(caps[1]) if caps else list(oc.allowed_range_pcts))
        )
        resolved_validated_count = (
            exchange_validated_strike_count
            if exchange_validated_strike_count is not None
            else (caps[2] if caps else None)
        )
        resolved_verified = (
            exchange_native_verified if exchange_native_verified is not None else (caps is not None)
        )

        if (
            quoted_contract_count is None
            or quote_coverage is None
            or prior_close_only_count is None
        ):
            quality = measure_quote_quality(enriched)
            resolved_quoted = quality.quoted_contract_count
            resolved_coverage = quality.quote_coverage
            resolved_prior_close = quality.prior_close_only_count
        else:
            resolved_quoted = quoted_contract_count
            resolved_coverage = quote_coverage
            resolved_prior_close = prior_close_only_count

        meta = ChainMetadataPayload(
            snapshot_id=str(first["snapshot_id"]),
            snapshot_ts_utc=str(first["snapshot_ts_utc"]),
            market_date=str(first["market_date"]),
            underlying=underlying_sym,
            underlying_conid=int(first["underlying_conid"]),
            underlying_price=float(first["underlying_price"]),
            market_data_type=int(first["market_data_type"]),
            contract_count=enriched.height,
            expirations=expirations,
            dtes=dtes,
            range_pct=resolved_range,
            strike_step=resolved_step,
            requested_strike_step=resolved_requested_step,
            exchange_validated_strike_count=resolved_validated_count,
            exchange_native_verified=resolved_verified,
            available_strike_steps=resolved_avail_steps,
            available_range_pcts=resolved_avail_ranges,
            greeks_source_counts=source_counts,
            source=source,
            notices=list(notices or []),
            spot_source=spot_source,
            quoted_contract_count=resolved_quoted,
            quote_coverage=resolved_coverage,
            prior_close_only_count=resolved_prior_close,
        )

        walls = compute_walls(enriched, top_n=self.settings.analytics.top_walls_count)
        anomalies = scan_anomalies(
            enriched,
            zscore_threshold=self.settings.analytics.unusual_volume_zscore_threshold,
        )
        profiles = build_multi_dte_profiles(
            enriched,
            default_market_data_type=self.settings.ibkr.default_market_data_type,
        )
        contracts = enriched.sort(["dte", "strike", "right"]).to_dicts()

        return ChainAnalyticsResponse(
            meta=meta,
            walls=walls,
            anomalies=anomalies,
            profiles=profiles,
            contracts=contracts,
            partial=partial or partial_reason is not None,
            partial_reason=partial_reason,
        )

    def isolate_dashboard_dte(
        self,
        df: pl.DataFrame,
        *,
        dte_min: int | None = None,
        dte_max: int | None = None,
        preserve_expiry: str | None = None,
    ) -> tuple[pl.DataFrame, bool]:
        """Filter `df` to requested DTE bounds or isolate `>= oc.dte_min` on merged snapshots."""
        if dte_min is not None and dte_max is not None and dte_min > dte_max:
            raise InvalidRequestError("dte_min must be <= dte_max")
        if dte_min is not None or dte_max is not None:
            filtered = df
            if dte_min is not None:
                filtered = filtered.filter(pl.col("dte") >= dte_min)
            if dte_max is not None:
                filtered = filtered.filter(pl.col("dte") <= dte_max)
            return filtered, True

        oc = self.settings.options_chain
        if preserve_expiry is not None:
            target_rows = df.filter(pl.col("expiry") == preserve_expiry)
            if target_rows.height > 0 and target_rows.filter(pl.col("dte") < oc.dte_min).height > 0:
                return df, False

        has_short = df.filter(pl.col("dte") < oc.dte_min).height > 0
        if not has_short:
            return df, False
        primary = df.filter(pl.col("dte").is_between(oc.dte_min, oc.dte_max))
        if primary.height == 0:
            primary = df.filter(pl.col("dte") >= oc.dte_min)
        if primary.height > 0:
            return primary, True
        return df, False

    def load_chain_analytics(
        self,
        raw_ticker: str,
        snapshot_id: str | None = None,
        *,
        dte_min: int | None = None,
        dte_max: int | None = None,
    ) -> ChainAnalyticsResponse:
        symbol = self.validator.validate_selection(raw_ticker)
        if dte_min is not None and dte_max is not None and dte_min > dte_max:
            raise InvalidRequestError("dte_min must be <= dte_max")
        if snapshot_id is not None and snapshot_id.strip():
            df = self.repo.load_snapshot(symbol, snapshot_id.strip())
        else:
            df = self.repo.load_latest(symbol)
        loaded_snap_id = str(df["snapshot_id"][0])
        df, explicit_filter = self.isolate_dashboard_dte(df, dte_min=dte_min, dte_max=dte_max)
        if explicit_filter and df.height == 0:
            raise SnapshotNotFoundError(f"No contracts found in requested DTE range for {symbol}")
        snap_meta = self.repo.get_snapshot_meta(symbol, loaded_snap_id)
        has_meta_quality = (
            snap_meta is not None
            and df.height == snap_meta.contract_count
            and (
                (snap_meta.quoted_contract_count or 0) > 0
                or (snap_meta.prior_close_only_count or 0) > 0
                or snap_meta.contract_count == 0
            )
        )
        return self.build_analytics_payload(
            df,
            source="CACHE",
            range_pct=snap_meta.range_pct if snap_meta else None,
            strike_step=snap_meta.strike_step if snap_meta else None,
            requested_strike_step=snap_meta.requested_strike_step if snap_meta else None,
            exchange_validated_strike_count=(
                snap_meta.exchange_validated_strike_count if snap_meta else None
            ),
            exchange_native_verified=(snap_meta.exchange_native_verified if snap_meta else None),
            available_strike_steps=(snap_meta.available_strike_steps if snap_meta else None),
            available_range_pcts=(snap_meta.available_range_pcts if snap_meta else None),
            spot_source=snap_meta.spot_source if snap_meta else None,
            quoted_contract_count=(
                snap_meta.quoted_contract_count if snap_meta and has_meta_quality else None
            ),
            quote_coverage=(snap_meta.quote_coverage if snap_meta and has_meta_quality else None),
            prior_close_only_count=(
                snap_meta.prior_close_only_count if snap_meta and has_meta_quality else None
            ),
            partial=snap_meta is not None and snap_meta.is_partial,
            partial_reason=snap_meta.partial_reason if snap_meta else None,
        )

    def resolve_csv_path(self, raw_ticker: str, snapshot_id: str | None = None) -> Path:
        symbol = self.validator.validate_selection(raw_ticker)
        if snapshot_id is not None and snapshot_id.strip():
            path = self.repo.snapshot_path(symbol, snapshot_id.strip())
            if not path.is_file():
                raise SnapshotNotFoundError(f"Snapshot not found: {snapshot_id.strip()}")
            return path
        latest = self.repo.latest_path(symbol)
        if latest.is_file():
            return latest
        for meta in self.repo.list_snapshots(symbol):
            candidate = self.repo.snapshot_path(symbol, meta.snapshot_id)
            if candidate.is_file():
                return candidate
        raise SnapshotNotFoundError(f"No snapshots available for {symbol}")

    def load_enriched_chain(
        self,
        raw_ticker: str,
        snapshot_id: str | None = None,
        *,
        apply_corridor_overlay: bool = True,
    ) -> tuple[str, str, pl.DataFrame]:
        symbol = self.validator.validate_selection(raw_ticker)
        df = (
            self.repo.load_snapshot(symbol, snapshot_id.strip())
            if snapshot_id is not None and snapshot_id.strip()
            else self.repo.load_latest(symbol)
        )
        loaded_snap_id = str(df["snapshot_id"][0])
        enriched = self.enrich_if_needed(df)
        if apply_corridor_overlay:
            enriched = self.corridor_cache.overlay(enriched, symbol, loaded_snap_id)
        return symbol, loaded_snap_id, enriched

    def load_enriched_snapshot(self, raw_ticker: str, snapshot_id: str) -> pl.DataFrame:
        """Archived snapshot `snapshot_id`, BSM-enriched exactly as Strategy Lab loads it."""
        if not snapshot_id.strip():
            raise InvalidRequestError("snapshot_id is required to load an archived snapshot")
        _, _, enriched = self.load_enriched_chain(
            raw_ticker, snapshot_id, apply_corridor_overlay=False
        )
        return enriched

    def select_corridor(
        self,
        enriched: pl.DataFrame,
        *,
        target_expiry: str | None,
        window_strikes: int,
        max_contracts: int,
        priority_legs: Sequence[CorridorLegRef],
    ) -> CorridorSelection:
        wall_df, isolated = self.isolate_dashboard_dte(enriched, preserve_expiry=target_expiry)
        walls = compute_walls(wall_df, top_n=self.settings.analytics.top_walls_count)
        resolved_target = target_expiry
        if resolved_target is None and isolated and wall_df.height > 0:
            resolved_target = str(wall_df.sort(["dte", "expiry"])["expiry"][0])
        try:
            return select_wall_corridor(
                enriched,
                wall_anchors=wall_anchors_from_report(walls),
                target_expiry=resolved_target,
                window_strikes=window_strikes,
                max_contracts=max_contracts,
                priority_legs=priority_legs,
            )
        except ValueError as exc:
            raise InvalidRequestError(str(exc)) from exc

    @staticmethod
    def normalize_strategy_filters(
        min_net_credit_dollars: float | None,
        min_ror_pct: float | None,
    ) -> tuple[float | None, float | None]:
        def _clean(field_name: str, val: float | None, upper: float | None = None) -> float | None:
            if val is None:
                return None
            if not math.isfinite(val) or val < 0.0 or (upper is not None and val > upper):
                bound = f"[0, {upper:g}]" if upper is not None else ">= 0"
                raise InvalidRequestError(f"{field_name} must be finite and {bound} (got {val!r}).")
            return None if val == 0.0 else val

        return (
            _clean("min_net_credit_dollars", min_net_credit_dollars),
            _clean("min_ror_pct", min_ror_pct, upper=1000.0),
        )

    def build_strategy_candidates(
        self,
        symbol: str,
        enriched: pl.DataFrame,
        kinds: Sequence[PresetStrategyKind],
        *,
        target_expiry: str | None = None,
        dte_min: int | None = None,
        dte_max: int | None = None,
        days_forward: int = 0,
        iv_shift: float = 0.0,
        qty_multiplier: int = 1,
        stock_shares: int = 0,
        min_net_credit_dollars: float | None = None,
        min_ror_pct: float | None = None,
    ) -> list[StrategyCandidateOutcome]:
        """Strategy Lab Autobuild of `kinds` on one enriched chain (shared with the screener)."""
        min_credit, min_ror = self.normalize_strategy_filters(min_net_credit_dollars, min_ror_pct)
        scoped_df, explicit_filter = self.isolate_dashboard_dte(
            enriched,
            dte_min=dte_min,
            dte_max=dte_max,
            preserve_expiry=target_expiry,
        )
        if explicit_filter and scoped_df.height == 0:
            raise InvalidRequestError(f"No contracts found in requested DTE range for {symbol}")
        walls = compute_walls(scoped_df, top_n=self.settings.analytics.top_walls_count)
        outcomes: list[StrategyCandidateOutcome] = []
        for kind in kinds:
            try:
                evaluation = evaluate_strategy_engine(
                    scoped_df,
                    strategy_kind=kind,
                    target_expiry=target_expiry,
                    days_forward=days_forward,
                    iv_shift=iv_shift,
                    qty_multiplier=qty_multiplier,
                    risk_free_rate=self.settings.analytics.risk_free_rate,
                    walls_report=walls,
                    min_net_credit_dollars=min_credit,
                    min_ror_pct=min_ror,
                    stock_shares=(stock_shares if stock_shares > 0 else None),
                )
            except ValueError as exc:
                outcomes.append(StrategyCandidateOutcome(kind=kind, error=exc))
            else:
                outcomes.append(StrategyCandidateOutcome(kind=kind, evaluation=evaluation))
        return outcomes

    def search_screener_candidates(
        self,
        symbol: str,
        enriched: pl.DataFrame,
        kinds: Sequence[PresetStrategyKind],
        *,
        dte_min: int | None = None,
        dte_max: int | None = None,
        filters: StrategyCandidateFilters | None = None,
        rank_by: ScreenerRankBy = "desk_score",
    ) -> dict[PresetStrategyKind, ScreenerSearchResult]:
        """Search all expiries in the DTE window for each preset honoring `filters` & `rank_by`."""
        scoped_df, explicit_filter = self.isolate_dashboard_dte(
            enriched,
            dte_min=dte_min,
            dte_max=dte_max,
        )
        if explicit_filter and scoped_df.height == 0:
            raise InvalidRequestError(f"No contracts found in requested DTE range for {symbol}")
        walls = compute_walls(scoped_df, top_n=self.settings.analytics.top_walls_count)
        prepared = prepare_rows(scoped_df)
        eff_filters = filters or StrategyCandidateFilters()
        rf = self.settings.analytics.risk_free_rate
        horizon_cache: dict[str, tuple[float, PopGrid | None]] = {}
        vol_ctx_cache: dict[str, ChainVolContext] = {}
        row_iv_cache: dict[tuple[str, float, str], float | None] = {}
        return {
            kind: search_best_strategy_candidate(
                scoped_df,
                kind,
                filters=eff_filters,
                rank_by=rank_by,
                walls_report=walls,
                risk_free_rate=rf,
                prepared_chain=prepared,
                horizon_cache=horizon_cache,
                vol_ctx_cache=vol_ctx_cache,
                row_iv_cache=row_iv_cache,
            )
            for kind in kinds
        }

    def suggest_strategies(
        self,
        payload: StrategySuggestRequest,
        *,
        build_candidates: Callable[..., list[StrategyCandidateOutcome]] | None = None,
    ) -> StrategySuggestResponse:
        min_credit, min_ror = self.normalize_strategy_filters(
            payload.min_net_credit_dollars, payload.min_ror_pct
        )
        symbol, snap_id, enriched = self.load_enriched_chain(payload.ticker, payload.snapshot_id)
        kinds: tuple[PresetStrategyKind, ...] = (
            (payload.strategy_kind,) if payload.strategy_kind is not None else PRESET_STRATEGIES
        )
        builder = build_candidates or self.build_strategy_candidates
        extra_kwargs: dict[str, Any] = (
            {"stock_shares": payload.stock_shares} if payload.stock_shares > 0 else {}
        )
        outcomes = builder(
            symbol,
            enriched,
            kinds,
            target_expiry=payload.target_expiry,
            dte_min=payload.dte_min,
            dte_max=payload.dte_max,
            days_forward=payload.days_forward,
            iv_shift=payload.iv_shift,
            qty_multiplier=payload.qty_multiplier,
            min_net_credit_dollars=min_credit,
            min_ror_pct=min_ror,
            **extra_kwargs,
        )
        evaluations: list[StrategyEvaluationResponse] = []
        errors: list[str] = []
        for outcome in outcomes:
            if outcome.evaluation is not None:
                evaluations.append(outcome.evaluation)
                continue
            if payload.strategy_kind is not None:
                raise InvalidRequestError(str(outcome.error)) from outcome.error
            errors.append(f"{outcome.kind}: {outcome.error}")

        if not evaluations:
            detail = "; ".join(errors) or "Unable to construct any preset strategy from snapshot"
            raise InvalidRequestError(detail)

        return StrategySuggestResponse(
            ticker=symbol,
            snapshot_id=snap_id,
            evaluations=evaluations,
        )

    def evaluate_strategy(self, payload: StrategyEvaluateRequest) -> StrategyEvaluationResponse:
        min_credit, min_ror = self.normalize_strategy_filters(
            payload.min_net_credit_dollars, payload.min_ror_pct
        )
        symbol, _, enriched = self.load_enriched_chain(payload.ticker, payload.snapshot_id)
        if payload.dte_min is not None or payload.dte_max is not None:
            scoped_df, _ = self.isolate_dashboard_dte(
                enriched, dte_min=payload.dte_min, dte_max=payload.dte_max
            )
            if scoped_df.height == 0:
                raise InvalidRequestError(f"No contracts found in requested DTE range for {symbol}")
        elif payload.legs is None:
            scoped_df, _ = self.isolate_dashboard_dte(
                enriched, preserve_expiry=payload.target_expiry
            )
        else:
            scoped_df = enriched
        try:
            return evaluate_strategy_engine(
                scoped_df,
                strategy_kind=payload.strategy_kind,
                target_expiry=payload.target_expiry,
                legs=payload.legs,
                days_forward=payload.days_forward,
                iv_shift=payload.iv_shift,
                qty_multiplier=payload.qty_multiplier,
                risk_free_rate=self.settings.analytics.risk_free_rate,
                min_net_credit_dollars=min_credit,
                min_ror_pct=min_ror,
                stock_shares=(payload.stock_shares if payload.stock_shares > 0 else None),
            )
        except ValueError as exc:
            raise InvalidRequestError(str(exc)) from exc
