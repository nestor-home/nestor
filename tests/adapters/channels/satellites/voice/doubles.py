"""Speech doubles with controlled latency, an assistant whose answers take time to come, and the link
of a satellite in the living room.

Only STT and TTS are simulated: VAD, Smart Turn, aggregation, interruptions and the transport
buffers are Pipecat's real components.
"""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Callable

import numpy as np
from pipecat.frames.frames import (
    Frame,
    InterimTranscriptionFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.settings import STTSettings, TTSSettings
from pipecat.services.stt_service import STTService
from pipecat.services.tts_service import TTSService
from pipecat.utils.time import time_now_iso8601

from nestor.adapters.channels.satellites.voice.replay import ReplayTransport, ScenarioClock
from nestor.adapters.channels.satellites.voice.speech import Speech
from nestor.adapters.channels.satellites.wake import Wakefulness
from nestor.adapters.models.pipecat.eager import EagerSentenceFlush
from nestor.core import Capability, PersonId, utc_now
from nestor.core.i18n import Locale, among
from nestor.modules.channels import Address, Answer, Assistant, InboundMessage, Reply, Sender, Signal
from nestor.modules.identity import Heard
from nestor.modules.journal import Journal
from nestor.modules.satellites import AUDIO_CAPTURE, AUDIO_PLAYBACK, PROTOCOL, Meaning, Satellite, Wake, WakeWord, wire
from nestor.testing.journal import MemoryEventLog
from nestor.testing.satellites import SOFTWARE


class ScriptedSTT(STTService):
    """A streaming STT that "hears" the script's words when they are spoken.

    Like Scribe with a manual commit: partial transcriptions as speech goes (`latency_s` late), then
    a final one after the VAD detects the end of speech. Words are spread evenly over each span.
    `fail_at_s` makes the provider fail once at that time and transcribe nothing.
    """

    def __init__(
        self,
        transport: ReplayTransport,
        texts: list[str],
        *,
        latency_s: float = 0.15,
        spans: list[tuple[float, float]] | None = None,
        fail_at_s: float | None = None,
    ) -> None:
        super().__init__(settings=STTSettings(model=None, language=None))
        self._clock = transport.clock
        self._words: list[tuple[float, str]] = []
        spans = spans if spans is not None else [(u.at_s, u.end_s) for u in transport.script]
        for (start, end), text in zip(spans, texts, strict=True):
            words = text.replace("...", " ").split()
            step = (end - start) / len(words)
            self._words += [(start + (i + 0.5) * step, w) for i, w in enumerate(words)]
        self._latency_s = latency_s
        self._fail_at_s = fail_at_s
        self._pending: list[str] = []
        self.received = 0  # bytes of audio it was given

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame | None, None]:
        self.received += len(audio)
        if self._fail_at_s is not None:
            if self._clock.now() >= self._fail_at_s:
                self._fail_at_s = float("inf")
                await self.push_error("transcription unavailable")
            return
        if heard := self._take_words_until(self._clock.now() - self._latency_s):
            self._pending += heard
            yield InterimTranscriptionFrame(" ".join(self._pending), "user", time_now_iso8601())

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, VADUserStoppedSpeakingFrame) and self._fail_at_s is None:
            self.create_task(self._finalize())

    async def _finalize(self) -> None:
        await asyncio.sleep(self._latency_s)
        self._pending += self._take_words_until(self._clock.now())
        text, self._pending = " ".join(self._pending), []
        if text:
            await self.push_frame(TranscriptionFrame(text, "user", time_now_iso8601(), finalized=True))

    def _take_words_until(self, t: float) -> list[str]:
        heard = [w for at, w in self._words if at <= t]
        self._words = [(at, w) for at, w in self._words if at > t]
        return heard


