"""Configuration of the satellites channel, and how it is built. Discovering it imports no Pipecat: only building a
channel with a `voice` section does, and without the `voice` extra that fails with the requirement to install."""

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from nestor.adapters.models.pipecat import PipecatSpeech, PipecatTranscription
from nestor.core import Component, ContractError
from nestor.modules.channels import SpeechModel, TranscriptionModel
from nestor.runtime.config import SPEECH_MODEL, TRANSCRIPTION_MODEL
from nestor.runtime.plugins import ChannelSettings, Services

VOICE_REQUIREMENT = "nestor-home[voice]"
LISTEN_S = 5.0  # counted from the device's first audio after its wake
# not measured: after an answer, room for a follow-up but not for the talk that comes after; after a question, the
# time to think and answer
IDLE_S = 4.0
QUESTION_S = 8.0
# Measured on the `speaker-id` bench with CAM++ (the default voice model), the first turn of a voice against the first
# second of its later turns, far from the microphone with another voice under it: 5.7 % of them fall below 0.1, against
# a third of another voice's (2.2 % and a quarter close to it). Ignoring the person costs more than letting the
# television cut in, as it would without a voice followed.
OTHER_VOICE_BELOW = 0.1
PORT = 8471  # the admin's default plus one; clear of Gradio (7860), llama.cpp (8080) and other usual ports


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnSettings:
    """When a spoken turn ends (`voice/turns.py`); the defaults are the ones the `turns` bench measured."""

    vad_start_s: float = 0.15
    vad_stop_s: float = 0.3  # silence before Smart Turn is asked whether the sentence is complete
    incomplete_stop_s: float = 1.5  # silence after which a turn Smart Turn judges incomplete is given anyway
    stop_timeout_s: float = 5.0  # a turn that no strategy ends is ended after this silence
    long_speech_s: float = 1.2  # speech this long over the assistant cuts it off, even mistranscribed
    speculation_s: float = 5.0  # an answer started at a pause that the turn neither confirms nor withdraws is dropped
    anticipate: bool = True  # answer from the first pause (`AnticipatedTurnStop`), or only once the turn ends


class VoiceSettings(BaseModel):
    """How satellites allowed audio are heard and answered aloud (needs the `voice` extra)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    transcription: str = Field(json_schema_extra=TRANSCRIPTION_MODEL)  # a model of `models` that hears people
    speech: str = Field(json_schema_extra=SPEECH_MODEL)  # a model of `models` that gives the assistant its voice
    style: str = ""  # how the assistant writes for this voice (e.g. the expression tags it performs)
    quiet_s: float = Field(default=0.5, ge=0)  # silence before an unprompted message is spoken
    # How long a device's microphone stays open for speech after it wakes or after a question, before it sleeps
    # again (`intent.sleep {no_speech}`); not measured yet.
    listen_s: float = Field(default=LISTEN_S, gt=0)
    # How long a conversation stays open after the assistant's answer with nothing said to it, before the device
    # sleeps again (`intent.sleep {no_speech}`): `question_s` when the answer asks the person something, `idle_s`
    # after any other answer and after a wordless acknowledgement.
    idle_s: float = Field(default=IDLE_S, gt=0)
    question_s: float = Field(default=QUESTION_S, gt=0)
    # Once woken, the conversation follows the first voice it answers, when voices are recognised (`voices`): speech
    # whose voiceprint is less similar than this to theirs (cosine, on the voice model's scale) is another voice's,
    # which neither opens a turn nor cuts the answer off. Speech too short or not recognised is told nothing and
    # counts as theirs. `null` follows no voice: whoever speaks near the device is heard.
    other_voice_below: float | None = Field(default=OTHER_VOICE_BELOW, ge=-1, le=1)


class SatellitesSettings(ChannelSettings):
    host: str = "localhost"
    port: int = Field(default=PORT, ge=0, le=65535)
    # How satellites reach this server ("http://nestor.local:8471"), for pairing URIs; by default its
    # host and port, or the admin's host name when it listens on every interface.
    public_url: str | None = Field(default=None, pattern=r"^https?://")
    voice: VoiceSettings | None = None  # without it, satellites talk in writing only
    send_timeout_s: float = Field(default=30.0, gt=0)  # how long an unprompted message waits to be said


def build(settings: SatellitesSettings, name: str, services: Services) -> Component:
    from nestor.adapters.channels.satellites.channel import SatellitesChannel

    voice = None
    if settings.voice is not None:
        from nestor.adapters.channels.satellites.voice.audio import SatelliteVoice
        from nestor.adapters.channels.satellites.voice.session import SessionSettings
        from nestor.adapters.channels.satellites.voice.speech import ModelSpeech

        said = settings.voice
        transcription = services.model(said.transcription, TranscriptionModel, ("voice", "transcription"))
        speech = services.model(said.speech, SpeechModel, ("voice", "speech"))
        if not isinstance(transcription, PipecatTranscription) or not isinstance(speech, PipecatSpeech):
            raise ContractError(
                f"{name}: the voice runs Pipecat services; {said.transcription} or {said.speech} has none"
            )
        voice = SatelliteVoice(
            name,
            speech=ModelSpeech(transcription, speech),
            settings=SessionSettings(
                quiet_s=said.quiet_s,
                listen_s=said.listen_s,
                idle_s=said.idle_s,
                question_s=said.question_s,
                other_voice_below=said.other_voice_below,
            ),
        )
    return SatellitesChannel(
        name,
        host=settings.host,
        port=settings.port,
        public_url=settings.public_url,
        voice=voice,
        ice=services.ice,
        style=settings.voice.style if settings.voice else "",
        send_timeout_s=settings.send_timeout_s,
        conversation_ends_after_s=settings.conversation_ends_after_s,
    )
