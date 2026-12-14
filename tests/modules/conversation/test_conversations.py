"""Conversations as Assist counts them: turns close in time form one, a long silence opens another, and
every event of a turn carries the conversation and the turn it belongs to."""

from datetime import datetime, timedelta

import pytest

from nestor.core import Event, ProviderError, utc_now
from nestor.core.events import JSON
from nestor.modules.channels import Address, Medium
from nestor.modules.cognition.delegation import TaskCreated
from nestor.modules.cognition.delegation.assistant import Delegation
from nestor.modules.cognition.delegation.service import TaskManager
from nestor.modules.cognition.model import Role, ToolCall
from nestor.modules.cognition.tools import ToolCalled, ToolCompleted
from nestor.modules.conversation import (
    About,
    Agent,
    AnswerCut,
    AnswerFailed,
    AssistantTurn,
    Notification,
    Source,
    UserTurn,
)
from nestor.modules.household import Household
from nestor.modules.journal import Journal
from nestor.modules.memory import Memories, MemoryRecorded
from nestor.modules.memory.assistant import MemoryTools
from nestor.modules.memory.episodes import Episodes
from nestor.testing.cognition import ScriptedExecutor
from nestor.testing.cognition.model import ScriptedModel
from nestor.testing.memory import InMemoryEpisodeStore, InMemoryMemoryStore

from .conftest import MATHIS, TELEGRAM, VOICE, MakeAgent, message, on

TELEGRAM_42: dict[str, JSON] = {"channel": "telegram", "conversation": "42"}


class Clock:
    def __init__(self) -> None:
        self.now = utc_now()

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


async def conversation_of_each_turn(journal: Journal) -> list[str | None]:
    return [t.exchange.conversation_id if t.exchange else None for t in await journal.history(UserTurn)]


async def two_turns(agent: Agent, address: Address, sender: str, pause: timedelta, clock: Clock) -> None:
    await agent.respond(message("Quelle température ?", address, sender)).collect()
    clock.now += pause
    await agent.respond(message("Et dehors ?", address, sender)).collect()


@pytest.mark.parametrize(
    ("address", "sender", "pause", "same"),
    [
        (VOICE, "mic", timedelta(minutes=4), True),
        (VOICE, "mic", timedelta(minutes=6), False),
        (TELEGRAM, "42", timedelta(hours=2), True),
        (TELEGRAM, "42", timedelta(hours=9), False),
    ],
    ids=["spoken-4min", "spoken-6min", "written-2h", "written-9h"],
)
async def test_a_turn_stays_in_the_conversation_while_its_medium_allows_and_sees_only_it(
    make_agent: MakeAgent, journal: Journal, clock: Clock, address: Address, sender: str, pause: timedelta, same: bool
) -> None:
    """Spoken: 5 minutes, as Assist. Written: hours, as a messaging thread."""
    model = ScriptedModel("Il fait 21 degrés.", "Douze.")
    await two_turns(make_agent(model=model, clock=clock), address, sender, pause, clock)

    first, second = await conversation_of_each_turn(journal)
    assert (first == second) is same
    replayed = [m.content for m in model.requests[1].messages[1:]]
    assert replayed == (["Quelle température ?", "Il fait 21 degrés.", "Et dehors ?"] if same else ["Et dehors ?"])


async def test_a_channel_without_a_profile_gets_the_default_of_writing(
    make_agent: MakeAgent, journal: Journal, clock: Clock
) -> None:
    web = Address("web", "x")
    agent = make_agent("Oui.", "Oui.", "Oui.", clock=clock)
    await two_turns(agent, web, "inconnu", timedelta(hours=3), clock)
    clock.now += timedelta(hours=5)
    await agent.respond(message("Encore", web, "inconnu")).collect()

    first, second, third = await conversation_of_each_turn(journal)
    assert first == second != third


