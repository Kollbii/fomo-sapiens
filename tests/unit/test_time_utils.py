"""Unit tests for `src/core/time_utils.py`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

from src.core.time_utils import (
    ensure_utc,
    normalize_iso_expiry,
    opt_float,
    opt_int,
    opt_str,
    today_et,
    today_et_iso,
    utc_now_iso,
)


def test_utc_now_iso_and_et_helpers() -> None:
    naive = datetime(2026, 11, 12, 2, 30, 0)
    assert ensure_utc(naive).tzinfo is UTC
    assert utc_now_iso(naive) == "2026-11-12T02:30:00Z"
    # 02:30 UTC is 21:30 ET on the previous calendar day (EST = UTC-5)
    assert today_et(naive).isoformat() == "2026-11-11"
    assert today_et_iso(naive) == "2026-11-11"

    plus2 = datetime(2026, 11, 12, 16, 0, 0, tzinfo=timezone(timedelta(hours=2)))
    assert utc_now_iso(plus2) == "2026-11-12T14:00:00Z"


def test_normalize_iso_expiry() -> None:
    assert normalize_iso_expiry("20261218") == "2026-12-18"
    assert normalize_iso_expiry("2026-12-18") == "2026-12-18"
    assert normalize_iso_expiry(" 2026-12-18T16:00:00Z ") == "2026-12-18"
    assert normalize_iso_expiry("20261399") is None
    assert normalize_iso_expiry("invalid") is None
    assert normalize_iso_expiry(None) is None


def test_scalar_coercion_helpers() -> None:
    assert opt_float("1.25") == 1.25
    assert opt_float(float("nan")) is None
    assert opt_float(float("inf")) is None
    assert opt_float(True) is None
    assert opt_float(None) is None

    assert opt_int(42) == 42
    assert opt_int(" 17 ") == 17
    assert opt_int(3.9) == 3
    assert opt_int(float("nan")) is None
    assert opt_int(True) is None
    assert opt_int("") is None

    assert opt_str("  NVDA ") == "NVDA"
    assert opt_str("   ") is None
    assert opt_str(None) is None
