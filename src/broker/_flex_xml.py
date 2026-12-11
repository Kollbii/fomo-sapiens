"""IBKR Flex XML parser and shared symbol/attribute/row normalization helpers."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any, Literal

from src.broker._flex_client import _tag_text
from src.core.exceptions import FlexServiceError, StorageSchemaError
from src.core.redaction import redact_flex_secrets
from src.storage.ledger_schema import (
    AccountSummarySnapshot,
    AccountSummarySource,
    LedgerAssetClass,
    LedgerEventCode,
    LedgerExecutionRow,
    LedgerOpenClose,
    LedgerPositionRow,
    LedgerSide,
    LedgerSource,
    compute_signed_proceeds,
    normalize_expiry_yyyymmdd,
    normalize_right_optional,
    normalize_underlying,
    normalize_utc_timestamp,
    sanitize_optional_conid,
    sanitize_signed_float,
    synthesize_exec_id,
)

_MONTHS: dict[str, int] = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}

_OCC_RE = re.compile(r"^([A-Z0-9 .-]+?)\s+(\d{6})([CP])(\d{8})$")
_ACT_OPT_RE = re.compile(
    r"^([A-Z0-9 .-]+?)\s+(\d{1,2})([A-Z]{3})(\d{2,4})\s+(\d+(?:\.\d+)?)\s+([CP])$"
)
_ISO_OPT_RE = re.compile(
    r"^([A-Z0-9 .-]+?)\s+(\d{8}|\d{4}-\d{2}-\d{2})\s+(\d+(?:\.\d+)?)\s+([CP])$"
)
_FX_PAIR_RE = re.compile(r"^[A-Z]{3}\.[A-Z]{3}$", re.IGNORECASE)
_LIFECYCLE_EVENTS: frozenset[str] = frozenset({"EXPIRED", "ASSIGNED", "EXERCISED"})

_SUMMARY_DETAIL_LEVELS: frozenset[str] = frozenset(
    {
        "SYMBOL_SUMMARY",
        "ASSET_SUMMARY",
        "BASE_SUMMARY",
        "CLOSED_LOT",
        "LOT",
        "TAX_LOT",
        "SUMMARY",
        "SUBTOTAL",
        "TOTAL",
    }
)

_ACCOUNT_ATTR_KEYS: frozenset[str] = frozenset(
    {"accountid", "acctid", "acctcode", "account", "clientaccountid"}
)

TradeLifecycleSig = tuple[str, str, str, str, float, str, str]


def parse_option_symbol(symbol: str) -> tuple[str, str, float, Literal["C", "P"]] | None:
    """Parse OCC (`NVDA  261218C00140000`) or Activity (`NVDA 18DEC26 140 C`) option symbols."""
    text = symbol.strip().upper()
    if not text:
        return None

    m_occ = _OCC_RE.match(text)
    if m_occ:
        und_raw, yymmdd, right, strike_raw = m_occ.groups()
        expiry = f"20{yymmdd}"
        try:
            date(int(expiry[:4]), int(expiry[4:6]), int(expiry[6:8]))
        except ValueError:
            return None
        right_norm: Literal["C", "P"] = "C" if right == "C" else "P"
        return (normalize_underlying(und_raw), expiry, int(strike_raw) / 1000.0, right_norm)

    m_act = _ACT_OPT_RE.match(text)
    if m_act:
        und_raw, day_s, mon_s, yr_s, strike_s, right = m_act.groups()
        month = _MONTHS.get(mon_s)
        if month is None:
            return None
        year = int(yr_s) + 2000 if len(yr_s) == 2 else int(yr_s)
        try:
            expiry = date(year, month, int(day_s)).strftime("%Y%m%d")
        except ValueError:
            return None
        right_norm = "C" if right == "C" else "P"
        return (normalize_underlying(und_raw), expiry, float(strike_s), right_norm)

    m_iso = _ISO_OPT_RE.match(text)
    if m_iso:
        und_raw, exp_raw, strike_s, right = m_iso.groups()
        expiry_opt = normalize_expiry_yyyymmdd(exp_raw)
        if expiry_opt is None:
            return None
        right_norm = "C" if right == "C" else "P"
        return (normalize_underlying(und_raw), expiry_opt, float(strike_s), right_norm)

    return None


def _normalize_asset_class(raw: Any) -> LedgerAssetClass | None:
    text = str(raw or "").strip().upper()
    if not text:
        return None
    if text in {"OPT", "OPTION", "OPTIONS", "EQUITY AND INDEX OPTIONS"}:
        return "OPT"
    if text in {"STK", "STOCK", "STOCKS", "EQUITY", "EQUITIES"}:
        return "STK"
    return None


def _has_option_attrs(attrs: Mapping[str, str]) -> bool:
    if (
        _extract_attr(attrs, "putCall", "right", "expiry", "lastTradeDateOrContractMonth")
        is not None
    ):
        return True
    strike_val = sanitize_signed_float(_extract_attr(attrs, "strike"))
    return strike_val is not None and strike_val > 0.0


def _resolve_asset_class(attrs: Mapping[str, str], symbol: str) -> LedgerAssetClass | None:
    """Resolve explicit assetCategory, or infer OPT/STK while skipping FX pairs and AFX rows."""
    raw_asset = _extract_attr(attrs, "assetCategory", "assetClass", "Asset Category")
    if raw_asset is not None:
        return _normalize_asset_class(raw_asset)

    if _has_option_attrs(attrs) or parse_option_symbol(symbol) is not None:
        return "OPT"

    upper_sym = symbol.strip().upper()
    underlying_raw = _extract_attr(attrs, "underlyingSymbol")
    und_upper = (underlying_raw or "").strip().upper()

    if _FX_PAIR_RE.match(upper_sym):
        base_ccy, quote_ccy = upper_sym.split(".", 1)
        row_ccy = (_extract_attr(attrs, "currency", "currencyPrimary") or "").strip().upper()
        if und_upper in {"", "FX", base_ccy, quote_ccy} or (row_ccy and und_upper == row_ccy):
            return None

    raw_codes = _extract_attr(attrs, "code", "Code", "notes", "Notes", "Notes/Codes")
    if raw_codes:
        tokens = {tok.strip() for tok in re.split(r"[;,/\s]+", raw_codes.upper()) if tok.strip()}
        if "AFX" in tokens and und_upper in {"", "FX"}:
            return None

    return "STK"


def _normalize_side(raw_side: Any, raw_qty: float | None) -> LedgerSide | None:
    text = str(raw_side or "").strip().upper()
    if text in {"BOT", "BUY", "B"} or text.startswith("BUY "):
        return "BOT"
    if text in {"SLD", "SELL", "S"} or text.startswith("SELL "):
        return "SLD"
    if raw_qty is not None and raw_qty != 0.0:
        return "BOT" if raw_qty > 0.0 else "SLD"
    return None


def _normalize_event_code(raw: Any) -> LedgerEventCode:
    text = str(raw or "").strip().upper()
    if not text or text == "TRADE":
        return "TRADE"
    if "EXPIR" in text or text == "EP":
        return "EXPIRED"
    if "ASSIGN" in text or text == "A":
        return "ASSIGNED"
    if "EXERCIS" in text or text == "EX":
        return "EXERCISED"
    return "TRADE"


def _parse_open_close_and_codes(
    raw_oc: Any, raw_codes: Any = None
) -> tuple[LedgerOpenClose | None, LedgerEventCode]:
    """Parse Flex `openCloseIndicator` and Activity `Code` (`O`, `C`, `Ep`, `A`, `Ex`)."""
    event_code: LedgerEventCode = "TRADE"
    open_close: LedgerOpenClose | None = None

    for source_val in (raw_oc, raw_codes):
        text = str(source_val or "").strip().upper()
        if not text:
            continue
        tokens = [tok.strip() for tok in re.split(r"[;,/\s]+", text) if tok.strip()]
        if "EP" in tokens or any("EXPIR" in t for t in tokens):
            event_code = "EXPIRED"
        elif "A" in tokens or any("ASSIGN" in t for t in tokens):
            event_code = "ASSIGNED"
        elif "EX" in tokens or any("EXERCIS" in t for t in tokens):
            event_code = "EXERCISED"

        has_open = "O" in tokens or "OPEN" in tokens
        has_close = "C" in tokens or "CLOSE" in tokens
        if has_open and not has_close:
            open_close = "O"
        elif has_close and not has_open:
            open_close = "C"

    if event_code in {"EXPIRED", "ASSIGNED", "EXERCISED"} and open_close is None:
        open_close = "C"
    return open_close, event_code


def _extract_attr(attrs: Mapping[str, str], *names: str) -> str | None:
    """Case-tolerant lookup of XML/CSV fields (ignoring account-ID keys)."""
    for name in names:
        if name in attrs:
            val = attrs[name].strip()
            if val:
                return val
    lower_map = {k.strip().lower(): v.strip() for k, v in attrs.items()}
    for name in names:
        val = lower_map.get(name.lower(), "")
        if val:
            return val
    return None


def _strip_account_attrs(attrs: Mapping[str, str]) -> dict[str, str]:
    """Return copy of attributes excluding any account identifier keys."""
    return {k: v for k, v in attrs.items() if k.strip().lower() not in _ACCOUNT_ATTR_KEYS}


def _trade_lifecycle_sig(row: LedgerExecutionRow) -> TradeLifecycleSig:
    return (
        row.underlying,
        row.asset_class,
        row.symbol,
        row.side,
        round(row.quantity, 4),
        row.executed_at[:10],
        row.event_code,
    )


def _resolve_contract_fields(
    attrs: Mapping[str, str],
) -> (
    tuple[str, str, LedgerAssetClass, str | None, float | None, Literal["C", "P"] | None, int]
    | None
):
    """Resolve `(symbol, underlying, asset_class, expiry, strike, right, multiplier)`."""
    symbol = _extract_attr(attrs, "symbol", "localSymbol") or ""
    if not symbol or symbol.upper().startswith(("TOTAL", "SUBTOTAL")):
        return None

    asset_class = _resolve_asset_class(attrs, symbol)
    if asset_class is None:
        return None

    parsed_opt = parse_option_symbol(symbol) if asset_class == "OPT" else None
    underlying_raw = _extract_attr(attrs, "underlyingSymbol")
    if not underlying_raw:
        underlying_raw = parsed_opt[0] if parsed_opt is not None else symbol.split()[0]
    underlying = normalize_underlying(underlying_raw)

    expiry = normalize_expiry_yyyymmdd(
        _extract_attr(attrs, "expiry", "lastTradeDateOrContractMonth")
    )
    strike = sanitize_signed_float(_extract_attr(attrs, "strike"))
    right = normalize_right_optional(_extract_attr(attrs, "putCall", "right"))

    if asset_class == "OPT" and parsed_opt is not None:
        if expiry is None:
            expiry = parsed_opt[1]
        if strike is None or strike <= 0.0:
            strike = parsed_opt[2]
        if right is None:
            right = parsed_opt[3]
    elif asset_class == "STK":
        expiry = None
        strike = None
        right = None

    mult_val = sanitize_signed_float(_extract_attr(attrs, "multiplier", "mult"))
    default_mult = 1 if asset_class == "STK" else 100
    multiplier = int(mult_val) if mult_val and mult_val > 0 else default_mult
    return (symbol, underlying, asset_class, expiry, strike, right, multiplier)


def _resolve_or_synthesize_exec_id(
    attrs: Mapping[str, str],
    *,
    event_code: LedgerEventCode,
    executed_at: str,
    underlying: str,
    asset_class: LedgerAssetClass,
    symbol: str,
    expiry: str | None,
    strike: float | None,
    right: Literal["C", "P"] | None,
    side: LedgerSide,
    quantity: float,
    price: float,
    proceeds: float,
    ib_order_id: str | None,
    seen_synthetic: Counter[str],
) -> str:
    exec_id = _extract_attr(attrs, "ibExecID", "execID", "execId", "transactionID", "tradeID")
    if exec_id:
        return exec_id
    base_id = synthesize_exec_id(
        event_code=event_code,
        executed_at=executed_at,
        underlying=underlying,
        asset_class=asset_class,
        symbol=symbol,
        expiry=expiry,
        strike=strike,
        right=right,
        side=side,
        quantity=quantity,
        price=price,
        proceeds=proceeds,
        ib_order_id=ib_order_id,
    )
    occ = seen_synthetic[base_id]
    seen_synthetic[base_id] += 1
    if occ == 0:
        return base_id
    return synthesize_exec_id(
        event_code=event_code,
        executed_at=executed_at,
        underlying=underlying,
        asset_class=asset_class,
        symbol=symbol,
        expiry=expiry,
        strike=strike,
        right=right,
        side=side,
        quantity=quantity,
        price=price,
        proceeds=proceeds,
        ib_order_id=ib_order_id,
        hint=f"occ:{occ}",
    )


def _build_execution_from_mapping(
    attrs: Mapping[str, str],
    *,
    default_source: LedgerSource,
    forced_event: LedgerEventCode | None = None,
    fallback_ts: str | None = None,
    seen_synthetic: Counter[str],
) -> LedgerExecutionRow | None:
    contract_fields = _resolve_contract_fields(attrs)
    if contract_fields is None:
        return None
    symbol, underlying, asset_class, expiry, strike, right, multiplier = contract_fields

    raw_qty = sanitize_signed_float(_extract_attr(attrs, "quantity"))
    if raw_qty is None or raw_qty == 0.0:
        return None
    quantity = abs(raw_qty)

    side = _normalize_side(_extract_attr(attrs, "buySell", "side"), raw_qty)
    if side is None:
        return None

    raw_price = sanitize_signed_float(_extract_attr(attrs, "tradePrice", "T. Price", "price"))
    price = max(0.0, raw_price) if raw_price is not None else 0.0

    proceeds = sanitize_signed_float(_extract_attr(attrs, "proceeds"))
    if proceeds is None:
        proceeds = compute_signed_proceeds(side, quantity, price, multiplier)

    commission_raw = sanitize_signed_float(
        _extract_attr(attrs, "ibCommission", "commission", "commisions", "Comm/Fee")
    )
    commission = abs(commission_raw) if commission_raw is not None else 0.0

    realized = sanitize_signed_float(
        _extract_attr(attrs, "fifoPnlRealized", "realizedPnl", "realizedPNL", "Realized P/L")
    )
    open_close, code_event = _parse_open_close_and_codes(
        _extract_attr(attrs, "openCloseIndicator", "openClose", "Open/CloseIndicator"),
        _extract_attr(attrs, "code", "Code", "notes", "Notes", "Notes/Codes", "transactionType"),
    )
    raw_tx_type = _extract_attr(attrs, "transactionType")
    tx_event = _normalize_event_code(raw_tx_type) if raw_tx_type else "TRADE"
    event_code = forced_event or (tx_event if tx_event != "TRADE" else code_event)
    if event_code in _LIFECYCLE_EVENTS and open_close is None:
        open_close = "C"

    raw_ts = _extract_attr(attrs, "dateTime", "Date/Time", "tradeDate", "date", "reportDate")
    if raw_ts is None:
        raw_ts = fallback_ts
    if raw_ts is None:
        return None
    executed_at = normalize_utc_timestamp(raw_ts)

    ib_order_id = _extract_attr(attrs, "ibOrderID", "orderID", "orderId")
    conid = sanitize_optional_conid(_extract_attr(attrs, "conid", "conId"))
    underlying_conid = sanitize_optional_conid(
        _extract_attr(attrs, "underlyingConid", "underlyingConId")
    )
    currency = (_extract_attr(attrs, "currency", "currencyPrimary") or "USD").upper()
    fx_val = sanitize_signed_float(_extract_attr(attrs, "fxRateToBase"))
    fx_rate = fx_val if fx_val is not None and fx_val > 0.0 else 1.0

    exec_id = _resolve_or_synthesize_exec_id(
        attrs,
        event_code=event_code,
        executed_at=executed_at,
        underlying=underlying,
        asset_class=asset_class,
        symbol=symbol,
        expiry=expiry,
        strike=strike,
        right=right,
        side=side,
        quantity=quantity,
        price=price,
        proceeds=proceeds,
        ib_order_id=ib_order_id,
        seen_synthetic=seen_synthetic,
    )

    return LedgerExecutionRow(
        exec_id=exec_id,
        ib_order_id=ib_order_id,
        conid=conid,
        underlying_conid=underlying_conid,
        symbol=symbol,
        underlying=underlying,
        asset_class=asset_class,
        expiry=expiry,
        strike=strike,
        right=right,
        multiplier=multiplier,
        side=side,
        quantity=quantity,
        price=price,
        proceeds=proceeds,
        commission=commission,
        realized_pnl_ib=realized,
        open_close=open_close,
        event_code=event_code,
        currency=currency,
        fx_rate_to_base=fx_rate,
        executed_at=executed_at,
        source=default_source,
    )


def _build_position_from_mapping(
    attrs: Mapping[str, str],
    *,
    default_source: LedgerSource,
    fallback_ts: str,
) -> LedgerPositionRow | None:
    contract_fields = _resolve_contract_fields(attrs)
    if contract_fields is None:
        return None
    symbol, underlying, asset_class, expiry, strike, right, multiplier = contract_fields

    mark_price = sanitize_signed_float(_extract_attr(attrs, "markPrice", "Close Price"))
    market_value = sanitize_signed_float(
        _extract_attr(attrs, "positionValue", "marketValue", "Value")
    )

    pos_qty = sanitize_signed_float(_extract_attr(attrs, "position", "quantity"))
    if pos_qty is None:
        if (
            market_value is not None
            and mark_price is not None
            and mark_price > 0.0
            and multiplier > 0
        ):
            pos_qty = round(market_value / (mark_price * multiplier), 6)
        else:
            return None
    pos_side = (_extract_attr(attrs, "side") or "").upper()
    if pos_side == "SHORT" and pos_qty > 0.0:
        pos_qty = -pos_qty
    if abs(pos_qty) <= 1e-6:
        return None

    avg_cost = sanitize_signed_float(
        _extract_attr(attrs, "costBasisPrice", "Cost Price", "openPrice", "avgCost")
    )
    if avg_cost is None:
        basis_money = sanitize_signed_float(_extract_attr(attrs, "costBasisMoney", "Cost Basis"))
        avg_cost = abs(basis_money / (pos_qty * multiplier)) if basis_money is not None else 0.0

    unrealized = sanitize_signed_float(
        _extract_attr(attrs, "fifoPnlUnrealized", "unrealizedPnl", "Unrealized P/L")
    )
    raw_updated = _extract_attr(attrs, "reportDate", "dateTime", "toDate") or fallback_ts
    updated_at = normalize_utc_timestamp(raw_updated)

    return LedgerPositionRow(
        conid=sanitize_optional_conid(_extract_attr(attrs, "conid", "conId")),
        symbol=symbol,
        underlying=underlying,
        asset_class=asset_class,
        expiry=expiry,
        strike=strike,
        right=right,
        multiplier=multiplier,
        position=pos_qty,
        avg_cost=avg_cost,
        mark_price=mark_price,
        market_value=market_value,
        unrealized_pnl=unrealized,
        source=default_source,
        updated_at=updated_at,
    )


def _parse_xml_root(xml_bytes: bytes | str) -> ET.Element:
    raw = xml_bytes.encode("utf-8") if isinstance(xml_bytes, str) else xml_bytes
    stripped = raw.lstrip()
    if not stripped:
        raise StorageSchemaError("Empty Flex XML payload")
    lowered = stripped.lower()
    if b"<!doctype" in lowered or b"<!entity" in lowered:
        raise StorageSchemaError("Malformed Flex XML payload: DTD/ENTITY disallowed")
    try:
        root = ET.fromstring(stripped)  # noqa: S314 - DTD/ENTITY rejected above; defusedxml absent
    except ET.ParseError as exc:
        raise StorageSchemaError(redact_flex_secrets(f"Malformed Flex XML payload: {exc}")) from exc

    if root.tag == "FlexStatementResponse":
        status = _tag_text(root, "Status")
        code = _tag_text(root, "ErrorCode")
        msg = redact_flex_secrets(_tag_text(root, "ErrorMessage"))
        raise FlexServiceError(f"Flex statement response {status} (code {code}): {msg}")
    return root


def _collect_statement_trades(
    stmt: ET.Element,
    *,
    default_source: LedgerSource,
    stmt_date: str,
    seen_synthetic: Counter[str],
    executions: list[LedgerExecutionRow],
    trade_lifecycle_keys: set[TradeLifecycleSig],
) -> None:
    trade_elems = list(stmt.iter("Trade"))
    has_exec_detail = any(
        elem.attrib.get("levelOfDetail", "").strip().upper() == "EXECUTION" for elem in trade_elems
    )
    for elem in trade_elems:
        lod = elem.attrib.get("levelOfDetail", "").strip().upper()
        if lod in _SUMMARY_DETAIL_LEVELS or (has_exec_detail and lod == "ORDER"):
            continue
        row = _build_execution_from_mapping(
            _strip_account_attrs(elem.attrib),
            default_source=default_source,
            fallback_ts=stmt_date,
            seen_synthetic=seen_synthetic,
        )
        if row is not None:
            executions.append(row)
            if row.event_code in _LIFECYCLE_EVENTS:
                trade_lifecycle_keys.add(_trade_lifecycle_sig(row))


def _collect_statement_trade_confirms(
    stmt: ET.Element,
    *,
    default_source: LedgerSource,
    stmt_date: str,
    seen_synthetic: Counter[str],
    executions: list[LedgerExecutionRow],
    trade_lifecycle_keys: set[TradeLifecycleSig],
) -> None:
    for elem in stmt.iter("TradeConfirm"):
        lod = elem.attrib.get("levelOfDetail", "").strip().upper()
        if lod in _SUMMARY_DETAIL_LEVELS:
            continue
        row = _build_execution_from_mapping(
            _strip_account_attrs(elem.attrib),
            default_source=default_source,
            fallback_ts=stmt_date,
            seen_synthetic=seen_synthetic,
        )
        if row is not None:
            executions.append(row)
            if row.event_code in _LIFECYCLE_EVENTS:
                trade_lifecycle_keys.add(_trade_lifecycle_sig(row))


def _collect_statement_option_eae(
    stmt: ET.Element,
    *,
    default_source: LedgerSource,
    stmt_date: str,
    seen_synthetic: Counter[str],
    executions: list[LedgerExecutionRow],
    trade_lifecycle_keys: set[TradeLifecycleSig],
) -> None:
    for elem in stmt.iter("OptionEAE"):
        lod = elem.attrib.get("levelOfDetail", "").strip().upper()
        if lod in _SUMMARY_DETAIL_LEVELS:
            continue
        raw_tt = elem.attrib.get("transactionType", "")
        forced_event = _normalize_event_code(raw_tt)
        if forced_event == "TRADE" and raw_tt:
            continue
        if forced_event == "TRADE":
            forced_event = "EXPIRED"
        row = _build_execution_from_mapping(
            _strip_account_attrs(elem.attrib),
            default_source=default_source,
            forced_event=forced_event,
            fallback_ts=stmt_date,
            seen_synthetic=seen_synthetic,
        )
        if row is not None and _trade_lifecycle_sig(row) not in trade_lifecycle_keys:
            executions.append(row)


def _collect_statement_positions(
    stmt: ET.Element,
    *,
    default_source: LedgerSource,
    stmt_date: str,
    positions: list[LedgerPositionRow],
) -> None:
    for elem in stmt.iter("OpenPosition"):
        lod = elem.attrib.get("levelOfDetail", "").strip().upper()
        if lod in {"LOT", "TAX_LOT", "CLOSED_LOT", "SUBTOTAL", "TOTAL"}:
            continue
        pos = _build_position_from_mapping(
            _strip_account_attrs(elem.attrib),
            default_source=default_source,
            fallback_ts=stmt_date,
        )
        if pos is not None:
            positions.append(pos)


def parse_flex_xml(
    xml_bytes: bytes | str,
    *,
    default_source: LedgerSource = "FLEX_ACTIVITY_365",
) -> tuple[list[LedgerExecutionRow], list[LedgerPositionRow]]:
    """Parse IBKR Flex XML (`Trade`, `TradeConfirm`, `OptionEAE`, `OpenPosition`) for OPT/STK."""
    root = _parse_xml_root(xml_bytes)
    statements = root.findall(".//FlexStatement") or [root]

    executions: list[LedgerExecutionRow] = []
    positions: list[LedgerPositionRow] = []
    seen_synthetic: Counter[str] = Counter()
    now_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    try:
        for stmt in statements:
            stmt_date = stmt.attrib.get("toDate") or stmt.attrib.get("reportDate") or now_utc
            trade_lifecycle_keys: set[TradeLifecycleSig] = set()
            _collect_statement_trades(
                stmt,
                default_source=default_source,
                stmt_date=stmt_date,
                seen_synthetic=seen_synthetic,
                executions=executions,
                trade_lifecycle_keys=trade_lifecycle_keys,
            )
            _collect_statement_trade_confirms(
                stmt,
                default_source=default_source,
                stmt_date=stmt_date,
                seen_synthetic=seen_synthetic,
                executions=executions,
                trade_lifecycle_keys=trade_lifecycle_keys,
            )
            _collect_statement_option_eae(
                stmt,
                default_source=default_source,
                stmt_date=stmt_date,
                seen_synthetic=seen_synthetic,
                executions=executions,
                trade_lifecycle_keys=trade_lifecycle_keys,
            )
            _collect_statement_positions(
                stmt,
                default_source=default_source,
                stmt_date=stmt_date,
                positions=positions,
            )
    except (StorageSchemaError, FlexServiceError):
        raise
    except ValueError as exc:
        raise StorageSchemaError(
            redact_flex_secrets(f"Malformed ledger row/payload: {exc}")
        ) from exc

    return executions, positions


def _latest_elem_by_date(elems: list[ET.Element], *date_keys: str) -> dict[str, str] | None:
    if not elems:
        return None
    best_attrs: dict[str, str] | None = None
    best_key: tuple[str, int] = ("", -1)
    for idx, elem in enumerate(elems):
        attrs = _strip_account_attrs(elem.attrib)
        raw_date = _extract_attr(attrs, *date_keys)
        ts_key = normalize_utc_timestamp(raw_date) if raw_date else ""
        key = (ts_key, idx)
        if key > best_key:
            best_key = key
            best_attrs = attrs
    return best_attrs


def _extract_statement_account_summary(
    stmt: ET.Element,
    *,
    now_utc: str,
) -> dict[str, Any] | None:
    nav_attrs = _latest_elem_by_date(
        list(stmt.iter("EquitySummaryByReportDateInBase")), "reportDate", "toDate"
    )
    cash_elems = [
        elem
        for elem in stmt.iter("CashReportCurrency")
        if (_extract_attr(_strip_account_attrs(elem.attrib), "currency") or "").upper()
        == "BASE_SUMMARY"
    ]
    cash_attrs = _latest_elem_by_date(cash_elems, "toDate", "reportDate")

    if nav_attrs is None and cash_attrs is None:
        return None

    nav_total = sanitize_signed_float(_extract_attr(nav_attrs, "total")) if nav_attrs else None
    nav_cash = sanitize_signed_float(_extract_attr(nav_attrs, "cash")) if nav_attrs else None
    nav_stock = sanitize_signed_float(_extract_attr(nav_attrs, "stock")) if nav_attrs else None
    nav_options = sanitize_signed_float(_extract_attr(nav_attrs, "options")) if nav_attrs else None
    nav_currency = _extract_attr(nav_attrs, "currency") if nav_attrs else None
    nav_date = _extract_attr(nav_attrs, "reportDate", "toDate") if nav_attrs else None

    ending_cash = (
        sanitize_signed_float(_extract_attr(cash_attrs, "endingCash")) if cash_attrs else None
    )
    ending_settled_cash = (
        sanitize_signed_float(_extract_attr(cash_attrs, "endingSettledCash"))
        if cash_attrs
        else None
    )
    cash_date = _extract_attr(cash_attrs, "toDate", "reportDate") if cash_attrs else None

    if all(
        val is None
        for val in (
            nav_total,
            nav_cash,
            nav_stock,
            nav_options,
            ending_cash,
            ending_settled_cash,
        )
    ):
        return None

    gross_pos = (
        abs(nav_stock or 0.0) + abs(nav_options or 0.0)
        if (nav_stock is not None or nav_options is not None)
        else None
    )
    total_cash = nav_cash if nav_cash is not None else ending_cash
    currency = (
        nav_currency.upper()
        if nav_currency and nav_currency.upper() not in {"BASE_SUMMARY", "BASE"}
        else "USD"
    )
    stmt_attrs = _strip_account_attrs(stmt.attrib)
    raw_ts = nav_date or cash_date or _extract_attr(stmt_attrs, "toDate", "reportDate") or now_utc
    return {
        "currency": currency,
        "net_liquidation": nav_total,
        "total_cash_value": total_cash,
        "settled_cash": ending_settled_cash,
        "gross_position_value": gross_pos,
        "updated_at": normalize_utc_timestamp(raw_ts),
    }


def parse_flex_xml_account_summary(
    xml_bytes: bytes | str,
    *,
    default_source: AccountSummarySource = "FLEX_NAV",
) -> AccountSummarySnapshot | None:
    """Parse latest NAV & Base Cash summary from Flex XML (`AccountSummarySnapshot` or `None`)."""
    root = _parse_xml_root(xml_bytes)
    statements = root.findall(".//FlexStatement") or [root]
    now_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    try:
        summaries = [
            s
            for stmt in statements
            if (s := _extract_statement_account_summary(stmt, now_utc=now_utc)) is not None
        ]
        if not summaries:
            return None

        def _sum_opt(key: str) -> float | None:
            vals = [s[key] for s in summaries if s[key] is not None]
            return round(sum(vals), 10) if vals else None

        return AccountSummarySnapshot(
            source=default_source,
            currency=summaries[0]["currency"],
            account_count=len(summaries),
            net_liquidation=_sum_opt("net_liquidation"),
            total_cash_value=_sum_opt("total_cash_value"),
            settled_cash=_sum_opt("settled_cash"),
            gross_position_value=_sum_opt("gross_position_value"),
            updated_at=max(s["updated_at"] for s in summaries),
        )
    except (StorageSchemaError, FlexServiceError):
        raise
    except ValueError as exc:
        raise StorageSchemaError(
            redact_flex_secrets(f"Malformed ledger row/payload: {exc}")
        ) from exc
