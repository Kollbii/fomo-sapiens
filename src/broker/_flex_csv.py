"""IBKR Flex CSV and multi-section Activity Statement CSV parsers."""

from __future__ import annotations

import csv
import io
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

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
    AccountSummarySnapshot,
    LedgerExecutionRow,
    LedgerPositionRow,
    LedgerSource,
    normalize_utc_timestamp,
    sanitize_signed_float,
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


def _read_csv_rows(csv_text: str | bytes) -> list[list[str]]:
    text = (
        csv_text.decode("utf-8-sig") if isinstance(csv_text, bytes) else csv_text.lstrip("\ufeff")
    )
    if not text.strip():
        return []
    if "\x00" in text:
        raise StorageSchemaError("Malformed ledger row/payload: unexpected NUL byte in CSV")
    return [row for row in csv.reader(io.StringIO(text)) if any(cell.strip() for cell in row)]


def parse_activity_csv(
    csv_text: str | bytes,
    *,
    default_source: LedgerSource = "FLEX_IMPORT",
) -> tuple[list[LedgerExecutionRow], list[LedgerPositionRow]]:
    """Parse either flat Flex CSV or multi-section IBKR Activity Statement CSV (`OPT`/`STK`)."""
    try:
        rows = _read_csv_rows(csv_text)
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


def _parse_activity_acct_info(
    row: Sequence[str],
    header: Sequence[str],
    *,
    currency: str,
    account_type: str | None,
) -> tuple[str, str | None]:
    mapped = _map_activity_row(header, row) if header else {}
    key = (row[2] if len(row) >= 3 else "").strip().lower()
    val = (row[3] if len(row) >= 4 else "").strip()
    if key == "base currency" and val and val.upper() not in {"BASE_SUMMARY", "BASE"}:
        currency = val.upper()
    elif key == "account type" and val:
        account_type = val
    else:
        bc = _extract_attr(mapped, "Base Currency")
        if bc and bc.upper() not in {"BASE_SUMMARY", "BASE"}:
            currency = bc.upper()
        at = _extract_attr(mapped, "Account Type")
        if at:
            account_type = at
    return currency, account_type


def _parse_activity_nav_row(
    row: Sequence[str],
    row_type: str,
    header: Sequence[str],
    nav_vals: dict[str, float | None],
) -> None:
    mapped = _map_activity_row(header, row) if header else {}
    header_lower = {c.lower() for c in header}
    if "total" in header_lower and not ({"asset class", "field name"} & header_lower):
        for key, aliases in (
            ("total", ("Total", "Current Total")),
            ("cash", ("Cash",)),
            ("stock", ("Stock", "Stocks")),
            ("options", ("Options", "Option")),
        ):
            parsed = sanitize_signed_float(_extract_attr(mapped, *aliases))
            if parsed is not None:
                nav_vals[key] = parsed
        return

    label = (row[2] if len(row) >= 3 else "").strip().lower()
    if not label and row_type == "Total":
        label = "total"
    raw_num = _extract_attr(mapped, "Current Total", "Total", "Field Value", "Value")
    if raw_num is None and len(row) >= 4:
        raw_num = row[3].strip()
    parsed_num = sanitize_signed_float(raw_num)
    if parsed_num is None:
        return
    label_map = {
        "total": "total",
        "cash": "cash",
        "stock": "stock",
        "stocks": "stock",
        "options": "options",
        "option": "options",
    }
    target = label_map.get(label)
    if target is not None:
        nav_vals[target] = parsed_num


