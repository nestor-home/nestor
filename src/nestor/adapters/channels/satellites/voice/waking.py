"""The wake cycle inside a device's voice pipeline (C7, C8, W8).

`WakeGate` sits right after the transport input. While the device sleeps, its audio stops there: it never reaches
the transcription, the turn detection or the voice recognition, so no turn opens. Awake, the audio goes on as before,
interruptions included. The gate also decides when the conversation ends, and how far the device turns to it:

- once woken, someone must speak within `listen_s`, counted from the device's first audio to reach the core after
  the wake (`listen_s` plus `REACH_S` from the wake when none comes), and the window does not close while the device
  says someone speaks near it, for at most one more `listen_s` (a television keeps talking); otherwise it sleeps again
  (`intent.sleep {no_speech}`), without a turn or a call to the model. The first turn after a wake is said to the
  assistant: the window waits for it to end and be answered. After a wake by the word, the audio starts with the word,
  whole (W3): the word said at the start of that turn is not said to the assistant (`said`), and a turn that only
  called it opens nothing: the window goes on;
- the device is asked for its full attention (`intent.attention`, once per wake) as soon as the answer to a second
  turn begins (`replying`): its first words or the sign of a quick action done. A turn the
  assistant keeps silent on never turns it;
- once answered, the conversation stays open: it ends with nothing said to the assistant (`no_speech`) after
  `question_s` when the answer asks the person something, after `idle_s` otherwise (a wordless acknowledgement
  too), or when the person or the model closes it (`end`, then `intent.sleep {ended}` once the goodbye is
  played; the person speaking again before that keeps it open). Only an answer opens the window again. What is heard
  now may not be said to the assistant (`answered`): a television, people talking to each other. Their speech does
  not stop the window: someone speaking when it runs out holds it for at most one more `listen_s`, long enough for a
  turn said to the assistant to end and be answered, and a turn the assistant kept silent on lets it close. Speech
  told to be another voice than the one the conversation follows (`VoiceToldFrame`) holds nothing;
- an announcement played to its end that asks a question reopens the microphone for the answer (`intent.listen`),
  when it was said to the person known to be there and the household lets the device wait for answers (C9).

The person cutting the listening on the device, or the link going down, cuts a reply on its way, as speech over it
would. Each change goes down the pipeline as a `WakeFrame`, so the body shows it in order with the rest.
"""

import asyncio
import math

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
from nestor.adapters.channels.satellites.voice.listener import VoiceToldFrame
from nestor.adapters.channels.satellites.wake import Wakefulness, WakeListener
from nestor.modules.satellites import Sleep, Wake

REACH_S = 2.0  # how late a device's first audio may reach the core after its wake
TURN_S = 1.0  # after speech, how long its turn may take to come (transcribed, then answered)
_TALKING_POLL_S = 0.1


