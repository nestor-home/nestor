"""Whether a linked device's microphone reaches the conversation (C7).

A device is asleep from its welcome: whatever audio it sends is dropped before transcription, and no turn opens. It
wakes when it says so (`observation.wake`: its word, or a person's action on it) or when the core asks it to hear the
answer to the question it just said (`intent.listen`). It sleeps when the core says so (`intent.sleep`: answered, or
nobody spoke), when the person cuts it (`observation.wake.cancelled`), or when its link or its audio goes down. Every
change is journaled (`satellite.woke`, `satellite.slept`, `satellite.audio.*`), so a false wake reads directly in the
journal.

The voice session of the device (`listener`) follows the changes: it shows them on the body, times the silence after
a wake, and cuts a reply when the person cut the listening.
"""

import logging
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

    async def listen(self) -> bool:
        """Open the microphone for the answer to the question just played (C9), when the device hears and the
        household lets it; whether it opened."""
        if self.awake or not self._hears or not self._awaits_answers():
            return False
        self._send(wire.ListenIntent())
        await self.wake(Wake.LISTEN)
        return True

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
