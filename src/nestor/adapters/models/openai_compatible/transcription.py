"""TranscriptionModel over any OpenAI-compatible `/audio/transcriptions` endpoint: OpenAI, Groq, Mistral (Voxtral),
DeepInfra, a local speaches or whisper.cpp server.

Recordings (a voice message) go to the endpoint as they are. The voice of satellites runs Pipecat's segmented
service against the same endpoint: the pipeline's voice activity detection cuts each turn, and the whole turn is
transcribed at once. No realtime stream: the first words wait for the end of the turn.

It cannot keep to the household's languages when there are several: the endpoint takes one language or none. A
recording is said in the household's when it speaks only one, else the endpoint finds it among all it knows. The live
voice always names one, the household's own: Pipecat's `OpenAISTTService` (1.18) asserts a language and sends it with
every turn, so it cannot leave the endpoint to find it, and hears every turn in that language."""

from typing import TYPE_CHECKING

from nestor.adapters.common.http import HttpApi
from nestor.adapters.models.common import brand, on_premises
from nestor.adapters.models.openai_compatible.wire import file_name
from nestor.adapters.models.pipecat import SAMPLE_RATE, PipecatTranscription
from nestor.adapters.models.recordings import duration_s
from nestor.core import ProviderError, Unit, Usage, report
from nestor.core.i18n import Locale, language_of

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
        languages: tuple[Locale, ...],
        timeout_s: float = 60.0,
        provider: str = "openai-compatible-transcription",
    ) -> None:
        self._base_url, self._api_key, self._model = base_url.rstrip("/"), api_key, model
        self.languages = languages
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
        self._api = HttpApi(provider, self._base_url, headers=headers, secret=api_key, timeout_s=timeout_s)
        self._provider = provider
        self.brand, self.local = brand(base_url), on_premises(base_url)

    def details(self) -> dict[str, str]:
        return {"model": self._model}

    async def close(self) -> None:
        await self._api.aclose()

    async def transcribe(self, audio: bytes, media_type: str) -> str:
        response = await self._api.request(
            "POST",
            "/audio/transcriptions",
            data={"model": self._model, "response_format": "json"}
            | ({"language": language_of(self.languages[0])} if len(self.languages) == 1 else {}),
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
            settings=OpenAISTTService.Settings(model=self._model, language=Language(language_of(self.languages[0]))),
        )
