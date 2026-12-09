"""ElevenLabs Scribe as a transcription model: realtime over WebSocket for the voice, over HTTP for recordings.

Retained on measurements (voice proof of concept): Scribe v2 Realtime with a manual commit, so that the local voice
activity detection and Smart Turn decide when a turn ends. Recordings (a voice message) go to the speech-to-text
endpoint, whose models are not the realtime ones (`file_model`). Scribe finds the language each turn is spoken in,
unless `languages` says which to expect: live, the first and the others it may hear (`secondary_languages`, which
`scribe_v2_realtime` takes); in a recording, the one language when only one is listed.
"""

from typing import TYPE_CHECKING

import httpx

from nestor.adapters.models.elevenlabs.api import elevenlabs_api
from nestor.adapters.models.pipecat import SAMPLE_RATE, PipecatTranscription
from nestor.adapters.models.recordings import duration_s
from nestor.core import ProviderError, Unit, Usage, report

if TYPE_CHECKING:
    from pipecat.services.stt_service import STTService


class ElevenLabsTranscription(PipecatTranscription):
    brand = "elevenlabs"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        languages: tuple[str, ...] = (),
        name: str,
        file_model: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.name = name
        self._api_key, self._model, self._languages, self._file_model = api_key, model, languages, file_model
        self._api = elevenlabs_api(api_key, transport=transport)

    async def close(self) -> None:
        await self._api.aclose()

    def details(self) -> dict[str, str]:
        languages = {"languages": ", ".join(self._languages)} if self._languages else {}
        return {"model": self._model, "file_model": self._file_model} | languages

    async def transcribe(self, audio: bytes, media_type: str) -> str:
        response = await self._api.request(
            "POST",
            "/v1/speech-to-text",
            # one language known is said; among several, Scribe finds the one spoken (the file endpoint takes others
            # only with scribe_v3, `secondary_language_codes`)
            data={"model_id": self._file_model, "tag_audio_events": "false"}
            | ({"language_code": self._languages[0]} if len(self._languages) == 1 else {}),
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
        from pipecat.transcriptions.language import Language

        first, *others = self._languages or (None,)
        return ElevenLabsRealtimeSTTService(
            api_key=self._api_key,
            sample_rate=SAMPLE_RATE,
            commit_strategy=CommitStrategy.MANUAL,
            settings=ElevenLabsRealtimeSTTService.Settings(
                model=self._model,
                language=Language(first) if first else None,
                secondary_languages=others or None,
            ),
        )
