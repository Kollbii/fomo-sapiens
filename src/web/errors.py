"""Map domain exceptions (`src/core/exceptions.py`) to structured JSON HTTP responses.

Stack traces never reach the browser; every error body carries `error_code` + `message` + `detail`.
"""

from __future__ import annotations

import math
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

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
from src.services.analyzer import AnalyzerService
from src.services.error_messages import describe_error

_SIMPLE_ERROR_SPECS: tuple[tuple[type[AnalyzerError], int, str], ...] = (
    (InvalidTickerError, 422, "INVALID_TICKER"),
    (LiveStreamNotFoundError, 404, "LIVE_STREAM_NOT_FOUND"),
    (InvalidRequestError, 422, "INVALID_REQUEST"),
    (WatchlistCapError, 409, "WATCHLIST_FULL"),
    (StorageUnavailableError, 503, "STORAGE_UNAVAILABLE"),
    (BatchNotFoundError, 404, "BATCH_NOT_FOUND"),
    (SnapshotNotFoundError, 404, "SNAPSHOT_NOT_FOUND"),
    (UnderlyingPriceUnavailableError, 502, "UNDERLYING_PRICE_UNAVAILABLE"),
    (CorridorBusyError, 409, "REFRESH_BUSY"),
    (PortfolioLiveBusyError, 409, "REFRESH_BUSY"),
    (ScreenerLiveBusyError, 409, "REFRESH_BUSY"),
    (OptionChainFetchError, 502, "OPTION_CHAIN_FETCH_ERROR"),
    (PacingViolationError, 429, "PACING_VIOLATION"),
    (StorageSchemaError, 422, "STORAGE_SCHEMA_ERROR"),
    (ConfigurationError, 422, "CONFIGURATION_ERROR"),
    (FlexServiceError, 502, "FLEX_SERVICE_ERROR"),
    (SecurityViolationError, 403, "SECURITY_VIOLATION"),
    (DuplicatePaperTradeError, 409, "DUPLICATE_PAPER_TRADE"),
    (PaperTradeCapError, 409, "PAPER_TRADE_CAP"),
    (PaperTradeStateError, 409, "PAPER_TRADE_STATE"),
    (BacktestValidationError, 422, "BACKTEST_VALIDATION_ERROR"),
)


def _error_body(error_code: str, message: str, **extra: Any) -> dict[str, Any]:
    # `detail` mirrors FastAPI's HTTPException body, which the dashboard reads first.
    return {"error_code": error_code, "message": message, "detail": message, **extra}


def _register_simple_handler(
    app: FastAPI,
    exc_type: type[AnalyzerError],
    status_code: int,
    error_code: str,
) -> None:
    async def _handler(_req: Request, exc: Exception) -> JSONResponse:
        safe = describe_error(exc)
        return JSONResponse(status_code=status_code, content=_error_body(error_code, safe.message))

    app.add_exception_handler(exc_type, _handler)


def _register_gateway_handler(app: FastAPI, exc_type: type[GatewayConnectionError]) -> None:
    async def _handler(req: Request, exc: Exception) -> JSONResponse:
        svc: AnalyzerService | None = getattr(req.app.state, "service", None)
        safe = describe_error(exc, ibkr=svc.settings.ibkr if svc is not None else None)
        return JSONResponse(status_code=503, content=_error_body(safe.code, safe.message))

    app.add_exception_handler(exc_type, _handler)


def register_exception_handlers(app: FastAPI) -> None:
    """Map domain exceptions in `src/core/exceptions.py` to structured HTTP JSON responses."""
    for exc_type, status_code, error_code in _SIMPLE_ERROR_SPECS:
        _register_simple_handler(app, exc_type, status_code, error_code)

    _register_gateway_handler(app, GatewayTimeoutError)
    _register_gateway_handler(app, GatewayConnectionError)

    @app.exception_handler(RefreshBusyError)
    async def _handle_refresh_busy(_req: Request, exc: RefreshBusyError) -> JSONResponse:
        retry_header = str(max(1, math.ceil(exc.retry_after_sec)))
        safe = describe_error(exc)
        return JSONResponse(
            status_code=409,
            headers={"Retry-After": retry_header},
            content=_error_body(safe.code, safe.message, retry_after_sec=exc.retry_after_sec),
        )