async def test_a_channel_may_set_its_own_window(make_agent: MakeAgent, journal: Journal, clock: Clock) -> None:
    telegram = on("telegram", conversation_ends_after_s=60)
    await two_turns(
        make_agent("Oui.", "Oui.", clock=clock, surfaces=telegram), TELEGRAM, "42", timedelta(minutes=2), clock
    )

    first, second = await conversation_of_each_turn(journal)
    assert first != second


async def test_the_silence_counts_from_the_end_of_the_reply(
    make_agent: MakeAgent, journal: Journal, clock: Clock
) -> None:
    class Slow(ScriptedModel):
        """Six minutes go by while it answers the first message."""

        async def stream(self, request):  # type: ignore[override]
            async for output in super().stream(request):
                yield output
            if len(self.requests) == 1:
                clock.now += timedelta(minutes=6)

    agent = make_agent(model=Slow("Voilà le résumé.", "De rien."), clock=clock)
    await two_turns(agent, VOICE, "mic", timedelta(minutes=1), clock)

    first, second = await conversation_of_each_turn(journal)
    assert first == second


async def test_a_typed_follow_up_to_a_spoken_question_stays_in_its_conversation(
    make_agent: MakeAgent, journal: Journal, clock: Clock
) -> None:
    agent = make_agent("Il fait 21 degrés.", "Dehors, 12.", clock=clock)
    await agent.respond(message("Quelle température ?", VOICE, "mic")).collect()
    clock.now += timedelta(minutes=30)
    await agent.respond(message("Et dehors ?", VOICE, "mic", Medium.WRITTEN)).collect()

    first, second = await conversation_of_each_turn(journal)
    assert first == second, "a typed turn waits as long as writing allows"


def test_a_conversation_is_over_once_no_medium_could_follow_it_up(make_agent: MakeAgent) -> None:
    conversations = make_agent(surfaces=on("telegram", conversation_ends_after_s=60)).conversations
    assert conversations.over_after_s(VOICE) == 4 * 3600, "a spoken question may still get a typed answer"
    assert conversations.over_after_s(TELEGRAM) == 60


async def test_a_spoken_turn_after_a_long_silence_opens_a_new_conversation(
    make_agent: MakeAgent, journal: Journal, clock: Clock
) -> None:
    agent = make_agent("Noté.", "Oui.", clock=clock)
    await agent.respond(message("Note le pain", VOICE, "mic", Medium.WRITTEN)).collect()
    clock.now += timedelta(minutes=30)
    await agent.respond(message("Tu es là ?", VOICE, "mic")).collect()

    first, second = await conversation_of_each_turn(journal)
    assert first != second, "a spoken turn waits only as long as speech allows"


async def test_the_open_conversation_survives_a_restart(make_agent: MakeAgent, journal: Journal, clock: Clock) -> None:
    await make_agent("Noté.", clock=clock).respond(message("Note ça", VOICE, "mic")).collect()
    clock.now += timedelta(seconds=30)
    await make_agent("Oui.", clock=clock).respond(message("Et ça", VOICE, "mic")).collect()
    clock.now += timedelta(minutes=10)
    await make_agent("Oui.", clock=clock).respond(message("Plus tard", VOICE, "mic")).collect()

    first, second, third = await conversation_of_each_turn(journal)
    assert first == second != third


async def test_a_late_answer_of_an_earlier_conversation_never_brings_it_back(
    make_agent: MakeAgent, clock: Clock
) -> None:
    conversations = make_agent(clock=clock).conversations
    earlier = await conversations.turn(VOICE, Medium.SPOKEN)
    clock.now += timedelta(minutes=10)
    later = await conversations.turn(VOICE, Medium.SPOKEN)
    await earlier.answered("Je disais…", interrupted=True)  # cut, written once the next one began

    assert await conversations.current(VOICE, Medium.SPOKEN) == later.exchange.conversation_id


