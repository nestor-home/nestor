"""The satellites' voice speaking through an OpenAI-compatible `/audio/speech` endpoint: each sentence played as its
PCM streams back. Imports Pipecat: only the voice pipeline loads it."""

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING

from pipecat.frames.frames import ErrorFrame, Frame, TTSAudioRawFrame
from pipecat.services.settings import TTSSettings

from nestor.adapters.models.pipecat.eager import EagerSentenceFlush
from nestor.core import ProviderError

if TYPE_CHECKING:
    from nestor.adapters.models.openai_compatible.speech import OpenAICompatibleSpeech

PCM_RATE = 24000  # what `response_format: pcm` sends back: OpenAI, Kokoro-FastAPI, speaches


class SpeechStream(EagerSentenceFlush):
    """Speaks in whichever voice the server has, Kokoro's `ff_siwis` as well as OpenAI's `alloy`."""

    def __init__(self, speech: "OpenAICompatibleSpeech") -> None:
        details = speech.details()
        super().__init__(
            push_start_frame=True,
            push_stop_frames=True,
            settings=TTSSettings(model=details["model"], voice=details["voice"], language=None),
        )
        self._speech = speech

    def can_generate_metrics(self) -> bool:
        return True

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame | None]:
        await self.start_tts_usage_metrics(text)
        try:
            async for chunk in self._speech.spoken(text, self.chunk_size):
                await self.stop_ttfb_metrics()
                yield TTSAudioRawFrame(chunk, PCM_RATE, 1, context_id=context_id)
        except ProviderError as error:
            yield ErrorFrame(str(error))
