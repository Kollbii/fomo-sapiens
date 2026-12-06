"""IBKR Flex Web Service v3 async HTTPS client and query-selection helpers."""

from __future__ import annotations

import asyncio
import http.client
import logging
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from typing import Literal

from src.core.config import LedgerSettings
from src.core.exceptions import ConfigurationError, FlexServiceError
from src.core.redaction import redact_flex_secrets

logger = logging.getLogger(__name__)

FLEX_SEND_REQUEST_URL = (
    "https://ndcdyn.interactivebrokers.com/AccountManagement/FlexWebService/SendRequest"
)
FLEX_GET_STATEMENT_URL = (
    "https://ndcdyn.interactivebrokers.com/AccountManagement/FlexWebService/GetStatement"
)
FLEX_ALLOWED_HOST_PREFIX = "https://ndcdyn.interactivebrokers.com/"
FLEX_API_VERSION = "3"
FLEX_RETRY_ERROR_CODES: frozenset[str] = frozenset({"1018", "1019"})

HttpFetchFn = Callable[[str], Awaitable[bytes]]
SleepFn = Callable[[float], Awaitable[None]]
FlexQuerySource = Literal["FLEX_ACTIVITY_365", "FLEX_MONTHLY", "FLEX_TRADE_CONF"]


async def _default_http_fetch(url: str, *, timeout_sec: float = 20.0) -> bytes:
    """Non-blocking stdlib HTTPS GET executed via `asyncio.to_thread`."""
    if not url.startswith("https://"):
        raise FlexServiceError("Flex Web Service URL must use HTTPS")

    def _sync_get() -> bytes:
        req = urllib.request.Request(  # noqa: S310 - HTTPS scheme verified above
            url,
            headers={
                "User-Agent": "IBKR-Options-Analyzer/1.0",
                "Accept": "application/xml,text/csv",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:  # noqa: S310 - HTTPS-only
            data: bytes = resp.read()
            return data

    return await asyncio.to_thread(_sync_get)


def select_flex_query_ids(
    settings: LedgerSettings,
    *,
    mode: Literal["auto", "monthly", "full"],
    has_existing_history: bool,
) -> list[tuple[str, FlexQuerySource]]:
    """Select Flex Query `(query_id, source)` sequence for `auto`, `monthly`, or `full` sync."""
    selected: list[tuple[str, FlexQuerySource]] = []

    if mode == "full":
        if not settings.flex_activity_query_id:
            raise ConfigurationError(
                "IBKR_FLEX_ACTIVITY_QUERY_ID is required for 'full' (365-day) Flex sync."
            )
        selected.append((settings.flex_activity_query_id, "FLEX_ACTIVITY_365"))
    elif mode == "monthly":
        if not settings.flex_monthly_query_id:
            raise ConfigurationError(
                "IBKR_FLEX_MONTHLY_QUERY_ID is not configured; configure "
                "IBKR_FLEX_MONTHLY_QUERY_ID for incremental monthly sync or use 'full' (365d) mode."
            )
        selected.append((settings.flex_monthly_query_id, "FLEX_MONTHLY"))
    elif mode == "auto":
        if has_existing_history and settings.flex_monthly_query_id:
            selected.append((settings.flex_monthly_query_id, "FLEX_MONTHLY"))
        elif settings.flex_activity_query_id:
            selected.append((settings.flex_activity_query_id, "FLEX_ACTIVITY_365"))
        elif not settings.flex_trade_conf_query_id:
            raise ConfigurationError(
                "No Flex Query ID configured; set IBKR_FLEX_ACTIVITY_QUERY_ID (365d) "
                "or IBKR_FLEX_MONTHLY_QUERY_ID."
            )
    else:
        raise ConfigurationError(f"Unsupported Flex sync mode: {mode!r}")

    if settings.flex_trade_conf_query_id:
        pair: tuple[str, FlexQuerySource] = (settings.flex_trade_conf_query_id, "FLEX_TRADE_CONF")
        if pair not in selected:
            selected.append(pair)
    return selected


def _parse_statement_response(raw_bytes: bytes, token: str | None = None) -> ET.Element | None:
    stripped = raw_bytes.lstrip()
    if not stripped.startswith(b"<"):
        return None
    lowered = stripped.lower()
    if b"<!doctype" in lowered or b"<!entity" in lowered:
        raise FlexServiceError("Invalid XML from IBKR Flex Web Service: DTD/ENTITY disallowed")
    try:
        root = ET.fromstring(stripped)  # noqa: S314 - DTD/ENTITY rejected above; defusedxml absent
    except ET.ParseError as exc:
        raise FlexServiceError(
            redact_flex_secrets(f"Invalid XML from IBKR Flex Web Service: {exc}", token)
        ) from exc
    return root if root.tag == "FlexStatementResponse" else None


def _tag_text(root: ET.Element, tag: str) -> str:
    node = root.find(tag)
    return (node.text or "").strip() if node is not None else ""


class FlexWebServiceClient:
    """Async read-only client for IBKR Flex Web Service v3 (`SendRequest` -> `GetStatement`)."""

    def __init__(
        self,
        *,
        token: str | None = None,
        http_fetch: HttpFetchFn | None = None,
        timeout_sec: float = 20.0,
        poll_interval_sec: float = 1.5,
        max_poll_attempts: int = 8,
        sleep: SleepFn = asyncio.sleep,
    ) -> None:
        self._token = token.strip() if isinstance(token, str) and token.strip() else None
        self._timeout_sec = timeout_sec
        self._http_fetch: HttpFetchFn = http_fetch or (
            lambda url: _default_http_fetch(url, timeout_sec=self._timeout_sec)
        )
        self.poll_interval_sec = poll_interval_sec
        self.max_poll_attempts = max(1, max_poll_attempts)
        self.sleep = sleep

    async def _get(self, url: str, token: str) -> bytes:
        try:
            return await self._http_fetch(url)
        except FlexServiceError:
            raise
        except (
            http.client.HTTPException,
            urllib.error.URLError,
            OSError,
            TimeoutError,
            ValueError,
        ) as exc:
            raise FlexServiceError(
                redact_flex_secrets(f"IBKR Flex HTTP request failed: {exc}", token)
            ) from exc

    async def fetch_statement(self, query_id: str, *, token: str | None = None) -> bytes:
        """Execute `SendRequest` then poll `GetStatement` until ready (`1018`/`1019` retries)."""
        resolved_token = (token or self._token or "").strip()
        if not resolved_token:
            raise ConfigurationError("IBKR_FLEX_TOKEN is not configured")
        qid = query_id.strip()
        if not qid:
            raise ConfigurationError("Flex Query ID must not be empty")

        send_url = (
            f"{FLEX_SEND_REQUEST_URL}?"
            f"{urllib.parse.urlencode({'t': resolved_token, 'q': qid, 'v': FLEX_API_VERSION})}"
        )

        ref_code = ""
        get_base_url = FLEX_GET_STATEMENT_URL
        for attempt in range(self.max_poll_attempts):
            raw_send = await self._get(send_url, resolved_token)
            resp = _parse_statement_response(raw_send, resolved_token)
            if resp is None:
                raise FlexServiceError("Unexpected non-FlexStatementResponse from SendRequest")

            status = _tag_text(resp, "Status").lower()
            if status == "success":
                ref_code = _tag_text(resp, "ReferenceCode")
                candidate_url = _tag_text(resp, "Url")
                if candidate_url.startswith(FLEX_ALLOWED_HOST_PREFIX):
                    get_base_url = candidate_url
                if not ref_code:
                    raise FlexServiceError("Flex SendRequest succeeded without ReferenceCode")
                break

            err_code = _tag_text(resp, "ErrorCode")
            err_msg = redact_flex_secrets(_tag_text(resp, "ErrorMessage"), resolved_token)
            if err_code in FLEX_RETRY_ERROR_CODES and attempt + 1 < self.max_poll_attempts:
                logger.info(
                    "IBKR Flex SendRequest code %s for query=%s; retrying (%d/%d)",
                    err_code,
                    qid,
                    attempt + 1,
                    self.max_poll_attempts,
                )
                await self.sleep(self.poll_interval_sec)
                continue
            raise FlexServiceError(
                f"IBKR Flex SendRequest failed (code {err_code or 'unknown'}): {err_msg}"
            )

        get_url = (
            f"{get_base_url}?"
            f"{urllib.parse.urlencode({'q': ref_code, 't': resolved_token, 'v': FLEX_API_VERSION})}"
        )
        for attempt in range(self.max_poll_attempts):
            raw_stmt = await self._get(get_url, resolved_token)
            status_resp = _parse_statement_response(raw_stmt, resolved_token)
            if status_resp is None:
                return raw_stmt

            err_code = _tag_text(status_resp, "ErrorCode")
            err_msg = redact_flex_secrets(_tag_text(status_resp, "ErrorMessage"), resolved_token)
            if err_code in FLEX_RETRY_ERROR_CODES and attempt + 1 < self.max_poll_attempts:
                logger.info(
                    "IBKR Flex GetStatement code %s (in progress/rate-limit); polling (%d/%d)",
                    err_code,
                    attempt + 1,
                    self.max_poll_attempts,
                )
                await self.sleep(self.poll_interval_sec)
                continue
            raise FlexServiceError(
                f"IBKR Flex GetStatement failed (code {err_code or 'unknown'}): {err_msg}"
            )

        raise FlexServiceError("IBKR Flex GetStatement timed out waiting for statement generation")
