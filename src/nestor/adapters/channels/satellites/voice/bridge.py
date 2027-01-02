"""Where the voice pipeline meets the assistant.

The assistant is not a Pipecat service: it lives behind the `Assistant` port. `AssistantBridge`
takes its place in the pipeline. For each user turn it streams the assistant's reply as LLM text
frames, so that the synthesis and the eager sentence flush work as with a language model. Turns only reach the
assistant while the device is awake (`WakeGate`), and announcements wait until it sleeps and nobody speaks near it.

What speech does to an answer on its way depends on what was heard of it, as `PlayedText` behind the speaker reports:

- heard, in part: the speech cuts it, and the reply is told what was heard;
- not heard yet: the speech leaves it alone, whoever speaks. The turn it opens, once it ends, is put to the reply
  (`Reply.continued`), which the assistant completes or follows with what was added, or leaves as it is when the words
  were not said to it. Meanwhile its words wait for the floor, `FLOOR_S` at most, those the synthesis already has
  taken back; the sign of an action done does not wait.
- the device asleep: an answer still on its way is cut, nothing is said to a room that no longer listens.

A turn is answered from its first pause (a speculative `LLMContextFrame`, `turns.py`): the reply is provisional
(`Assistant.respond(provisional=True)`), nothing of it reaches the synthesis until the turn ends with it still standing
(the aggregator's `LLMContextUserTurnFrame`, ordered with the turn's frames), which confirms it. The stop strategy
withdraws it otherwise (`UserTurnResponseCancelFrame`), and the turn's own `LLMContextFrame` follows.

Words recognised as an action at a pause (`Reply.recognised`) are a request by themselves, whatever Smart Turn says: a
reply withdrawn on them is kept. What is said next, by anyone, may complete them: recognised too at a later pause, the
longer words take their place. Otherwise the first stand, at once, or `stands_s` after their pause even if someone
still speaks, and the rest of the turn is put to the assistant as a turn of its own.
"""

import asyncio
import logging
import math
from collections import Counter, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InterimTranscriptionFrame,
    InterruptionFrame,
    LLMContextFrame,
    LLMContextUserTurnFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TranscriptionFrame,
    TTSTextFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
    UserTurnResponseCancelFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor, FrameProcessorSetup

from nestor.adapters.channels.satellites.voice.embodiment import WakeFrame, words_in
from nestor.adapters.channels.satellites.voice.listener import VoiceListener
from nestor.adapters.channels.satellites.voice.turns import WORDS_S
from nestor.adapters.channels.satellites.voice.waking import WakeGate
from nestor.adapters.channels.satellites.wake import Said
from nestor.core import ProviderError
from nestor.core.i18n import Locale
from nestor.modules.channels import Address, Assistant, InboundMessage, Medium, Reply, Signal

logger = logging.getLogger(__name__)

PROVIDER = "voice"
_POLL_S = 0.05
_SETTLE_S = 0.1  # after someone's turn ended, how long it may take to reach the bridge
# how long the first words of an answer wait for people to stop speaking, not measured: room for the person to add
# something, but a television never stops
FLOOR_S = 3.0


class PlayedText(FrameProcessor):
    """Placed after the transport output, where text arrives only once its audio has been played.

    It follows one response at a time (from its start frame): the words played so far, and whether
    its end has been played too; `ended` hears each response played to its end: its start frame's id, its words.
    """

    def __init__(self, ended: Callable[[int, str], Awaitable[None]]) -> None:
        super().__init__()
        self._ended = ended
        self._response: int | None = None
        self._words: list[str] = []
        self._finished: deque[int] = deque(maxlen=8)  # the latest ones: few are on their way at once

    def heard(self, response: int) -> str:
        """What the user heard of `response` (its start frame's id)."""
        return " ".join(self._words) if response == self._response else ""

    def finished(self, response: int) -> bool:
        """Whether `response` was played to the end."""
        return response in self._finished

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMFullResponseStartFrame):
            self._response, self._words = frame.id, []
        elif isinstance(frame, TTSTextFrame) and (word := frame.text.strip()):
            self._words.append(word)
        elif isinstance(frame, LLMFullResponseEndFrame) and self._response is not None:
            self._finished.append(self._response)
            await self._ended(self._response, " ".join(self._words))
        await self.push_frame(frame, direction)