class WakeGate(FrameProcessor, WakeListener):
    """Follows the device's `wake` for as long as its voice session runs."""

    def __init__(self, wake: Wakefulness, *, listen_s: float, idle_s: float, question_s: float) -> None:
        super().__init__()
        self._wake, self._listen_s, self._idle_s, self._question_s = wake, listen_s, idle_s, question_s
        self._timer: asyncio.Task[None] | None = None
        self._closes_at: float | None = None  # when the window runs out, on the loop's clock, paused or not
        self._first_audio = False  # the window starts with the device's first audio after its wake
        self._answered = False  # a reply was played since the wake: the device's own speech report no longer holds
        self._reply: int | None = None  # the start frame's id of the reply on its way to the current turn
        self._replied: int | None = None  # the last reply that gave words or the sign of a quick action done
        self._ending: int | None = None  # the conversation was closed by the reply starting with this frame's id
        self._questions: set[int] = set()  # the announcements whose answer may be heard, by their start frame's id
        self._in_turn = False  # a user turn opened and has not ended
        self._first: int | None = None  # the first turn answered since the wake (`replying`)
        self._bot_speaking = False
        self._spoke_at = -math.inf  # when the core last heard someone stop speaking, on the loop's clock (inf: speaks)
        self._other = False  # the speech being heard is another voice than the one followed: it holds nothing

    @property
    def awake(self) -> bool:
        return self._wake.awake

    @property
    def answered(self) -> bool:
        """The assistant answered since the wake: what is heard now may be people talking to each other."""
        return self._answered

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
        elif direction is FrameDirection.UPSTREAM:
            # the voice activity is heard before the turn opens, which may wait to know whose voice it is; once open,
            # the turn holds until it ends, past the pauses of a sentence left unfinished
            match frame:
                case VADUserStartedSpeakingFrame() | UserStartedSpeakingFrame():
                    self._spoke_at, self._other = math.inf, False
                    self._in_turn = self._in_turn or isinstance(frame, UserStartedSpeakingFrame)
                case UserStoppedSpeakingFrame():
                    self._spoke_at, self._in_turn = loop_now(), False
                case VoiceToldFrame(other=True) if not self._in_turn:
                    self._spoke_at, self._other = -math.inf, True
                case VADUserStoppedSpeakingFrame() if not self._in_turn and not self._other:
                    self._spoke_at = loop_now()
            if isinstance(frame, UserStartedSpeakingFrame) and self._wake.awake:
                cut = self._reply is not None
                heard = cut and self._bot_speaking  # its reply, heard in part, answered: the window opens again
                self._answered = self._answered or heard
                self._reply = self._ending = None  # a new turn: the reply to the previous one, if any, is cut
                if not self._answered:
                    await self._pause()  # the first turn is said to the assistant: the window waits for it
                elif heard:
                    await self._run(self._idle_s)
                elif cut:  # the reply it cut, nothing of it heard, held the window: it runs on as it was
                    await self._resume()
            elif isinstance(frame, UserStoppedSpeakingFrame) and self._wake.awake:
                if self._reply is None and not self._answered:
                    await self._resume(at_least_s=TURN_S)  # its turn, if any, comes next (`answering`)
            elif isinstance(frame, BotStartedSpeakingFrame | BotStoppedSpeakingFrame):
                self._bot_speaking = isinstance(frame, BotStartedSpeakingFrame)
        await self.push_frame(frame, direction)

    def said(self, text: str) -> str:
        """What a turn transcribed as `text` says to the assistant (`Wakefulness.said`)."""
        return self._wake.said(text)

    async def answering(self, response: int) -> None:
        """A turn's reply, starting with the frame `response`, is on its way: the window waits for it to be played."""
        self._wake.opened()
        self._reply = response
        await self._pause()

    def replying(self, response: int, turn: int) -> None:
        """The reply starting with the frame `response` gives its first words, or the sign of a quick action done: it
        answers its turn (the start frame's id of the turn's first reply). The answer to a second turn since the wake
        asks the device for its full attention (W8)."""
        self._replied = response
        if self._first is None:
            self._first = turn
        elif turn != self._first:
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
        """The response starting with the frame `response` was played to its end. The reply to the turn opens the
        window again, longer when it asks the person something, unless it said nothing (the turn was not said to the
        assistant: the window runs on as it was) or the conversation was closed. An announcement asking a question of
        the person known to be there opens the microphone. Any other announcement leaves it as it is (one may end just
        as the device wakes)."""
        answerable = response in self._questions
        self._questions.clear()  # one at a time: an earlier one cut before its end is forgotten
        if response == self._reply:
            self._reply = None
            if self._ending == response:
                await self._wake.sleep(Sleep.ENDED)
            elif response == self._replied:
                self._answered = True
                await self.push_frame(WakeFrame(awake=True))
                await self._run(self._question_s if asks(text) else self._idle_s)
            else:
                await self._resume()
        elif answerable and asks(text):
            self._wake.listen()

    async def woke(self, by: Wake) -> None:
        if by is not Wake.LISTEN and self._bot_speaking:
            await self.broadcast_interruption()  # the word said over the assistant cuts it, as speech would
        self._first_audio, self._answered, self._ending, self._spoke_at = True, False, None, -math.inf
        self._first = None
        await self.push_frame(WakeFrame(awake=True))
        await self._run(self._listen_s + REACH_S)  # until its first audio, which starts the window anew

    async def slept(self, reason: Sleep) -> None:
        await self._pause()
        self._closes_at, self._first_audio, self._reply = None, False, None
        if reason in (Sleep.CANCELLED, Sleep.LOST):
            await self.broadcast_interruption()  # the person cut it: a reply on its way stops
        await self.push_frame(WakeFrame(awake=False))

    async def _run(self, window_s: float) -> None:
        """A new window of `window_s` from now."""
        await self._pause()
        self._closes_at = loop_now() + window_s
        await self._resume()

    async def _resume(self, *, at_least_s: float = 0.0) -> None:
        """The window runs again, to where it stood (`at_least_s` from now at least)."""
        if self._closes_at is None or not self._wake.awake:
            return
        await self._pause()
        self._closes_at = max(self._closes_at, loop_now() + at_least_s)
        self._timer = self.create_task(self._close(), name="no speech")

    async def _pause(self) -> None:
        timer, self._timer = self._timer, None
        if timer is not None:
            await self.cancel_task(timer)

    async def _close(self) -> None:
        assert self._closes_at is not None
        await asyncio.sleep(max(0.0, self._closes_at - loop_now()))
        held_until = self._closes_at + self._listen_s
        # someone speaks, whose turn may be said to the assistant; not for ever: a television talks on
        while self._heard() and loop_now() < held_until:
            await asyncio.sleep(_TALKING_POLL_S)
        self._timer = None
        await self._wake.sleep(Sleep.NO_SPEECH)

    def _heard(self) -> bool:
        """Before an answer, the device hears someone the core does not hear yet; after one, the core hears someone
        speak, or did a moment ago: their turn may still open and end."""
        if not self._answered:
            return self._wake.talking
        return loop_now() - self._spoke_at < TURN_S


def loop_now() -> float:
    """The running loop's clock, which the windows and timers of the voice pipeline count on."""
    return asyncio.get_running_loop().time()
