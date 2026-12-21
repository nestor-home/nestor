"""A long conversation reads its start summed up, then its latest turns word for word: the summary is written after an
answer, in the background, never in the way of a turn, and a turn reads the latest events while there is none."""

import logging
from collections.abc import Mapping
from datetime import datetime, timedelta

import pytest

from nestor.core import ProviderError, utc_now
from nestor.modules.channels import Medium
from nestor.modules.cognition.model import ModelRequest, Role, ToolCall, ToolSpec
from nestor.modules.cognition.tools import Tool, ToolContext
from nestor.modules.conversation import (
    About,
    Agent,
    AgentSettings,
    Compaction,
    ConversationCompacted,
    Notification,
    Source,
)
from nestor.modules.household import Household
from nestor.modules.identity import Speaker
from nestor.modules.journal import Journal
from nestor.modules.usage import CallPurpose, attribution
from nestor.testing.cognition.model import ScriptedModel

from .conftest import MATHIS, TELEGRAM, MakeAgent, message


class Clock:
    def __init__(self) -> None:
        self.now = utc_now()

    def __call__(self) -> datetime:
        return self.now


async def current(agent: Agent) -> str:
    """The conversation open on Mathis's chat."""
    found = await agent.conversations.current(TELEGRAM, Medium.WRITTEN)
    assert found is not None
    return found


def read_by_model(model: ScriptedModel, request: int) -> list[str]:
    """What a request of the agent's model replays of the conversation, its own instructions aside."""
    return [m.content for m in model.requests[request].messages if m.role is not Role.SYSTEM]


