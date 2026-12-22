"""Whether a linked device's microphone reaches the conversation (C7).

A device is asleep from its welcome: whatever audio it sends is dropped before transcription, and no turn opens. It
wakes when it says so (`observation.wake`): its word, a person's action on it, or `intent.listen` it took to hear the
answer to the question the core just said (a device ignores one it may not take, W5: unconfirmed, nothing opens). A
device may wake on another sound than its word: after a wake by the word, only a turn that opens with it is said to
the assistant for certain (W3, `said`); the others are heard aside, which the assistant may keep silent on. A
wake while its audio is down opens nothing: the core could not hear it, so the device is told to sleep again. It
sleeps when the core says so (`intent.sleep`: the conversation was closed, or nothing was said to the assistant),
when the person cuts it (`observation.wake.cancelled`), or when its link or its audio goes down. Every change is
journaled (`satellite.woke`, `satellite.slept`, `satellite.audio.*`), so a false wake reads directly in the journal.

The core asks the device for its full attention once per wake, when a second turn is answered (`intent.attention`,
W8).

The voice session of the device (`listener`) follows the changes: it shows them on the body, decides when the
conversation ends, and cuts a reply when the person cut the listening.
"""

import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, replace

from nestor.modules.journal import Journal
from nestor.modules.satellites import (
    AudioEnd,
    Satellite,
    SatelliteAudioConnected,
    SatelliteAudioDisconnected,
    SatelliteSlept,
    SatelliteWoke,
    Sleep,
    SleepReason,
    Wake,
    WakeWord,
    wire,
)

logger = logging.getLogger(__name__)

SOURCE = "satellites"
_TOLD = frozenset(SleepReason)  # the reasons the core decides, so tells the device
CONFIRM_S = 2.0  # how long the core waits for a device to confirm `intent.listen`; not measured


