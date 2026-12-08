"""Time helpers: every timestamp in Nestor is timezone-aware UTC; days of the week, and the dates and times people
give, are read in the household's clock. `keep_time` runs what is due on the clock, then sleeps until the next due
moment or a change."""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from enum import StrEnum
from zoneinfo import ZoneInfo

IDLE_S = 3600.0  # the longest sleep between two looks at the clock, against drift and clock changes


class Day(StrEnum):
    """A day of the week, Monday first."""

    MON = "mon"
    TUE = "tue"
    WED = "wed"
    THU = "thu"
    FRI = "fri"
    SAT = "sat"
    SUN = "sun"

    @classmethod
    def of(cls, day: date) -> "Day":
        return tuple(cls)[day.weekday()]


def utc_now() -> datetime:
    return datetime.now(UTC)


def local_moment(text: str, timezone: str) -> datetime:
    """A date and time written in ISO 8601 (`2026-11-03T21:00`), in the household's clock (`timezone`, an IANA name)
    unless it gives its own offset; `ValueError` when it cannot be read."""
    moment = datetime.fromisoformat(text)
    return moment.replace(tzinfo=ZoneInfo(timezone)) if moment.tzinfo is None else moment


async def keep_time(
    due: Callable[[], Awaitable[datetime | None]], changed: asyncio.Event, clock: Callable[[], datetime]
) -> None:
    """Forever: `due` does what the clock calls for and says when it next will (`None`: nothing waits), then this
    sleeps until that moment or until `changed` is set, `IDLE_S` at the longest. Its first round, at start, catches up
    with what came due while it was stopped."""
    while True:
        changed.clear()
        soonest = await due()
        wait = IDLE_S if soonest is None else min(IDLE_S, max(0.0, (soonest - clock()).total_seconds()))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(changed.wait(), wait)