class ToneTTS(EagerSentenceFlush, TTSService):
    """A fake synthesis: an audible tone whose length follows the text; `down` refuses everything."""

    def __init__(
        self, clock: ScenarioClock, *, ttfb_s: float = 0.1, secs_per_char: float = 0.06, down: bool = False
    ) -> None:
        super().__init__(
            sample_rate=24000, push_stop_frames=True, settings=TTSSettings(model=None, voice=None, language=None)
        )
        self._clock = clock
        self._ttfb_s = ttfb_s
        self._secs_per_char = secs_per_char
        self._down = down
        self.spoken: list[tuple[float, str]] = []  # (when it was asked, text)

    @property
    def texts(self) -> list[str]:
        return [text for _, text in self.spoken]

    def can_generate_metrics(self) -> bool:
        return True

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame | None, None]:
        if self._down:
            await self.push_error("synthesis unavailable", force_treat_as_permanent=True)
            return
        self.spoken.append((self._clock.now(), text))
        await self.start_ttfb_metrics()
        await asyncio.sleep(self._ttfb_s)
        await self.stop_ttfb_metrics()
        rate = self.sample_rate
        samples = int(len(text) * self._secs_per_char * rate)
        tone = (8000 * np.sin(2 * np.pi * 220 * np.arange(samples) / rate)).astype(np.int16)
        for i in range(0, samples, rate // 10):
            yield TTSAudioRawFrame(tone[i : i + rate // 10].tobytes(), rate, 1, context_id=context_id)


class FakeSpeech(Speech):
    """Hands out the given services, or builds new ones per session when given factories."""

    def __init__(self, stt: STTService | Callable[[], STTService], tts: TTSService | Callable[[], TTSService]) -> None:
        self._stt, self._tts = stt, tts

    def stt(self) -> STTService:
        return self._stt if isinstance(self._stt, STTService) else self._stt()

    def tts(self) -> TTSService:
        return self._tts if isinstance(self._tts, TTSService) else self._tts()

    def recognised(self, code: str | None) -> Locale | None:
        return among(code, (Locale("fr-FR"),))


class TimedReply(Reply):
    """Streams `text` word by word after `ttft_s`, like a model, or only shows a signal when `text` is one;
    remembers what it was told was heard. `provisional`: the model starts at once, its words held back until it is
    confirmed, never said if it is dropped."""

    def __init__(
        self, text: str | Signal, *, ttft_s: float, token_interval_s: float, fail: bool, provisional: bool
    ) -> None:
        self.text = text
        self._ttft_s, self._token_interval_s, self._fail = ttft_s, token_interval_s, fail
        self._released = asyncio.Event()  # confirmed, or dropped
        if not provisional:
            self._released.set()
        self.confirmed = not provisional
        self.heard: str | None = None

    async def __aiter__(self) -> AsyncIterator[str | Answer | Signal]:
        await asyncio.sleep(self._ttft_s)
        await self._released.wait()
        if self.dropped:
            return
        if self._fail:
            raise RuntimeError("the agent crashed")
        if isinstance(self.text, Signal):
            yield self.text
            return
        for i, word in enumerate(self.text.split(" ")):
            if self.heard is not None:
                return
            yield word if i == 0 else f" {word}"
            await asyncio.sleep(self._token_interval_s)
        yield Answer(self.text)

    async def interrupt(self, heard: str) -> None:
        if not self.confirmed:
            await self.drop()
        self.heard = heard

    async def _on_confirm(self) -> None:
        self._released.set()

    async def _on_drop(self) -> None:
        self._released.set()


class FakeAssistant(Assistant):
    """Answers with `answers` in order (a signal alone: a quick action done without a word). With `voice`, it
    recognises voices: every speech it hears is that one. With `voices` (from when, on the scenario's clock, which
    voice speaks), each speech is the voice speaking when it is heard. `tells_apart`: it tells two recognised voices
    apart, from a second of speech."""

    def __init__(
        self,
        answers: list[str | Signal],
        *,
        clock: ScenarioClock | None = None,
        ttft_s: float = 0.3,
        token_interval_s: float = 0.02,
        voice: Heard | None = None,
        voices: list[tuple[float, Heard]] | None = None,
        fail: bool = False,
        tells_apart: bool = True,
    ) -> None:
        self._answers = list(answers)
        self._tells_apart = tells_apart
        self._clock = clock
        self._ttft_s, self._token_interval_s = ttft_s, token_interval_s
        self._voices = voices or ([(0.0, voice)] if voice else [])
        self.heard: list[bytes] = []  # every speech handed to `hear`
        self._fail = fail
        self.messages: list[InboundMessage] = []
        self.arrivals: list[float] = []
        self.replies: list[TimedReply] = []

    def identify(self, address: Address, sender: Sender) -> PersonId | None:
        return PersonId(sender.id)

    @property
    def voice_wait_s(self) -> float | None:
        return 0.5 if self._voices else None

    async def hear(self, address: Address, audio: bytes) -> Heard | None:
        self.heard.append(audio)
        now = self._clock.now() if self._clock is not None else 0.0
        return next((voice for at, voice in reversed(self._voices) if at <= now), None)

    @property
    def other_voice_after_s(self) -> float | None:
        return 1.0 if self._voices and self._tells_apart else None

    def other_voice(self, heard: Heard, followed: Heard) -> bool:
        """Two voiceprints at a right angle or more are two voices."""
        a, b = heard.voiceprint, followed.voiceprint
        return a is not None and b is not None and sum(x * y for x, y in zip(a, b, strict=True)) <= 0

    def respond(self, message: InboundMessage, *, provisional: bool = False) -> TimedReply:
        self.messages.append(message)
        if self._clock:
            self.arrivals.append(self._clock.now())
        text = self._answers.pop(0) if self._answers else "D'accord."
        reply = TimedReply(
            text, ttft_s=self._ttft_s, token_interval_s=self._token_interval_s, fail=self._fail, provisional=provisional
        )
        self.replies.append(reply)
        return reply


class FakeLink:
    """The link of a paired satellite in the living room: what the core sends it is kept, its wake state is the real
    one, journaled in `journal`; `awaits_answers` is the household's setting; `confirms`: the device takes
    `intent.listen` and says so, as one that just played the core's voice does (W5). With a `clock`, `timed` says when
    each message was sent."""

    def __init__(
        self,
        *allowed: Capability,
        room: str = "salon",
        device_id: str = "enceinte-salon",
        clock: ScenarioClock | None = None,
    ) -> None:
        self.allowed = frozenset(allowed or (AUDIO_CAPTURE, AUDIO_PLAYBACK))
        self.satellite = Satellite(
            id=device_id,
            model="test",
            room=room,
            declared=self.allowed,
            token_hash="x",
            paired_at=utc_now(),
            software=SOFTWARE,
            protocol=PROTOCOL,
        )
        self.sent: list[wire.Message] = []
        self.timed: list[tuple[float, wire.Message]] = []
        self._clock = clock
        self.awaits_answers = True
        self.confirms = True
        self._confirming: set[asyncio.Task[None]] = set()
        self.journal = Journal(MemoryEventLog())
        self.wake_word = WakeWord.checked("Richie")
        self.wake = Wakefulness(self.satellite, self.journal, self.send, hears=AUDIO_CAPTURE in self.allowed,
                                awaits_answers=lambda: self.awaits_answers,
                                wake_word=lambda: self.wake_word)  # fmt: skip

    def send(self, message: wire.Message) -> None:
        self.sent.append(message)
        if self._clock is not None:
            self.timed.append((self._clock.now(), message))
        if isinstance(message, wire.ListenIntent) and self.confirms:
            confirming = asyncio.get_running_loop().create_task(self.wake.wake(Wake.LISTEN))
            self._confirming.add(confirming)
            confirming.add_done_callback(self._confirming.discard)

    def show(self, text: str) -> None:
        self.send(wire.TextIntent(text=text))

    def identify(self) -> None:
        self.send(wire.IdentifyIntent())

    def signal(self, signal: Signal) -> None:
        self.send(wire.AcknowledgeIntent(meaning=Meaning(signal.value)))
