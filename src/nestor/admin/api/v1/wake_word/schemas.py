"""The household's wake word as the admin shows it: the word, its variants and sensitivity, and its model."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field

from nestor.admin.api.v1.shared import Input
from nestor.modules.satellites import WakeModel, WakeSensitivity, WakeWords
from nestor.modules.satellites.types import MAX_VARIANTS, MAX_WAKE_WORD

Spelling = Annotated[str, Field(min_length=1, max_length=MAX_WAKE_WORD)]  # a word or one of its variants


class WakeModelOut(BaseModel):
    format: str  # what devices pick their engine by, as its uploader named it
    sha256: str
    size: int  # bytes
    word: str  # the word it was trained for
    added_at: datetime

    @classmethod
    def of(cls, model: WakeModel) -> "WakeModelOut":
        return cls(format=model.format, sha256=model.sha256, size=model.size, word=model.word, added_at=model.added_at)


class WakeWordOut(BaseModel):
    word: str  # what every device listens for
    variants: list[str]  # other spellings that wake a device too
    sensitivity: WakeSensitivity  # fewer false wakes, balanced, or fewer misses
    default_word: str  # the assistant's name: the word until a person sets one
    model: WakeModelOut | None  # None: devices spot the word as keywords, with more false wakes

    @classmethod
    def of(cls, words: WakeWords) -> "WakeWordOut":
        wake = words.current
        return cls(
            word=wake.word,
            variants=list(wake.variants),
            sensitivity=wake.sensitivity,
            default_word=words.default,
            model=WakeModelOut.of(wake.model) if wake.model else None,
        )


class WakeWordIn(Input):
    word: Spelling
    variants: list[Spelling] = Field(default=[], max_length=MAX_VARIANTS)  # repeats are dropped
    sensitivity: WakeSensitivity
