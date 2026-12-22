"""The wake cycle inside a device's voice pipeline (C7, C8, W8).

`WakeGate` sits right after the transport input. While the device sleeps, its audio stops there: it never reaches
the transcription, the turn detection or the voice recognition, so no turn opens. Awake, the audio goes on as before,
interruptions included. The gate also decides when the conversation ends, and how far the device turns to it:

- once woken, someone must speak within `listen_s`, counted from the device's first audio to reach the core after
  the wake (`listen_s` plus `REACH_S` from the wake when none comes), and the window does not close while the device
  says someone speaks near it, for at most one more `listen_s` (a television keeps talking); otherwise it sleeps again
  (`intent.sleep {no_speech}`), without a turn or a call to the model. After a wake by the word, the audio starts
  before the word, whole (W3), and the device may have woken on another sound: until a turn opens with the word,
  the others are heard aside (`said`), the assistant may keep silent on them, and they never hold the window. A turn
  holds it as soon as its words so far open with the word (`HeardTurn`), without waiting for a pause. A turn
  that only called it opens nothing: the window goes on, and the next turn is said to the assistant;
- the window waits for a turn said to the assistant for certain (`said`): while it is open before an answer, while
  its reply is on its way or played (`_Exchange`), and while a turn that cut that reply before anything of it was
  heard goes on with it (the window then starts again); it runs on with the time it had left, so a device never
  sleeps on a person waiting for an answer. A turn heard aside holds it only once its reply gives words. A reply
  that gave words, or the sign of a quick action done, answered its turn; one cut once heard in part did too;
- the device is asked for its full attention (`intent.attention`, once per wake) as soon as the answer to a second
  turn begins (`replying`). A turn the assistant keeps silent on never turns it;
- once answered, the conversation stays open: it ends with nothing said to the assistant (`no_speech`) after
  `question_s` when the answer asks the person something, after `idle_s` otherwise, or when the person or the model
  closes it (`end`, then `intent.sleep {ended}` once the goodbye is played; the person speaking again before that
  keeps it open). Only an answer opens the window again. What is heard now may not be said to the assistant
  (`answered`): a television, people talking to each other. Their speech does not stop the window: someone speaking
  when it runs out, or a reply on its way, holds it for at most one more `listen_s`, and a turn the assistant kept
  silent on lets it close.
  The turn open when the device sleeps ends there, said to nobody (`turns.py`);
- an announcement played to its end that asks a question reopens the microphone for the answer (`intent.listen`),
  when it was said to the person known to be there and the household lets the device wait for answers (C9).

The person cutting the listening on the device, or the link going down, cuts a reply on its way, as speech over it
would. Each change goes down the pipeline as a `WakeFrame`, so the body shows it in order with the rest.
"""

import asyncio
import math
from dataclasses import replace
from enum import Enum, auto

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InputAudioRawFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor, FrameProcessorSetup

from nestor.adapters.channels.satellites.voice.embodiment import WakeFrame, asks
from nestor.adapters.channels.satellites.wake import Said, Wakefulness, WakeListener
from nestor.modules.satellites import Sleep, Wake

REACH_S = 2.0  # how late a device's first audio may reach the core after its wake
TURN_S = 1.0  # after speech, how long its turn may take to come (transcribed, then answered)
_TALKING_POLL_S = 0.1


class _Exchange(Enum):
    """Where the exchange with the device stands, while it is awake."""

    LISTENING = auto()  # the window runs
    TURN = auto()  # someone's turn is open
    PENDING = auto()  # a reply to a turn is on its way
    PLAYING = auto()  # and it started to be played


