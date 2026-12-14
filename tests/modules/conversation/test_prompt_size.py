"""What a request to the agent's model carries: the tools kept aside until it looks for them, and what each request
was made of, recorded with its call."""

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pytest

from nestor.core import ModelType
from nestor.modules.channels import Medium
from nestor.modules.cognition.model import LanguageModel, ModelRequest, ToolCall, ToolSpec
from nestor.modules.cognition.tools import FIND_TOOLS, Tool, ToolCompleted, ToolContext, ToolProvider
from nestor.modules.conversation import About, ModelChoice, Notification, Source
from nestor.modules.journal import Journal
from nestor.modules.usage import Consumer, Meter, PriceBook, UsageRecorded, metered
from nestor.testing.cognition.model import ScriptedModel

from .conftest import MATHIS, TELEGRAM, MakeAgent, message


async def done(arguments: Mapping[str, object], context: ToolContext) -> str:
    return "done"


def tool(name: str, description: str) -> Tool:
    return Tool(spec=ToolSpec(name, description, {"type": "object", "properties": {}}), run=done)


class Lights(ToolProvider):
    name = "lights"

    def tools(self) -> tuple[Tool, ...]:
        return (tool("light_on", "Turn a light on"),)


class HomeComplete(ToolProvider):
    """A third-party server of many tools, rarely needed."""

    name = "home-complete"
    on_demand = True

    def tools(self) -> tuple[Tool, ...]:
        return (
            tool("ha_config_set_automation", "Create or update an automation of the home"),
            tool("ha_manage_backup", "Create, list or restore the home's backups"),
        )


def offered(request: ModelRequest) -> list[str]:
    return [spec.name for spec in request.tools]


async def test_tools_kept_aside_are_offered_once_found_and_for_the_rest_of_the_conversation_only(
    make_agent: MakeAgent,
) -> None:
    now = datetime(2026, 12, 13, 18, tzinfo=UTC)
    model = ScriptedModel(
        ToolCall("c1", FIND_TOOLS, {"query": "automation"}),
        ToolCall("c2", "ha_config_set_automation"),
        "C'est fait.",
        "Oui.",
        "Bonjour.",
    )
    agent = make_agent(model=model, providers=[Lights(), HomeComplete()], clock=lambda: now)

    await agent.respond(message("Crée une automatisation pour le soir")).collect()
    await agent.respond(message("Merci")).collect()
    now += timedelta(hours=5)  # a new conversation
    await agent.respond(message("Salut")).collect()

    base = ["light_on", FIND_TOOLS]
    found = [*base, "ha_config_set_automation"]
    assert [offered(r) for r in model.requests] == [base, found, found, found, base]
    first = model.requests[0]
    assert "home-complete" in first.messages[0].text, "the model knows where more tools are"
    assert "backup" not in first.messages[0].text, "and nothing more of them"
    result = json.loads(model.requests[1].messages[-1].content)
    assert [f["name"] for f in result["found"]] == ["ha_config_set_automation"]


async def test_a_tool_kept_aside_called_by_its_name_runs_and_stays_offered(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """After a restart, the model may call a tool it found earlier in the conversation by the name it read then."""
    model = ScriptedModel(ToolCall("c1", "ha_manage_backup"), "Sauvegardé.")
    agent = make_agent(model=model, providers=[HomeComplete()])

    await agent.respond(message("Fais une sauvegarde")).collect()

    (completed,) = await journal.history(ToolCompleted)
    assert completed.ok and completed.output == "done"
    assert offered(model.requests[1]) == [FIND_TOOLS, "ha_manage_backup"]


async def test_each_call_records_what_its_request_was_made_of(make_agent: MakeAgent, journal: Journal) -> None:
    model = ScriptedModel(ToolCall("c1", FIND_TOOLS, {"query": "backup"}), "Voilà.")
    async with Meter(journal, PriceBook({})) as meter:
        counted = metered(model, Consumer(key="main", kind=ModelType.LANGUAGE, provider="openrouter"), meter)
        assert isinstance(counted, LanguageModel)
        agent = make_agent(models=ModelChoice.single(counted), providers=[Lights(), HomeComplete()])
        await agent.respond(message("Tu peux sauvegarder la maison ?")).collect()

    before, after = (call.prompt for call in await journal.history(UsageRecorded))
    assert before is not None and after is not None
    stable, household = model.requests[0].messages[0].layers
    assert (before.stable, before.household, before.turn) == (
        len(stable),
        len(household),
        len(model.requests[0].messages[0].content),
    )
    assert (before.tools, after.tools) == (2, 3), "the tool found is offered from the next request"
    added = len("ha_manage_backup") + len("Create, list or restore the home's backups")
    assert after.tool_chars - before.tool_chars > added, "its name, description and schema"
    assert after.stable == before.stable, "the same instructions throughout the turn"


async def test_find_tools_matches_the_words_of_a_query_not_its_small_words(make_agent: MakeAgent) -> None:
    """The model writes a few words as it would say them: plurals and small words such as `to` find nothing more."""
    model = ScriptedModel(
        ToolCall("c1", FIND_TOOLS, {"query": "how to restore the backups"}),
        ToolCall("c2", FIND_TOOLS, {"query": "automations"}),
        "Voilà.",
    )
    agent = make_agent(model=model, providers=[HomeComplete()])

    await agent.respond(message("Restaure la sauvegarde d'hier")).collect()

    restored, automations = (json.loads(r.messages[-1].content) for r in model.requests[1:])
    assert [f["name"] for f in restored["found"]] == ["ha_manage_backup"]
    assert [f["name"] for f in automations["found"]] == ["ha_config_set_automation"]


async def test_a_notification_drafted_meanwhile_leaves_the_tools_found_in_the_conversation(
    make_agent: MakeAgent,
) -> None:
    model = ScriptedModel(ToolCall("c1", FIND_TOOLS, {"query": "backup"}), "Je regarde.", "C'est fini.", "Oui.")
    agent = make_agent(model=model, providers=[HomeComplete()])

    await agent.respond(message("Tu peux sauvegarder la maison ?")).collect()
    await agent.compose(
        TELEGRAM, MATHIS, Notification("The backup is done.", About(Source.ALERT, "a1")), Medium.WRITTEN
    )
    await agent.respond(message("Merci")).collect()

    assert offered(model.requests[-1]) == [FIND_TOOLS, "ha_manage_backup"], "still the conversation's"


@pytest.mark.parametrize("open_before", [True, False], ids=["in the conversation open", "with none open"])
async def test_tools_found_while_drafting_a_notification_are_offered_in_its_next_rounds(
    make_agent: MakeAgent, open_before: bool
) -> None:
    drafting = (ToolCall("c1", FIND_TOOLS, {"query": "backup"}), "Sauvegarde faite.")
    model = ScriptedModel(*(("Bonjour.", *drafting, "Oui.") if open_before else drafting))
    agent = make_agent(model=model, providers=[HomeComplete()])

    if open_before:
        await agent.respond(message("Salut")).collect()
    await agent.compose(TELEGRAM, MATHIS, Notification("Back up the home.", About(Source.ALERT, "a1")), Medium.WRITTEN)
    if open_before:
        await agent.respond(message("Merci")).collect()

    found = [FIND_TOOLS, "ha_manage_backup"]
    drafted = [offered(r) for r in model.requests[1 if open_before else 0 :]]
    assert drafted == ([[FIND_TOOLS], found, found] if open_before else [[FIND_TOOLS], found]), "then on"
