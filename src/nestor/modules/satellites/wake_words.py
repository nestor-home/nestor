"""The household's wake word: one for every device, by default the assistant's name, with its variants, its
sensitivity, and the model trained for it when a person uploaded one.

Devices spot the word themselves: nothing of the microphone leaves them before a wake. With no model, or one in a format
they have no engine for, they spot it as keywords (the word and its variants spelt out). A model is trained elsewhere
for that exact word and uploaded with its format; Nestor never trains one. A model serves only the word it was trained
for: changing the word drops it. The word and the model are journaled (`wake_word.*`): whoever tells the devices follows
those events. The model's file is a blob of a store of its own, so dropping it never touches what else Nestor keeps by
content; devices fetch it by its digest. How each device says it listens is its own state, kept by the pairing service
(`Pairing.wake_report`).
"""

import asyncio
import logging
import re
from collections.abc import Iterable
from dataclasses import replace

from nestor.core import Component, ContractError, PersonId
from nestor.modules.journal import BlobStore, Journal
from nestor.modules.satellites.events import WakeModelAdded, WakeModelRemoved, WakeWordSet
from nestor.modules.satellites.types import FORMAT_PATTERN, WakeModel, WakeSensitivity, WakeWord, same_word

logger = logging.getLogger(__name__)

MODEL_MAX = 20_000_000  # bytes of a model file: a wake word model weighs a few megabytes at most


class WakeWords(Component):
    """The household's word (`current`) and the file of its model (`model_file`)."""

    name = "wake-words"

    def __init__(self, journal: Journal, models: BlobStore, *, default: str) -> None:
        """`models`: where model files are kept, for them alone. `default`: the word until a person sets one, the
        assistant's name."""
        self.journal, self._blobs = journal, models
        self._changing = asyncio.Lock()  # one change at a time: a model always matches the word and its file is there
        self._default = WakeWord.checked(default)
        self._set: WakeWord | None = None  # by a person
        self._model: WakeModel | None = None
        self._file: bytes | None = None  # the model's file once read: one copy, whatever the devices fetching it

    async def start(self) -> None:
        """Rebuild the word and its model."""
        for event in await self.journal.history(WakeWordSet, WakeModelAdded, WakeModelRemoved):
            match event:
                case WakeWordSet():
                    self._set = WakeWord(word=event.word, variants=event.variants, sensitivity=event.sensitivity)
                case WakeModelAdded():
                    self._model = WakeModel(
                        format=event.format, sha256=event.sha256, size=event.size, word=event.word, added_at=event.at
                    )
                case WakeModelRemoved() if self._model is not None and self._model.sha256 == event.sha256:
                    self._model = None
        if self._model is not None and not same_word(self._model.word, self.current.word):
            # the assistant was renamed while nobody had set a word: the model serves the old name
            await self._drop_model(self._model)

    @property
    def default(self) -> str:
        """The assistant's name: the word while nobody set one."""
        return self._default.word

    @property
    def current(self) -> WakeWord:
        return replace(self._set or self._default, model=self._model)

    async def set_word(
        self, word: str, variants: Iterable[str], sensitivity: WakeSensitivity, *, by: PersonId | None = None
    ) -> WakeWord:
        """Every device listens for `word` and its variants at that sensitivity from now on; a model trained for
        another word is dropped. `ContractError` when they are off limits (`WakeWord.checked`)."""
        wanted = WakeWord.checked(word, variants, sensitivity)
        async with self._changing:
            if wanted == (self._set or self._default):
                return self.current
            model = self._model
            dropped = model if model is not None and not same_word(model.word, wanted.word) else None
            await self.journal.publish(
                WakeWordSet(
                    source=self.name, word=wanted.word, variants=wanted.variants, sensitivity=wanted.sensitivity, by=by
                )
            )
            if dropped is not None:  # journaled before either is applied: whoever follows reads the word with no model
                await self.journal.publish(WakeModelRemoved(source=self.name, sha256=dropped.sha256, by=by))
                self._model, self._file = None, None
            self._set = wanted
            if dropped is not None:
                await self._blobs.delete(dropped.sha256)
            return self.current

    async def add_model(self, data: bytes, format: str, *, by: PersonId | None = None) -> WakeWord:
        """A model trained for the household's word as it is now, in `format`: devices with an engine for that format
        fetch and use it. It replaces the previous one. `ContractError` for an empty file or one beyond `MODEL_MAX`,
        or a format off its pattern (`FORMAT_PATTERN`)."""
        if not 0 < len(data) <= MODEL_MAX:
            raise ContractError(f"a wake word model is 1 byte to {MODEL_MAX // 1_000_000} MB")
        if not re.match(FORMAT_PATTERN, format):
            raise ContractError(
                f"model format {format!r}: 1 to 64 of a-z, 0-9, '.', '_' and '-', not starting with a sign"
            )
        async with self._changing:
            word = self.current.word  # the word it was trained for: the one as the upload began
            blob = await self._blobs.put(data, "application/octet-stream")
            previous = self._model
            if previous is not None and (previous.sha256, previous.format) == (blob.digest, format):
                return self.current
            event = WakeModelAdded(
                source=self.name, format=format, sha256=blob.digest, size=blob.size, word=word, by=by
            )
            await self.journal.publish(event)
            self._model = WakeModel(format=format, sha256=blob.digest, size=blob.size, word=word, added_at=event.at)
            self._file = data
            if previous is not None and previous.sha256 != blob.digest:
                await self._blobs.delete(previous.sha256)
            return self.current

    async def remove_model(self, *, by: PersonId | None = None) -> WakeWord:
        """Devices go back to keyword spotting; `KeyError` when there is no model."""
        async with self._changing:
            if self._model is None:
                raise KeyError("no wake word model")
            await self._drop_model(self._model, by)
            return self.current

    async def _drop_model(self, model: WakeModel, by: PersonId | None = None) -> None:
        """Journal the model's removal, then forget it and delete its file."""
        sha256 = model.sha256
        await self.journal.publish(WakeModelRemoved(source=self.name, sha256=sha256, by=by))
        self._model, self._file = None, None
        await self._blobs.delete(sha256)

    async def model_file(self, sha256: str) -> bytes | None:
        """The current model's file, when `sha256` is its digest; `None` for any other (an old one, a guess)."""
        model = self._model
        if model is None or model.sha256 != sha256:
            return None
        if self._file is None:
            try:
                data = await self._blobs.get(sha256)
            except KeyError:
                logger.warning("the wake word model %s is missing from the blobs: upload it again", sha256)
                return None
            if self._model is model:  # still the current one once read
                self._file = data
            return data
        return self._file
