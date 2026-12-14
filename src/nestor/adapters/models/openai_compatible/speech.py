"""SpeechModel over any OpenAI-compatible `/audio/speech` endpoint: OpenAI, a local Kokoro-FastAPI or speaches server.

Recordings (a voice message) come back as OGG/Opus (`response_format: opus`); the voice of satellites plays PCM
(`response_format: pcm`) as it streams back (`pipeline.py`)."""

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

from nestor.adapters.common.http import HttpApi
from nestor.adapters.models.common import brand, on_premises
from nestor.adapters.models.pipecat import PipecatSpeech
from nestor.core import Unit, Usage, report

if TYPE_CHECKING:
    from pipecat.services.tts_service import TTSService


class OpenAICompatibleSpeech(PipecatSpeech):
    name = "openai-compatible"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        model: str,
        voice: str,
        timeout_s: float = 60.0,
        provider: str = "openai-compatible-speech",
    ) -> None:
        self._model, self._voice = model, voice
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
        self._api = HttpApi(provider, base_url.rstrip("/"), headers=headers, secret=api_key, timeout_s=timeout_s)
        self.brand, self.local = brand(base_url), on_premises(base_url)

    def details(self) -> dict[str, str]:
        return {"model": self._model, "voice": self._voice}

    async def close(self) -> None:
        await self._api.aclose()

    async def synthesize(self, text: str) -> bytes:
        response = await self._api.request("POST", "/audio/speech", json=self._asked(text, "opus"))
        report(Usage({Unit.CHARACTERS: len(text), Unit.REQUESTS: 1}, served=self._model))
        return response.content

    async def spoken(self, text: str, chunk_size: int) -> AsyncGenerator[bytes]:
        """`text` spoken as 16-bit mono PCM, in chunks of `chunk_size` bytes as they arrive."""
        async with self._api.stream("POST", "/audio/speech", json=self._asked(text, "pcm")) as response:
            async for chunk in response.aiter_bytes(chunk_size):
                yield chunk

    def tts(self) -> "TTSService":
        from nestor.adapters.models.openai_compatible.pipeline import SpeechStream

        return SpeechStream(self)

    def _asked(self, text: str, response_format: str) -> dict[str, Any]:
        return {"model": self._model, "input": text, "voice": self._voice, "response_format": response_format}
