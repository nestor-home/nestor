"""What the `replies` bench's voice session hears and speaks through: the variant's transcription, and a synthesis that
only notes when the first words reach it."""

import asyncio
from collections.abc import AsyncGenerator

from pipecat.frames.frames import Frame, TTSAudioRawFrame
from pipecat.services.settings import TTSSettings
from pipecat.services.stt_service import STTService
from pipecat.services.tts_service import TTSService

from nestor.adapters.channels.satellites.voice.replay import ScenarioClock
from nestor.adapters.channels.satellites.voice.speech import Speech
from nestor.adapters.models.pipecat import PipecatTranscription
from nestor.adapters.models.pipecat.eager import EagerSentenceFlush
from nestor.core.i18n import Locale

RATE = 24000
SILENCE = bytes(2 * RATE // 50)  # 20 ms


class FirstWords(EagerSentenceFlush, TTSService):
    """Notes, on the replay's clock, when the first words reach the synthesis; plays a moment of silence for them."""

    def __init__(self, clock: ScenarioClock) -> None:
        super().__init__(
            sample_rate=RATE, push_stop_frames=True, settings=TTSSettings(model=None, voice=None, language=None)
        )
        self._clock = clock
        self.first: tuple[float, str] | None = None  # when, and the words
        self.started = asyncio.Event()

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame | None, None]:
        if self.first is None:
            self.first = (self._clock.now(), text)
            self.started.set()
        yield TTSAudioRawFrame(SILENCE, RATE, 1, context_id=context_id)


class BenchSpeech(Speech):
    def __init__(self, transcription: PipecatTranscription, synthesis: FirstWords) -> None:
        self._transcription, self._synthesis = transcription, synthesis

    def stt(self) -> STTService:
        return self._transcription.stt()

    def tts(self) -> TTSService:
        return self._synthesis

    def recognised(self, code: str | None) -> Locale | None:
        return self._transcription.recognised(code)