async def test_every_event_of_a_turn_carries_its_conversation_and_its_turn(
    make_agent: MakeAgent, journal: Journal
) -> None:
    memories = MemoryTools(
        Memories(journal, InMemoryMemoryStore()),
        Episodes(journal, InMemoryEpisodeStore()),
        Household([MATHIS]),
        journal,
        assistant="Richie",
    )
    async with TaskManager(journal, [ScriptedExecutor()]) as tasks:
        model = ScriptedModel(
            ToolCall("c1", "remember", {"text": "Mathis aime le thé", "place": "people/mathis"}),
            ToolCall(
                "c2",
                "start_task",
                {
                    "executor": "scripted-executor",
                    "title": "Comparer les théières",
                    "instruction": "Comparer les théières",
                },
            ),
            "C'est noté, et je compare les théières.",
        )
        agent = make_agent(model=model, tools=[*memories.tools(), *Delegation(tasks).tools()])
        await agent.respond(message("J'aime le thé, trouve-moi une théière")).collect()
        await agent.respond(message("Merci")).collect()

    [opening, thanks] = await journal.history(UserTurn)
    turn = opening.exchange
    assert turn is not None and thanks.exchange is not None
    assert thanks.exchange.conversation_id == turn.conversation_id and thanks.exchange.turn_id != turn.turn_id
    of_the_turn: list[Event] = [
        *await journal.history(ToolCalled, ToolCompleted),
        *await journal.history(MemoryRecorded),
        *await journal.history(TaskCreated),
    ]
    [answer] = await journal.history(AssistantTurn)  # "Merci" got no answer: nothing to log
    assert len(of_the_turn) == 6
    assert {getattr(e, "exchange", None) for e in [*of_the_turn, answer]} == {turn}
    assert [t.asked for t in await journal.history(TaskCreated)] == [True], "Mathis asked for it: always told"


async def test_a_failure_and_a_cut_belong_to_the_turn_they_happened_in(make_agent: MakeAgent, journal: Journal) -> None:
    down = ScriptedModel(fail=ProviderError("openrouter", "503", transient=True))
    await make_agent(model=down).respond(message("Allô ?")).collect()
    reply = make_agent("Une longue réponse.").respond(message("Dis", VOICE, "mic"))
    await reply.collect()
    await reply.interrupt("Une")

    failed, said = await journal.history(UserTurn)
    [failure] = await journal.history(AnswerFailed)
    [cut] = await journal.history(AnswerCut)
    assert failure.exchange == failed.exchange
    assert cut.exchange == said.exchange
    assert cut.answer == (await journal.history(AssistantTurn))[-1].id


async def test_a_composed_message_sees_only_the_open_conversation(
    make_agent: MakeAgent, journal: Journal, clock: Clock
) -> None:
    await make_agent("Je lance l'analyse.", clock=clock).respond(message("Analyse")).collect()
    model = ScriptedModel("C'est fini.", "C'est fini.")
    agent = make_agent(model=model, clock=clock)
    notification = Notification("Task finished.", About(Source.TASK, "t1", "completed"))
    await agent.compose(TELEGRAM, MATHIS, notification, Medium.WRITTEN)
    clock.now += timedelta(hours=5)
    await agent.compose(TELEGRAM, MATHIS, notification, Medium.WRITTEN)

    soon, late = ([m.role for m in r.messages] for r in model.requests)
    assert soon == [Role.SYSTEM, Role.USER, Role.ASSISTANT, Role.USER]  # the conversation, then the notification
    assert late == [Role.SYSTEM, Role.USER]
    assert len(await journal.history(UserTurn)) == 1, "a draft is not a turn"


def test_a_cue_keeps_the_beginning_and_end_of_a_long_result() -> None:
    long = "début " + "x" * 20_000 + " fin"
    notification = Notification(long, About(Source.TASK, "t1", "completed"))
    assert (
        len(notification.text) < 8100
        and notification.text.startswith("début")
        and notification.text.endswith("fin")
        and "[… cut …]" in notification.text
    )
    assert Notification("court", About(Source.TASK, "t1", "completed")).text == "court"
