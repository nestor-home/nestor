"""Where the voice pipeline meets the assistant.

The assistant is not a Pipecat service: it lives behind the `Assistant` port. `AssistantBridge`
takes its place in the pipeline. For each user turn it streams the assistant's reply as LLM text
frames, so that the synthesis and the eager sentence flush work as with a language model; when the
user cuts in, it tells the reply what was actually heard, as reported by `PlayedText` behind the
speaker; cut before anything of it was heard, the reply waits for what the user says next, which goes on with it in
the same turn (a sentence said in two goes). Turns only reach the assistant while the device is awake (`WakeGate`),
and announcements wait until it sleeps and nobody speaks near it.

A turn is answered from its first pause (a speculative `LLMContextFrame`, `turns.py`): the reply is provisional
(`Assistant.respond(provisional=True)`), nothing of it reaches the synthesis until the turn ends with it still standing
(the aggregator's `LLMContextUserTurnFrame`, ordered with the turn's frames), which confirms it. The stop strategy
withdraws it otherwise (`UserTurnResponseCancelFrame`), and the turn's own `LLMContextFrame` follows.
"""

import asyncio
import contextlib
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace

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
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor, FrameProcessorSetup

from nestor.adapters.channels.satellites.voice.embodiment import WakeFrame, words_in
from nestor.adapters.channels.satellites.voice.listener import VoiceListener
from nestor.adapters.channels.satellites.voice.waking import WakeGate
from nestor.adapters.channels.satellites.wake import Said
from nestor.core import ProviderError
from nestor.core.i18n import Locale
from nestor.modules.channels import Address, Assistant, InboundMessage, Medium, Reply, Signal

logger = logging.getLogger(__name__)

