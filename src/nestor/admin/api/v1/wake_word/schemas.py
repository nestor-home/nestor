"""The household's wake word as the admin shows it: the word, its variants and sensitivity, its model and how each
device listens for it."""

from datetime import datetime
from typing import Annotated

from pydantic import Base64Bytes, BaseModel, Field

from nestor.admin.api.v1.shared import Input
from nestor.modules.satellites import (
    AUDIO_CAPTURE,
    Pairing,
    Satellite,
    WakeEngine,
    WakeModel,
    WakeWord,
    WakeWordReport,
    WakeWords,
    same_word,
)
from nestor.modules.satellites.types import FORMAT_PATTERN, MAX_VARIANTS, MAX_WAKE_WORD

Spelling = Annotated[str, Field(min_length=1, max_length=MAX_WAKE_WORD)]  # a word or one of its variants


class WakeModelOut(BaseModel):
    format: str  # what devices pick their engine by, as its uploader named it
    sha256: str
    size: int  # bytes
    word: str  # the word it was trained for
    added_at: datetime | None

    @classmethod
    def of(cls, model: WakeModel) -> "WakeModelOut":
        return cls(format=model.format, sha256=model.sha256, size=model.size, word=model.word, added_at=model.added_at)


class DeviceWakeOut(BaseModel):
    """A satellite allowed `audio.capture`, and how it last said it listens for the word."""

    device_id: str
    name: str | None
    room: str
    engine: WakeEngine | None  # None: it has not said yet
    word: str | None  # the word it said it listens for
    current: bool  # it listens for the household's word as it is now
    error: str | None  # why it could not use the model, in English, as the device said
    reported_at: datetime | None

    @classmethod
    def of(cls, satellite: Satellite, report: WakeWordReport | None, word: str) -> "DeviceWakeOut":
        return cls(
            device_id=satellite.id,
            name=satellite.name,
            room=satellite.room,
            engine=report.engine if report else None,
            word=report.word if report else None,
            current=report is not None and same_word(report.word, word),
            error=report.error if report else None,
            reported_at=report.at if report else None,
        )


class WakeWordOut(BaseModel):
    word: str  # what every device listens for
    variants: list[str]  # other spellings that wake a device too
    sensitivity: float  # 0 to 1: higher wakes more easily, and by mistake more often
    default_word: str  # the assistant's name: the word until a person sets one
    model: WakeModelOut | None  # None: devices spot the word as keywords, with more false wakes
    devices: list[DeviceWakeOut]  # every paired satellite allowed `audio.capture`

    @classmethod
    def of(cls, wake: WakeWord, words: WakeWords, pairing: Pairing) -> "WakeWordOut":
        reports = words.reports()
        return cls(
            word=wake.word,
            variants=list(wake.variants),
            sensitivity=wake.sensitivity,
            default_word=words.default,
            model=WakeModelOut.of(wake.model) if wake.model else None,
            devices=[
                DeviceWakeOut.of(s, reports.get(s.id), wake.word)
                for s in pairing.satellites()
                if AUDIO_CAPTURE in s.capabilities
            ],
        )


class WakeWordIn(Input):
    word: Spelling
    variants: list[Spelling] = Field(default=[], max_length=MAX_VARIANTS)  # repeats are dropped
    sensitivity: float = Field(ge=0, le=1)


class WakeModelIn(Input):
    format: str = Field(pattern=FORMAT_PATTERN)  # `livekit-v2`, `openwakeword`, or a format of one's own
    model: Base64Bytes  # the file, in base64
