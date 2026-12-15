"""Home Assistant's own agent asked first, against a fake Home Assistant: recognised in the turn's language without
acting, then acted on, only when nothing the household guards is touched; what Assist did is the outcome, questions
and the rest go on to the model."""

from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import pytest

from nestor.adapters.home.home_assistant import HomeAssistantSettings, PresenceMapping
from nestor.adapters.home.home_assistant.assist import AssistSettings, HomeAssistantCommands
from nestor.modules.conversation import Handled, LocalAnswer, Passed, Recognised

from .test_home_assistant import TOKEN, FakeHomeAssistant, entity

SALON = "Allume la lumière du salon"
LIGHT = "HassTurnOn light.salon"  # what it acts on


def matched(intent: str, *targets: str, source: str = "builtin") -> dict[str, Any]:
    """What Assist's debug says of a sentence it recognised, acting on nothing."""
    return {
        "intent": {"name": intent},
        "slots": {},
        "details": {},
        "targets": {target: {"matched": True} for target in targets},
        "match": True,
        "sentence_template": "",
        "unmatched_slots": {},
        "source": source,
    }


def said(kind: str, speech: str, **data: Any) -> dict[str, Any]:
    return {"response_type": kind, "language": "fr", "speech": {"plain": {"speech": speech}}, "data": data}


async def handle(commands: HomeAssistantCommands, text: str, language: str) -> LocalAnswer | Passed:
    """Recognised, then done: what a turn said for sure goes through."""
    found = await commands.recognise(text, language)
    return await commands.act(found) if isinstance(found, Recognised) else found


@pytest.fixture
async def home() -> AsyncIterator[FakeHomeAssistant]:
    async with FakeHomeAssistant() as fake:
        fake.expose("light.salon", "off", friendly_name="Lumière salon")
        fake.expose("lock.entree", "locked", friendly_name="Porte d'entrée")
        fake.expose("cover.garage", "closed", friendly_name="Porte du garage", device_class="garage")
        fake.entities.append(entity("switch.cachee"))  # not shown to Assist: nothing says what it is
        fake.state("switch.cachee", "off")
        yield fake


@pytest.fixture
async def commands(home: FakeHomeAssistant) -> AsyncIterator[HomeAssistantCommands]:
    settings = HomeAssistantSettings(url=home.url, token=TOKEN)
    presence = home.source(PresenceMapping(people={}), covers=settings.covers)
    await presence.start()
    commands = HomeAssistantCommands(home.url, TOKEN, AssistSettings(timeout_s=1.0), presence.guarded)
    yield commands
    await commands.aclose()
    await presence.close()


@pytest.mark.parametrize(
    ("words", "intent"),
    [
        ("Déverrouille l'entrée", matched("HassTurnOff", "lock.entree")),
        ("Ouvre le garage", matched("HassTurnOn", "cover.garage")),
        ("Allume tout", matched("HassTurnOn", "light.salon", "lock.entree")),
        ("Allume la prise cachée", matched("HassTurnOn", "switch.cachee")),
        ("Ouvre tout", matched("OpenEverything", source="custom")),  # an intent_script: it may do anything
    ],
    ids=["a lock", "a garage door", "one of several", "an entity it does not show", "an intent of its own"],
)
async def test_what_the_household_guards_is_never_acted_on_and_goes_to_the_model(
    home: FakeHomeAssistant, commands: HomeAssistantCommands, words: str, intent: dict[str, Any]
) -> None:
    home.intents[words] = intent
    home.answers[words] = said("action_done", "C'est fait")
    assert await handle(commands, words, "fr") is Passed.GUARDED
    assert home.processed == [], "Assist was never asked to act"


async def test_a_request_assist_recognises_is_done_there_and_says_what_it_acted_on(
    home: FakeHomeAssistant, commands: HomeAssistantCommands
) -> None:
    home.intents[SALON] = matched("HassTurnOn", "light.salon")
    home.answers[SALON] = said("action_done", "Lumière allumée", success=[{"id": "light.salon"}], failed=[])
    found = await commands.recognise(SALON, "fr")
    assert home.processed == [], "recognised, not done: the request may not be complete yet"
    assert isinstance(found, Recognised) and (found.text, found.language, found.done) == (SALON, "fr", LIGHT)
    assert await commands.act(found) == LocalAnswer(Handled.ACTED, "Lumière allumée", LIGHT)
    home.intents["Mets un minuteur de 5 minutes"] = matched("HassStartTimer")  # acts on no entity
    home.answers["Mets un minuteur de 5 minutes"] = said("action_done", "Minuteur lancé")
    assert (await handle(commands, "Mets un minuteur de 5 minutes", "fr")) == LocalAnswer(
        Handled.ACTED, "Minuteur lancé", "HassStartTimer"
    )
    assert home.processed == [SALON, "Mets un minuteur de 5 minutes"]


