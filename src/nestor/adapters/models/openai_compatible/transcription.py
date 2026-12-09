"""TranscriptionModel over any OpenAI-compatible `/audio/transcriptions` endpoint: OpenAI, Groq, Mistral (Voxtral),
DeepInfra, a local speaches or whisper.cpp server.

Recordings (a voice message) go to the endpoint as they are. The voice of satellites runs Pipecat's segmented
service against the same endpoint: the pipeline's voice activity detection cuts each turn, and the whole turn is
transcribed at once. No realtime stream: the first words wait for the end of the turn.

A recording's language is found by the endpoint unless `language` says it. The live voice always names one (the
household's when none is set): Pipecat's `OpenAISTTService` (1.17) asserts a language and sends it with every turn,
so it cannot leave the endpoint to find it."""

from typing import TYPE_CHECKING

from nestor.adapters.common.http import HttpApi
from nestor.adapters.models.common import brand, on_premises
from nestor.adapters.models.openai_compatible.wire import file_name
from nestor.adapters.models.pipecat import SAMPLE_RATE, PipecatTranscription
from nestor.adapters.models.recordings import duration_s
from nestor.core import ProviderError, Unit, Usage, report

if TYPE_CHECKING:
    from pipecat.services.stt_service import STTService


class OpenAICompatibleTranscription(PipecatTranscription):
    name = "openai-compatible"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        model: str,
        language: str | None,
        household: str,
        timeout_s: float = 60.0,
        provider: str = "openai-compatible-transcription",
    ) -> None:
        """`language`: what people speak, ISO 639-1, if set; `household`: the household's, which the live voice names
        without one."""
        self._base_url, self._api_key, self._model = base_url.rstrip("/"), api_key, model
        self._language, self._household = language, household
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
        self._api = HttpApi(provider, self._base_url, headers=headers, secret=api_key, timeout_s=timeout_s)
        self._provider = provider
        self.brand, self.local = brand(base_url), on_premises(base_url)

    def details(self) -> dict[str, str]:
        return {"model": self._model} | ({"language": self._language} if self._language else {})

    async def close(self) -> None:
        await self._api.aclose()

    async def transcribe(self, audio: bytes, media_type: str) -> str:
        response = await self._api.request(
            "POST",
            "/audio/transcriptions",
            data={"model": self._model, "response_format": "json"}
            | ({"language": self._language} if self._language else {}),
            files={"file": (file_name(media_type), audio, media_type)},
        )
        try:
            text = response.json().get("text")
        except (ValueError, AttributeError):
            raise ProviderError(self._provider, "transcription: the answer is not JSON", transient=True) from None
        seconds = await duration_s(audio)  # billed by how long it lasts
        report(Usage({Unit.REQUESTS: 1} | ({Unit.AUDIO_SECONDS: seconds} if seconds else {}), served=self._model))
        return text.strip() if isinstance(text, str) else ""

    def stt(self) -> "STTService":
        from pipecat.services.openai.stt import OpenAISTTService
        from pipecat.transcriptions.language import Language

        return OpenAISTTService(
            api_key=self._api_key or "none",  # a local server asks for none, the SDK for one
            base_url=self._base_url,
            sample_rate=SAMPLE_RATE,
            settings=OpenAISTTService.Settings(model=self._model, language=Language(self._language or self._household)),
        )
