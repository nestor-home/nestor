"""Speech recognition with sherpa-onnx (`pip install 'nestor-home[voice,voice-id]'`): a model run on the CPU, on
this machine, so nothing said leaves the house and no key is needed.

`model` names one of the catalogue (`catalogue.py`), downloaded once from the sherpa-onnx releases into
`<data_dir>/models/speech/`, checked against its pinned sha256 and unpacked there. Parakeet TDT v3 hears 25 European
languages, French and English among them, and finds the language by itself: it cannot keep to the household's, and
does not say which it heard.

Recordings (a voice message, OGG/Opus or any format FFmpeg reads) are decoded by PyAV, which the voice extra
installs. The voice of satellites runs it segment by segment: the pipeline's voice activity detection cuts each
turn, transcribed whole (0.26 s for 4 s of speech on an Apple M-series laptop, not measured on a Raspberry Pi)."""

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from nestor.adapters.models.pipecat import SAMPLE_RATE, PipecatTranscription
from nestor.adapters.models.sherpa_onnx.audio import decoded
from nestor.adapters.models.sherpa_onnx.catalogue import TRANSCRIPTION_FOLDER, TRANSCRIPTION_RELEASE, TRANSCRIPTIONS
from nestor.adapters.models.sherpa_onnx.releases import fetch_archive
from nestor.core import ContractError, ProviderError, Unit, Usage, report
from nestor.core.i18n import Locale

if TYPE_CHECKING:
    import numpy
    import sherpa_onnx
    from pipecat.services.stt_service import STTService


class SherpaOnnxTranscription(PipecatTranscription):
    """Contract: `start` fetches the model when it is not there yet and loads it; each transcription runs its own
    stream in a worker thread, so recordings and turns may be heard at once."""

    name = "sherpa-onnx"
    local = True

    def __init__(
        self,
        *,
        model: str,
        data_dir: Path,
        languages: tuple[Locale, ...],
        threads: int = 2,
        release: str = TRANSCRIPTION_RELEASE,
        provider: str = "sherpa-onnx",
    ) -> None:
        if model not in TRANSCRIPTIONS:
            raise ContractError(f"{provider}: {model!r} is not in the catalogue ({', '.join(TRANSCRIPTIONS)})")
        self._model, self._catalogued = model, TRANSCRIPTIONS[model]
        self._threads, self._release, self._provider = threads, release, provider
        self.languages = languages
        self._folder = data_dir / TRANSCRIPTION_FOLDER
        self._recognizer: sherpa_onnx.OfflineRecognizer | None = None
        self.brand = self._catalogued.brand

    def details(self) -> Mapping[str, str]:
        return {"model": self._model, "threads": str(self._threads)}

    async def start(self) -> None:
        model = self._catalogued
        into, archive = self._folder / model.folder, self._folder / model.archive
        await fetch_archive(self._release + model.archive, archive, into, model.sha256, provider=self._provider)
        self._recognizer = await asyncio.to_thread(self._load)

    async def close(self) -> None:
        self._recognizer = None

    def _load(self) -> "sherpa_onnx.OfflineRecognizer":
        import sherpa_onnx

        model = self._catalogued
        found = self._folder / model.folder / model.folder  # the archive holds its own folder
        try:
            return sherpa_onnx.OfflineRecognizer.from_transducer(
                encoder=str(found / model.encoder),
                decoder=str(found / model.decoder),
                joiner=str(found / model.joiner),
                tokens=str(found / "tokens.txt"),
                model_type=model.kind,
                num_threads=self._threads,
            )
        except (RuntimeError, ValueError) as error:
            raise ProviderError(self._provider, f"cannot load {self._model}: {error}", transient=False) from None

    async def transcribe(self, audio: bytes, media_type: str) -> str:
        samples = await asyncio.to_thread(decoded, audio, self._provider)
        report(Usage({Unit.AUDIO_SECONDS: len(samples) / SAMPLE_RATE, Unit.REQUESTS: 1}, served=self._model))
        return await self.hear(samples)

    async def hear(self, samples: "numpy.ndarray") -> str:
        """What is said in mono `SAMPLE_RATE` samples between -1 and 1."""
        recognizer = self._recognizer
        if recognizer is None:
            raise ContractError(f"{self._provider}: used before start()")
        return await asyncio.to_thread(_recognized, recognizer, samples)

    def stt(self) -> "STTService":
        from nestor.adapters.models.sherpa_onnx.pipeline import SherpaSegmentedSTT

        return SherpaSegmentedSTT(self)


def _recognized(recognizer: "sherpa_onnx.OfflineRecognizer", samples: "numpy.ndarray") -> str:
    stream = recognizer.create_stream()
    stream.accept_waveform(SAMPLE_RATE, samples)
    recognizer.decode_stream(stream)
    return stream.result.text.strip()
