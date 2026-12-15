"""Where the voice pipeline meets the assistant.

The assistant is not a Pipecat service: it lives behind the `Assistant` port. `AssistantBridge`
takes its place in the pipeline. For each user turn it streams the assistant's reply as LLM text
frames, so that the synthesis and the eager sentence flush work as with a language model; when the
user cuts in, it tells the reply what was actually heard, as reported by `PlayedText` behind the
speaker; cut before anything of it was heard, the reply waits for what the user says next, which goes on with it in
the same turn (a sentence said in two goes). Turns only reach the assistant while the device is awake (`WakeGate`),
and announcements wait until it sleeps and nobody speaks near it.
"""

import asyncio
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InterruptionFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TranscriptionFrame,
    TTSTextFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor, FrameProcessorSetup

from nestor.adapters.channels.satellites.voice.embodiment import WakeFrame, words_in
from nestor.adapters.channels.satellites.voice.listener import VoiceListener
from nestor.adapters.channels.satellites.voice.waking import WakeGate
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


class HeardLanguage(FrameProcessor):
    """Placed after the transcription: of the household's languages, the one a turn was heard in, as its transcriptions
    say (`recognised`): the one most of its words were heard in. `take` gives it once the turn ends."""

    def __init__(self, recognised: Callable[[str | None], Locale | None]) -> None:
        super().__init__()
        self._recognised = recognised
        self._words: Counter[Locale] = Counter()

    def take(self) -> Locale | None:
        """The language of the turn that ended, `None` when no transcription said one; the next turn starts afresh."""
        counted, self._words = self._words, Counter()
        return counted.most_common(1)[0][0] if counted else None

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame) and (language := self._recognised(frame.language)):
            self._words[language] += words_in(frame.text)
        await self.push_frame(frame, direction)


@dataclass(slots=True)
class _Answer:
    """The reply being spoken: `start` identifies it on its way to the speaker."""

    reply: Reply
    start: LLMFullResponseStartFrame
    stream: asyncio.Task[None]


class AssistantBridge(FrameProcessor):
    """Turns each user turn into a message for the assistant and streams its reply to the synthesis.

    - Whoever speaks to the awake device is answered: a satellite is a place. Each turn names the device that heard it
      (`device`), its surface, and the language it was heard in (`language`). `listener`, when voices are recognised,
      says who it was.
    - One reply at a time: a new turn or the user cutting in drops the current one, and a reply cut
      before its end is interrupted with the text played so far; one cut before a word of it was heard is `held`
      until the next turn, which continues it (`Reply.continued`).
    - What a turn will look things up with starts while its voice is recognised (`Assistant.anticipate`).
    - `announce` speaks an unprompted message once the device has been asleep, with nobody speaking near it
      and nothing playing, for `quiet_s`.
    - The reply's signals (`Signal`) are shown by `signal`, on the device: heard, done, failed. A quick action done
      without a word (`Signal.DONE`) keeps the conversation open as an answer does.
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
        language: HeardLanguage | None = None,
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
        self._language = language
        self._quiet_s = quiet_s
        self._answer: _Answer | None = None
        self._held: _Answer | None = None  # cut before a word of it was heard: the next turn may go on with it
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
            if not frame.speculation:
                await self._on_turn(frame.context)
            return
        if isinstance(frame, InterruptionFrame):
            answer = await self._drop()  # before the interruption goes on, so no text follows it
            await self.push_frame(frame, direction)
            if answer is not None and not self._bot_speaking and self._unheard(answer):
                await self._tell_heard(self._held)
                self._held = answer
            else:
                await self._tell_heard(answer)
            return
        if isinstance(frame, BotStartedSpeakingFrame | BotStoppedSpeakingFrame):
            self._bot_speaking = isinstance(frame, BotStartedSpeakingFrame)
        elif isinstance(frame, WakeFrame) and not frame.awake:
            await self._tell_heard(self._release())  # asleep: no turn goes on with it
        await self.push_frame(frame, direction)

    async def setup(self, setup: FrameProcessorSetup) -> None:
        await super().setup(setup)
        self._announcer = self.create_task(self._announce_when_quiet())

    async def cleanup(self) -> None:
        await self.cancel_task(self._announcer)
        while not self._announcements.empty():
            _abandon(self._announcements.get_nowait()[2])
        await self._cut()
        await super().cleanup()

    async def _on_turn(self, context: LLMContext) -> None:
        text = _last_user_text(context)
        language = self._language.take() if self._language else None
        context.set_messages([])  # the conversation lives in the assistant, not in the pipeline
        previous = await self._drop()
        if previous is None or not self._unheard(previous):
            await self._tell_heard(previous)
            previous = self._release()
        else:
            await self._tell_heard(self._release())
        if not text or not self._gate.awake:  # asleep: the person cut the listening before the turn ended
            await self._tell_heard(previous)
            return
        start = LLMFullResponseStartFrame()
        await self._gate.answering(start.id)
        message = InboundMessage(
            address=self._address,
            sender=None,
            text=text,
            medium=Medium.SPOKEN,
            aside=self._gate.answered,
            device=self._device,
            language=language,
        )
        self._assistant.anticipate(message)  # meanwhile: who spoke, what was said before
        wait_s = self._assistant.voice_wait_s
        if self._listener is not None and wait_s:
            message = replace(message, heard=await self._listener.heard(wait_s))
        reply = await previous.reply.continued(message) if previous is not None else None
        if reply is None:
            await self._tell_heard(previous)
            reply = self._assistant.respond(message)
        self._answer = _Answer(reply, start, self.create_task(self._stream(reply, start)))

    async def _stream(self, reply: Reply, start: LLMFullResponseStartFrame) -> None:
        async with self._speaking:
            await self.push_frame(start)
            said: list[str] = []
            try:
                async for chunk in reply.speech():
                    if isinstance(chunk, Signal):
                        self._signalled(chunk, start)
                        continue
                    said.append(chunk)
                    await self.push_frame(LLMTextFrame(chunk))
            except Exception:
                logger.exception("voice: the assistant failed to answer in %s", self._address)
                self._signalled(Signal.FAILED, start)
            await self.push_frame(LLMFullResponseEndFrame())
            self._show("".join(said))

    def _signalled(self, signal: Signal, start: LLMFullResponseStartFrame) -> None:
        if signal is Signal.DONE:
            self._gate.acknowledged(start.id)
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
