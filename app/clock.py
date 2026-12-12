from datetime import datetime, timedelta, timezone
from typing import Protocol


def _to_utc(dt: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class Clock(Protocol):
    """Abstraction over wall-clock time for deterministic testing."""

    def now(self) -> datetime:
        """Return the current timezone-aware UTC datetime."""
        ...


class SystemClock:
    """Production clock backed by the system UTC clock."""

    def now(self) -> datetime:
        """Return the current UTC time."""
        return datetime.now(timezone.utc)


class FakeClock:
    """Controllable clock for deterministic timer tests without sleep()."""

    def __init__(self, initial: datetime) -> None:
        self._now = _to_utc(initial)

    def now(self) -> datetime:
        """Return the current fake UTC time."""
        return self._now

    def set(self, dt: datetime) -> None:
        """Set the fake clock to the given datetime (normalized to UTC)."""
        self._now = _to_utc(dt)

    def advance(self, delta: timedelta) -> None:
        """Advance the fake clock forward by delta."""
        self._now = self._now + delta


def get_clock() -> Clock:
    """FastAPI dependency providing the active Clock implementation."""
    return SystemClock()