class HeardTurn(FrameProcessor):
    """Placed after the transcription: what the turn was heard to say so far, from its transcriptions (committed, then
    the partial one, when the transcription gives partial ones).

    - Its language, of the household's (`recognised`): the one most of its words were heard in.
    - Its words, as they come, tell the gate whether the turn calls the assistant (`WakeGate.said`): a call said
      without a pause holds the window from its first words, not from its first pause. The words so far decide: a
      partial transcription written otherwise later no longer calls it, as the turn's end will not.

    A turn's words are counted from the first transcription after the last turn ended (`UserStoppedSpeakingFrame`,
    which the user aggregator sends back upstream), and stay until the next one: the turn is answered after it ended.
    Not from when a turn starts: while the device speaks, a turn starts on a transcription that already went by.

    Speech not transcribed yet as the device falls asleep was said to nobody: its words stop here, even when they come
    once the device woke again."""

    def __init__(self, recognised: Callable[[str | None], Locale | None], gate: WakeGate) -> None:
        super().__init__()
        self._recognised, self._gate = recognised, gate
        self._words: Counter[Locale] = Counter()
        self._committed: list[str] = []  # the turn's committed transcriptions
        self._ended = False  # the turn counted ended: the next transcription starts another
        self._speaking = self._untranscribed = False  # someone speaks; words of theirs are still to come
        self._stale_until = -math.inf  # what comes until then, on the loop's clock, was said before the sleep

    def heard(self) -> Locale | None:
        """The language of the turn, so far or that just ended; `None` while no transcription said one."""
        return self._words.most_common(1)[0][0] if self._words else None

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, UserStoppedSpeakingFrame):
            self._ended = True
        elif isinstance(frame, VADUserStartedSpeakingFrame):
            self._speaking = self._untranscribed = True
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self._speaking = False
        elif isinstance(frame, WakeFrame) and not frame.awake:
            self._stale_until = asyncio.get_running_loop().time() + WORDS_S if self._untranscribed else -math.inf
        elif isinstance(frame, TranscriptionFrame | InterimTranscriptionFrame):
            stale = asyncio.get_running_loop().time() < self._stale_until
            if isinstance(frame, TranscriptionFrame):
                self._untranscribed, self._stale_until = self._speaking, -math.inf
            if stale:
                return
            if self._ended:
                self._words, self._committed, self._ended = Counter(), [], False
            so_far = [*self._committed, frame.text]
            if isinstance(frame, TranscriptionFrame):
                self._committed = so_far
                if language := self._recognised(frame.language):
                    self._words[language] += words_in(frame.text)
            await self._gate.said(" ".join(so_far), ended=False)
        await self.push_frame(frame, direction)


@dataclass(slots=True, eq=False)
class _Answer:
    """A reply on its way to the speaker, which `start` identifies, read by `stream` from the start: a provisional one
    gives nothing before it is confirmed. `text`: what it wrote so far; `saying`: it went to the synthesis, and was not
    taken back; `written`: to its end. It gives way to people speaking until `yields_until`, on the loop's clock."""

    reply: Reply
    start: LLMFullResponseStartFrame
    stream: asyncio.Task[None] = field(init=False)
    text: list[str] = field(default_factory=list)
    saying: bool = False
    written: bool = False
    yields_until: float = math.inf


@dataclass(slots=True, eq=False)
class _Speculation:
    """A turn heard to a pause, which may not be over, and the reply started on it: none when only the turn's end tells,
    as when an earlier reply is still to be heard, which it is put to. `heard`: every word of the turn so far; `text`:
    those not answered yet; `said`: what they say to the assistant. `recognised`: as an action, once known; done `due`
    at the latest, on the loop's clock, by `standing`."""

    heard: str
    text: str = ""
    said: Said | None = None
    due: float = math.inf
    answer: _Answer | None = None
    recognised: bool | None = None
    standing: asyncio.Task[None] | None = None


