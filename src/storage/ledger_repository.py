"""Atomic CSV & JSON repository for the Hybrid Options Trade Ledger (`data/ledger/`)."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import polars as pl
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.core.config import PROJECT_ROOT
from src.core.exceptions import StorageSchemaError
from src.core.time_utils import parse_utc_iso
from src.core.time_utils import utc_now_iso as _utc_now_iso
from src.storage._atomic import (
    StatSig,
    atomic_write_bytes,
    atomic_write_csv,
    path_stat_sig,
    read_validated_csv,
)
from src.storage.ledger_schema import (
    FLEX_SOURCES,
    LEDGER_EXECUTION_COLUMNS,
    LEDGER_EXECUTION_NON_NULLABLE,
    LEDGER_EXECUTION_POLARS_SCHEMA,
    LEDGER_POSITION_COLUMNS,
    LEDGER_POSITION_NON_NULLABLE,
    LEDGER_POSITION_POLARS_SCHEMA,
    AccountSummarySnapshot,
    LedgerExecutionRow,
    LedgerPositionRow,
    normalize_utc_timestamp,
)

logger = logging.getLogger(__name__)


def _parse_utc_iso(ts: str) -> datetime:
    text = ts.strip()
    if text.endswith("Z"):
        try:
            return parse_utc_iso(text)
        except ValueError:
            pass
    return parse_utc_iso(normalize_utc_timestamp(text))


def _exec_id_suffix_match(id_a: str, id_b: str) -> bool:
    a = id_a.strip()
    b = id_b.strip()
    if not a or not b or a.startswith("sha256:") or b.startswith("sha256:"):
        return False
    if a == b:
        return True
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    return len(shorter) >= 8 and (longer.endswith(f".{shorter}") or longer.endswith(shorter))


def _matches_lifecycle_gateway_to_flex(gw: LedgerExecutionRow, fx: LedgerExecutionRow) -> bool:
    """Match an overnight `GATEWAY_LIVE` lifecycle row against a settled `FLEX_*` lifecycle row."""
    if (
        gw.source != "GATEWAY_LIVE"
        or fx.source not in FLEX_SOURCES
        or fx.event_code not in _LIFECYCLE_EVENTS
    ):
        return False
    delta_hours = (
        _parse_utc_iso(gw.executed_at) - _parse_utc_iso(fx.executed_at)
    ).total_seconds() / 3600.0
    if fx.executed_at.endswith("T00:00:00Z"):
        if not (0.0 <= delta_hours <= 36.0):
            return False
    elif not (-6.0 <= delta_hours <= 20.0):
        return False

    if fx.asset_class == "OPT":
        return fx.price <= 1e-6 and gw.price <= 1e-6
    return fx.event_code in ("ASSIGNED", "EXERCISED") and (
        gw.event_code in ("ASSIGNED", "EXERCISED")
        or (gw.commission <= 1e-6 and gw.open_close is None)
    )


def _matches_secondary(gw: LedgerExecutionRow, fx: LedgerExecutionRow) -> bool:
    """Match a provisional `GATEWAY_LIVE` fill to an authoritative `FLEX_*` execution."""
    if (
        gw.underlying != fx.underlying
        or gw.asset_class != fx.asset_class
        or gw.expiry != fx.expiry
        or gw.right != fx.right
        or gw.side != fx.side
    ):
        return False
    if (gw.strike is None) != (fx.strike is None):
        return False
    if gw.strike is not None and fx.strike is not None and abs(gw.strike - fx.strike) > 1e-6:
        return False
    if abs(gw.quantity - fx.quantity) > 1e-6 or abs(gw.price - fx.price) > 1e-4:
        return False
    same_minute = gw.executed_at[:16] == fx.executed_at[:16]
    return (
        same_minute
        or _exec_id_suffix_match(gw.exec_id, fx.exec_id)
        or _matches_lifecycle_gateway_to_flex(gw, fx)
    )


_LIFECYCLE_EVENTS: frozenset[str] = frozenset({"EXPIRED", "ASSIGNED", "EXERCISED"})
LifecycleKey = tuple[str, str, str | None, float | None, str | None, str, float, str, str]
SecondaryBucketKey = tuple[str, str, str | None, str | None, str]


def _lifecycle_key(row: LedgerExecutionRow) -> LifecycleKey:
    strike_norm = round(row.strike, 6) if row.strike is not None else None
    return (
        row.underlying,
        row.asset_class,
        row.expiry,
        strike_norm,
        row.right,
        row.side,
        round(row.quantity, 4),
        row.executed_at[:10],
        row.event_code,
    )


def _secondary_bucket_key(row: LedgerExecutionRow) -> SecondaryBucketKey:
    """Exact-equality bucket key for secondary matching (never hashes floats)."""
    return (row.underlying, row.asset_class, row.expiry, row.right, row.side)


def _merge_execution_metadata(
    primary: LedgerExecutionRow, fallback: LedgerExecutionRow
) -> LedgerExecutionRow:
    """Keep authoritative `primary` fields while backfilling null metadata from `fallback`."""
    updates: dict[str, Any] = {}
    for field_name in (
        "ib_order_id",
        "conid",
        "underlying_conid",
        "realized_pnl_ib",
        "open_close",
    ):
        if getattr(primary, field_name) is None and getattr(fallback, field_name) is not None:
            updates[field_name] = getattr(fallback, field_name)
    return primary.model_copy(update=updates) if updates else primary


class _ExecutionIndex:
    """Insertion-ordered bucket indices alongside `by_id` to avoid O(N*M) upsert scans."""

    def __init__(self, initial_rows: Iterable[LedgerExecutionRow] = ()) -> None:
        self.by_id: dict[str, LedgerExecutionRow] = {}
        self.lifecycle_syn_idx: dict[LifecycleKey, list[str]] = {}
        self.lifecycle_real_idx: dict[LifecycleKey, list[str]] = {}
        self.secondary_gw_idx: dict[SecondaryBucketKey, list[str]] = {}
        self.secondary_fx_idx: dict[SecondaryBucketKey, list[str]] = {}
        for row in initial_rows:
            self.put(row)

    def _index_row(self, row: LedgerExecutionRow) -> None:
        eid = row.exec_id
        if row.event_code in _LIFECYCLE_EVENTS:
            lk = _lifecycle_key(row)
            target = (
                self.lifecycle_syn_idx if eid.startswith("sha256:") else self.lifecycle_real_idx
            )
            target.setdefault(lk, []).append(eid)
        if row.source == "GATEWAY_LIVE":
            self.secondary_gw_idx.setdefault(_secondary_bucket_key(row), []).append(eid)
        elif row.source in FLEX_SOURCES:
            self.secondary_fx_idx.setdefault(_secondary_bucket_key(row), []).append(eid)

    def _remove_from_bucket(
        self,
        index: dict[Any, list[str]],
        key: Any,
        exec_id: str,
    ) -> None:
        bucket = index.get(key)
        if bucket is None:
            return
        try:
            bucket.remove(exec_id)
        except ValueError:
            return
        if not bucket:
            del index[key]

    def _unindex_row(self, row: LedgerExecutionRow) -> None:
        eid = row.exec_id
        if row.event_code in _LIFECYCLE_EVENTS:
            target = (
                self.lifecycle_syn_idx if eid.startswith("sha256:") else self.lifecycle_real_idx
            )
            self._remove_from_bucket(target, _lifecycle_key(row), eid)
        if row.source == "GATEWAY_LIVE":
            self._remove_from_bucket(self.secondary_gw_idx, _secondary_bucket_key(row), eid)
        elif row.source in FLEX_SOURCES:
            self._remove_from_bucket(self.secondary_fx_idx, _secondary_bucket_key(row), eid)

    def put(self, row: LedgerExecutionRow) -> None:
        eid = row.exec_id
        existing = self.by_id.get(eid)
        if existing is None:
            self.by_id[eid] = row
            self._index_row(row)
            return
        same_buckets = (
            existing.source == row.source
            and existing.event_code == row.event_code
            and _lifecycle_key(existing) == _lifecycle_key(row)
            and _secondary_bucket_key(existing) == _secondary_bucket_key(row)
        )
        if same_buckets:
            self.by_id[eid] = row
            return
        self._unindex_row(existing)
        self.by_id[eid] = row
        self._index_row(row)

    def remove(self, exec_id: str) -> LedgerExecutionRow | None:
        row = self.by_id.pop(exec_id, None)
        if row is not None:
            self._unindex_row(row)
        return row

    def find_lifecycle_syn(self, inc: LedgerExecutionRow) -> LedgerExecutionRow | None:
        inc_key = _lifecycle_key(inc)
        for eid in self.lifecycle_syn_idx.get(inc_key, ()):
            row = self.by_id.get(eid)
            if (
                row is not None
                and row.exec_id.startswith("sha256:")
                and row.event_code in _LIFECYCLE_EVENTS
                and _lifecycle_key(row) == inc_key
            ):
                return row
        return None

    def find_lifecycle_real(self, inc: LedgerExecutionRow) -> LedgerExecutionRow | None:
        inc_key = _lifecycle_key(inc)
        for eid in self.lifecycle_real_idx.get(inc_key, ()):
            row = self.by_id.get(eid)
            if (
                row is not None
                and not row.exec_id.startswith("sha256:")
                and row.event_code in _LIFECYCLE_EVENTS
                and _lifecycle_key(row) == inc_key
            ):
                return row
        return None

    def find_gateway_match(self, inc: LedgerExecutionRow) -> LedgerExecutionRow | None:
        for eid in self.secondary_gw_idx.get(_secondary_bucket_key(inc), ()):
            row = self.by_id.get(eid)
            if row is not None and row.source == "GATEWAY_LIVE" and _matches_secondary(row, inc):
                return row
        return None

    def find_flex_match(
        self, inc: LedgerExecutionRow, used_fx_ids: set[str]
    ) -> LedgerExecutionRow | None:
        for eid in self.secondary_fx_idx.get(_secondary_bucket_key(inc), ()):
            row = self.by_id.get(eid)
            if (
                row is not None
                and row.source in FLEX_SOURCES
                and row.exec_id not in used_fx_ids
                and _matches_secondary(inc, row)
            ):
                return row
        return None


def _try_merge_lifecycle_syn(
    index: _ExecutionIndex,
    inc: LedgerExecutionRow,
    inserted_ids: set[str],
    updated_ids: set[str],
    used_fx_ids: set[str],
) -> bool:
    if not (
        inc.source in FLEX_SOURCES
        and inc.event_code in _LIFECYCLE_EVENTS
        and not inc.exec_id.startswith("sha256:")
    ):
        return False
    syn_match = index.find_lifecycle_syn(inc)
    if syn_match is None:
        return False
    if syn_match.source == "GATEWAY_LIVE":
        used_fx_ids.add(inc.exec_id)
    index.remove(syn_match.exec_id)
    cur = index.by_id.get(inc.exec_id)
    merged = _merge_execution_metadata(inc, cur) if cur is not None else inc
    merged = _merge_execution_metadata(merged, syn_match)
    index.put(merged)
    if syn_match.exec_id in inserted_ids:
        inserted_ids.remove(syn_match.exec_id)
        if cur is None:
            inserted_ids.add(inc.exec_id)
        elif inc.exec_id not in inserted_ids:
            updated_ids.add(inc.exec_id)
    elif cur is None or inc.exec_id not in inserted_ids:
        updated_ids.add(inc.exec_id)
    return True


def _try_merge_lifecycle_real(
    index: _ExecutionIndex,
    inc: LedgerExecutionRow,
    inserted_ids: set[str],
    updated_ids: set[str],
    used_fx_ids: set[str],
) -> bool:
    if not (inc.exec_id.startswith("sha256:") and inc.event_code in _LIFECYCLE_EVENTS):
        return False
    real_match = index.find_lifecycle_real(inc)
    if real_match is None:
        return False
    if inc.source == "GATEWAY_LIVE" and real_match.source in FLEX_SOURCES:
        used_fx_ids.add(real_match.exec_id)
    if inc.exec_id in index.by_id:
        index.remove(inc.exec_id)
        inserted_ids.discard(inc.exec_id)
        if real_match.exec_id not in inserted_ids:
            updated_ids.add(real_match.exec_id)
    updated = _merge_execution_metadata(real_match, inc)
    if updated != real_match:
        index.put(updated)
        if real_match.exec_id not in inserted_ids:
            updated_ids.add(real_match.exec_id)
    return True


def _try_merge_exact_id(
    index: _ExecutionIndex,
    inc: LedgerExecutionRow,
    inserted_ids: set[str],
    updated_ids: set[str],
    used_fx_ids: set[str],
) -> bool:
    cur = index.by_id.get(inc.exec_id)
    if cur is None:
        return False
    if cur.source in FLEX_SOURCES and inc.source == "GATEWAY_LIVE":
        used_fx_ids.add(cur.exec_id)
        return True
    merged = _merge_execution_metadata(inc, cur)
    if merged != cur:
        index.put(merged)
        if inc.exec_id not in inserted_ids:
            updated_ids.add(inc.exec_id)
    return True


def _try_merge_secondary(
    index: _ExecutionIndex,
    inc: LedgerExecutionRow,
    inserted_ids: set[str],
    updated_ids: set[str],
    used_fx_ids: set[str],
) -> bool:
    if inc.source in FLEX_SOURCES:
        gw_match = index.find_gateway_match(inc)
        if gw_match is None:
            return False
        used_fx_ids.add(inc.exec_id)
        index.remove(gw_match.exec_id)
        merged = _merge_execution_metadata(inc, gw_match)
        index.put(merged)
        if gw_match.exec_id in inserted_ids:
            inserted_ids.remove(gw_match.exec_id)
            inserted_ids.add(inc.exec_id)
        else:
            updated_ids.add(inc.exec_id)
        return True

    fx_match = index.find_flex_match(inc, used_fx_ids)
    if fx_match is None:
        return False
    used_fx_ids.add(fx_match.exec_id)
    return True


def _reconcile_gateway_duplicates(
    by_id: dict[str, LedgerExecutionRow],
    inserted_ids: set[str],
    updated_ids: set[str],
    *,
    used_fx_ids: set[str] | None = None,
) -> int:
    """Upgrade/prune `GATEWAY_LIVE` rows already matched 1-to-1 by `FLEX_*` rows in `by_id`."""
    fx_rows = sorted(
        (r for r in by_id.values() if r.source in FLEX_SOURCES),
        key=lambda r: (r.executed_at, r.exec_id),
    )
    gw_rows = sorted(
        (r for r in by_id.values() if r.source == "GATEWAY_LIVE"),
        key=lambda r: (r.executed_at, r.exec_id),
    )
    if not fx_rows or not gw_rows:
        return 0

    fx_buckets: dict[SecondaryBucketKey, list[LedgerExecutionRow]] = {}
    for fx in fx_rows:
        fx_buckets.setdefault(_secondary_bucket_key(fx), []).append(fx)

    paired_fx: set[str] = set(used_fx_ids) if used_fx_ids is not None else set()
    removed = 0
    for gw in gw_rows:
        candidates = fx_buckets.get(_secondary_bucket_key(gw), ())
        match = next(
            (fx for fx in candidates if fx.exec_id not in paired_fx and _matches_secondary(gw, fx)),
            None,
        )
        if match is None:
            continue
        paired_fx.add(match.exec_id)
        del by_id[gw.exec_id]
        merged = _merge_execution_metadata(by_id[match.exec_id], gw)
        by_id[match.exec_id] = merged
        inserted_ids.discard(gw.exec_id)
        if match.exec_id not in inserted_ids:
            updated_ids.add(match.exec_id)
        removed += 1
    return removed


class LedgerSyncState(BaseModel):
    """Metadata persisted in `data/ledger/sync_state.json` (never stores credentials/accounts)."""

    model_config = ConfigDict(extra="forbid")

    last_sync_at: str | None = None
    last_sync_mode: str | None = None
    last_account_sync_at: str | None = None
    account_summary_source: str | None = None
    source_counts: dict[str, int] = Field(default_factory=dict)
    total_executions: int = 0
    open_positions_count: int = 0
    recommended_incremental_mode: Literal["full", "monthly"] = "full"


class LedgerRepository:
    """Thread-safe, atomic CSV + JSON storage for executions, positions, and account summary."""

    def __init__(self, ledger_dir: str | Path = "data/ledger", root: Path | None = None) -> None:
        base_root = Path(root) if root is not None else PROJECT_ROOT
        raw_dir = Path(ledger_dir)
        self.ledger_dir = raw_dir if raw_dir.is_absolute() else base_root / raw_dir
        self.imports_dir = self.ledger_dir / "imports"
        self.executions_path = self.ledger_dir / "executions.csv"
        self.positions_path = self.ledger_dir / "open_positions.csv"
        self.account_summary_path = self.ledger_dir / "account_summary.json"
        self.sync_state_path = self.ledger_dir / "sync_state.json"
        self._lock = threading.RLock()
        self._exec_cache_sig: StatSig | None = None
        self._exec_cache_df: pl.DataFrame | None = None
        self._pos_cache_sig: StatSig | None = None
        self._pos_cache_df: pl.DataFrame | None = None
        self._acct_cache_sig: StatSig | None = None
        self._acct_cache_data: AccountSummarySnapshot | None = None
        self._sync_cache_sig: (
            tuple[StatSig | None, StatSig | None, StatSig | None, StatSig | None] | None
        ) = None
        self._sync_cache_data: dict[str, Any] | None = None

    def ensure_layout(self) -> None:
        """Create `ledger_dir` and `ledger_dir/imports` idempotently."""
        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        self.imports_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ read
    def _read_typed_csv(
        self,
        path: Path,
        *,
        columns: tuple[str, ...],
        non_nullable: tuple[str, ...],
        schema: pl.Schema,
    ) -> pl.DataFrame:
        if not path.is_file():
            return pl.DataFrame(schema=schema)
        return read_validated_csv(
            path,
            columns=columns,
            schema=schema,
            non_nullable=non_nullable,
            allow_empty=True,
        )

    def load_executions(self) -> pl.DataFrame:
        """Load `executions.csv`, returning an empty schema-typed DataFrame if absent."""
        with self._lock:
            sig = path_stat_sig(self.executions_path)
            if sig is None:
                self._exec_cache_sig = None
                self._exec_cache_df = None
                return pl.DataFrame(schema=LEDGER_EXECUTION_POLARS_SCHEMA)
            if sig == self._exec_cache_sig and self._exec_cache_df is not None:
                return self._exec_cache_df.clone()
            try:
                df = self._read_typed_csv(
                    self.executions_path,
                    columns=LEDGER_EXECUTION_COLUMNS,
                    non_nullable=LEDGER_EXECUTION_NON_NULLABLE,
                    schema=LEDGER_EXECUTION_POLARS_SCHEMA,
                )
            except Exception:
                self._exec_cache_sig = None
                self._exec_cache_df = None
                raise
            self._exec_cache_sig = sig
            self._exec_cache_df = df
            return df.clone()

    def load_positions(self) -> pl.DataFrame:
        """Load `open_positions.csv`, returning an empty schema-typed DataFrame if absent."""
        with self._lock:
            sig = path_stat_sig(self.positions_path)
            if sig is None:
                self._pos_cache_sig = None
                self._pos_cache_df = None
                return pl.DataFrame(schema=LEDGER_POSITION_POLARS_SCHEMA)
            if sig == self._pos_cache_sig and self._pos_cache_df is not None:
                return self._pos_cache_df.clone()
            try:
                df = self._read_typed_csv(
                    self.positions_path,
                    columns=LEDGER_POSITION_COLUMNS,
                    non_nullable=LEDGER_POSITION_NON_NULLABLE,
                    schema=LEDGER_POSITION_POLARS_SCHEMA,
                )
            except Exception:
                self._pos_cache_sig = None
                self._pos_cache_df = None
                raise
            self._pos_cache_sig = sig
            self._pos_cache_df = df
            return df.clone()

    def has_existing_history(self) -> bool:
        """Return True if `executions.csv` already stores at least one execution row."""
        return self.load_executions().height > 0

    def cache_token(self) -> tuple[StatSig | None, StatSig | None]:
        """Return current stat signatures for `(executions.csv, open_positions.csv)`."""
        with self._lock:
            return (
                path_stat_sig(self.executions_path),
                path_stat_sig(self.positions_path),
            )

    def _write_executions_locked(self, rows: Iterable[LedgerExecutionRow]) -> None:
        ordered = sorted(rows, key=lambda r: (r.executed_at, r.exec_id))
        out_df = pl.DataFrame(
            [r.model_dump() for r in ordered],
            schema=LEDGER_EXECUTION_POLARS_SCHEMA,
        )
        atomic_write_csv(out_df, self.executions_path)
        sig = path_stat_sig(self.executions_path)
        self._exec_cache_sig = sig
        self._exec_cache_df = out_df if sig is not None else None
        self._sync_cache_sig = None
        self._sync_cache_data = None

    def reconcile_duplicates(self) -> int:
        """Prune existing `GATEWAY_LIVE` duplicates already covered by `FLEX_*` rows on disk."""
        with self._lock:
            existing_df = self.load_executions()
            if existing_df.is_empty():
                return 0
            by_id: dict[str, LedgerExecutionRow] = {}
            for rec in existing_df.to_dicts():
                model = LedgerExecutionRow.model_validate(rec)
                by_id[model.exec_id] = model
            removed = _reconcile_gateway_duplicates(by_id, set(), set())
            if removed <= 0:
                return 0
            self.ensure_layout()
            self._write_executions_locked(by_id.values())
            return removed

    # ------------------------------------------------------------------ write
    def upsert_executions(
        self, rows: Sequence[LedgerExecutionRow | Mapping[str, Any]]
    ) -> tuple[int, int]:
        """Validate, deduplicate, upgrade Gateway->Flex matches, sort, and write atomically."""
        if not rows:
            return (0, 0)
        try:
            incoming = [
                r if isinstance(r, LedgerExecutionRow) else LedgerExecutionRow.model_validate(r)
                for r in rows
            ]
        except ValidationError as exc:
            raise StorageSchemaError(f"Execution row validation failed: {exc}") from exc

        with self._lock:
            self.ensure_layout()
            existing_df = self.load_executions()
            index = _ExecutionIndex(
                LedgerExecutionRow.model_validate(rec) for rec in existing_df.to_dicts()
            )
            inserted_ids: set[str] = set()
            updated_ids: set[str] = set()
            used_fx_ids: set[str] = set()

            for inc in incoming:
                if (
                    _try_merge_lifecycle_syn(index, inc, inserted_ids, updated_ids, used_fx_ids)
                    or _try_merge_lifecycle_real(index, inc, inserted_ids, updated_ids, used_fx_ids)
                    or _try_merge_exact_id(index, inc, inserted_ids, updated_ids, used_fx_ids)
                    or _try_merge_secondary(index, inc, inserted_ids, updated_ids, used_fx_ids)
                ):
                    continue
                index.put(inc)
                inserted_ids.add(inc.exec_id)

            _reconcile_gateway_duplicates(
                index.by_id,
                inserted_ids,
                updated_ids,
                used_fx_ids=used_fx_ids,
            )
            self._write_executions_locked(index.by_id.values())
            return (len(inserted_ids), len(updated_ids))

    def replace_positions(self, rows: Sequence[LedgerPositionRow | Mapping[str, Any]]) -> int:
        """Atomically replace `open_positions.csv` with validated current open positions."""
        try:
            models = [
                r if isinstance(r, LedgerPositionRow) else LedgerPositionRow.model_validate(r)
                for r in rows
            ]
        except ValidationError as exc:
            raise StorageSchemaError(f"Position row validation failed: {exc}") from exc

        ordered = sorted(
            models,
            key=lambda r: (
                r.underlying,
                r.asset_class,
                r.expiry or "",
                r.strike or 0.0,
                r.right or "",
                r.symbol,
            ),
        )
        with self._lock:
            self.ensure_layout()
            df = (
                pl.DataFrame(
                    [m.model_dump() for m in ordered],
                    schema=LEDGER_POSITION_POLARS_SCHEMA,
                )
                if ordered
                else pl.DataFrame(schema=LEDGER_POSITION_POLARS_SCHEMA)
            )
            atomic_write_csv(df, self.positions_path)
            sig = path_stat_sig(self.positions_path)
            self._pos_cache_sig = sig
            self._pos_cache_df = df if sig is not None else None
            self._sync_cache_sig = None
            self._sync_cache_data = None
        return len(ordered)

    # ------------------------------------------------------------------ account summary
    def load_account_summary(self) -> AccountSummarySnapshot | None:
        """Load `account_summary.json`, returning `None` if absent or corrupt."""
        with self._lock:
            sig = path_stat_sig(self.account_summary_path)
            if sig is None:
                self._acct_cache_sig = None
                self._acct_cache_data = None
                return None
            if sig == self._acct_cache_sig and self._acct_cache_data is not None:
                return self._acct_cache_data.model_copy()
            try:
                raw = json.loads(self.account_summary_path.read_text(encoding="utf-8"))
                parsed = AccountSummarySnapshot.model_validate(raw)
            except (ValueError, ValidationError, OSError) as exc:
                logger.warning("ledger account_summary.json corrupt (%s); ignoring", exc)
                self._acct_cache_sig = None
                self._acct_cache_data = None
                return None
            self._acct_cache_sig = sig
            self._acct_cache_data = parsed
            return parsed.model_copy()

    def save_account_summary(self, snapshot: AccountSummarySnapshot) -> AccountSummarySnapshot:
        """Atomically persist `account_summary.json` (zero account IDs)."""
        validated = AccountSummarySnapshot.model_validate(snapshot)
        payload = validated.model_dump()
        with self._lock:
            self.ensure_layout()
            atomic_write_bytes(
                self.account_summary_path,
                json.dumps(payload, indent=2).encode("utf-8"),
            )
            sig = path_stat_sig(self.account_summary_path)
            self._acct_cache_sig = sig
            self._acct_cache_data = validated if sig is not None else None
            self._sync_cache_sig = None
            self._sync_cache_data = None
            return validated.model_copy()

    # ------------------------------------------------------------------ sync state
    def _compute_source_counts(self, exec_df: pl.DataFrame) -> dict[str, int]:
        if exec_df.height == 0:
            return {}
        grouped = exec_df.group_by("source").len().sort("source")
        return {str(row["source"]): int(row["len"]) for row in grouped.to_dicts()}

    def _read_sync_state_model_locked(self) -> LedgerSyncState | None:
        if not self.sync_state_path.is_file():
            return None
        try:
            raw = json.loads(self.sync_state_path.read_text(encoding="utf-8"))
            return LedgerSyncState.model_validate(raw)
        except (ValueError, ValidationError, OSError) as exc:
            logger.warning("ledger sync_state.json corrupt (%s); using computed state", exc)
            return None

    def _sync_state_stat_sig_locked(
        self,
    ) -> tuple[StatSig | None, StatSig | None, StatSig | None, StatSig | None]:
        return (
            path_stat_sig(self.executions_path),
            path_stat_sig(self.positions_path),
            path_stat_sig(self.sync_state_path),
            path_stat_sig(self.account_summary_path),
        )

    def load_sync_state(self) -> dict[str, Any]:
        """Load `sync_state.json` or return computed defaults when missing/corrupt."""
        with self._lock:
            combined_sig = self._sync_state_stat_sig_locked()
            if combined_sig == self._sync_cache_sig and self._sync_cache_data is not None:
                return {
                    **self._sync_cache_data,
                    "source_counts": dict(self._sync_cache_data.get("source_counts", {})),
                }
            exec_df = self.load_executions()
            pos_df = self.load_positions()
            acct = self.load_account_summary()
            source_counts = self._compute_source_counts(exec_df)
            recommended: Literal["full", "monthly"] = "monthly" if exec_df.height > 0 else "full"
            parsed = self._read_sync_state_model_locked()
            if parsed is not None:
                data = parsed.model_dump()
                data["source_counts"] = source_counts or parsed.source_counts
                data["total_executions"] = exec_df.height
                data["open_positions_count"] = pos_df.height
                data["recommended_incremental_mode"] = recommended
            else:
                data = LedgerSyncState(
                    source_counts=source_counts,
                    total_executions=exec_df.height,
                    open_positions_count=pos_df.height,
                    recommended_incremental_mode=recommended,
                ).model_dump()
            if acct is not None:
                if data.get("last_account_sync_at") is None:
                    data["last_account_sync_at"] = acct.updated_at
                if data.get("account_summary_source") is None:
                    data["account_summary_source"] = acct.source
            self._sync_cache_sig = self._sync_state_stat_sig_locked()
            self._sync_cache_data = {
                **data,
                "source_counts": dict(data.get("source_counts", {})),
            }
            return data

    def save_sync_state(
        self,
        *,
        last_sync_at: str | None = None,
        last_sync_mode: str | None = None,
        last_account_sync_at: str | None = None,
        account_summary_source: str | None = None,
    ) -> dict[str, Any]:
        """Persist `sync_state.json` atomically using current execution/position counts."""
        with self._lock:
            self.ensure_layout()
            exec_df = self.load_executions()
            pos_df = self.load_positions()
            source_counts = self._compute_source_counts(exec_df)
            recommended: Literal["full", "monthly"] = "monthly" if exec_df.height > 0 else "full"

            resolved_acct_sync_at = last_account_sync_at
            resolved_acct_source = account_summary_source
            if resolved_acct_sync_at is None or resolved_acct_source is None:
                acct = self.load_account_summary()
                prior = self._read_sync_state_model_locked()
                if resolved_acct_sync_at is None:
                    resolved_acct_sync_at = (
                        acct.updated_at
                        if acct is not None
                        else (prior.last_account_sync_at if prior is not None else None)
                    )
                if resolved_acct_source is None:
                    resolved_acct_source = (
                        acct.source
                        if acct is not None
                        else (prior.account_summary_source if prior is not None else None)
                    )

            state = LedgerSyncState(
                last_sync_at=last_sync_at or _utc_now_iso(),
                last_sync_mode=last_sync_mode,
                last_account_sync_at=resolved_acct_sync_at,
                account_summary_source=resolved_acct_source,
                source_counts=source_counts,
                total_executions=exec_df.height,
                open_positions_count=pos_df.height,
                recommended_incremental_mode=recommended,
            )
            payload = state.model_dump()
            atomic_write_bytes(
                self.sync_state_path,
                json.dumps(payload, indent=2).encode("utf-8"),
            )
            self._sync_cache_sig = self._sync_state_stat_sig_locked()
            self._sync_cache_data = {
                **payload,
                "source_counts": dict(payload["source_counts"]),
            }
            return payload
