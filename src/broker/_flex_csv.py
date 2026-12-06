"""IBKR Flex CSV and multi-section Activity Statement CSV parsers."""

from __future__ import annotations

import csv
import io
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime

from src.broker._flex_xml import (
    _SUMMARY_DETAIL_LEVELS,
    _build_execution_from_mapping,
    _build_position_from_mapping,
    _extract_attr,
    _strip_account_attrs,
)
from src.core.exceptions import StorageSchemaError
from src.core.redaction import redact_flex_secrets
from src.storage.ledger_schema import (
    LedgerExecutionRow,
    LedgerPositionRow,
    LedgerSource,
    normalize_utc_timestamp,
)

_ACTIVITY_SECTIONS: frozenset[str] = frozenset(
    {
        "Statement",
        "Account Information",
        "Trades",
        "Open Positions",
        "Net Asset Value",
        "Cash Report",
    }
)


def _parse_period_end_date(period_text: str) -> str | None:
    """Extract end date from IBKR Activity `Statement,Data,Period` strings if recognizable."""
    parts = [p.strip() for p in period_text.split("-") if p.strip()]
    candidate = parts[-1] if parts else period_text.strip()
    try:
        return normalize_utc_timestamp(candidate)
    except ValueError:
        pass
    for fmt in ("%B %d, %Y", "%b %d, %Y"):
        try:
            dt = datetime.strptime(candidate, fmt).replace(tzinfo=UTC)
            return dt.strftime("%Y-%m-%dT00:00:00Z")
        except ValueError:
            continue
    return None


def _is_activity_statement(rows: Sequence[list[str]]) -> bool:
    for row in rows[:20]:
        if (
            len(row) >= 3
            and row[1].strip() in {"Header", "Data", "SubTotal", "Total"}
            and row[0].strip() in _ACTIVITY_SECTIONS
        ):
            return True
    return False


def _map_activity_row(header: Sequence[str], row: Sequence[str]) -> dict[str, str]:
    mapped = {
        col: (row[2 + idx].strip() if 2 + idx < len(row) else "") for idx, col in enumerate(header)
    }
    return _strip_account_attrs(mapped)


def _parse_activity_statement_rows(
    rows: Sequence[list[str]],
    *,
    default_source: LedgerSource,
) -> tuple[list[LedgerExecutionRow], list[LedgerPositionRow]]:
    now_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    stmt_ts = now_utc
    trades_header: list[str] = []
    positions_header: list[str] = []
    trade_dicts: list[dict[str, str]] = []
    position_dicts: list[dict[str, str]] = []

    for row in rows:
        if len(row) < 2:
            continue
        section = row[0].strip()
        row_type = row[1].strip()
        if (
            section == "Statement"
            and row_type == "Data"
            and len(row) >= 4
            and row[2].strip().lower() == "period"
        ):
            parsed_end = _parse_period_end_date(row[3])
            if parsed_end is not None:
                stmt_ts = parsed_end
        elif section == "Trades":
            if row_type == "Header":
                trades_header = [col.strip() for col in row[2:]]
            elif row_type == "Data" and trades_header:
                trade_dicts.append(_map_activity_row(trades_header, row))
        elif section == "Open Positions":
            if row_type == "Header":
                positions_header = [col.strip() for col in row[2:]]
            elif row_type == "Data" and positions_header:
                position_dicts.append(_map_activity_row(positions_header, row))

    has_order_rows = any(
        d.get("DataDiscriminator", "").strip().upper() == "ORDER" for d in trade_dicts
    )
    executions: list[LedgerExecutionRow] = []
    seen_synthetic: Counter[str] = Counter()
    for d in trade_dicts:
        disc = d.get("DataDiscriminator", "").strip().upper()
        if disc in {"SUBTOTAL", "TOTAL", "CLOSEDLOT", "LOT", "WASHSALE"}:
            continue
        if has_order_rows and disc not in {"ORDER", ""}:
            continue
        ex = _build_execution_from_mapping(
            d,
            default_source=default_source,
            fallback_ts=stmt_ts,
            seen_synthetic=seen_synthetic,
        )
        if ex is not None:
            executions.append(ex)

    positions: list[LedgerPositionRow] = []
    for d in position_dicts:
        disc = d.get("DataDiscriminator", "").strip().upper()
        if disc in {"LOT", "TAXLOT", "CLOSEDLOT", "SUBTOTAL", "TOTAL"}:
            continue
        pos = _build_position_from_mapping(
            d,
            default_source=default_source,
            fallback_ts=stmt_ts,
        )
        if pos is not None:
            positions.append(pos)

    return executions, positions


