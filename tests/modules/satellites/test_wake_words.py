"""The household's wake word: one word with its variants and sensitivity, the model trained for it, and how each
device says it listens."""

import hashlib

import pytest

from nestor.core import ContractError, PersonId, utc_now
from nestor.modules.journal import Journal
from nestor.modules.satellites import (
    PROTOCOL,
    Satellite,
    SatelliteRevoked,
    SatelliteWakeWord,
    WakeEngine,
    WakeModelTooLarge,
    WakeWord,
    WakeWords,
)
from nestor.modules.satellites.wake_words import MODEL_MAX
from nestor.testing.journal import MemoryBlobStore, MemoryEventLog
from nestor.testing.satellites import SOFTWARE

MODEL = b"a model trained for Richie"
OTHER_MODEL = b"another one"
MATHIS = PersonId("mathis")
SALON = Satellite(id="enceinte-salon", model="pi", room="salon", capabilities=frozenset(), token_hash="x",
                  paired_at=utc_now(), software=SOFTWARE, protocol=PROTOCOL)  # fmt: skip


async def started(log: MemoryEventLog, blobs: MemoryBlobStore) -> WakeWords:
    """The household's word as a restarted Nestor rebuilds it from the journal."""
    words = WakeWords(Journal(log), blobs, default="Richie")
    await words.start()
    return words


async def test_the_word_is_the_assistants_name_until_a_person_sets_it_and_it_survives_a_restart() -> None:
    log, blobs = MemoryEventLog(), MemoryBlobStore()
    words = await started(log, blobs)
    told: list[WakeWord] = []
    words.follow(told.append)
    assert words.current == WakeWord(word="Richie", variants=(), sensitivity=0.5)

    await words.set_word("  Hé   Richie ", ["Ritchie", "ritchie", "hé richie", " Richi "], 0.7, by=MATHIS)

    wanted = WakeWord(word="Hé Richie", variants=("Ritchie", "Richi"), sensitivity=0.7)
    assert told == [wanted], "spaces tidied, a variant repeating the word or another one dropped"
    assert (await started(log, blobs)).current == wanted


async def test_setting_the_word_as_it_is_tells_nobody_and_changing_only_its_sensitivity_tells_everyone() -> None:
    words = await started(MemoryEventLog(), MemoryBlobStore())
    told: list[WakeWord] = []
    words.follow(told.append)
    await words.set_word("Richie", [], 0.5)
    assert told == []
    await words.set_word("Richie", [], 0.2)
    assert [w.sensitivity for w in told] == [0.2]


@pytest.mark.parametrize(
    ("word", "variants", "sensitivity"),
    [("   ", [], 0.5), ("x" * 65, [], 0.5), ("Richie", [f"Richie {n}" for n in range(11)], 0.5), ("Richie", [], 1.2)],
    ids=["empty", "too long", "eleven variants", "sensitivity above 1"],
)
async def test_a_word_off_limits_is_refused_and_changes_nothing(
    word: str, variants: list[str], sensitivity: float
) -> None:
    log = MemoryEventLog()
    words = await started(log, MemoryBlobStore())
    with pytest.raises(ContractError):
        await words.set_word(word, variants, sensitivity)
    assert words.current.word == "Richie" and log.entries == []


async def test_a_model_is_served_by_its_digest_only_with_its_format_and_survives_a_restart() -> None:
    log, blobs = MemoryEventLog(), MemoryBlobStore()
    words = await started(log, blobs)
    told: list[WakeWord] = []
    words.follow(told.append)

    current = await words.add_model(MODEL, "livekit-v2")

    digest = hashlib.sha256(MODEL).hexdigest()
    assert current.model is not None
    assert (current.model.format, current.model.sha256, current.model.size, current.model.word) == (
        "livekit-v2",
        digest,
        len(MODEL),
        "Richie",
    )
    assert told == [current]
    assert await words.model_file(digest) == MODEL
    picture = await blobs.put(b"a snapshot kept by the journal", "image/jpeg")
    assert await words.model_file(picture.digest) is None, "only the model, never another blob"
    assert (await started(log, blobs)).current == current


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

    await words.set_word("RICHIE", ["Ritchie"], 0.6)  # the same word, spelt otherwise: the model stays
    assert words.current.model is not None

    told: list[WakeWord] = []
    words.follow(told.append)
    await words.set_word("Jeeves", [], 0.6)

    assert told == [WakeWord(word="Jeeves", sensitivity=0.6)]
    assert await words.model_file(digest) is None
    assert digest not in blobs.blobs
    assert (await started(log, blobs)).current == WakeWord(word="Jeeves", sensitivity=0.6)


async def test_removing_the_model_brings_back_keywords() -> None:
    log, blobs = MemoryEventLog(), MemoryBlobStore()
    words = await started(log, blobs)
    await words.add_model(MODEL, "openwakeword")
    assert await words.remove_model() == WakeWord(word="Richie")
    assert (await started(log, blobs)).current == WakeWord(word="Richie")
    with pytest.raises(KeyError):
        await words.remove_model()


@pytest.mark.parametrize(
    ("data", "format", "refused"),
    [
        (b"x" * (MODEL_MAX + 1), "openwakeword", WakeModelTooLarge),
        (b"", "openwakeword", ContractError),
        (MODEL, "Livekit V2", ContractError),
        (MODEL, "-livekit", ContractError),
    ],
    ids=["too large", "empty", "format with capitals and a space", "format starting with a sign"],
)
async def test_a_model_that_cannot_serve_is_refused(data: bytes, format: str, refused: type[Exception]) -> None:
    blobs = MemoryBlobStore()
    words = await started(MemoryEventLog(), blobs)
    with pytest.raises(refused):
        await words.add_model(data, format)
    assert words.current.model is None
    assert blobs.blobs == {}


async def test_what_a_device_says_is_journaled_when_it_changes_and_forgotten_with_the_device() -> None:
    log, blobs = MemoryEventLog(), MemoryBlobStore()
    words = await started(log, blobs)
    await words.observed(SALON, "Richie", WakeEngine.KEYWORDS, None)
    await words.observed(SALON, "Richie", WakeEngine.KEYWORDS, None)  # after a reconnection: nothing new
    await words.observed(SALON, "Richie", WakeEngine.KEYWORDS, "no engine for the format livekit-v2")

    journaled = await Journal(log).history(SatelliteWakeWord)
    assert [e.error for e in journaled] == [None, "no engine for the format livekit-v2"]
    restarted = (await started(log, blobs)).reports()
    assert restarted[SALON.id].error == "no engine for the format livekit-v2"

    await Journal(log).publish(SatelliteRevoked(source="satellites", device_id=SALON.id))
    assert (await started(log, blobs)).reports() == {}