@dataclass(frozen=True, slots=True)
class Said:
    """What a turn says to the assistant (`text`); `aside`: it may not be said to it."""

    text: str
    aside: bool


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
    household lets the core listen there for the answer to a question it said unprompted; `wake_word`, the household's
    word as it is now."""

    def __init__(
        self,
        satellite: Satellite,
        journal: Journal,
        send: Callable[[wire.Message], object],
        *,
        hears: bool,
        awaits_answers: Callable[[], bool],
        wake_word: Callable[[], WakeWord],
    ) -> None:
        """`hears`: the device was allowed `audio.capture` and the core talks with it."""
        self._satellite, self._journal, self._send = satellite, journal, send
        self._hears = hears
        self._awaits_answers, self._wake_word = awaits_answers, wake_word
        self.awake = False
        self._conversing = False  # turned to the conversation since its wake (W8)
        self.talking = False  # someone speaks near it, as it reports (`observation.speech.activity`, W6)
        self._word: WakeWord | None = None  # woken by its word, until a turn opens with it (W3)
        self.listener: WakeListener | None = None
        self._turn = False  # someone spoke to the assistant since it woke
        self._confirm_by: float | None = None  # until when a device may confirm the `intent.listen` sent (monotonic)
        self._audio = False  # its audio connection is up: what it sends reaches a voice session

    @property
    def quiet(self) -> bool:
        """Nobody talks with the assistant here, nor near the device, as far as the core knows (C9)."""
        return not (self.awake or self.talking)

    async def wake(self, by: Wake, *, word: str | None = None, score: float | None = None) -> None:
        """The device says it woke: the microphone opens, unless it is already open (W4: the word said again changes
        nothing) or the core does not talk with the device (its audio only serves calls). A `listen` opens only when
        the core asked it within `CONFIRM_S`; otherwise the device, listening on its side (W4), is told to sleep
        again, so it never streams to a core that drops its audio."""
        if by is Wake.LISTEN:
            confirm_by, self._confirm_by = self._confirm_by, None
            if confirm_by is None or time.monotonic() > confirm_by:
                logger.debug("satellite %s confirmed a listening nobody asked for, or too late", self._satellite.id)
                if not self.awake:
                    self._send(wire.SleepIntent(reason=SleepReason.NO_SPEECH))
                return
        if self.awake or not self._hears:
            return
        if not self._audio:
            logger.debug("satellite %s woke while its audio is down", self._satellite.id)
            self._send(wire.SleepIntent(reason=SleepReason.NO_SPEECH))
            return
        self.awake, self._turn, self._conversing = True, False, False
        self.talking = False  # what it reported before its wake is stale: it reports anew (W6)
        self._word = self._calls(word) if by is Wake.WORD else None
        satellite = self._satellite
        await self._journal.publish(SatelliteWoke(source=SOURCE, device_id=satellite.id, room=satellite.room, by=by,
                                                  word=word, score=score))  # fmt: skip
        if self.listener is not None and self.awake:  # not put back to sleep meanwhile
            await self.listener.woke(by)

    def _calls(self, word: str | None) -> WakeWord:
        """The household's word, and the one the device says it woke on: it may still listen for an earlier one."""
        household = self._wake_word()
        return household if word is None else replace(household, variants=(*household.variants, word))

    async def sleep(self, reason: Sleep) -> None:
        """The microphone closes; the device is told when the core decided it (closed, nothing said to it)."""
        if not self.awake:
            return
        self.awake = False
        if reason in _TOLD:
            self._send(wire.SleepIntent(reason=SleepReason(reason)))
        satellite = self._satellite
        await self._journal.publish(SatelliteSlept(source=SOURCE, device_id=satellite.id, room=satellite.room,
                                                   reason=reason, turn=self._turn))  # fmt: skip
        if self.listener is not None and not self.awake:  # not woken again meanwhile
            await self.listener.slept(reason)

    def converse(self) -> None:
        """A second turn is answered: the device gives the conversation its full attention, once per wake (W8)."""
        if not self.awake or self._conversing:
            return
        self._conversing = True
        self._send(wire.AttentionIntent())

    def listen(self) -> None:
        """Ask the device to hear the answer to the question just played (C9), when it hears and the household lets
        it. It is awake once it confirms (`wake` with `listen`)."""
        if self.awake or not self._hears or not self._awaits_answers():
            return
        self._send(wire.ListenIntent())
        self._confirm_by = time.monotonic() + CONFIRM_S

    async def audio(self, up: bool) -> None:
        """Its audio connection came up, or went down: the device sleeps then (W4)."""
        self._audio = up
        device, room = self._satellite.id, self._satellite.room
        if up:
            await self._journal.publish(SatelliteAudioConnected(source=SOURCE, device_id=device, room=room))
            return
        await self._journal.publish(
            SatelliteAudioDisconnected(source=SOURCE, device_id=device, room=room, reason=AudioEnd.CLOSED)
        )
        self._confirm_by = None  # a listening asked of the audio that went down is not taken by the next
        await self.sleep(Sleep.LOST)

    async def unreachable(self) -> None:
        """A new audio connection of the device did not come up in time: journaled, nothing else changes (an earlier
        one may still carry its audio)."""
        device, room = self._satellite.id, self._satellite.room
        await self._journal.publish(
            SatelliteAudioDisconnected(source=SOURCE, device_id=device, room=room, reason=AudioEnd.UNREACHABLE)
        )

    @property
    def called(self) -> bool:
        """The assistant was called since the wake: by hand, by the core (`listen`), or by a turn that opened with the
        word it woke on. Until then, what is heard may not be said to it."""
        return self._word is None

    def said(self, text: str, *, ended: bool) -> Said:
        """What a turn heard as `text` says to the assistant. Until it is called, only a turn that opens with the word
        is said to it for certain, from after the word: whoever said it called the assistant, and what came before
        was heard before the call (W3, `WakeWord.called`); the others are heard `aside`, kept as they were heard. Once
        a turn that opens with it ends, the call is made. Empty when they only called. `ended`: the turn ended."""
        word = self._word
        if word is None:
            return Said(text, aside=False)
        rest = word.called(text)
        if rest is None:
            return Said(text, aside=True)
        if ended:
            self._word = None
        return Said(rest, aside=False)

    def opened(self) -> None:
        """A turn was said to the assistant while the microphone is open."""
        self._turn = True
