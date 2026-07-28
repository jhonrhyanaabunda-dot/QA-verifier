"""Time source.

Every date-sensitive decision — offer expiry, model-year staleness, evidence recency —
goes through a `Clock`. Injecting the clock is what makes those rules testable: a test
can assert "this lease offer reads as OUTDATED on 2026-09-01" without waiting.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Protocol


class Clock(Protocol):
    """Abstract time source."""

    def now(self) -> datetime: ...

    def today(self) -> date: ...


class SystemClock:
    """Real wall-clock time, in UTC."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def today(self) -> date:
        return self.now().date()


class FrozenClock:
    """Fixed time source for tests and reproducible report generation."""

    def __init__(self, moment: datetime) -> None:
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        self._moment = moment

    def now(self) -> datetime:
        return self._moment

    def today(self) -> date:
        return self._moment.date()

    def advance(self, *, days: int = 0, seconds: int = 0) -> None:
        from datetime import timedelta

        self._moment = self._moment + timedelta(days=days, seconds=seconds)
