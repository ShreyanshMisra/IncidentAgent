"""UTC timestamp helpers shared by the models, tools, and advisory formatter."""
from __future__ import annotations

from datetime import UTC, datetime


def parse_ts(value: str) -> datetime:
    """Parse an ISO 8601 timestamp (trailing Z allowed) into an aware datetime."""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def iso_z(dt: datetime | None) -> str | None:
    """ISO 8601 in UTC with a trailing Z.

    Naive datetimes are treated as UTC (that's how they're stored). Aware ones
    are converted, so a Postgres-backed tz-aware column never yields the
    malformed "+00:00Z" you'd get from naive string concatenation.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def utcnow_naive() -> datetime:
    """Current UTC time as a naive datetime (the DB storage convention)."""
    return datetime.now(UTC).replace(tzinfo=None)
