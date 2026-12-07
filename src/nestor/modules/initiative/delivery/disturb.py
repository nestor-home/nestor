"""Do not disturb: rooms, or the whole home, where Nestor says nothing unprompted until a time.

Asked aloud ("silence for 3 hours", "don't disturb us until 9 pm") and ended the same way, or from the admin. While
one lasts, the delivery policy treats its rooms as rooms without a satellite: what Nestor brings goes to another
satellite where the person is, or in writing, and it never waits for an answer there. A person may still wake a
satellite and talk to Nestor: a reply to a turn, or what comes back later to that spoken conversation while it goes
on (a slow tool, a task), is not unprompted. Every start and end is journaled, an end at its time included; the
active ones are rebuilt from the journal.
"""

import asyncio
import contextlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime

from nestor.core import Component, PersonId, new_id, utc_now
from nestor.modules.initiative.delivery.events import DoNotDisturbEnd, DoNotDisturbEnded, DoNotDisturbStarted
from nestor.modules.journal import Journal

IDLE_S = 3600.0  # the longest sleep between two looks at the clock, against drift and clock changes


@dataclass(frozen=True, slots=True, kw_only=True)
class DoNotDisturb:
    id: str
    rooms: frozenset[str]  # empty: the whole home
    until: datetime
    by: PersonId | None = None

    def covers(self, room: str) -> bool:
        return not self.rooms or room in self.rooms


class DoNotDisturbBook(Component):
    """The only writer of do-not-disturb events; ends each at its time, a past one at start."""

    name = "do-not-disturb"

    def __init__(self, journal: Journal, *, clock: Callable[[], datetime] = utc_now) -> None:
        self.journal, self.clock = journal, clock
        self.active: dict[str, DoNotDisturb] = {}
        self._changed = asyncio.Event()
        self._watch: asyncio.Task[None] | None = None

    async def start(self) -> None:
        for event in await self.journal.history(DoNotDisturbStarted, DoNotDisturbEnded):
            match event:
                case DoNotDisturbStarted():
                    self.active[event.do_not_disturb_id] = DoNotDisturb(
                        id=event.do_not_disturb_id, rooms=frozenset(event.rooms), until=event.until, by=event.by
                    )
                case DoNotDisturbEnded():
                    self.active.pop(event.do_not_disturb_id, None)
        self._watch = asyncio.create_task(self._expire(), name="do not disturb")

    async def close(self) -> None:
        if self._watch is not None:
            self._watch.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._watch

    def lasting(self) -> list[DoNotDisturb]:
        """The ones not over yet, soonest to end first (one past its time may wait a moment for its end)."""
        now = self.clock()
        return sorted((d for d in self.active.values() if d.until > now), key=lambda d: d.until)

    def silenced(self, room: str) -> bool:
        """Whether Nestor may not speak unprompted in `room` now."""
        now = self.clock()
        return any(d.until > now and d.covers(room) for d in self.active.values())

    async def begin(self, rooms: Iterable[str], until: datetime, *, by: PersonId | None = None) -> DoNotDisturb:
        """Quiet in `rooms` (none: the whole home) until `until`."""
        quiet = DoNotDisturb(id=new_id(), rooms=frozenset(rooms), until=until, by=by)
        await self.journal.publish(
            DoNotDisturbStarted(
                source=self.name, do_not_disturb_id=quiet.id, rooms=tuple(sorted(quiet.rooms)), until=until, by=by
            )
        )
        self.active[quiet.id] = quiet
        self._changed.set()
        return quiet

    async def end(
        self, do_not_disturb_id: str, *, by: PersonId | None = None, reason: DoNotDisturbEnd = DoNotDisturbEnd.ENDED
    ) -> bool:
        """End it now; whether it was active."""
        if self.active.pop(do_not_disturb_id, None) is None:
            return False
        await self.journal.publish(
            DoNotDisturbEnded(source=self.name, do_not_disturb_id=do_not_disturb_id, reason=reason, by=by)
        )
        self._changed.set()
        return True

    async def _expire(self) -> None:
        while True:
            self._changed.clear()
            now = self.clock()
            for quiet in [d for d in self.active.values() if d.until <= now]:
                await self.end(quiet.id, reason=DoNotDisturbEnd.EXPIRED)
            soonest = min((d.until for d in self.active.values()), default=None)
            wait = IDLE_S if soonest is None else min(IDLE_S, max(0.0, (soonest - self.clock()).total_seconds()))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), wait)