async def test_a_long_conversation_reads_its_start_summed_up_then_its_latest_turns_word_for_word(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """Six events since the last summary at most, four kept word for word: a summary every two exchanges, the latest
    folding the one before in. A new conversation of the session starts without any."""
    asked: list[CallPurpose] = []

    def summary(request: ModelRequest) -> str:
        asked.append(attribution().purpose)
        return f"Résumé {len(asked)}"

    clock = Clock()
    model = ScriptedModel(*[f"R{i}" for i in range(1, 8)], "Bonjour.", "Oui.")
    summariser = ScriptedModel(summary, summary)
    settings = AgentSettings(history_events=12, compact_after_events=6, compact_keeps_events=4)
    agent = make_agent(model=model, settings=settings, clock=clock)
    compaction = Compaction(
        agent.conversations,
        summariser,
        Household([MATHIS]),
        assistant="Richie",
        timezone="Europe/Paris",
        settings=settings,
    )
    written = journal.subscribe(ConversationCompacted)
    async with compaction:
        for i in range(1, 8):
            await agent.respond(message(f"Q{i}")).collect()
            if i in (4, 6):
                await written.next(timeout_s=2)
        clock.now += timedelta(hours=9)
        await agent.respond(message("Salut")).collect()
        await agent.respond(message("Ça va ?")).collect()

    assert read_by_model(model, 4) == [
        "[The start of this conversation, summed up, not said by anyone here]\nRésumé 1",
        *("Q3", "R3", "Q4", "R4", "Q5"),
    ]
    assert read_by_model(model, 6)[0].endswith("Résumé 2") and read_by_model(model, 6)[1:] == [
        *("Q5", "R5", "Q6", "R6", "Q7")
    ]
    assert read_by_model(model, 8) == ["Salut", "Bonjour.", "Ça va ?"], "a summary belongs to its conversation only"
    first, second = (str(r.messages[-1].content) for r in summariser.requests)
    assert "Mathis: Q1" in first and "Richie: R2" in first and "Q3" not in first
    assert "Résumé 1" in second and "Mathis: Q3" in second and "Richie: R4" in second
    assert "Q1" not in second and "Q5" not in second
    assert asked == [CallPurpose.COMPACTION] * 2
    assert len(await journal.history(ConversationCompacted)) == 2


async def test_a_turn_is_never_split_and_what_is_kept_starts_with_what_a_person_said(make_agent: MakeAgent) -> None:
    """Only Nestor told things at first: nothing to sum up before a person speaks. Then the latest exchange holds more
    than what is kept word for word: it is kept whole, its call with its result."""

    async def lamp(arguments: Mapping[str, object], context: ToolContext) -> dict[str, object]:
        return {"state": "on"}

    model = ScriptedModel("R1", ToolCall("c1", "lamp", {}), "R2", "R3")
    settings = AgentSettings(compact_after_events=4, compact_keeps_events=2)
    agent = make_agent(model=model, settings=settings, tools=[Tool(spec=ToolSpec("lamp", "lamp"), run=lamp)])
    summariser = ScriptedModel("Résumé")
    compaction = Compaction(agent.conversations, summariser, Household([MATHIS]), assistant="Richie", settings=settings)
    for alert in ("Colis livré", "Lave-vaisselle fini", "Pluie à 17 h"):
        await agent.delivered(TELEGRAM, MATHIS, Notification(alert, About(Source.ALERT, alert)), Medium.WRITTEN, alert)
    assert await compaction.compact(TELEGRAM, await current(agent)) is None
    await agent.respond(message("Q1")).collect()
    await agent.respond(message("Allume la lampe")).collect()
    assert await compaction.compact(TELEGRAM, await current(agent)) is not None
    assert "Colis livré" in str(summariser.requests[0].messages[-1].content), "summed up with the first exchange"

    await agent.respond(message("Q3")).collect()
    history = [m for m in model.requests[-1].messages if m.role is not Role.SYSTEM]
    assert [m.role for m in history] == [Role.USER, Role.USER, Role.ASSISTANT, Role.TOOL, Role.ASSISTANT, Role.USER]
    assert [m.content for m in history][1:2] == ["Allume la lampe"] and history[2].tool_calls[0].name == "lamp"


async def test_without_a_summary_a_turn_reads_the_latest_events_from_a_turn_and_a_failing_model_is_told_once(
    make_agent: MakeAgent, caplog: pytest.LogCaptureFixture
) -> None:
    """The summary model is down: every answer tries again, only the first failure is logged, and a turn reads its
    latest events, from the first turn among them, as it would without any compaction."""
    model = ScriptedModel(*[f"R{i}" for i in range(1, 6)])
    settings = AgentSettings(history_events=5, compact_after_events=2, compact_keeps_events=2)
    agent = make_agent(model=model, settings=settings)
    down = ScriptedModel(fail=ProviderError("summary", "down", transient=True))
    compaction = Compaction(agent.conversations, down, Household([MATHIS]), assistant="Richie", settings=settings)
    with caplog.at_level(logging.WARNING, "nestor.conversation"):
        for i in range(1, 6):
            await agent.respond(message(f"Q{i}")).collect()
            assert await compaction.compact(TELEGRAM, await current(agent)) is None
    assert len(down.requests) == 4, "every answer past two exchanges tries again"
    assert len([r for r in caplog.records if "not summed up" in r.message]) == 1
    assert read_by_model(model, 4) == ["Q3", "R3", "Q4", "R4", "Q5"], "five events, the first an answer: left out"


async def test_a_message_written_before_the_summed_up_answer_ended_is_read_after_the_summary(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """A person's message is written as it comes: its turn may open while the answer before it goes on. The summary
    of the earlier turn takes none of the later one, wherever its events fall."""
    conversations = make_agent().conversations
    speaker = Speaker.account(MATHIS.id)
    first = await conversations.turn(TELEGRAM, Medium.WRITTEN)
    await first.said("Q1", Medium.WRITTEN, speaker)
    second = await conversations.turn(TELEGRAM, Medium.WRITTEN)
    await second.said("Q2", Medium.WRITTEN, speaker)
    await first.answered("R1")
    await second.answered("R2")
    conversation = second.exchange.conversation_id
    await journal.publish(
        ConversationCompacted(
            source="compaction",
            session=TELEGRAM.session,
            address=TELEGRAM,
            conversation_id=conversation,
            through=first.exchange.turn_id,
            summary="Résumé",
        )
    )

    read = [m.content for m in await conversations.history(TELEGRAM, conversation)]

    assert read[1:] == ["Q2", "R2"] and read[0].endswith("Résumé")


async def test_what_an_answer_taken_over_logs_after_the_next_message_is_summed_up_with_its_turn(
    make_agent: MakeAgent,
) -> None:
    """A message took over the first answer, whose tool logged its result after it: the summary waits for a turn clear
    of it, and takes it all, so that nothing falls between the summary and the turns kept."""
    settings = AgentSettings(compact_after_events=4, compact_keeps_events=5)
    conversations = make_agent(settings=settings).conversations
    speaker = Speaker.account(MATHIS.id)
    first = await conversations.turn(TELEGRAM, Medium.WRITTEN)
    await first.said("Q1", Medium.WRITTEN, speaker)
    second = await conversations.turn(TELEGRAM, Medium.WRITTEN)
    await second.said("Q2", Medium.WRITTEN, speaker)
    await first.answered("R1, after Q2")
    await second.answered("R2")
    third = await conversations.turn(TELEGRAM, Medium.WRITTEN)
    await third.said("Q3", Medium.WRITTEN, speaker)
    await third.answered("R3")
    conversation = third.exchange.conversation_id
    summariser = ScriptedModel("Résumé")
    compaction = Compaction(conversations, summariser, Household([MATHIS]), assistant="Richie", settings=settings)

    assert await compaction.compact(TELEGRAM, conversation) is not None
    summed_up = str(summariser.requests[0].messages[-1].content)
    read = [m.content for m in await conversations.history(TELEGRAM, conversation)]

    assert "R1, after Q2" in summed_up and "R2" in summed_up
    assert read[1:] == ["Q3", "R3"]
