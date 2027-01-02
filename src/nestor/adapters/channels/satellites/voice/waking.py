"""The wake cycle inside a device's voice pipeline (C7, C8, W8).

`WakeGate` sits right after the transport input. While the device sleeps, its audio stops there: it never reaches
the transcription, the turn detection or the voice recognition, so no turn opens. Awake, the audio goes on. The gate
also decides when the conversation ends, and how far the device turns to it:

- once woken, someone must speak within `listen_s`, counted from the device's first audio to reach the core after
  the wake (`listen_s` plus `REACH_S` from the wake when none comes), and the window does not close while the device
  says someone speaks near it, for at most one more `listen_s` (a television keeps talking); otherwise it sleeps again
  (`intent.sleep {no_speech}`), without a turn or a call to the model. After a wake by the word, the audio starts
  before the word, whole (W3), and the device may have woken on another sound: until a turn opens with the word,
  the others are heard aside (`said`), the assistant may keep silent on them, and they never hold the window. A turn
  holds it as soon as its words so far open with the word (`HeardTurn`), without waiting for a pause. A turn
  that only called it opens nothing: the window goes on, and the next turn is said to the assistant;
- the window waits for what is said to the assistant for certain (`said`): a turn open before an answer, and every
  reply on its way to one (`_Reply`), whoever speaks meanwhile; it runs on with the time it had left, so a device never
  sleeps on a person waiting for an answer. A reply to a turn heard aside holds it only once it gives words;
- a quick action done, shown without a word, ends the exchange: the device sleeps at once (`intent.sleep {ended}`),
  unless another reply is on its way. The person says the word again to go on;
- an answer with words opens a discussion: the device is asked for its full attention as soon as it begins
  (`intent.attention`, once per wake, `replying`), and the conversation stays open once it was played. It ends with
  nothing said to the assistant (`no_speech`) after `question_s` when the answer asks the person something, after
  `idle_s` otherwise, or when the person or the model closes it (`end`, then `intent.sleep {ended}` once the goodbye is
  played; the person cutting it, or asking something more before, keeps it open). Only an answer opens the window
  again, one cut once heard in part too. What is heard now may not be said to the assistant (`answered`): a
  television, people talking to each other. Their speech does not stop the window: someone speaking when it runs out,
  or a reply on its way, holds it for at most one more `listen_s`, and a turn the assistant kept silent on lets it
  close. The turn open when the device sleeps ends there, said to nobody (`turns.py`);
- an announcement played to its end that asks a question reopens the microphone for the answer (`intent.listen`),
  when it was said to the person known to be there and the household lets the device wait for answers (C9).

The person cutting the listening on the device, or the link going down, cuts every reply on its way. Each change goes
down the pipeline as a `WakeFrame`, so the body shows it in order with the rest.
"""

import asyncio
import math
from dataclasses import dataclass, replace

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


@dataclass(slots=True)
class _Reply:
    """A reply on its way, from its turn to its end."""

    certain: bool  # its turn was said to the assistant for certain
    speaks: bool = False  # it gave words
    done: bool = False  # it gave the sign of a quick action done
    playing: bool = False  # its words started to be played
    closes: bool = False  # the conversation was closed by it


