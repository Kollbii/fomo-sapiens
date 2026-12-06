"""Shared UTC/ET timestamp, ISO expiry normalization, and scalar coercion helpers."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime

from src.core.calendar import et_date


def ensure_utc(dt: datetime) -> datetime:
    """Return an aware UTC datetime (naive datetimes are interpreted as UTC)."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def parse_utc_iso(raw: str) -> datetime:
    """Parse an ISO-8601 timestamp string (supporting trailing ``'Z'``) into aware UTC."""
    text = raw.strip()
    if not text:
        raise ValueError("Empty ISO-8601 timestamp")
    normalized = f"{text[:-1]}+00:00" if text.endswith(("Z", "z")) else text
    return ensure_utc(datetime.fromisoformat(normalized))


def try_parse_utc_iso(raw: str) -> datetime | None:
    """Parse an ISO-8601 timestamp string into aware UTC, or ``None`` if empty/invalid."""
    if not raw or not raw.strip():
        return None
    try:
        return parse_utc_iso(raw)
    except ValueError:
        return None


def utc_now_iso(now: datetime | None = None) -> str:
    """Format a UTC timestamp as ``YYYY-MM-DDTHH:MM:SSZ``."""
    target = datetime.now(UTC) if now is None else ensure_utc(now)
    return target.strftime("%Y-%m-%dT%H:%M:%SZ")


def today_et(now: datetime | None = None) -> date:
    """Return the US Eastern calendar date for ``now`` (defaults to current UTC time)."""
    target = datetime.now(UTC) if now is None else ensure_utc(now)
    return et_date(target)


def today_et_iso(now: datetime | None = None) -> str:
    """Return the US Eastern calendar date as ``YYYY-MM-DD``."""
    return today_et(now).isoformat()


def normalize_iso_expiry(raw: object) -> str | None:
    """Normalize ``YYYYMMDD`` or ``YYYY-MM-DD`` expiry strings to ``YYYY-MM-DD``, or ``None``."""
    if raw is None:
        return None
    text = str(raw).strip()[:10]
    if len(text) == 8 and text.isdigit():
        iso = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    elif len(text) == 10 and text[4] == "-" and text[7] == "-":
        iso = text
    else:
        return None
    try:
        date.fromisoformat(iso)
    except ValueError:
        return None
    return iso


def opt_float(val: object) -> float | None:
    """Coerce ``val`` to a finite ``float``, or ``None``."""
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if math.isnan(out) or math.isinf(out):
        return None
    return out


def opt_int(val: object) -> int | None:
    """Coerce ``val`` to a finite ``int``, or ``None``."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return None
        return int(val)
    if isinstance(val, str):
        text = val.strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            return None
    return None


def opt_str(val: object) -> str | None:
    """Coerce ``val`` to a stripped non-empty ``str``, or ``None``."""
    if val is None:
        return None
    text = str(val).strip()
    return text or None