def _parse_multisection_flex_csv(
    rows: Sequence[list[str]],
    *,
    default_source: LedgerSource,
    now_utc: str,
) -> tuple[list[LedgerExecutionRow], list[LedgerPositionRow]]:
    executions: list[LedgerExecutionRow] = []
    positions: list[LedgerPositionRow] = []
    seen_synthetic: Counter[str] = Counter()
    current_headers: dict[str, list[str]] = {}

    for row in rows:
        tag = row[0].strip().upper()
        if tag in {"BOF", "BOA", "BOS", "EOS", "EOA", "EOF"} or len(row) < 3:
            continue
        section_code = row[1].strip().upper()
        if tag == "HEADER":
            current_headers[section_code] = [c.strip() for c in row[2:]]
        elif tag == "DATA" and section_code in current_headers:
            mapped = _map_activity_row(current_headers[section_code], row)
            if _extract_attr(mapped, "position") is not None and (
                _extract_attr(mapped, "buySell", "tradePrice") is None
            ):
                pos = _build_position_from_mapping(
                    mapped, default_source=default_source, fallback_ts=now_utc
                )
                if pos is not None:
                    positions.append(pos)
            else:
                ex = _build_execution_from_mapping(
                    mapped,
                    default_source=default_source,
                    fallback_ts=now_utc,
                    seen_synthetic=seen_synthetic,
                )
                if ex is not None:
                    executions.append(ex)
    return executions, positions


def _parse_flat_flex_csv_rows(
    rows: Sequence[list[str]],
    *,
    default_source: LedgerSource,
) -> tuple[list[LedgerExecutionRow], list[LedgerPositionRow]]:
    now_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    has_header_markers = any(
        len(r) >= 2 and r[0].strip().upper() in {"BOF", "HEADER", "DATA"} for r in rows[:10]
    )
    if has_header_markers:
        return _parse_multisection_flex_csv(rows, default_source=default_source, now_utc=now_utc)

    executions: list[LedgerExecutionRow] = []
    positions: list[LedgerPositionRow] = []
    seen_synthetic: Counter[str] = Counter()

    header = [c.strip() for c in rows[0]]
    header_lower = {c.lower() for c in header}
    is_position_table = "position" in header_lower and not (
        {"buy/sell", "buysell", "tradeprice", "t. price"} & header_lower
    )
    for row in rows[1:]:
        if not any(cell.strip() for cell in row):
            continue
        mapped = _strip_account_attrs(
            {col: (row[idx].strip() if idx < len(row) else "") for idx, col in enumerate(header)}
        )
        lod = (_extract_attr(mapped, "levelOfDetail") or "").upper()
        if lod in _SUMMARY_DETAIL_LEVELS and not (is_position_table and lod == "SUMMARY"):
            continue
        if is_position_table:
            pos = _build_position_from_mapping(
                mapped, default_source=default_source, fallback_ts=now_utc
            )
            if pos is not None:
                positions.append(pos)
        else:
            ex = _build_execution_from_mapping(
                mapped,
                default_source=default_source,
                fallback_ts=now_utc,
                seen_synthetic=seen_synthetic,
            )
            if ex is not None:
                executions.append(ex)

    return executions, positions


def parse_activity_csv(
    csv_text: str | bytes,
    *,
    default_source: LedgerSource = "FLEX_IMPORT",
) -> tuple[list[LedgerExecutionRow], list[LedgerPositionRow]]:
    """Parse either flat Flex CSV or multi-section IBKR Activity Statement CSV (`OPT`/`STK`)."""
    try:
        text = (
            csv_text.decode("utf-8-sig")
            if isinstance(csv_text, bytes)
            else csv_text.lstrip("\ufeff")
        )
        if not text.strip():
            return ([], [])
        if "\x00" in text:
            raise StorageSchemaError("Malformed ledger row/payload: unexpected NUL byte in CSV")

        rows = [row for row in csv.reader(io.StringIO(text)) if any(cell.strip() for cell in row)]
        if not rows:
            return ([], [])

        if _is_activity_statement(rows):
            return _parse_activity_statement_rows(rows, default_source=default_source)
        return _parse_flat_flex_csv_rows(rows, default_source=default_source)
    except (StorageSchemaError, UnicodeDecodeError):
        raise
    except (ValueError, csv.Error) as exc:
        raise StorageSchemaError(
            redact_flex_secrets(f"Malformed ledger row/payload: {exc}")
        ) from exc