class WakeGate(FrameProcessor, WakeListener):
    """Follows the device's `wake` for as long as its voice session runs."""

    def __init__(self, wake: Wakefulness, *, listen_s: float, idle_s: float, question_s: float) -> None:
        super().__init__()
        self._wake, self._listen_s, self._idle_s, self._question_s = wake, listen_s, idle_s, question_s
        self._timer: asyncio.Task[None] | None = None  # the window running; awake without it, the window waits
        self._left_s = 0.0  # what is left of the window while it waits; past its end, how long it was held
        self._closes_at = 0.0  # while it runs: when it runs out, on the loop's clock
        self._first_audio = False  # the window starts with the device's first audio after its wake
        self._calls = False  # the turn open, if any, is said to the assistant for certain, as far as it was heard
        self._turn = False  # someone's turn is open
        self._replies: dict[int, _Reply] = {}  # on their way, by their start frame's id, in the order they are said
        self._after: float | Sleep | None = None  # what the last reply heard leaves: a window to answer, or sleep
        self.answered = False  # the assistant did since the wake: what is heard now may be people among themselves
        self._questions: set[int] = set()  # the announcements whose answer may be heard, by their start frame's id
        self._bot_speaking = False
        self._spoke_at = -math.inf  # when the core last heard someone stop speaking, on the loop's clock (inf: speaks)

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
            first = next(iter(self._replies.values()), None)  # replies are said one after the other
            if self._bot_speaking and first is not None and first.speaks:
                first.playing = True
        elif direction is FrameDirection.UPSTREAM and self._wake.awake:
            # the voice activity is heard before the turn opens, which may wait to know whose voice it is; once open,
            # the turn holds until it ends, past the pauses of a sentence left unfinished
            match frame:
                case UserStartedSpeakingFrame():
                    self._spoke_at, self._turn, self._calls = math.inf, True, self._wake.called
                    await self._settle()
                case VADUserStartedSpeakingFrame():
                    self._spoke_at = math.inf
                case UserStoppedSpeakingFrame():
                    self._spoke_at, self._turn = self._now(), False
                    await self._settle(at_least_s=TURN_S)  # its turn, if any, comes next
                case VADUserStoppedSpeakingFrame() if not self._turn:
                    self._spoke_at = self._now()
        await self.push_frame(frame, direction)

    async def said(self, text: str, *, ended: bool) -> Said:
        """What a turn transcribed as `text`, whole or so far, says to the assistant (`Wakefulness.said`), heard aside
        once the assistant answered (`answered`); `ended`, the turn ended. Until then, the turn open holds the window
        while what it says so far is said to the assistant for certain, and lets it run again once heard otherwise."""
        said = self._wake.said(text, ended=ended)
        if self.answered:
            return replace(said, aside=True)
        if self._turn:
            self._calls = not said.aside
            await self._settle()
        return said

    async def answering(self, response: int, *, aside: bool) -> None:
        """A reply to a turn, starting with the frame `response`, is on its way: the window waits for it to be played,
        unless the turn was heard `aside`."""
        self._replies[response] = _Reply(certain=not aside)
        if not aside:
            self._wake.opened()
        await self._settle()

    async def replying(self, response: int, *, done: bool) -> None:
        """The reply starting with the frame `response` gives its first words, or the sign of a quick action done
        (`done`): an answer, the window waits for it to be played. Words open a discussion: the device is asked for its
        full attention (W8)."""
        reply = self._replies.get(response)
        if reply is None:
            return
        reply.done, reply.speaks = reply.done or done, reply.speaks or not done
        await self._settle()
        if not done:
            self._wake.converse()

    async def left(self, response: int) -> None:
        """Nothing of the reply starting with the frame `response` will be heard: its turn was not said to the
        assistant, or another reply took its place."""
        if self._replies.pop(response, None) is not None:
            await self._go_on()

    async def cut(self, response: int) -> None:
        """The reply starting with the frame `response` was cut while it was heard: in part, it answered."""
        if self._replies.pop(response, None) is not None:
            self.answered, self._after = True, self._idle_s
            await self._go_on()

    def hear_answer_to(self, response: int) -> None:
        """The announcement starting with the frame `response` is said to the person known to be there: should it end
        with a question, the room may be heard for the answer."""
        self._questions.add(response)

    async def end(self) -> None:
        """The person, or the model, closed the conversation: the device sleeps once the reply on its way is played,
        at once without one. Speech that cuts it, or another reply after it, keeps the conversation open."""
        if self._replies:
            self._replies[next(reversed(self._replies))].closes = True
        else:
            await self._wake.sleep(Sleep.ENDED)

    async def played(self, response: int, text: str) -> None:
        """The response starting with the frame `response` was played to its end. A reply whose words were heard, or
        that gave the sign of a quick action done, answered its turn: the window opens again after words, longer when
        they ask the person something, and the device sleeps after an action alone, or when the conversation was closed.
        One that was not heard (the turn was not said to the assistant, or its speech failed) lets the window run on as
        it was. An announcement asking a question of the person known to be there opens the microphone. Any other
        announcement leaves it as it is (one may end just as the device wakes)."""
        answerable = response in self._questions
        self._questions.clear()  # one at a time: an earlier one cut before its end is forgotten
        reply = self._replies.pop(response, None)
        if reply is None:
            if answerable and asks(text):
                self._wake.listen()
            return
        self.answered = self.answered or reply.playing or reply.done
        if reply.closes or (reply.done and not reply.speaks):
            self._after = Sleep.ENDED
        elif reply.playing:
            self._after = self._question_s if asks(text) else self._idle_s
        if not self._replies and not isinstance(self._after, Sleep):
            await self.push_frame(WakeFrame(awake=True))  # the body listens again
        await self._go_on()

    async def woke(self, by: Wake) -> None:
        if by is not Wake.LISTEN and self._bot_speaking:
            await self.broadcast_interruption()  # the word said over the assistant cuts it
        self._forget()
        self._first_audio, self._spoke_at, self.answered = True, -math.inf, False
        await self.push_frame(WakeFrame(awake=True))
        await self._run(self._listen_s + REACH_S)  # until its first audio, which starts the window anew

    async def slept(self, reason: Sleep) -> None:
        await self._pause()
        self._forget()
        self._first_audio = False
        if reason in (Sleep.CANCELLED, Sleep.LOST):
            await self.broadcast_interruption()  # the person cut it: the replies on their way stop
        await self.push_frame(WakeFrame(awake=False))  # the turn open, if any, ends: said to nobody

    def _forget(self) -> None:
        self._replies.clear()
        self._turn, self._after = False, None

    def _waits(self) -> bool:
        """Whether the window waits: for an answer, or for a turn said to the assistant for certain before any."""
        if any(reply.certain or reply.speaks or reply.done for reply in self._replies.values()):
            return True
        return self._turn and self._calls and not self.answered

    async def _settle(self, *, at_least_s: float = -math.inf) -> None:
        """The window waits or runs, as things stand; running again, for `at_least_s` at least."""
        await (self._pause() if self._waits() else self._resume(at_least_s=at_least_s))

    async def _go_on(self) -> None:
        """A reply is over: once none is on its way, what the last one heard leaves, if any was; the window as it stood
        otherwise."""
        if self._replies or self._after is None:
            await self._settle()
            return
        after, self._after = self._after, None
        if isinstance(after, Sleep):
            await self._wake.sleep(after)
        else:
            await self._run(after)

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
        if self._replies:
            return True
        if not self.answered:
            return self._wake.talking
        return self._now() - self._spoke_at < TURN_S

    def _now(self) -> float:
        return asyncio.get_running_loop().time()
