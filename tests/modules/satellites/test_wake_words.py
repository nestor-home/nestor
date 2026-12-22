"""The household's wake word: one word with its variants and sensitivity, and the model trained for it."""

import asyncio
import hashlib
from pathlib import Path

import pytest

from nestor.adapters.storage.file import FileBlobStore
from nestor.core import ContractError, PersonId
from nestor.modules.journal import BlobStore, Journal
from nestor.modules.satellites import (
    WakeModelAdded,
    WakeModelRemoved,
    WakeSensitivity,
    WakeWord,
    WakeWords,
    WakeWordSet,
)
from nestor.modules.satellites.wake_words import MODEL_MAX
from nestor.testing.journal import MemoryBlobStore, MemoryEventLog

MODEL = b"a model trained for Richie"
OTHER_MODEL = b"another one"
MATHIS = PersonId("mathis")
LOW, BALANCED, HIGH = WakeSensitivity.LOW, WakeSensitivity.BALANCED, WakeSensitivity.HIGH


async def started(log: MemoryEventLog, blobs: BlobStore, *, name: str = "Richie") -> WakeWords:
    """The household's word as a restarted Nestor named `name` rebuilds it from the journal."""
    words = WakeWords(Journal(log), blobs, default=name)
    await words.start()
    return words


async def test_the_word_is_the_assistants_name_until_a_person_sets_it_and_it_survives_a_restart() -> None:
    log, blobs = MemoryEventLog(), MemoryBlobStore()
    words = await started(log, blobs)
    assert words.current == WakeWord(word="Richie", variants=(), sensitivity=BALANCED)

    await words.set_word("  Hé   Richie ", ["Ritchie", "ritchie", "hé richie", " Richi "], HIGH, by=MATHIS)

    wanted = WakeWord(word="Hé Richie", variants=("Ritchie", "Richi"), sensitivity=HIGH)
    assert words.current == wanted, "spaces tidied, a variant repeating the word or another one dropped"
    assert (await started(log, blobs)).current == wanted


async def test_setting_the_word_as_it_is_journals_nothing_and_changing_only_its_sensitivity_does() -> None:
    log = MemoryEventLog()
    words = await started(log, MemoryBlobStore())
    journal = Journal(log)
    await words.set_word("Richie", [], BALANCED)
    assert await journal.history(WakeWordSet) == []
    await words.set_word("Richie", [], LOW)
    assert [e.sensitivity for e in await journal.history(WakeWordSet)] == [LOW]
    await words.set_word("Richie", [], LOW)
    assert len(await journal.history(WakeWordSet)) == 1, "the word a person set, as it is: nothing new"


@pytest.mark.parametrize(
    ("word", "variants"),
    [("   ", []), ("x" * 65, []), ("Richie", [f"Richie {n}" for n in range(11)]), ("Richie", ["!!!"])],
    ids=["empty", "too long", "eleven variants", "no word in a variant"],
)
async def test_a_word_off_limits_is_refused_and_changes_nothing(word: str, variants: list[str]) -> None:
    log = MemoryEventLog()
    words = await started(log, MemoryBlobStore())
    with pytest.raises(ContractError):
        await words.set_word(word, variants, BALANCED)
    assert words.current.word == "Richie" and log.entries == []


async def test_a_model_is_served_by_its_digest_only_with_its_format_and_survives_a_restart() -> None:
    log, blobs = MemoryEventLog(), MemoryBlobStore()
    words = await started(log, blobs)

    current = await words.add_model(MODEL, "livekit-v2")

    digest = hashlib.sha256(MODEL).hexdigest()
    assert current.model is not None
    assert (current.model.format, current.model.sha256, current.model.size, current.model.word) == (
        "livekit-v2",
        digest,
        len(MODEL),
        "Richie",
    )
    assert await words.model_file(digest) == MODEL
    picture = await blobs.put(b"a snapshot kept by the journal", "image/jpeg")
    assert await words.model_file(picture.digest) is None, "only the model, never another blob"
    restarted = await started(log, blobs)
    assert restarted.current == current
    assert await restarted.model_file(digest) == MODEL


async def test_a_new_model_replaces_the_old_one_and_its_file() -> None:
    blobs = MemoryBlobStore()
    words = await started(MemoryEventLog(), blobs)
    await words.add_model(MODEL, "openwakeword")
    await words.add_model(OTHER_MODEL, "openwakeword")
    assert await words.model_file(hashlib.sha256(MODEL).hexdigest()) is None
    assert hashlib.sha256(MODEL).hexdigest() not in blobs.blobs
    assert await words.model_file(hashlib.sha256(OTHER_MODEL).hexdigest()) == OTHER_MODEL