async def test_acting_has_only_the_time_recognising_left(
    home: FakeHomeAssistant, commands: HomeAssistantCommands
) -> None:
    """One timeout for both, so that a slow Home Assistant never makes the turn wait twice for it."""
    home.intents[SALON] = matched("HassTurnOn", "light.salon")
    home.answers[SALON] = said("action_done", "Lumière allumée", success=[{"id": "light.salon"}], failed=[])
    found = await commands.recognise(SALON, "fr")
    assert isinstance(found, Recognised) and 0 < found.within_s < 1.0, "recognising took some of it"
    out_of_time = await commands.act(replace(found, within_s=0.0))
    assert out_of_time == LocalAnswer(Handled.FAILED, done=LIGHT), "asked to act, then out of time: it may have"


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (said("action_done", "Je n'ai pas pu", success=[], failed=[{"id": "light.salon"}]),
         LocalAnswer(Handled.FAILED, "Je n'ai pas pu", LIGHT)),
        (said("query_answer", "Elle est éteinte"), Passed.QUESTION),
        (said("error", "Une erreur", code="failed_to_handle"), LocalAnswer(Handled.FAILED, "Une erreur", LIGHT)),
        (said("error", "Je n'ai pas compris", code="no_intent_match"), Passed.NOT_UNDERSTOOD),
        (None, LocalAnswer(Handled.FAILED, "", LIGHT)),
    ],
    ids=["some failed", "answered a question", "failed", "not understood", "no answer once asked to act"],
)  # fmt: skip
async def test_what_assist_made_of_a_request_it_was_asked_to_act_on(
    home: FakeHomeAssistant, commands: HomeAssistantCommands, answer: dict[str, Any] | None, expected: object
) -> None:
    home.intents[SALON] = matched("HassTurnOn", "light.salon")
    if answer is not None:
        home.answers[SALON] = answer
    assert await handle(commands, SALON, "fr") == expected


async def test_assist_is_asked_in_the_language_of_the_turn_not_its_own(
    home: FakeHomeAssistant, commands: HomeAssistantCommands
) -> None:
    home.intents[SALON] = matched("HassTurnOn", "light.salon")
    home.answers[SALON] = said("action_done", "Lumière allumée", success=[{"id": "light.salon"}], failed=[])
    assert await handle(commands, SALON, "en") is Passed.NOT_UNDERSTOOD, "a French sentence in English matches nothing"
    assert await handle(commands, SALON, "fr") == LocalAnswer(Handled.ACTED, "Lumière allumée", LIGHT)


@pytest.mark.parametrize("intent", ["HassGetState", "HassClimateGetTemperature", "HassGetWeather", "HassTimerStatus"])
async def test_a_question_is_left_to_the_model_and_nothing_is_run(
    home: FakeHomeAssistant, commands: HomeAssistantCommands, intent: str
) -> None:
    home.intents["La lumière du salon est allumée ?"] = matched(intent, "light.salon")
    assert await handle(commands, "La lumière du salon est allumée ?", "fr") is Passed.QUESTION
    assert home.processed == [], "answering takes words: the model's"


async def test_words_assist_does_not_recognise_are_never_acted_on(
    home: FakeHomeAssistant, commands: HomeAssistantCommands
) -> None:
    home.intents["Allume le"] = {**matched("HassTurnOn"), "match": False}  # a partial match: its best guess
    assert await handle(commands, "Raconte une blague", "fr") is Passed.NOT_UNDERSTOOD
    assert await handle(commands, "Allume le", "fr") is Passed.NOT_UNDERSTOOD
    home.intents["Bonne nuit"] = {"match": True, "source": "trigger", "sentence_template": "bonne nuit"}
    assert await handle(commands, "Bonne nuit", "fr") is Passed.NOT_UNDERSTOOD, "an automation's: whatever it does"
    assert home.processed == []


async def test_a_home_assistant_out_of_reach_leaves_the_request_to_the_model_but_one_asked_to_act_may_have(
    home: FakeHomeAssistant, commands: HomeAssistantCommands
) -> None:
    home.refused.add("conversation/agent/homeassistant/debug")  # an older version: it cannot match without acting
    assert await handle(commands, SALON, "fr") is Passed.UNREACHABLE
    home.refused.clear()
    home.intents[SALON] = matched("HassTurnOn", "light.salon")
    home.slow_process = True
    found = await commands.recognise(SALON, "fr")
    assert isinstance(found, Recognised)
    assert await commands.act(found) == LocalAnswer(Handled.FAILED, done=LIGHT), "asked to act: it may have"
    home.slow_process, home.available = False, False
    await home.drop()
    assert await commands.act(found) is Passed.UNREACHABLE, "recognised, then out of reach: nothing was asked"
    assert await handle(commands, SALON, "fr") is Passed.UNREACHABLE
