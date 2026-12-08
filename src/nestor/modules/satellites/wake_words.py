"""The household's wake word: one for every device, by default the assistant's name, with its variants, its
sensitivity, and the model trained for it when a person uploaded one.

Devices spot the word themselves: nothing of the microphone leaves them before a wake. With no model, or one in a format
they have no engine for, they spot it as keywords (the word and its variants spelt out). A model is trained elsewhere
for that exact word and uploaded with its format; Nestor never trains one. A model serves only the word it was trained
for: changing the word drops it. The word and the model are journaled (`wake_word.*`), the model's file is a blob,
fetched by the devices by its digest. Each device says how it listens once it applied the word
(`observation.wake_word`): that is journaled when it changes (`satellite.wake_word`) and kept for the admin.
"""

import logging
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import datetime

from nestor.core import Component, ContractError, PersonId, utc_now
from nestor.modules.journal import BlobStore, Journal
from nestor.modules.satellites.events import (
    SatelliteRevoked,
    SatelliteWakeWord,
    WakeModelAdded,
    WakeModelRemoved,
    WakeWordSet,
)
from nestor.modules.satellites.types import (
    Satellite,
    WakeEngine,
    WakeModel,
    WakeWord,
    WakeWordReport,
    check_model_format,
    same_word,
)

logger = logging.getLogger(__name__)

MODEL_MAX = 20_000_000  # bytes of a model file: a wake word model weighs a few megabytes at most
MODEL_MEDIA_TYPE = "application/octet-stream"


class WakeModelTooLarge(ContractError):
    """An uploaded model is larger than `MODEL_MAX`."""


type Follower = Callable[[WakeWord], None]


class WakeWords(Component):
    """The household's word (`current`), what each device said of it (`reports`), and who follows a change
    (`follow`: the hosts of the devices, which tell their links)."""

    name = "wake-words"

    def __init__(self, journal: Journal, blobs: BlobStore, *, default: str) -> None:
        """`default`: the word until a person sets one, the assistant's name."""
        self.journal, self._blobs = journal, blobs
        self._default = WakeWord.checked(default)
        self._set: WakeWord | None = None  # by a person
        self._model: WakeModel | None = None
        self._reports: dict[str, WakeWordReport] = {}
        self._followers: list[Follower] = []

    async def start(self) -> None:
        """Rebuild the word, its model, and what each device still paired last said."""
        history = await self.journal.history(
            WakeWordSet, WakeModelAdded, WakeModelRemoved, SatelliteWakeWord, SatelliteRevoked
        )
        for event in history:
            match event:
                case WakeWordSet():
                    self._set = WakeWord(word=event.word, variants=event.variants, sensitivity=event.sensitivity)
                case WakeModelAdded():
                    self._model = WakeModel(
                        format=event.format, sha256=event.sha256, size=event.size, word=event.word, added_at=event.at
                    )
                case WakeModelRemoved() if self._model is not None and self._model.sha256 == event.sha256:
                    self._model = None
                case SatelliteWakeWord():
                    self._reports[event.device_id] = WakeWordReport(
                        word=event.word, engine=event.engine, error=event.error, at=event.at
                    )
                case SatelliteRevoked():
                    self._reports.pop(event.device_id, None)

    @property
    def default(self) -> str:
        """The assistant's name: the word while nobody set one."""
        return self._default.word

    @property
    def current(self) -> WakeWord:
        return replace(self._set or self._default, model=self._model)

    def follow(self, follower: Follower) -> None:
        """Call `follower` with the household's word each time it, its variants, its sensitivity or its model change."""
        self._followers.append(follower)

    async def set_word(
        self, word: str, variants: Iterable[str], sensitivity: float, *, by: PersonId | None = None
    ) -> WakeWord:
        """Every device listens for `word` and its variants at that sensitivity from now on; a model trained for
        another word is dropped. `ContractError` when they are off limits (`WakeWord.checked`)."""
        wanted = WakeWord.checked(word, variants, sensitivity)
        if wanted == replace(self.current, model=None):
            return self.current
        await self.journal.publish(
            WakeWordSet(
                source=self.name, word=wanted.word, variants=wanted.variants, sensitivity=wanted.sensitivity, by=by
            )
        )
        self._set = wanted
        if self._model is not None and not same_word(self._model.word, wanted.word):
            await self._drop(by)
        return self._told()

    async def add_model(self, data: bytes, format: str, *, by: PersonId | None = None) -> WakeWord:
        """A model trained for the household's word as it is now, in `format`: devices with an engine for that format
        fetch and use it. It replaces the previous one. `WakeModelTooLarge` beyond `MODEL_MAX`, `ContractError` for a
        format off its pattern."""
        format = check_model_format(format)
        if not data:
            raise ContractError("a wake word model is not empty")
        if len(data) > MODEL_MAX:
            raise WakeModelTooLarge(f"a wake word model is at most {MODEL_MAX // 1_000_000} MB")
        blob = await self._blobs.put(data, MODEL_MEDIA_TYPE)
        previous = self._model
        if previous is not None and (previous.sha256, previous.format) == (blob.digest, format):
            return self.current
        event = WakeModelAdded(
            source=self.name, format=format, sha256=blob.digest, size=blob.size, word=self.current.word, by=by
        )
        await self.journal.publish(event)
        self._model = WakeModel(format=format, sha256=blob.digest, size=blob.size, word=event.word, added_at=event.at)
        if previous is not None and previous.sha256 != blob.digest:
            await self._blobs.delete(previous.sha256)
        return self._told()

    async def remove_model(self, *, by: PersonId | None = None) -> WakeWord:
        """Devices go back to keyword spotting; `KeyError` when there is no model."""
        if self._model is None:
            raise KeyError("no wake word model")
        await self._drop(by)
        return self._told()

    async def model_file(self, sha256: str) -> bytes | None:
        """The current model's file, when `sha256` is its digest; `None` for any other (an old one, a guess)."""
        if self._model is None or self._model.sha256 != sha256:
            return None
        try:
            return await self._blobs.get(sha256)
        except KeyError:
            logger.warning("the wake word model %s is missing from the blobs: upload it again", sha256)
            return None

    def reports(self) -> dict[str, WakeWordReport]:
        """How each device last said it listens for the word, by device id."""
        return dict(self._reports)

    async def observed(
        self, satellite: Satellite, word: str, engine: WakeEngine, error: str | None, *, at: datetime | None = None
    ) -> None:
        """What a device said once it applied the word: journaled when it changed."""
        report = WakeWordReport(word=word, engine=engine, error=error, at=at or utc_now())
        known = self._reports.get(satellite.id)
        if known is not None and replace(known, at=report.at) == report:
            return
        self._reports[satellite.id] = report
        await self.journal.publish(
            SatelliteWakeWord(
                source=self.name, device_id=satellite.id, room=satellite.room, word=word, engine=engine, error=error
            )
        )

    async def _drop(self, by: PersonId | None) -> None:
        assert self._model is not None
        sha256 = self._model.sha256
        await self.journal.publish(WakeModelRemoved(source=self.name, sha256=sha256, by=by))
        self._model = None
        await self._blobs.delete(sha256)

    def _told(self) -> WakeWord:
        current = self.current
        for follower in self._followers:
            follower(current)
        return current