PROVIDER = "voice"
_POLL_S = 0.05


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
        self._finished: int | None = None

    def heard(self, response: int) -> str:
        """What the user heard of `response` (its start frame's id)."""
        return " ".join(self._words) if response == self._response else ""

    def finished(self, response: int) -> bool:
        """Whether `response` was played to the end."""
        return response == self._finished

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMFullResponseStartFrame):
            self._response, self._words = frame.id, []
        elif isinstance(frame, TTSTextFrame) and (word := frame.text.strip()):
            self._words.append(word)
        elif isinstance(frame, LLMFullResponseEndFrame):
            self._finished = self._response
            if self._response is not None:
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
    Not from when a turn starts: while the device speaks, a turn starts on a transcription that already went by."""

    def __init__(self, recognised: Callable[[str | None], Locale | None], gate: WakeGate) -> None:
        super().__init__()
        self._recognised, self._gate = recognised, gate
        self._words: Counter[Locale] = Counter()
        self._committed: list[str] = []  # the turn's committed transcriptions
        self._ended = False  # the turn counted ended: the next transcription starts another

    def heard(self) -> Locale | None:
        """The language of the turn, so far or that just ended; `None` while no transcription said one."""
        return self._words.most_common(1)[0][0] if self._words else None

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, UserStoppedSpeakingFrame):
            self._ended = True
        elif isinstance(frame, TranscriptionFrame | InterimTranscriptionFrame):
            if self._ended:
                self._words, self._committed, self._ended = Counter(), [], False
            so_far = [*self._committed, frame.text]
            if isinstance(frame, TranscriptionFrame):
                self._committed = so_far
                if language := self._recognised(frame.language):
                    self._words[language] += words_in(frame.text)
            await self._gate.said(" ".join(so_far), ended=False)
        await self.push_frame(frame, direction)


@dataclass(frozen=True, slots=True)
class _Answer:
    """A reply on its way to the speaker, which `start` identifies, read by `stream` from the start: a provisional one
    gives nothing before it is confirmed. `turn`: the start frame's id of the first reply to its turn, which a reply
    that goes on with it keeps; `aside`: its turn may not be said to the assistant."""

    reply: Reply
    start: LLMFullResponseStartFrame
    stream: asyncio.Task[None]
    turn: int
    aside: bool


@dataclass(slots=True)
class _Speculation:
    """A turn heard to a pause, which may not be over, and the reply started on it: none when the turn goes on with
    an earlier reply, which its end continues."""

    answer: _Answer | None = None


class AssistantBridge(FrameProcessor):
    """Turns each user turn into a message for the assistant and streams its reply to the synthesis.

    - Whoever speaks to the awake device is answered: a satellite is a place. Each turn names the device that heard it
      (`device`), its surface, and the language it was heard in (`heard`). `listener`, when voices are recognised,
      says who it was.
    - One reply at a time: a new turn or the user cutting in drops the current one, and a reply cut
      before its end is interrupted with the text played so far; one cut before a word of it was heard is `held`
      until the next turn, which continues it (`Reply.continued`).
    - After a wake by the word, a turn that opens with it is said to the assistant from after the word (W3), and one
      that only called it is not: the body listens for the request. Until one does, turns are heard aside
      (`InboundMessage.aside`, `WakeGate.said`): the wake may have been false.
    - What a turn will look things up with starts while its voice is recognised (`Assistant.anticipate`).
    - A turn is answered from its first pause, provisionally: the reply goes out once the turn ends on the same words,
      and is dropped when the person speaks again or says more.
    - `announce` speaks an unprompted message once the device has been asleep, with nobody speaking near it
      and nothing playing, for `quiet_s`.
    - The reply's signals (`Signal`) are shown by `signal`, on the device: heard, done, failed. A quick action done
      without a word (`Signal.DONE`) keeps the conversation open as an answer does.
    - A reply's first words, or the sign of a quick action done, tell the gate (`replying`): the answer to a second
      turn turns the device to the conversation.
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
        self._quiet_s = quiet_s
        self._answer: _Answer | None = None
        self._held: _Answer | None = None  # cut before a word of it was heard: the next turn may go on with it
        self._speculation: _Speculation | None = None  # the turn heard to a pause, answered ahead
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
            await (self._speculate(text) if frame.speculation else self._on_turn(text))
            return
        if isinstance(frame, LLMContextUserTurnFrame) and not frame.speculation:
            await self._turn_ended(frame.text.strip())
        elif isinstance(frame, UserTurnResponseCancelFrame | UserStartedSpeakingFrame):
            await self._forget()  # withdrawn, or a new turn: what was heard before ended without it
        elif isinstance(frame, InterruptionFrame):
            await self._forget()
            answer = await self._drop()  # before the interruption goes on, so no text follows it
            await self.push_frame(frame, direction)
            if answer is not None and not self._bot_speaking and self._unheard(answer):
                await self._tell_heard(self._held)
                self._held = answer
            else:
                await self._tell_heard(answer)
            return
        elif isinstance(frame, BotStartedSpeakingFrame | BotStoppedSpeakingFrame):
            self._bot_speaking = isinstance(frame, BotStartedSpeakingFrame)
        elif isinstance(frame, WakeFrame) and not frame.awake:
            await self._forget()
            await self._tell_heard(self._release())  # asleep: no turn goes on with it
        await self.push_frame(frame, direction)

    async def setup(self, setup: FrameProcessorSetup) -> None:
        await super().setup(setup)
        self._announcer = self.create_task(self._announce_when_quiet())

    async def cleanup(self) -> None:
        await self.cancel_task(self._announcer)
        while not self._announcements.empty():
            _abandon(self._announcements.get_nowait()[2])
        await self._forget()
        await self._cut()
        await super().cleanup()

    async def _on_turn(self, text: str) -> None:
        """Answer a turn that ended: going on with the reply nothing of which was heard, if any."""
        await self._forget()
        previous = await self._drop()
        if previous is None or not self._unheard(previous):
            await self._tell_heard(previous)
            previous = self._release()
        else:
            await self._tell_heard(self._release())
        said = await self._ended(text)
        if said is None:
            await self._tell_heard(previous)
            return
        start = LLMFullResponseStartFrame()
        turn = previous.turn if previous is not None else start.id  # unheard: the same turn, said in two goes
        await self._gate.answering(start.id, turn, aside=said.aside)
        message = await self._message(said.text, aside=said.aside)
        reply = await previous.reply.continued(message) if previous is not None else None
        if reply is None:
            await self._tell_heard(previous)
            reply = self._assistant.respond(message)
        self._answer = self._answering(reply, start, turn, said.aside)

    async def _speculate(self, text: str) -> None:
        """Answer a turn heard to a pause, provisionally, unless it goes on with an earlier reply."""
        await self._forget()
        self._speculation = speculation = _Speculation()
        said = await self._gate.said(text, ended=False)
        if not said.text or not self._gate.awake:  # its end tells (`_on_turn`)
            return
        if self._held is not None or (self._answer is not None and self._unheard(self._answer)):
            return  # it goes on with that reply, which only the turn's end may stop
        message = await self._message(said.text, aside=said.aside)
        if self._speculation is not speculation:  # withdrawn meanwhile
            return
        reply = self._assistant.respond(message, provisional=True)
        start = LLMFullResponseStartFrame()
        speculation.answer = self._answering(reply, start, start.id, said.aside)

    async def _turn_ended(self, text: str) -> None:
        """The turn ended on `text` with a speculation still standing, which confirms it: no context frame follows.
        Without one (never started, or withdrawn), the turn's own context frame follows."""
        speculation, self._speculation = self._speculation, None
        if speculation is None:
            return
        answer = speculation.answer
        if answer is None:  # never started: as any turn
            await self._on_turn(text)
            return
        await self._tell_heard(await self._drop())  # the last reply, played: nothing goes on with it
        await self._tell_heard(self._release())
        if await self._ended(text) is None:
            await self._drop_provisional(answer)
            return
        await self._gate.answering(answer.start.id, answer.turn, aside=answer.aside)
        self._answer = answer
        await answer.reply.confirm()
        logger.info("voice: the turn in %s was answered ahead, from its first pause", self._address)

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

    async def _forget(self) -> None:
        """The turn heard to a pause went on: the reply started on it is dropped."""
        speculation, self._speculation = self._speculation, None
        if speculation is not None:
            await self._drop_provisional(speculation.answer)

    async def _drop_provisional(self, answer: _Answer | None) -> None:
        """Stop reading it first, so that nothing of it goes out once it ends, then drop it."""
        if answer is None:
            return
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

    def _answering(self, reply: Reply, start: LLMFullResponseStartFrame, turn: int, aside: bool) -> _Answer:
        return _Answer(reply, start, self.create_task(self._stream(reply, start)), turn, aside)

    async def _stream(self, reply: Reply, start: LLMFullResponseStartFrame) -> None:
        """Speak `reply` as one response, from its first words or signal to its end: a provisional reply gives none
        before it is confirmed, so nothing of it goes out before. One that gives nothing at all is still one response,
        empty: the device hears that it ended."""
        said: list[str] = []
        started = False
        async with contextlib.AsyncExitStack() as speaking:

            async def begin() -> None:
                nonlocal started
                if not started:
                    started = True
                    await speaking.enter_async_context(self._speaking)
                    await self.push_frame(start)

            try:
                async for chunk in reply.speech():
                    await begin()
                    if chunk is Signal.DONE or (isinstance(chunk, str) and chunk.strip()):
                        await self._gate.replying(start.id, done=chunk is Signal.DONE)
                    if isinstance(chunk, Signal):
                        self._signalled(chunk)
                    else:
                        said.append(chunk)
                        await self.push_frame(LLMTextFrame(chunk))
            except Exception:
                logger.exception("voice: the assistant failed to answer in %s", self._address)
                self._signalled(Signal.FAILED)
            await begin()
            await self.push_frame(LLMFullResponseEndFrame())
        self._show("".join(said))

    def _signalled(self, signal: Signal) -> None:
        if self._signal is not None:
            self._signal(signal)

    async def _cut(self) -> None:
        await self._tell_heard(await self._drop())
        await self._tell_heard(self._release())

    def _release(self) -> _Answer | None:
        held, self._held = self._held, None
        return held

    def _unheard(self, answer: _Answer) -> bool:
        """Whether nothing of `answer` reached the user yet."""
        return not (self._played.finished(answer.start.id) or self._played.heard(answer.start.id))

    async def _drop(self) -> _Answer | None:
        """Stop streaming the current reply."""
        answer, self._answer = self._answer, None
        if answer is not None:
            await self.cancel_task(answer.stream)
        return answer

    async def _tell_heard(self, answer: _Answer | None) -> None:
        """A reply not played to its end learns what the user heard of it."""
        if answer is None or self._played.finished(answer.start.id):
            return
        heard = self._played.heard(answer.start.id)
        try:
            await answer.reply.interrupt(heard)
        except Exception:
            logger.exception("voice: the assistant failed to take an interruption in %s", self._address)

    def _quiet(self) -> bool:
        answering = self._answer is not None and not self._played.finished(self._answer.start.id)
        return self._gate.quiet and not (self._bot_speaking or answering)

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
