"""What configures ElevenLabs' transcription and speech models, and how they are built."""

from typing import Annotated

from pydantic import Field

from nestor.adapters.models.elevenlabs.speech import ElevenLabsSpeech
from nestor.adapters.models.elevenlabs.transcription import ElevenLabsTranscription
from nestor.runtime.plugins import AdapterSettings, RequiredSecret, Services


class ElevenLabsTranscriptionSettings(AdapterSettings):
    api_key: RequiredSecret
    model: str = "scribe_v2_realtime"  # the voice's, live
    file_model: str = "scribe_v2"  # recordings' (a voice message)
    # what people speak, ISO 639-1 (fr), the most heard first: none, Scribe finds each turn's language by itself;
    # given, the first is the one it expects and the others those it may also hear (Scribe v3)
    languages: tuple[Annotated[str, Field(pattern=r"^[a-z]{2}$")], ...] = ()


def build_transcription(
    settings: ElevenLabsTranscriptionSettings, name: str, services: Services
) -> ElevenLabsTranscription:
    return ElevenLabsTranscription(
        api_key=settings.api_key.get_secret_value(),
        model=settings.model,
        file_model=settings.file_model,
        languages=settings.languages,
        name=name,
    )


class ElevenLabsSpeechSettings(AdapterSettings):
    api_key: RequiredSecret
    voice_id: str = Field(min_length=1)  # a voice of the account's library
    model: str = "eleven_v4_turbo"


def build_speech(settings: ElevenLabsSpeechSettings, name: str, services: Services) -> ElevenLabsSpeech:
    return ElevenLabsSpeech(
        api_key=settings.api_key.get_secret_value(), model=settings.model, voice_id=settings.voice_id, name=name
    )