class AssistantBridge(FrameProcessor):
    """Turns each user turn into a message for the assistant and streams its reply to the synthesis.

    - Whoever speaks to the awake device is answered: a satellite is a place. Each turn names the device that heard it
      (`device`), its surface, and the language it was heard in (`heard`). `listener`, when voices are recognised,
      says who it was.
    - Replies are said one after the other. One that was not heard yet goes on while people speak, and takes what the
      next turn adds (`Reply.continued`); speech over one that is heard cuts it, with the text played so far.
    - After a wake by the word, a turn that opens with it is said to the assistant from after the word (W3), and one
      that only called it is not: the body listens for the request. Until one does, turns are heard aside
      (`InboundMessage.aside`, `WakeGate.said`): the wake may have been false.
    - What a turn will look things up with starts while its voice is recognised (`Assistant.anticipate`).
    - A turn is answered from its first pause, provisionally: the reply goes out once the turn ends on the same words,
      and is dropped when the turn goes on, unless they were recognised as an action, which stands (`stands_s`).
    - `announce` speaks an unprompted message once the device has been asleep, with nobody speaking near it
      and nothing playing, for `quiet_s`.
    - The reply's signals (`Signal`) are shown by `signal`, on the device, at once: done, failed.
    - A reply's first words, or the sign of a quick action done, tell the gate (`replying`), which turns the device to
      the conversation or lets it sleep.
    - `shown`, when given, receives the words of each reply and announcement as they go to the
      synthesis (a satellite with a screen shows what it says).
    """

    def __init__(
        self,
        assistant: Assistant,
        *,
        address: Address,
        device: str,
        played: PlayedText,
        gate: WakeGate,
        heard: HeardTurn,
        listener: VoiceListener | None = None,
        quiet_s: float = 0.5,
        stands_s: float = 1.5,
        shown: Callable[[str], None] | None = None,
        signal: Callable[[Signal], None] | None = None,
    ) -> None:
        super().__init__()
        self._signal = signal
        self._assistant = assistant
        self._address, self._device, self._listener = address, device, listener
        self._shown = shown
        self._played = played
        self._gate = gate
        self._heard = heard
        self._quiet_s, self._stands_s = quiet_s, stands_s
        self._answers: dict[int, _Answer] = {}  # on their way, by their start frame's id, in the order they are said
        self._deciding = False  # a turn that ended is being put to the assistant
        self._taken_until = -math.inf  # the floor is someone's, on the loop's clock (inf: their turn is open)
        self._speculation: _Speculation | None = None  # the turn heard to a pause, answered ahead
        self._kept: list[_Speculation] = []  # with a reply not confirmed yet, the withdrawn ones that may stand too
        self._settling = asyncio.Lock()  # what becomes of them: as the turn goes on, or once one is due
        self._turn = ""  # the turn heard, by its timestamp, and its words that were answered before it ended
        self._stood = ""
        self._paused_at = -math.inf  # the last pause, on the loop's clock
        self._bot_speaking = False
        self._speaking = asyncio.Lock()  # a response's frames are never interleaved with another's
        self._announcements: asyncio.Queue[tuple[str, bool, asyncio.Future[None]]] = asyncio.Queue()

    async def announce(self, text: str, *, listen: bool = False) -> None:
        """Speak `text` when nobody is speaking; returns once it is on its way to the synthesis. `listen`: the room
        may be heard for the answer, should it end with a question."""
        spoken = asyncio.get_running_loop().create_future()
        self._announcements.put_nowait((text, listen, spoken))
        await spoken

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            text = _last_user_text(frame.context)
            frame.context.set_messages([])  # the conversation lives in the assistant, not in the pipeline
            async with self._settling:
                await (self._speculate(text) if frame.speculation else self._on_turn(text))
            return
        if isinstance(frame, LLMContextUserTurnFrame):
            async with self._settling:
                if frame.timestamp != self._turn:
                    self._turn, self._stood = frame.timestamp, ""
                if not frame.speculation:
                    await self._turn_ended(frame.text.strip())
        elif isinstance(frame, UserTurnResponseCancelFrame):
            await self._withdraw()
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self._paused_at = self._now()
        elif isinstance(frame, UserStartedSpeakingFrame):
            self._taken_until = math.inf
            await self.push_frame(frame, direction)
            await self._speak_over()
            return
        elif isinstance(frame, UserStoppedSpeakingFrame):
            self._taken_until = self._now() + _SETTLE_S  # the turn follows, unless it had no words
        elif isinstance(frame, InterruptionFrame):  # the person cut it all, by the word or on the device
            await self._forget()
            await self._cut(self._on_their_way(), frame)
            return
        elif isinstance(frame, BotStartedSpeakingFrame | BotStoppedSpeakingFrame):
            self._bot_speaking = isinstance(frame, BotStartedSpeakingFrame)
        elif isinstance(frame, WakeFrame) and not frame.awake:
            await self._forget()
            self._taken_until = -math.inf  # the turn open ended, said to nobody
            if on_their_way := self._on_their_way():  # only those that did not hold it awake
                await self._cut(on_their_way, InterruptionFrame())
        await self.push_frame(frame, direction)

    async def setup(self, setup: FrameProcessorSetup) -> None:
        await super().setup(setup)
        self._announcer = self.create_task(self._announce_when_quiet())

    async def cleanup(self) -> None:
        await self.cancel_task(self._announcer)
        while not self._announcements.empty():
            _abandon(self._announcements.get_nowait()[2])
        await self._forget()
        await self._cut(self._on_their_way())
        await super().cleanup()

    async def _on_turn(self, heard: str) -> None:
        """Answer a turn that ended, with the reply nothing of which was heard yet, if any: what the turn adds to it
        takes its place, and what was not said to the assistant leaves it alone."""
        if self._kept:  # words of it may stand, without the rest
            await self._speculate(heard)
            if await self._confirmed():
                return
        await self._forget()
        text, self._stood = self._rest(heard), ""
        if heard and not text:  # answered already
            return
        self._taken_until = -math.inf
        said = await self._ended(text)
        if said is None:
            return
        start = LLMFullResponseStartFrame()
        reply = earlier = None
        self._deciding = True  # nothing more is heard until it is known what becomes of it
        try:
            await self._gate.answering(start.id, aside=said.aside)
            message = await self._message(said.text, aside=said.aside)
            earlier = self._unheard()
            if earlier is not None and earlier.saying:  # it must not be heard while it is asked
                await self._take_back(earlier)
            reply = self._assistant.respond(message) if earlier is None else await earlier.reply.continued(message)
            if reply is not None:
                self._answers[start.id] = self._answering(reply, start)
        except Exception:
            self._failed(said)
        finally:
            self._deciding = False
            if reply is None:  # nobody answers: the device is not kept awake for it
                await self._gate.left(start.id)
        if reply is None:
            return
        if earlier is not None:
            await self._replace(earlier)
        if not self._gate.awake:  # asleep meanwhile
            await self._cut([self._answers[start.id]])

    def _failed(self, said: Said) -> None:
        """The assistant broke on a turn: logged, and shown unless the turn may not have been said to it."""
        logger.exception("voice: the assistant failed to answer in %s", self._address)
        if not said.aside:
            self._signalled(Signal.FAILED)

    async def _speculate(self, heard: str) -> None:
        """Answer a turn heard to a pause, provisionally, unless an earlier reply is still to be heard. The same words
        again keep the reply started on them."""
        await self._withdraw()
        self._speculation = next((kept for kept in self._kept if kept.heard == heard), None)
        if self._speculation is not None:
            return
        self._speculation = speculation = _Speculation(heard, due=self._paused_at + self._stands_s)
        if not (text := self._rest(heard)):
            return
        said = await self._gate.said(text, ended=False)
        if not said.text or not self._gate.awake:  # its end tells (`_on_turn`)
            return
        if self._unheard() is not None:
            return  # only the turn's end is put to that reply
        speculation.text, speculation.said = text, said
        self._kept.append(speculation)
        message = await self._message(said.text, aside=said.aside)
        if speculation not in self._kept:  # cut meanwhile
            return
        if said.aside and self._speculation is not speculation:  # withdrawn meanwhile, and none of it can stand
            self._kept.remove(speculation)
            return
        reply = self._assistant.respond(message, provisional=True)
        speculation.answer = self._answering(reply, LLMFullResponseStartFrame())
        speculation.standing = self.create_task(self._stand(speculation, reply))

    async def _stand(self, speculation: _Speculation, reply: Reply) -> None:
        """Once known whether the words of `speculation` are an action: they stand when it is due, if nothing took
        their place."""
        recognised = await reply.recognised()
        async with self._settling:
            await self._weigh(speculation, recognised)
        if not recognised:
            return
        await asyncio.sleep(speculation.due - self._now())
        async with self._settling:
            if speculation in self._kept:
                await self._confirm(speculation)

    async def _weigh(self, speculation: _Speculation, recognised: bool) -> None:
        """Recognised, the words of `speculation` take the place of the shorter ones; not recognised, they were not the
        rest of the action recognised before them, which stands. Withdrawn without being one, they are dropped."""
        if speculation not in self._kept or speculation.recognised is not None:
            return
        speculation.recognised = recognised
        at = self._kept.index(speculation)
        shorter, longer = self._kept[:at], self._kept[at + 1 :]
        if recognised and any(kept.recognised is False for kept in longer):
            await self._confirm(speculation)
        elif recognised:
            for kept in shorter:
                await self._drop(kept)
        elif standing := next((kept for kept in reversed(shorter) if kept.recognised), None):
            await self._confirm(standing)
        elif speculation is not self._speculation:
            await self._drop(speculation)

    async def _turn_ended(self, heard: str) -> None:
        """The turn ended on `heard` with a speculation still standing, which confirms it: no context frame follows.
        Without one (never started, or withdrawn), the turn's own context frame follows."""
        if self._speculation is not None and not await self._confirmed():
            await self._on_turn(heard)  # never started: as any turn

    async def _confirmed(self) -> bool:
        """The turn ended on the words of the speculation: its reply goes out, unless there is none, or an action
        recognised before them stands without them."""
        if len(self._kept) > 1:
            for kept in list(self._kept):
                if kept.answer is not None:
                    await self._weigh(kept, await kept.answer.reply.recognised())
        speculation = self._speculation
        if speculation is None or speculation not in self._kept:
            return False
        self._taken_until = -math.inf
        await self._confirm(speculation)
        self._stood = ""
        return True

    async def _confirm(self, speculation: _Speculation) -> None:
        """The words of `speculation` are said to the assistant, complete: its reply goes on, the others are dropped,
        and the turn, if it goes on, goes on after them."""
        answer, said = speculation.answer, speculation.said
        assert answer is not None and said is not None  # the kept ones have a reply
        self._kept.remove(speculation)
        for kept in list(self._kept):
            await self._drop(kept)
        if self._speculation is speculation:
            self._speculation = None
        self._stood = speculation.heard
        if speculation.standing is not asyncio.current_task() and speculation.standing is not None:
            await self.cancel_task(speculation.standing)
        if await self._ended(speculation.text) is None:
            await self._drop_provisional(answer)
            return
        self._answers[answer.start.id] = answer
        await self._gate.answering(answer.start.id, aside=said.aside)
        try:
            await answer.reply.confirm()
        except Exception:
            self._failed(said)
            await self._replace(answer)
            return
        logger.info("voice: the turn in %s was answered ahead, from a pause", self._address)

    def _rest(self, heard: str) -> str:
        """The words of the turn after those answered before it ended."""
        return heard.removeprefix(self._stood).strip()

    async def _ended(self, text: str) -> Said | None:
        """What the turn that ended on `text` says to the assistant (`WakeGate.said`): nothing when it only called
        it (the body listens for the request), or when the device is asleep (the person cut the listening)."""
        said = await self._gate.said(text, ended=True)
        if not self._gate.awake:
            return None
        if not said.text:
            await self.push_frame(WakeFrame(awake=True))
            return None
        return said

    async def _withdraw(self) -> None:
        """The turn heard to a pause went on: the reply started on it is dropped, unless its words are an action, or
        may be."""
        speculation, self._speculation = self._speculation, None
        if speculation in self._kept and speculation.recognised is False:
            await self._drop(speculation)

    async def _forget(self) -> None:
        """Nothing heard to a pause stands."""
        self._speculation = None
        for kept in list(self._kept):
            await self._drop(kept)

    async def _drop(self, speculation: _Speculation) -> None:
        if speculation not in self._kept:
            return
        self._kept.remove(speculation)
        if speculation.standing is not None and speculation.standing is not asyncio.current_task():
            await self.cancel_task(speculation.standing)
        if speculation.answer is not None:
            await self._drop_provisional(speculation.answer)

    async def _drop_provisional(self, answer: _Answer) -> None:
        """Stop reading it first, so that nothing of it goes out once it ends, then drop it."""
        await self.cancel_task(answer.stream)
        try:
            await answer.reply.drop()
        except Exception:
            logger.exception("voice: the assistant failed to drop a reply in %s", self._address)

    async def _message(self, text: str, *, aside: bool) -> InboundMessage:
        """The message of a turn heard on this device, in the language it was heard in; what it will look things up
        with starts meanwhile, and who spoke is waited for a little, when voices are recognised."""
        message = InboundMessage(
            address=self._address,
            sender=None,
            text=text,
            medium=Medium.SPOKEN,
            aside=aside,
            device=self._device,
            language=self._heard.heard(),
        )
        self._assistant.anticipate(message)
        wait_s = self._assistant.voice_wait_s
        if self._listener is not None and wait_s:
            message = replace(message, heard=await self._listener.heard(wait_s))
        return message

    def _answering(self, reply: Reply, start: LLMFullResponseStartFrame) -> _Answer:
        answer = _Answer(reply, start)
        answer.stream = self.create_task(self._stream(answer))
        return answer

    async def _stream(self, answer: _Answer) -> None:
        """Speak `answer` as one response, from its first words to its end, once the replies before it were: a
        provisional reply gives none before it is confirmed, so nothing of it goes out before. Its signals are shown at
        once. One that gives no words is still one response, empty: the device hears that it ended."""
        response = answer.start.id
        try:
            async for chunk in answer.reply.speech():
                if response not in self._answers:
                    return  # cut, or replaced
                if isinstance(chunk, Signal):
                    if chunk is Signal.DONE:
                        await self._gate.replying(response, done=True)
                    self._signalled(chunk)
                    continue
                if not answer.text and not chunk.strip():
                    continue
                answer.text.append(chunk)
                if answer.saying:
                    await self._send(response, LLMTextFrame(chunk))
                else:
                    await self._say(answer)
        except Exception:
            logger.exception("voice: the assistant failed to answer in %s", self._address)
            self._signalled(Signal.FAILED)
        await self._finish(answer)
        if response in self._answers:
            self._show("".join(answer.text))

    async def _say(self, answer: _Answer) -> None:
        """Give the synthesis what `answer` wrote so far, from its start, once it may speak."""
        response = answer.start.id
        await self._turn_to_speak(answer)
        if answer.text:
            await self._gate.replying(response, done=False)
        async with self._speaking:
            await self._send(response, answer.start)
            if answer.text:
                answer.saying = True
                await self._send(response, LLMTextFrame("".join(answer.text)))

    async def _finish(self, answer: _Answer) -> None:
        """`answer` is written to its end: close its response, said again first if it was taken back."""
        if not answer.text:
            await self._say(answer)
        while answer.text and not answer.saying:
            await self._say(answer)
        answer.written = True
        await self._send(answer.start.id, LLMFullResponseEndFrame())

    async def _take_back(self, answer: _Answer) -> None:
        """Nothing of `answer` was heard: what the synthesis has of it is dropped, and said once the floor is free."""
        answer.saying = False
        await self.push_frame(InterruptionFrame())
        if answer.written:  # nothing more comes to say it again
            answer.written = False
            answer.stream = self.create_task(self._finish(answer))

    async def _send(self, response: int, frame: Frame) -> None:
        """Send a frame of `response` to the synthesis, unless it was cut or replaced."""
        if response in self._answers:
            await self.push_frame(frame)

    async def _turn_to_speak(self, answer: _Answer) -> None:
        """Wait until the replies before `answer` were said, and no turn is being put to the assistant, which may change
        what it says; then, for words, until nobody's turn is open, `FLOOR_S` at most."""
        while True:
            if next(iter(self._on_their_way()), answer) is answer:
                answer.yields_until = min(answer.yields_until, self._now() + FLOOR_S)
                free = self._now() >= min(self._taken_until, answer.yields_until)
                if not self._deciding and (free or not answer.text):
                    return
            await asyncio.sleep(_POLL_S)

    def _signalled(self, signal: Signal) -> None:
        if self._signal is not None:
            self._signal(signal)

    def _on_their_way(self) -> list[_Answer]:
        """The replies not said to their end, in the order they are said."""
        for response in [r for r in self._answers if self._played.finished(r)]:
            del self._answers[response]
        return list(self._answers.values())

    def _is_heard(self, answer: _Answer) -> bool:
        """Whether something of `answer`, not said to its end, reached the user."""
        return answer.saying and (self._bot_speaking or bool(self._played.heard(answer.start.id)))

    def _unheard(self) -> _Answer | None:
        """The last reply on its way, when nothing of it was heard yet."""
        last = next(reversed(self._on_their_way()), None)
        return last if last is not None and not self._is_heard(last) else None

    async def _speak_over(self) -> None:
        """Someone speaks: what is heard stops, a reply in part or an announcement; what is not heard yet waits for the
        floor."""
        first = next(iter(self._on_their_way()), None)
        if first is not None and self._is_heard(first):
            await self._cut([first], InterruptionFrame())
        elif first is not None and first.saying and self._now() < first.yields_until:
            await self._take_back(first)
        elif self._bot_speaking:
            await self.push_frame(InterruptionFrame())

    async def _cut(self, answers: list[_Answer], interruption: InterruptionFrame | None = None) -> None:
        """Stop `answers`, with what they gave the synthesis (`interruption`), and tell each what was heard of it."""
        for answer in answers:
            self._answers.pop(answer.start.id, None)  # no text follows the interruption
        if interruption is not None:
            await self.push_frame(interruption)
        for answer in answers:
            await self._gate.cut(answer.start.id)
            try:
                await answer.reply.interrupt(self._played.heard(answer.start.id))
            except Exception:
                logger.exception("voice: the assistant failed to take an interruption in %s", self._address)
            await self.cancel_task(answer.stream)  # last: a reply nobody reads any more stops without being told

    async def _replace(self, answer: _Answer) -> None:
        """`answer` is given up, another reply taking its place or not: what it gave the synthesis, not heard, is taken
        back."""
        if self._answers.pop(answer.start.id, None) is not None and answer.saying:
            await self.push_frame(InterruptionFrame())
        await self._gate.left(answer.start.id)
        await self.cancel_task(answer.stream)

    def _quiet(self) -> bool:
        return self._gate.quiet and not (self._bot_speaking or self._on_their_way())

    def _now(self) -> float:
        return asyncio.get_running_loop().time()

    async def _announce_when_quiet(self) -> None:
        while True:
            text, listen, spoken = await self._announcements.get()
            try:
                await self._until_quiet()
                if spoken.done():
                    continue  # the sender gave up waiting: too late to say it
                async with self._speaking:  # free unless a reply is streaming, which is not quiet
                    start = LLMFullResponseStartFrame()
                    if listen:
                        self._gate.hear_answer_to(start.id)
                    await self.push_frame(start)
                    await self.push_frame(LLMTextFrame(text))
                    await self.push_frame(LLMFullResponseEndFrame())
                self._show(text)
                if not spoken.done():  # the sender may have stopped waiting meanwhile
                    spoken.set_result(None)
            finally:
                _abandon(spoken)

    def _show(self, text: str) -> None:
        if self._shown is not None and text.strip():
            self._shown(text.strip())

    async def _until_quiet(self) -> None:
        quiet_for = 0.0
        while quiet_for < self._quiet_s:
            await asyncio.sleep(_POLL_S)
            quiet_for = quiet_for + _POLL_S if self._quiet() else 0.0


def _abandon(spoken: asyncio.Future[None]) -> None:
    if not spoken.done():
        spoken.set_exception(ProviderError(PROVIDER, "the voice session ended", transient=True))


def _last_user_text(context: LLMContext) -> str:
    """The user aggregator writes the turn as the last user message: plain text, or text parts."""
    for message in reversed(context.get_messages()):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            return content.strip()
        parts = content if isinstance(content, list) else []
        return " ".join(
            str(p.get("text", "")) for p in parts if isinstance(p, dict) and p.get("type") == "text"
        ).strip()
    return ""
