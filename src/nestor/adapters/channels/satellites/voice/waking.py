"""The wake cycle inside a device's voice pipeline (C7, C8).

`WakeGate` sits right after the transport input. While the device sleeps, its audio stops there: it never reaches
the transcription, the turn detection or the voice recognition, so no turn opens. Awake, the audio goes on as before,
interruptions included. The gate also decides when the listening ends:

- a reply played to its end that asks nothing puts the device back to sleep (`intent.sleep {answered}`); one that
  asks a question keeps it listening;
- nobody speaking within `listen_s` of the wake, of such a question, or of a turn that brought no reply, puts it back
  to sleep too (`intent.sleep {no_speech}`), without a turn or a call to the model;
- an announcement played to its end that asks a question reopens the microphone for the answer (`intent.listen`),
  when it was said to the person known to be there and the household lets the device wait for answers (C9).

The person cutting the listening on the device, or the link going down, cuts a reply on its way, as speech over it
would. Each change goes down the pipeline as a `WakeFrame`, so the body shows it in order with the rest.
"""

import asyncio

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InputAudioRawFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor, FrameProcessorSetup

from nestor.adapters.channels.satellites.voice.embodiment import WakeFrame, asks
from nestor.adapters.channels.satellites.wake import Wakefulness, WakeListener
from nestor.modules.satellites import Sleep, Wake


class WakeGate(FrameProcessor, WakeListener):
    """Follows the device's `wake` for as long as its voice session runs."""

    def __init__(self, wake: Wakefulness, *, listen_s: float) -> None:
        super().__init__()
        self._wake, self._listen_s = wake, listen_s
        self._timer: asyncio.Task[None] | None = None
        self._reply: int | None = None  # the start frame's id of the reply on its way to the current turn
        self._questions: set[int] = set()  # the announcements whose answer may be heard, by their start frame's id
        self._bot_speaking = False

    @property
    def awake(self) -> bool:
        return self._wake.awake

    @property
    def quiet(self) -> bool:
        """Nobody talks with the assistant here, nor near the device (C9)."""
        return self._wake.quiet

    async def setup(self, setup: FrameProcessorSetup) -> None:
        await super().setup(setup)
        self._wake.listener = self
        if self._wake.awake:  # it woke between its audio coming up and this session starting
            await self.push_frame(WakeFrame(awake=True))
            await self._arm()

    async def cleanup(self) -> None:
        if self._wake.listener is self:
            self._wake.listener = None
        await self._disarm()
        await super().cleanup()

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, InputAudioRawFrame) and not self._wake.awake:
            return  # C7: asleep, nothing of the room goes further
        if direction is FrameDirection.UPSTREAM:
            if isinstance(frame, UserStartedSpeakingFrame) and self._wake.awake:
                self._wake.opened()
                self._reply = None  # a new turn: the reply to the previous one, if any, is cut
                await self._disarm()
            elif isinstance(frame, UserStoppedSpeakingFrame) and self._wake.awake and self._reply is None:
                await self._arm()  # a turn that brings no reply leaves the listening to run out
            elif isinstance(frame, BotStartedSpeakingFrame | BotStoppedSpeakingFrame):
                self._bot_speaking = isinstance(frame, BotStartedSpeakingFrame)
        await self.push_frame(frame, direction)

    async def answering(self, response: int) -> None:
        """A turn's reply, starting with the frame `response`, is on its way: the listening waits for it to be
        played."""
        self._reply = response
        await self._disarm()

    def hear_answer_to(self, response: int) -> None:
        """The announcement starting with the frame `response` is said to the person known to be there: should it end
        with a question, the room may be heard for the answer."""
        self._questions.add(response)

    async def played(self, response: int, text: str) -> None:
        """The response starting with the frame `response` was played to its end: the reply to the turn ends the
        listening unless it asks something; an announcement asking a question of the person known to be there opens
        it. Any other announcement leaves it as it is (one may end just as the device wakes)."""
        answerable = response in self._questions
        self._questions.clear()  # one at a time: an earlier one cut before its end is forgotten
        if response == self._reply:
            self._reply = None
            if not asks(text):
                await self._wake.sleep(Sleep.ANSWERED)
            elif self._wake.awake:
                await self.push_frame(WakeFrame(awake=True))
                await self._arm()
        elif answerable and asks(text):
            self._wake.listen()

    async def woke(self, by: Wake) -> None:
        if by is not Wake.LISTEN and self._bot_speaking:
            await self.broadcast_interruption()  # the word said over the assistant cuts it, as speech would
        await self.push_frame(WakeFrame(awake=True))
        await self._arm()

    async def slept(self, reason: Sleep) -> None:
        await self._disarm()
        self._reply = None
        if reason in (Sleep.CANCELLED, Sleep.LOST):
            await self.broadcast_interruption()  # the person cut it: a reply on its way stops
        await self.push_frame(WakeFrame(awake=False))

    async def _arm(self) -> None:
        await self._disarm()
        self._timer = self.create_task(self._no_speech(), name="no speech")

    async def _disarm(self) -> None:
        timer, self._timer = self._timer, None
        if timer is not None:
            await self.cancel_task(timer)

    async def _no_speech(self) -> None:
        await asyncio.sleep(self._listen_s)
        self._timer = None
        await self._wake.sleep(Sleep.NO_SPEECH)