class WakeGate(FrameProcessor, WakeListener):
    """Follows the device's `wake` for as long as its voice session runs."""

    def __init__(self, wake: Wakefulness, *, listen_s: float, idle_s: float, question_s: float) -> None:
        super().__init__()
        self._wake, self._listen_s, self._idle_s, self._question_s = wake, listen_s, idle_s, question_s
        self._state = _Exchange.LISTENING
        self._timer: asyncio.Task[None] | None = None  # the window running; awake without it, the window waits
        self._left_s = 0.0  # what is left of the window while it waits; past its end, how long it was held
        self._closes_at = 0.0  # while it runs: when it runs out, on the loop's clock
        self._first_audio = False  # the window starts with the device's first audio after its wake
        self._reply: int | None = None  # pending or playing: the reply's start frame id
        self._turn: int | None = None  # and the turn it answers (the start frame id of the turn's first reply)
        self._done = False  # and it gave the sign of a quick action done
        self._first: int | None = None  # the first turn answered since the wake
        self._ending: int | None = None  # the conversation was closed by the reply starting with this frame's id
        self._questions: set[int] = set()  # the announcements whose answer may be heard, by their start frame's id
        self._bot_speaking = False
        self._spoke_at = -math.inf  # when the core last heard someone stop speaking, on the loop's clock (inf: speaks)

    @property
    def awake(self) -> bool:
        return self._wake.awake

    @property
    def answered(self) -> bool:
        """The assistant answered since the wake: what is heard now may be people talking to each other."""
        return self._first is not None

    @property
    def quiet(self) -> bool:
        """Nobody talks with the assistant here, nor near the device (C9)."""
        return self._wake.quiet

    async def setup(self, setup: FrameProcessorSetup) -> None:
        await super().setup(setup)
        self._wake.listener = self
        if self._wake.awake:  # it woke between its audio coming up and this session starting
            await self.woke(Wake.MANUAL)

    async def cleanup(self) -> None:
        if self._wake.listener is self:
            self._wake.listener = None
        await self._pause()
        await super().cleanup()

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, InputAudioRawFrame):
            if not self._wake.awake:
                return  # C7: asleep, nothing of the room goes further
            if self._first_audio:
                self._first_audio = False
                await self._run(self._listen_s)
        elif isinstance(frame, BotStartedSpeakingFrame | BotStoppedSpeakingFrame):
            self._bot_speaking = isinstance(frame, BotStartedSpeakingFrame)
            if self._bot_speaking and self._state is _Exchange.PENDING:
                self._state = _Exchange.PLAYING
        elif direction is FrameDirection.UPSTREAM and self._wake.awake:
            # the voice activity is heard before the turn opens, which may wait to know whose voice it is; once open,
            # the turn holds until it ends, past the pauses of a sentence left unfinished
            match frame:
                case UserStartedSpeakingFrame():
                    self._spoke_at = math.inf
                    await self._opened()
                case VADUserStartedSpeakingFrame():
                    self._spoke_at = math.inf
                case UserStoppedSpeakingFrame():
                    self._spoke_at = self._now()
                    if self._state is _Exchange.TURN:  # not answered yet (`answering`)
                        self._state = _Exchange.LISTENING
                        if self._timer is None:  # the window waited for it
                            await self._resume(at_least_s=TURN_S)  # its turn, if any, comes next
                case VADUserStoppedSpeakingFrame() if self._state is not _Exchange.TURN:
                    self._spoke_at = self._now()
        await self.push_frame(frame, direction)

    async def said(self, text: str, *, ended: bool) -> Said:
        """What a turn transcribed as `text`, whole or so far, says to the assistant (`Wakefulness.said`), heard aside
        once the assistant answered (`answered`); `ended`, the turn ended. Until then, the turn open holds the window
        while what it says so far is said to the assistant for certain, and lets it run again once heard otherwise."""
        said = self._wake.said(text, ended=ended)
        if self.answered:
            return replace(said, aside=True)
        if self._state is _Exchange.TURN:
            await (self._resume() if said.aside else self._pause())
        return said

    async def answering(self, response: int, turn: int, *, aside: bool) -> None:
        """The reply to `turn` (the start frame id of the turn's first reply), starting with the frame `response`, is
        on its way: the window waits for it to be played, unless the turn was heard `aside`."""
        if self._state is _Exchange.PLAYING:  # it cut the reply playing (an interruption), heard in part
            self._answer()
        self._state, self._reply, self._turn, self._done = _Exchange.PENDING, response, turn, False
        if not aside:
            self._wake.opened()
            await self._pause()

    async def replying(self, response: int, *, done: bool) -> None:
        """The reply starting with the frame `response` gives its first words, or the sign of a quick action done
        (`done`): an answer, the window waits for it to be played. The answer to a second turn since the wake asks
        the device for its full attention (W8)."""
        if response != self._reply:
            return
        self._done = self._done or done
        await self._pause()
        if self.answered and self._turn != self._first:
            self._wake.converse()

    def hear_answer_to(self, response: int) -> None:
        """The announcement starting with the frame `response` is said to the person known to be there: should it end
        with a question, the room may be heard for the answer."""
        self._questions.add(response)

    async def end(self) -> None:
        """The person, or the model, closed the conversation: the device sleeps once the reply on its way is played,
        at once without one. The person speaking again before keeps it open."""
        self._ending = self._reply
        if self._reply is None:
            await self._wake.sleep(Sleep.ENDED)

    async def played(self, response: int, text: str) -> None:
        """The response starting with the frame `response` was played to its end. The reply to the turn that was heard,
        or gave the sign of a quick action done, answered it: the window opens again, longer when it asks the person
        something, unless the conversation was closed. One that was not (the turn was not said to the assistant, or its
        speech failed) lets the window run on as it was. An announcement asking a question of the person known
        to be there opens the microphone. Any other announcement leaves it as it is (one may end just as the device
        wakes)."""
        answerable = response in self._questions
        self._questions.clear()  # one at a time: an earlier one cut before its end is forgotten
        if response != self._reply:
            if answerable and asks(text):
                self._wake.listen()
            return
        heard, self._state, self._reply = self._state is _Exchange.PLAYING, _Exchange.LISTENING, None
        if self._ending == response:
            await self._wake.sleep(Sleep.ENDED)
            return
        await self.push_frame(WakeFrame(awake=True))  # the body listens again
        if heard or self._done:
            self._answer()
            await self._run(self._question_s if asks(text) else self._idle_s)
        else:
            await self._resume()

    async def woke(self, by: Wake) -> None:
        if by is not Wake.LISTEN and self._bot_speaking:
            await self.broadcast_interruption()  # the word said over the assistant cuts it, as speech would
        self._state, self._reply, self._first, self._ending = _Exchange.LISTENING, None, None, None
        self._first_audio, self._spoke_at = True, -math.inf
        await self.push_frame(WakeFrame(awake=True))
        await self._run(self._listen_s + REACH_S)  # until its first audio, which starts the window anew

    async def slept(self, reason: Sleep) -> None:
        await self._pause()
        self._state, self._reply, self._first_audio = _Exchange.LISTENING, None, False
        if reason in (Sleep.CANCELLED, Sleep.LOST):
            await self.broadcast_interruption()  # the person cut it: a reply on its way stops
        await self.push_frame(WakeFrame(awake=False))  # the turn open, if any, ends: said to nobody

    async def _opened(self) -> None:
        """Someone's turn opens, cutting the reply on its way, if any: heard in part, it answered."""
        cut, self._state, self._reply, self._ending = self._state, _Exchange.TURN, None, None
        if cut is _Exchange.PLAYING:
            self._answer()
            await self._run(self._idle_s)
        elif cut is _Exchange.PENDING:  # nothing of it heard: this turn goes on with it
            if self._timer is None:  # and the window waits for it, then starts again
                self._left_s = max(self._left_s, 0.0)
        elif not self.answered and self._wake.called:
            await self._pause()  # said to the assistant: the window waits for it

    def _answer(self) -> None:
        if self._first is None:
            self._first = self._turn

    async def _run(self, window_s: float) -> None:
        """A new window of `window_s` from now."""
        await self._pause()
        self._left_s = window_s
        await self._resume()

    async def _resume(self, *, at_least_s: float = -math.inf) -> None:
        """The window runs again from where it stood (`at_least_s` from now at least), unless it already runs."""
        if self._timer is not None or not self._wake.awake:
            return
        self._closes_at = self._now() + max(self._left_s, at_least_s)
        self._timer = self.create_task(self._close(), name="no speech")

    async def _pause(self) -> None:
        """The window waits, keeping what is left of it."""
        timer, self._timer = self._timer, None
        if timer is not None:
            self._left_s = self._closes_at - self._now()
            await self.cancel_task(timer)

    async def _close(self) -> None:
        await asyncio.sleep(max(0.0, self._closes_at - self._now()))
        held_until = self._closes_at + self._listen_s
        # someone speaks, whose turn may be said to the assistant; not for ever: a television talks on
        while self._heard() and self._now() < held_until:
            await asyncio.sleep(_TALKING_POLL_S)
        self._timer = None
        await self._wake.sleep(Sleep.NO_SPEECH)

    def _heard(self) -> bool:
        """A reply is on its way, which may answer; before an answer, the device hears someone the core does not hear
        yet; after one, the core hears someone speak, or did a moment ago: their turn may still open and end."""
        if self._state is _Exchange.PENDING:
            return True
        if not self.answered:
            return self._wake.talking
        return self._now() - self._spoke_at < TURN_S

    def _now(self) -> float:
        return asyncio.get_running_loop().time()
