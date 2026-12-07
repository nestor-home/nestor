"""Whether a linked device's microphone reaches the conversation (C7).

A device is asleep from its welcome: whatever audio it sends is dropped before transcription, and no turn opens. It
wakes when it says so (`observation.wake`): its word, a person's action on it, or `intent.listen` it took to hear the
answer to the question the core just said (a device ignores one it may not take, W5: unconfirmed, nothing opens). It
sleeps when the core says so (`intent.sleep`: answered, or
nobody spoke), when the person cuts it (`observation.wake.cancelled`), or when its link or its audio goes down. Every
change is journaled (`satellite.woke`, `satellite.slept`, `satellite.audio.*`), so a false wake reads directly in the
journal.

The voice session of the device (`listener`) follows the changes: it shows them on the body, times the silence after
a wake, and cuts a reply when the person cut the listening.
"""

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable

from nestor.modules.journal import Journal
from nestor.modules.satellites import (
    Satellite,
    SatelliteAudioConnected,
    SatelliteAudioDisconnected,
    SatelliteSlept,
    SatelliteWoke,
    Sleep,
    SleepReason,
    Wake,
    wire,
)

logger = logging.getLogger(__name__)

SOURCE = "satellites"
CONFIRM_S = 2.0  # how long the core waits for a device to confirm `intent.listen`; not measured


class WakeListener(ABC):
    """What follows a device's wake state: its voice session."""

    @abstractmethod
    async def woke(self, by: Wake) -> None:
        """The microphone opened to the conversation."""

    @abstractmethod
    async def slept(self, reason: Sleep) -> None:
        """The microphone closed to the conversation."""


class Wakefulness:
    """The wake state of one linked device. `send` reaches the device; `awaits_answers` tells, when asked, whether the
    household lets the core listen there for the answer to a question it said unprompted."""

    def __init__(
        self,
        satellite: Satellite,
        journal: Journal,
        send: Callable[[wire.Message], object],
        *,
        hears: bool,
        awaits_answers: Callable[[], bool],
    ) -> None:
        """`hears`: the device was allowed `audio.capture` and the core talks with it."""
        self._satellite, self._journal, self._send = satellite, journal, send
        self._hears = hears
        self._awaits_answers = awaits_answers
        self.awake = False
        self.talking = False  # someone speaks near it, as it reports while asleep (`observation.speech.activity`, W7)
        self.listener: WakeListener | None = None
        self._turn = False  # someone spoke to the assistant since it woke
        self._asked: float | None = None  # when the core sent `intent.listen` (monotonic), until confirmed

    @property
    def quiet(self) -> bool:
        """Nobody talks with the assistant here, nor near the device, as far as the core knows (C9)."""
        return not (self.awake or self.talking)

    async def wake(self, by: Wake, *, word: str | None = None, score: float | None = None) -> None:
        """The microphone opens, unless it is already open (W4: the word said again changes nothing) or the core does
        not talk with the device (its audio only serves calls)."""
        if self.awake or not self._hears:
            return
        self.awake, self._turn = True, False
        self.talking = False  # awake, the core hears the room itself; asleep again, the device reports anew (W7)
        satellite = self._satellite
        await self._journal.publish(SatelliteWoke(source=SOURCE, device_id=satellite.id, room=satellite.room, by=by,
                                                  word=word, score=score))  # fmt: skip
        if self.listener is not None:
            await self.listener.woke(by)

    async def sleep(self, reason: Sleep) -> None:
        """The microphone closes; the device is told when the core decided it (answered, nobody spoke)."""
        if not self.awake:
            return
        self.awake = False
        if reason in (Sleep.ANSWERED, Sleep.NO_SPEECH):
            self._send(wire.SleepIntent(reason=SleepReason(reason.value)))
        satellite = self._satellite
        await self._journal.publish(SatelliteSlept(source=SOURCE, device_id=satellite.id, room=satellite.room,
                                                   reason=reason, turn=self._turn))  # fmt: skip
        if self.listener is not None:
            await self.listener.slept(reason)

    def listen(self) -> bool:
        """Ask the device to hear the answer to the question just played (C9), when it hears and the household lets
        it; whether it was asked. It is awake once it confirms (`woken` with `listen`)."""
        if self.awake or not self._hears or not self._awaits_answers():
            return False
        self._send(wire.ListenIntent())
        asked = self._asked = time.monotonic()
        asyncio.get_running_loop().call_later(CONFIRM_S, self._unconfirmed, asked)
        return True

    def _unconfirmed(self, asked: float) -> None:
        if self._asked == asked:
            self._asked = None
            logger.debug("satellite %s did not take intent.listen: nothing opened", self._satellite.id)

    async def woken(self, by: Wake, *, word: str | None = None, score: float | None = None) -> None:
        """The device says it woke. A `listen` it confirms opens only after the core asked it, within `CONFIRM_S`."""
        if by is Wake.LISTEN:
            asked, self._asked = self._asked, None
            if asked is None:
                logger.debug("satellite %s confirmed a listening nobody asked for, or too late", self._satellite.id)
                return
        await self.wake(by, word=word, score=score)

    async def audio(self, up: bool) -> None:
        """Its audio connection came up, or went down: the device sleeps then (W4)."""
        satellite = self._satellite
        event = SatelliteAudioConnected if up else SatelliteAudioDisconnected
        await self._journal.publish(event(source=SOURCE, device_id=satellite.id, room=satellite.room))
        if not up:
            await self.sleep(Sleep.LOST)

    def opened(self) -> None:
        """Someone started speaking to the assistant while the microphone is open."""
        self._turn = True