async def test_changing_the_word_drops_the_model_trained_for_the_old_one_but_variants_keep_it() -> None:
    log, blobs = MemoryEventLog(), MemoryBlobStore()
    words = await started(log, blobs)
    await words.add_model(MODEL, "openwakeword")
    digest = hashlib.sha256(MODEL).hexdigest()

    await words.set_word("RICHIE", ["Ritchie"], BALANCED)  # the same word, spelt otherwise: the model stays
    assert words.current.model is not None

    await words.set_word("Jeeves", [], HIGH)

    assert words.current == WakeWord(word="Jeeves", sensitivity=HIGH)
    assert await words.model_file(digest) is None
    assert digest not in blobs.blobs
    assert (await started(log, blobs)).current == WakeWord(word="Jeeves", sensitivity=HIGH)
    journaled = [type(e) for e in await Journal(log).history(WakeWordSet, WakeModelAdded, WakeModelRemoved)]
    assert journaled[-2:] == [WakeWordSet, WakeModelRemoved], "whoever follows reads the new word with no model"


async def test_renaming_the_assistant_drops_the_model_trained_for_its_old_name_unless_a_person_set_the_word() -> None:
    log, blobs = MemoryEventLog(), MemoryBlobStore()
    await (await started(log, blobs)).add_model(MODEL, "openwakeword")
    digest = hashlib.sha256(MODEL).hexdigest()

    renamed = await started(log, blobs, name="Jeeves")  # the configuration renamed it, then Nestor restarted

    assert renamed.current == WakeWord(word="Jeeves")
    assert digest not in blobs.blobs
    assert (await started(log, blobs, name="Jeeves")).current == WakeWord(word="Jeeves")
    assert [type(e) for e in await Journal(log).history(WakeModelAdded, WakeModelRemoved)] == [
        WakeModelAdded,
        WakeModelRemoved,
    ], "dropped once, journaled for whoever follows"

    log, blobs = MemoryEventLog(), MemoryBlobStore()
    words = await started(log, blobs)
    await words.set_word("Hé Richie", [], BALANCED)
    await words.add_model(MODEL, "openwakeword")
    assert (await started(log, blobs, name="Jeeves")).current.model is not None, "the word a person set stays"


async def test_a_removal_racing_an_upload_of_the_same_model_never_leaves_a_model_without_its_file(
    tmp_path: Path,
) -> None:
    log, models = MemoryEventLog(), FileBlobStore(tmp_path)  # a real store: writing and deleting take turns
    words = await started(log, models)
    await words.add_model(MODEL, "openwakeword")

    await asyncio.gather(words.add_model(MODEL, "openwakeword"), words.remove_model())

    restarted = await started(log, models)
    model = restarted.current.model
    assert model is None or await restarted.model_file(model.sha256) == MODEL


async def test_removing_the_model_brings_back_keywords() -> None:
    log, blobs = MemoryEventLog(), MemoryBlobStore()
    words = await started(log, blobs)
    await words.add_model(MODEL, "openwakeword")
    assert await words.remove_model() == WakeWord(word="Richie")
    assert (await started(log, blobs)).current == WakeWord(word="Richie")
    with pytest.raises(KeyError):
        await words.remove_model()


@pytest.mark.parametrize(
    ("data", "format"),
    [
        (b"x" * (MODEL_MAX + 1), "openwakeword"),
        (b"", "openwakeword"),
        (MODEL, "Livekit V2"),
        (MODEL, "-livekit"),
    ],
    ids=["too large", "empty", "format with capitals and a space", "format starting with a sign"],
)
async def test_a_model_that_cannot_serve_is_refused(data: bytes, format: str) -> None:
    blobs = MemoryBlobStore()
    words = await started(MemoryEventLog(), blobs)
    with pytest.raises(ContractError):
        await words.add_model(data, format)
    assert words.current.model is None
    assert blobs.blobs == {}


@pytest.mark.parametrize(
    ("said", "to_the_assistant"),
    [
        ("Richie, allume les lumières du salon", "allume les lumières du salon"),
        ("Richie.", ""),
        ("richie !", ""),
        ("ritchie, éteins la télé.", "éteins la télé."),  # a variant
        ("Richy, éteins la télé.", "Richy, éteins la télé."),  # another spelling: not a variant
        ("Hey Richie quelle heure est-il ?", "quelle heure est-il ?"),
        ("Dis Richie, la météo", "la météo"),
        ("demain. Richie, allume la lampe", "allume la lampe"),  # heard before the call
        ("demain. Richie.", ""),
        ("Richie-", ""),  # a dash or quotes written around the call
        ("Richie- allume la cuisine", "allume la cuisine"),
        ("Richie —", ""),
        ('"Richie."', ""),
        ("...", "..."),
        ("Riche idée, ça.", "Riche idée, ça."),  # only starts the same
        ("Richies et compagnie", "Richies et compagnie"),
        (
            "Quelle heure est-il, et peux-tu dire à Richie de venir ?",
            "Quelle heure est-il, et peux-tu dire à Richie de venir ?",
        ),
    ],
)
def test_the_call_heard_at_the_opening_is_not_said_to_the_assistant(said: str, to_the_assistant: str) -> None:
    assert WakeWord.checked("Richie", ["Ritchie"]).called(said) == to_the_assistant
