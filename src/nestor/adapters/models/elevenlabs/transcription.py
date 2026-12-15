"""ElevenLabs Scribe as a transcription model: realtime over WebSocket for the voice, over HTTP for recordings.

Retained on measurements (voice proof of concept): Scribe v2 Realtime with a manual commit, so that the local voice
activity detection and Smart Turn decide when a turn ends. Recordings (a voice message) go to the speech-to-text
endpoint, whose models are not the realtime ones (`file_model`). It hears the household's languages: live, its own
first and the others it may hear (`secondary_languages`, which `scribe_v2_realtime` takes), each committed turn saying
the one it was heard in; in a recording, the household's when it speaks only one, else the one Scribe finds.
"""

from functools import cached_property
from typing import TYPE_CHECKING

import httpx

from nestor.adapters.models.elevenlabs.api import elevenlabs_api
from nestor.adapters.models.pipecat import SAMPLE_RATE, PipecatTranscription
from nestor.adapters.models.recordings import duration_s
from nestor.core import ProviderError, Unit, Usage, report
from nestor.core.i18n import Locale, language_of

if TYPE_CHECKING:
    from pipecat.services.stt_service import STTService


class ElevenLabsTranscription(PipecatTranscription):
    brand = "elevenlabs"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        languages: tuple[Locale, ...],
        name: str,
        file_model: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(languages)
        self.name = name
        self._api_key, self._model, self._file_model = api_key, model, file_model
        self._api = elevenlabs_api(api_key, transport=transport)

    async def close(self) -> None:
        await self._api.aclose()

    def details(self) -> dict[str, str]:
        return {"model": self._model, "file_model": self._file_model}

    async def transcribe(self, audio: bytes, media_type: str) -> str:
        response = await self._api.request(
            "POST",
            "/v1/speech-to-text",
            # one language spoken is said; among several, Scribe finds the one spoken (the file endpoint takes others
            # only with scribe_v3, `secondary_language_codes`)
            data={"model_id": self._file_model, "tag_audio_events": "false"}
            | ({"language_code": self.sole_language} if self.sole_language else {}),
            files={"file": ("recording", audio, media_type)},
        )
        try:
            text = response.json().get("text")
        except ValueError:
            raise ProviderError("elevenlabs", "speech-to-text: the answer is not JSON", transient=True) from None
        seconds = await duration_s(audio)  # billed by how long it lasts
        report(Usage({Unit.REQUESTS: 1} | ({Unit.AUDIO_SECONDS: seconds} if seconds else {}), served=self._file_model))
        return text.strip() if isinstance(text, str) else ""

    def stt(self) -> "STTService":
        from pipecat.services.elevenlabs.stt import CommitStrategy, ElevenLabsRealtimeSTTService

        first, *others = self.languages
        return ElevenLabsRealtimeSTTService(
            api_key=self._api_key,
            sample_rate=SAMPLE_RATE,
            commit_strategy=CommitStrategy.MANUAL,
            include_language_detection=True,  # each committed turn says the language it was heard in
            settings=ElevenLabsRealtimeSTTService.Settings(
                model=self._model,
                language=language_of(first),
                secondary_languages=[language_of(other) for other in others] or None,
            ),
        )

    def recognised(self, code: str | None) -> Locale | None:
        """Scribe names a language in ISO 639-1 (`fr`) or 639-3 (`fra`)."""
        return super().recognised(code) or self._by_scribe_code.get(code or "")

    @cached_property
    def _by_scribe_code(self) -> dict[str, Locale]:
        """The household's languages by how Scribe names them in ISO 639-3 (`fra`), as Pipecat maps them."""
        from pipecat.services.elevenlabs.stt import language_to_elevenlabs_language
        from pipecat.transcriptions.language import Language

        named: dict[str, Locale] = {}
        for language in self.languages:
            try:
                code = language_to_elevenlabs_language(Language(language_of(language)))
            except ValueError:  # a language Pipecat does not know
                continue
            if code:
                named.setdefault(code, language)
        return named
