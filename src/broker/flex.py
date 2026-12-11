"""IBKR Flex Web Service v3 client and XML/CSV trade & position parsers (facade)."""

from __future__ import annotations

from src.broker._flex_client import (
    FLEX_ALLOWED_HOST_PREFIX as FLEX_ALLOWED_HOST_PREFIX,
)
from src.broker._flex_client import (
    FLEX_API_VERSION as FLEX_API_VERSION,
)
from src.broker._flex_client import (
    FLEX_GET_STATEMENT_URL as FLEX_GET_STATEMENT_URL,
)
from src.broker._flex_client import (
    FLEX_RETRY_ERROR_CODES as FLEX_RETRY_ERROR_CODES,
)
from src.broker._flex_client import (
    FLEX_SEND_REQUEST_URL as FLEX_SEND_REQUEST_URL,
)
from src.broker._flex_client import (
    FlexQuerySource as FlexQuerySource,
)
from src.broker._flex_client import (
    FlexWebServiceClient as FlexWebServiceClient,
)
from src.broker._flex_client import (
    HttpFetchFn as HttpFetchFn,
)
from src.broker._flex_client import (
    SleepFn as SleepFn,
)
from src.broker._flex_client import (
    _default_http_fetch as _default_http_fetch,
)
from src.broker._flex_client import (
    _parse_statement_response as _parse_statement_response,
)
from src.broker._flex_client import (
    _tag_text as _tag_text,
)
from src.broker._flex_client import (
    select_flex_query_ids as select_flex_query_ids,
)
from src.broker._flex_csv import (
    _is_activity_statement as _is_activity_statement,
)
from src.broker._flex_csv import (
    _parse_activity_statement_rows as _parse_activity_statement_rows,
)
from src.broker._flex_csv import (
    _parse_flat_flex_csv_rows as _parse_flat_flex_csv_rows,
)
from src.broker._flex_csv import (
    _parse_period_end_date as _parse_period_end_date,
)
from src.broker._flex_csv import (
    parse_activity_csv as parse_activity_csv,
)
from src.broker._flex_csv import (
    parse_activity_csv_account_summary as parse_activity_csv_account_summary,
)
from src.broker._flex_xml import (
    _build_execution_from_mapping as _build_execution_from_mapping,
)
from src.broker._flex_xml import (
    _build_position_from_mapping as _build_position_from_mapping,
)
from src.broker._flex_xml import (
    _extract_attr as _extract_attr,
)
from src.broker._flex_xml import (
    _has_option_attrs as _has_option_attrs,
)
from src.broker._flex_xml import (
    _normalize_asset_class as _normalize_asset_class,
)
from src.broker._flex_xml import (
    _normalize_event_code as _normalize_event_code,
)
from src.broker._flex_xml import (
    _normalize_side as _normalize_side,
)
from src.broker._flex_xml import (
    _parse_open_close_and_codes as _parse_open_close_and_codes,
)
from src.broker._flex_xml import (
    _resolve_asset_class as _resolve_asset_class,
)
from src.broker._flex_xml import (
    _strip_account_attrs as _strip_account_attrs,
)
from src.broker._flex_xml import (
    _trade_lifecycle_sig as _trade_lifecycle_sig,
)
from src.broker._flex_xml import (
    parse_flex_xml as parse_flex_xml,
)
from src.broker._flex_xml import (
    parse_flex_xml_account_summary as parse_flex_xml_account_summary,
)
from src.broker._flex_xml import (
    parse_option_symbol as parse_option_symbol,
)
from src.core.exceptions import FlexServiceError as FlexServiceError
from src.core.redaction import (
    MAX_SAFE_MESSAGE_CHARS as MAX_SAFE_MESSAGE_CHARS,
)
from src.core.redaction import (
    redact_flex_secrets as redact_flex_secrets,
)
from src.core.redaction import (
    sanitize_client_notice as sanitize_client_notice,
)
