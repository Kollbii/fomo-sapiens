"""Unit tests for all 24 domain HTTP error handlers and `_DOMAIN_CODES` parity."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from src.core import exceptions as exc_mod
from src.core.config import IBKRSettings, Settings
from src.core.exceptions import (
    AnalyzerError,
    BacktestValidationError,
    BatchNotFoundError,
    ConfigurationError,
    CorridorBusyError,
    DuplicatePaperTradeError,
    FlexServiceError,
    GatewayConnectionError,
    GatewayTimeoutError,
    InvalidRequestError,
    InvalidTickerError,
    LiveStreamNotFoundError,
    OptionChainFetchError,
    PacingViolationError,
    PaperTradeCapError,
    PaperTradeStateError,
    PortfolioLiveBusyError,
    RefreshBusyError,
    ScreenerLiveBusyError,
    SecurityViolationError,
    SnapshotNotFoundError,
    StorageSchemaError,
    StorageUnavailableError,
    UnderlyingPriceUnavailableError,
    WatchlistCapError,
)
from src.services.error_messages import (
    _DOMAIN_CODES,
    GENERIC_ERROR_CODE,
    GENERIC_ERROR_MESSAGE,
    describe_error,
)
from src.web.errors import register_exception_handlers
from tests.support.aio import run_virtual_loop

_EXPECTED_CASES: tuple[tuple[type[AnalyzerError], int, str, AnalyzerError], ...] = (
    (InvalidTickerError, 422, "INVALID_TICKER", InvalidTickerError("bad ticker")),
    (LiveStreamNotFoundError, 404, "LIVE_STREAM_NOT_FOUND", LiveStreamNotFoundError("gone")),
    (InvalidRequestError, 422, "INVALID_REQUEST", InvalidRequestError("bad req")),
    (WatchlistCapError, 409, "WATCHLIST_FULL", WatchlistCapError("watchlist full")),
    (StorageUnavailableError, 503, "STORAGE_UNAVAILABLE", StorageUnavailableError("locked")),
    (BatchNotFoundError, 404, "BATCH_NOT_FOUND", BatchNotFoundError("no batch")),
    (SnapshotNotFoundError, 404, "SNAPSHOT_NOT_FOUND", SnapshotNotFoundError("no snap")),
    (GatewayTimeoutError, 503, "GATEWAY_TIMEOUT", GatewayTimeoutError("timed out")),
    (GatewayConnectionError, 503, "GATEWAY_OFFLINE", GatewayConnectionError("offline")),
    (
        UnderlyingPriceUnavailableError,
        502,
        "UNDERLYING_PRICE_UNAVAILABLE",
        UnderlyingPriceUnavailableError("no spot"),
    ),
    (CorridorBusyError, 409, "REFRESH_BUSY", CorridorBusyError("corridor busy")),
    (ScreenerLiveBusyError, 409, "REFRESH_BUSY", ScreenerLiveBusyError("screener busy")),
    (PortfolioLiveBusyError, 409, "REFRESH_BUSY", PortfolioLiveBusyError("portfolio busy")),
    (OptionChainFetchError, 502, "OPTION_CHAIN_FETCH_ERROR", OptionChainFetchError("chain err")),
    (PacingViolationError, 429, "PACING_VIOLATION", PacingViolationError("pacing")),
    (StorageSchemaError, 422, "STORAGE_SCHEMA_ERROR", StorageSchemaError("schema")),
    (ConfigurationError, 422, "CONFIGURATION_ERROR", ConfigurationError("bad config")),
    (FlexServiceError, 502, "FLEX_SERVICE_ERROR", FlexServiceError("flex err")),
    (SecurityViolationError, 403, "SECURITY_VIOLATION", SecurityViolationError("blocked")),
    (
        RefreshBusyError,
        409,
        "REFRESH_BUSY",
        RefreshBusyError("busy", owner="refresh:NVDA", retry_after_sec=10),
    ),
    (DuplicatePaperTradeError, 409, "DUPLICATE_PAPER_TRADE", DuplicatePaperTradeError("dup")),
    (PaperTradeCapError, 409, "PAPER_TRADE_CAP", PaperTradeCapError("cap")),
    (PaperTradeStateError, 409, "PAPER_TRADE_STATE", PaperTradeStateError("state")),
    (BacktestValidationError, 422, "BACKTEST_VALIDATION_ERROR", BacktestValidationError("bt")),
)


def _all_concrete_analyzer_subclasses() -> set[type[AnalyzerError]]:
    found: set[type[AnalyzerError]] = set()
    for obj in vars(exc_mod).values():
        if isinstance(obj, type) and issubclass(obj, AnalyzerError) and obj is not AnalyzerError:
            found.add(obj)
    return found


def test_domain_codes_and_web_handlers_cover_every_analyzer_error_1_to_1() -> None:
    all_subclasses = _all_concrete_analyzer_subclasses()
    assert len(all_subclasses) == 24
    assert len(_EXPECTED_CASES) == 24

    expected_types = {cls for cls, _, _, _ in _EXPECTED_CASES}
    domain_types = {cls for cls, _ in _DOMAIN_CODES}
    assert expected_types == all_subclasses
    assert domain_types == all_subclasses
    assert len(_DOMAIN_CODES) == len(all_subclasses)

    app = FastAPI()
    register_exception_handlers(app)
    for cls, _status, expected_code, sample in _EXPECTED_CASES:
        assert cls in app.exception_handlers
        assert describe_error(sample).code == expected_code


@pytest.mark.parametrize(
    ("exc_type", "expected_status", "expected_code", "sample_exc"),
    _EXPECTED_CASES,
)
def test_web_exception_handlers_return_uniform_error_body_with_detail(
    exc_type: type[AnalyzerError],
    expected_status: int,
    expected_code: str,
    sample_exc: AnalyzerError,
) -> None:
    app = FastAPI()
    register_exception_handlers(app)
    app.state.service = SimpleNamespace(
        settings=Settings(ibkr=IBKRSettings(host="10.0.0.5", port=4002))
    )

    @app.get("/raise")
    async def _raise() -> dict[str, Any]:
        raise sample_exc

    async def _call() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.get("/raise")

    resp = run_virtual_loop(_call())
    assert resp.status_code == expected_status
    body = resp.json()
    assert body["error_code"] == expected_code
    assert isinstance(body["message"], str) and body["message"]
    assert body["detail"] == body["message"]

    if exc_type is RefreshBusyError:
        assert resp.headers["retry-after"] == "10"
        assert body["retry_after_sec"] == 10
    elif exc_type in (GatewayTimeoutError, GatewayConnectionError):
        assert "10.0.0.5:4002" in body["message"]


def test_gateway_handlers_fallback_host_port_and_refresh_busy_min_retry_after() -> None:
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/gw-offline")
    async def _gw_offline() -> dict[str, Any]:
        raise GatewayConnectionError("socket closed")

    @app.get("/gw-timeout")
    async def _gw_timeout() -> dict[str, Any]:
        raise GatewayTimeoutError("timed out")

    @app.get("/busy-zero")
    async def _busy_zero() -> dict[str, Any]:
        raise RefreshBusyError("busy", owner="refresh:AAPL", retry_after_sec=0)

    async def _exercise() -> tuple[httpx.Response, httpx.Response, httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return (
                await client.get("/gw-offline"),
                await client.get("/gw-timeout"),
                await client.get("/busy-zero"),
            )

    r_off, r_to, r_busy = run_virtual_loop(_exercise())
    assert r_off.status_code == 503
    assert "127.0.0.1:4001" in r_off.json()["message"]
    assert r_off.json()["detail"] == r_off.json()["message"]

    assert r_to.status_code == 503
    assert "127.0.0.1:4001" in r_to.json()["message"]
    assert r_to.json()["detail"] == r_to.json()["message"]

    assert r_busy.status_code == 409
    assert r_busy.headers["retry-after"] == "1"
    assert r_busy.json()["retry_after_sec"] == 0

    assert describe_error(RuntimeError("secret traceback")).code == GENERIC_ERROR_CODE
    assert describe_error(RuntimeError("secret traceback")).message == GENERIC_ERROR_MESSAGE
    assert describe_error(AnalyzerError("bare")).code == GENERIC_ERROR_CODE