def _parse_activity_cash_row(
    row: Sequence[str],
    header: Sequence[str],
    cash_state: dict[str, Any],
) -> None:
    mapped = _map_activity_row(header, row) if header else {}
    header_lower = {c.lower() for c in header}
    if "ending cash" in header_lower or "ending settled cash" in header_lower:
        ec = sanitize_signed_float(_extract_attr(mapped, "Ending Cash"))
        esc = sanitize_signed_float(_extract_attr(mapped, "Ending Settled Cash"))
        if ec is not None:
            cash_state["ending_cash"] = ec
        if esc is not None:
            cash_state["ending_settled_cash"] = esc
        return

    label = (row[2] if len(row) >= 3 else "").strip()
    label_lower = label.lower()
    if label_lower in {"base currency summary", "base summary"}:
        cash_state["in_base"] = True
        return
    if (
        len(label) == 3
        and label.isalpha()
        and label.isupper()
        and not any(c.strip() for c in row[3:])
    ):
        if cash_state["in_base"] is True:
            cash_state["in_base"] = False
        return
    if label_lower not in {"ending cash", "ending settled cash"}:
        return
    if cash_state["in_base"] is False:
        return

    raw_num = _extract_attr(mapped, "Total", "Field Value", "Value", "Amount")
    if raw_num is None and len(row) >= 4:
        raw_num = row[3].strip()
    parsed_num = sanitize_signed_float(raw_num)
    if parsed_num is None:
        return
    field = "ending_cash" if label_lower == "ending cash" else "ending_settled_cash"
    if cash_state[field] is None or cash_state["in_base"] is True:
        cash_state[field] = parsed_num


def parse_activity_csv_account_summary(
    raw_bytes: bytes | str,
) -> AccountSummarySnapshot | None:
    """Extract `Net Asset Value` and `Cash Report` standing from a multi-section Activity CSV."""
    try:
        rows = _read_csv_rows(raw_bytes)
        if not rows or not _is_activity_statement(rows):
            return None

        stmt_ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        currency = "USD"
        account_type: str | None = None
        headers: dict[str, list[str]] = {}
        nav_vals: dict[str, float | None] = {
            "total": None,
            "cash": None,
            "stock": None,
            "options": None,
        }
        cash_state: dict[str, Any] = {
            "in_base": None,
            "ending_cash": None,
            "ending_settled_cash": None,
        }

        for row in rows:
            if len(row) < 2:
                continue
            section, row_type = row[0].strip(), row[1].strip()
            if (
                section == "Statement"
                and row_type == "Data"
                and len(row) >= 4
                and row[2].strip().lower() == "period"
            ):
                parsed_end = _parse_period_end_date(row[3])
                if parsed_end is not None:
                    stmt_ts = parsed_end
            elif section in {"Account Information", "Net Asset Value", "Cash Report"}:
                if row_type == "Header":
                    headers[section] = [col.strip() for col in row[2:]]
                elif section == "Account Information" and row_type == "Data":
                    currency, account_type = _parse_activity_acct_info(
                        row,
                        headers.get(section, ()),
                        currency=currency,
                        account_type=account_type,
                    )
                elif section == "Net Asset Value" and row_type in {"Data", "Total"}:
                    _parse_activity_nav_row(row, row_type, headers.get(section, ()), nav_vals)
                elif section == "Cash Report" and row_type == "Data":
                    _parse_activity_cash_row(row, headers.get(section, ()), cash_state)

        nav_total = nav_vals["total"]
        nav_cash = nav_vals["cash"]
        nav_stock = nav_vals["stock"]
        nav_options = nav_vals["options"]
        ending_cash: float | None = cash_state["ending_cash"]
        ending_settled_cash: float | None = cash_state["ending_settled_cash"]

        if all(
            v is None
            for v in (nav_total, nav_cash, nav_stock, nav_options, ending_cash, ending_settled_cash)
        ):
            return None

        gross_pos = (
            abs(nav_stock or 0.0) + abs(nav_options or 0.0)
            if (nav_stock is not None or nav_options is not None)
            else None
        )
        total_cash = nav_cash if nav_cash is not None else ending_cash

        return AccountSummarySnapshot(
            source="ACTIVITY_CSV",
            currency=currency,
            account_type=account_type,
            account_count=1,
            net_liquidation=nav_total,
            total_cash_value=total_cash,
            settled_cash=ending_settled_cash,
            gross_position_value=gross_pos,
            updated_at=stmt_ts,
        )
    except (StorageSchemaError, UnicodeDecodeError):
        raise
    except (ValueError, csv.Error) as exc:
        raise StorageSchemaError(
            redact_flex_secrets(f"Malformed ledger row/payload: {exc}")
        ) from exc
