"""Isolated offline-fixture FastAPI app & seeded snapshot archive for E2E user journeys."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from src.broker.client import IBKRBrokerClient
from src.broker.fetcher import PagedOptionChainFetcher
from src.core.config import PaperTrackerSettings, Settings
from src.main import create_app
from src.storage.csv_repository import CSVRepository
from tests.support.aio import noop_sleep
from tests.support.factories import OfflineIB, make_backtest_chain_rows, trading_days


def _forbid_ibkr() -> OfflineIB:
    return OfflineIB(fail_message="Offline E2E fixture app must never connect to live IBKR")


def build_offline_e2e_app(tmp_path: Path, *, num_days: int = 8) -> Any:
    """Create a FastAPI app backed solely by tmp_path CSV/JSON fixtures."""
    settings = Settings(
        tracker=PaperTrackerSettings(
            max_active_trades=20,
            tracked_dir="data/tracked",
        )
    )
    repo = CSVRepository(settings.storage, root=tmp_path)
    repo.ensure_layout()
    broker = IBKRBrokerClient(settings, ib_factory=_forbid_ibkr)
    fixed_now = datetime(2026, 11, 20, 19, 0, tzinfo=UTC)
    fetcher = PagedOptionChainFetcher(
        broker,
        settings,
        clock=lambda: fixed_now,
        sleep=noop_sleep,
    )

    expiry = "2026-12-18"
    for idx, day in enumerate(trading_days(date(2026, 11, 2), num_days)):
        mkt = day.isoformat()
        snap_id = f"NVDA_{day.strftime('%Y%m%d')}_190000"
        ts_utc = f"{mkt}T19:00:00Z"
        decay = max(0.35, 1.0 - idx * 0.05)
        rows = make_backtest_chain_rows(
            snapshot_id=snap_id,
            ts_utc=ts_utc,
            market_date=mkt,
            expiry=expiry,
            spot=142.0 + idx * 0.4,
            short_put_mid=3.60 * decay,
            long_put_mid=1.70 * decay,
            call_strikes=((150.0, 2.90 * decay), (155.0, 1.45 * decay)),
            volume=150,
            iv=0.40,
            put_delta=-0.25,
            round_bid_ask_from_mid=True,
        )
        repo.save_snapshot("NVDA", rows)

    return create_app(
        settings=settings,
        repo=repo,
        broker_client=broker,
        fetcher=fetcher,
    )


@pytest.fixture
def e2e_app(tmp_path: Path) -> Any:
    """Offline FastAPI app seeded with multi-day NVDA option chain snapshots."""
    return build_offline_e2e_app(tmp_path)
