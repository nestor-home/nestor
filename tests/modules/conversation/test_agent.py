"""The central agent: answers, tools, signals, interruptions and history, with doubles only."""

import asyncio
import json
from collections.abc import AsyncGenerator, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nestor.core import ContractError, Event, ModelType, PersonId, ProviderError, new_id, utc_now
from nestor.core.i18n import Locale
from nestor.modules.channels import Address, Answer, Medium, Reply, Sender, Signal, Surface, Working
from nestor.modules.cognition.model import (
    Finished,
    FinishReason,
    LanguageModel,
    ModelOutput,
    ModelRequest,
    Role,
    TextDelta,
    ToolCall,
    ToolCallRequested,
    ToolSpec,
)
from nestor.modules.cognition.tools import Risk, Tool, ToolCalled, ToolCompleted, ToolContext, ToolFailed, ToolProvider
from nestor.modules.conversation import (
    SILENT,
    About,
    AgentSettings,
    AnswerAbandoned,
    AnswerCut,
    AnswerFailed,
    AnswerWithheld,
    AssistantTurn,
    ContextProvider,
    Draft,
    Handled,
    HandledAtHome,
    Layer,
    LocalAnswer,
    LocalCommands,
    ModelChoice,
    Notification,
    NotificationTurn,
    Passed,
    PassedByHome,
    Persona,
    Recognised,
    Sections,
    Silence,
    Situation,
    Source,
    Speakers,
    TurnContext,
    UserTurn,
    WhoIsHome,
)
from nestor.modules.conversation.events import SpeakerDeclared
from nestor.modules.conversation.history import ABANDONED, STILL_RUNNING
from nestor.modules.conversation.persona import MUST_TELL, NOTHING_TO_TELL
from nestor.modules.household import Household, Person
from nestor.modules.identity import Heard, Speaker
from nestor.modules.journal import Journal
from nestor.modules.usage import CallPurpose, Consumer, Meter, PriceBook, UsageRecorded, metered
from nestor.testing.channels import InMemoryChannel
from nestor.testing.cognition.model import ScriptedModel

from .conftest import MATHIS, TELEGRAM, VOICE, MakeAgent, message, on


async def read(reply: Reply) -> tuple[str, list[Signal]]:
    """What the reply says, its messages whole, and the signals it gives on the way."""
    words, signals = [], []
    async for part in reply.answers():
        if isinstance(part, Signal):
            signals.append(part)
        else:
            words.append(part.text)
    return "".join(words), signals


def tool(name: str, run, **kwargs) -> Tool:
    return Tool(spec=ToolSpec(name, f"{name} tool", {"type": "object", "properties": {}, **kwargs}), run=run)


async def test_an_answer_is_streamed_and_both_turns_are_logged(make_agent: MakeAgent, journal: Journal) -> None:
    agent = make_agent("Bonjour Mathis, tout va bien.")

    (answer,) = await agent.respond(message("Salut")).collect()

    assert answer == "Bonjour Mathis, tout va bien."
    user, assistant = await journal.history(UserTurn), await journal.history(AssistantTurn)
    assert (user[0].text, user[0].person, user[0].session) == ("Salut", "mathis", TELEGRAM.session)
    assert (assistant[0].text, assistant[0].interrupted) == (answer, False)


async def test_each_medium_answers_with_its_own_model(make_agent: MakeAgent) -> None:
    spoken, written = ScriptedModel("Il fait beau.", "C'est prêt."), ScriptedModel("Voici le détail.", "Envoyé.")
    agent = make_agent(models=ModelChoice(spoken=spoken, written=written))

    said = await agent.respond(message("Quel temps ?", VOICE, "mic")).collect()
    typed = await agent.respond(message("Et en détail ?", VOICE, "mic", medium=Medium.WRITTEN)).collect()
    parcel = Notification("The parcel arrived.", About(Source.ALERT, "a1"))
    composed = await agent.compose(TELEGRAM, MATHIS, parcel, Medium.SPOKEN)

    assert (said, typed, composed) == (("Il fait beau.",), ("Voici le détail.",), Draft("C'est prêt."))
    assert (len(spoken.requests), len(written.requests)) == (2, 1)


def test_strangers_are_not_identified(make_agent: MakeAgent) -> None:
    agent = make_agent()
    assert agent.identify(TELEGRAM, Sender("42")) == "mathis"
    assert agent.identify(TELEGRAM, Sender("666")) is None


async def test_the_conversation_survives_a_restart(make_agent: MakeAgent) -> None:
    await make_agent("Noté, ton chat s'appelle Biscotte.").respond(message("Mon chat s'appelle Biscotte")).collect()
    model = ScriptedModel("Biscotte.")
    await make_agent(model=model).respond(message("Comment s'appelle mon chat ?")).collect()

    seen = [(m.role, m.content) for m in model.requests[0].messages[1:]]
    assert seen == [
        (Role.USER, "Mon chat s'appelle Biscotte"),
        (Role.ASSISTANT, "Noté, ton chat s'appelle Biscotte."),
        (Role.USER, "Comment s'appelle mon chat ?"),
    ]


async def test_conversations_do_not_share_their_history(make_agent: MakeAgent, journal: Journal) -> None:
    model = ScriptedModel("Ok.", "Oui ?")
    agent = make_agent(model=model)
    await agent.respond(message("Secret de Telegram")).collect()
    await agent.respond(message("Salut", VOICE, "mic")).collect()

    assert [m.content for m in model.requests[1].messages[1:]] == ["Salut"]
    telegram, voice = (t.exchange.conversation_id for t in await journal.history(UserTurn) if t.exchange)
    assert telegram != voice, "each session holds its own conversations"


async def test_the_agent_calls_tools_and_answers_with_their_result(make_agent: MakeAgent, journal: Journal) -> None:
    contexts: list[ToolContext] = []

    async def light(arguments: Mapping[str, object], context: ToolContext) -> dict[str, object]:
        contexts.append(context)
        return {"room": arguments["room"], "state": "on"}

    def answer(request: ModelRequest) -> str:
        result = json.loads(request.messages[-1].content)
        return f"C'est allumé dans le {result['room']}."

    agent = make_agent(ToolCall("c1", "light_on", {"room": "salon"}), answer, tools=[tool("light_on", light)])

    assert await agent.respond(message("Allume le salon")).collect() == ("C'est allumé dans le salon.",)
    assert [(c.address, c.person) for c in contexts] == [(TELEGRAM, PersonId("mathis"))]
    called, completed = (await journal.history(ToolCalled))[0], (await journal.history(ToolCompleted))[0]
    assert (called.name, called.arguments, called.person) == ("light_on", {"room": "salon"}, "mathis")
    assert completed.ok and json.loads(completed.output) == {"room": "salon", "state": "on"}


async def test_a_satellite_turn_is_said_on_a_shared_device_and_a_sensitive_action_runs_there_at_once(
    make_agent: MakeAgent,
) -> None:
    opened: list[Address] = []

    async def garage(arguments: Mapping[str, object], context: ToolContext) -> str:
        opened.append(context.address)
        return "ouvert"

    sensitive = replace(tool("open_garage", garage), risk=Risk.SENSITIVE)
    model = ScriptedModel(
        ToolCall("c1", "open_garage"), "C'est ouvert.", ToolCall("c2", "open_garage"), "Non.",
        ToolCall("c3", "open_garage"), "Non.",
    )  # fmt: skip
    agent = make_agent(model=model, tools=[sensitive])

    await agent.respond(message("Ouvre le garage", VOICE)).collect()
    await agent.respond(message("Ouvre le garage")).collect()
    await agent.respond(message("Ouvre le garage", VOICE, aside=True)).collect()  # the television, maybe
    assert opened == [VOICE], "on the satellite at once; on one's account, or only overheard, it waits"
    assert "confirmed" in model.requests[3].messages[-1].content


@pytest.mark.parametrize(("check", "opened"), [("yes", True), ("maybe", False)], ids=["said to it", "unsure"])
async def test_a_follow_up_the_listening_filter_finds_said_to_the_assistant_runs_a_sensitive_action_at_once(
    make_agent: MakeAgent, check: str, opened: bool
) -> None:
    done: list[Address] = []

    async def garage(arguments: Mapping[str, object], context: ToolContext) -> str:
        done.append(context.address)
        return "ouvert"

    sensitive = replace(tool("open_garage", garage), risk=Risk.SENSITIVE)
    agent = make_agent(
        model=ScriptedModel(ToolCall("c1", "open_garage"), "C'est ouvert."),
        tools=[sensitive],
        addressed=ScriptedModel(check),
    )
    await agent.respond(message("Et ouvre le garage", VOICE, aside=True)).collect()
    assert done == ([VOICE] if opened else []), "only a clear yes vouches, as a wake word does"


class Seeing(ScriptedModel):
    vision = True


async def test_a_tool_that_takes_pictures_is_only_for_a_model_that_sees_them(make_agent: MakeAgent) -> None:
    taken: list[ToolContext] = []

    async def look(arguments: Mapping[str, object], context: ToolContext) -> str:
        taken.append(context)
        return "a picture"

    camera = Tool(spec=ToolSpec("look", "look", {"type": "object", "properties": {}}), run=look, looks=True)
    spoken = ScriptedModel(ToolCall("c1", "look"), "Je ne peux pas voir.")  # blind, it asks for it anyway
    written = Seeing(ToolCall("c2", "look"), "Je vois le salon.")
    agent = make_agent(models=ModelChoice(spoken=spoken, written=written), tools=[camera])

    await agent.respond(message("Qu'est-ce que tu vois ?", VOICE, "mic")).collect()
    assert [s.name for s in spoken.requests[0].tools] == [] and taken == []
    await agent.respond(message("Et maintenant ?")).collect()
    assert [s.name for s in written.requests[0].tools] == ["look"] and len(taken) == 1


class InTheLivingRoom(ToolProvider):
    """A tool offered only in the living room's conversation, as a device there offers its own."""

    name = "living-room"

    def tools(self) -> tuple[Tool, ...]:
        return ()

    def tools_for(self, context: ToolContext) -> tuple[Tool, ...]:
        return (tool("device_wave", light_on), tool("device_nod", light_on)) if context.address == VOICE else ()


class Everywhere(ToolProvider):
    name = "everywhere"

    def tools(self) -> tuple[Tool, ...]:
        return (tool("light_on", light_on),)


async def test_a_tool_offered_in_one_conversation_is_offered_after_the_others_and_runs_there_only(
    make_agent: MakeAgent, journal: Journal
) -> None:
    model = ScriptedModel(ToolCall("c1", "device_nod"), "Voilà.", ToolCall("c2", "device_nod"), "Je ne peux pas.")
    agent = make_agent(model=model, providers=[InTheLivingRoom(), Everywhere()])

    await agent.respond(message("Fais oui de la tête", VOICE)).collect()
    await agent.respond(message("Fais oui de la tête")).collect()

    offered = [[spec.name for spec in request.tools] for request in model.requests]
    here = ["light_on", "device_nod", "device_wave"]  # the cached prefix first, the room's own after, by name
    assert offered == [here, here, ["light_on"], ["light_on"]]
    there, elsewhere = await journal.history(ToolCompleted)
    assert there.ok and not elsewhere.ok and "unknown tool" in elsewhere.output


class Waving(ToolProvider):
    """A channel's own tool, offered in all its turns (`tools`)."""

    name = "gestures"

    def tools(self) -> tuple[Tool, ...]:
        return (tool("wave", light_on),)


class Web(InMemoryChannel):
    """A channel with a tool of its own, that shows reactions: those it was asked to show."""

    reacts = True

    def __init__(self) -> None:
        super().__init__("web")
        self.reactions: list[tuple[Address, str, str]] = []

    def tool_providers(self) -> list[ToolProvider]:
        return [Waving()]

    async def react(self, to: Address, message: str, emoji: str) -> None:
        self.reactions.append((to, message, emoji))


WEB = Address("web", "mathis")


async def test_a_channel_s_own_tools_are_offered_and_run_in_its_turns_only(
    make_agent: MakeAgent, journal: Journal
) -> None:
    model = ScriptedModel(ToolCall("c1", "wave"), "Coucou.", ToolCall("c2", "wave"), "Je ne peux pas.")
    agent = make_agent(model=model, providers=[Everywhere()], channels=[Web()])

    await agent.respond(message("Fais coucou", WEB)).collect()
    await agent.respond(message("Fais coucou")).collect()

    offered = [[spec.name for spec in request.tools] for request in model.requests]
    assert offered == [["light_on", "react", "wave"]] * 2 + [["light_on"]] * 2
    on_web, elsewhere = await journal.history(ToolCompleted)
    assert on_web.ok and not elsewhere.ok and "unknown tool" in elsewhere.output


async def test_nestor_reacts_to_the_message_it_answers_where_its_channel_shows_reactions(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """One emoji, to the person's message the turn answers; anything else is refused, and so is a reaction where the
    channel shows none."""
    web = Web()
    model = ScriptedModel(
        ToolCall("c1", "react", {"emoji": "trop bien"}), ToolCall("c2", "react", {"emoji": "👍"}), "", ToolCall(
            "c3", "react", {"emoji": "👍"}), "Avec plaisir."
    )  # fmt: skip
    agent = make_agent(model=model, channels=[web])
    thanks = message("Merci !", WEB)

    assert await agent.respond(thanks).collect() == ()
    await agent.respond(message("Merci !")).collect()

    assert web.reactions == [(WEB, thanks.id, "👍")]
    refused, reacted, elsewhere = await journal.history(ToolCompleted)
    assert not refused.ok and reacted.ok
    assert not elsewhere.ok and "unknown tool" in elsewhere.output


class Announcing(ScriptedModel):
    """Says a sentence, then calls a tool in the same round (what real models do), then answers."""

    async def stream(self, request: ModelRequest) -> AsyncGenerator[ModelOutput]:
        self.requests.append(request)
        if len(self.requests) == 1:
            yield TextDelta("Je regarde")
            yield TextDelta(".")
            yield ToolCallRequested(ToolCall("c1", "light_on"))
            yield Finished(FinishReason.TOOL_CALLS)
        else:
            yield TextDelta("C'est allumé.")
            yield Finished(FinishReason.STOP)


async def light_on(arguments: Mapping[str, object], context: ToolContext) -> str:
    return "on"


async def light_slow(arguments: Mapping[str, object], context: ToolContext) -> str:
    """Slower than a person waits without a word (`IMPATIENT`)."""
    await asyncio.sleep(0.1)
    return "on"


IMPATIENT = AgentSettings(tool_quiet_s=0.02)


async def test_text_before_a_tool_call_is_a_message_of_its_own_handed_over_before_the_tool_runs(
    make_agent: MakeAgent,
) -> None:
    first_read = asyncio.Event()

    async def light(arguments: Mapping[str, object], context: ToolContext) -> str:
        await first_read.wait()  # the tool cannot end before the first message is out
        return "on"

    reply = make_agent(model=Announcing(), tools=[tool("light_on", light)]).respond(message("Allume"))
    messages = (part.text async for part in reply.answers() if isinstance(part, Answer))

    assert await asyncio.wait_for(anext(messages), 1) == "Je regarde."
    first_read.set()
    assert [m async for m in messages] == ["C'est allumé."]


class SaysThenCalls(ScriptedModel):
    """Writes `first` with calls to `names` in the same round, then `then` if asked again."""

    def __init__(
        self, first: str, names: str | tuple[str, ...], then: str, arguments: Mapping[str, object] | None = None
    ) -> None:
        super().__init__()
        self._arguments = arguments or {}
        self._first, self._then = first, then
        self._names = (names,) if isinstance(names, str) else names

    async def stream(self, request: ModelRequest) -> AsyncGenerator[ModelOutput]:
        self.requests.append(request)
        if len(self.requests) == 1:
            yield TextDelta(self._first)
            for i, name in enumerate(self._names):
                yield ToolCallRequested(ToolCall(f"c{i}", name, self._arguments))
            yield Finished(FinishReason.TOOL_CALLS)
        else:
            yield TextDelta(self._then)
            yield Finished(FinishReason.STOP)


@pytest.mark.parametrize("names", [("end_conversation",), ("light_on", "end_conversation")])
async def test_a_tool_that_ends_the_turn_leaves_the_model_nothing_more_to_say(
    make_agent: MakeAgent, journal: Journal, names: tuple[str, ...]
) -> None:
    """A goodbye written with the call that closes the conversation is the last word: never a second goodbye."""
    model = SaysThenCalls("Bonne soirée.", names, "Bonne soirée à toi !")
    closing = Tool(
        spec=ToolSpec("end_conversation", "close", {"type": "object", "properties": {}}), run=light_on, ends_turn=True
    )

    agent = make_agent(model=model, tools=[closing, tool("light_on", light_on)])

    said = await agent.respond(message("Merci, c'est tout", VOICE)).collect()

    assert said == ("Bonne soirée.",)
    assert len(model.requests) == 1
    assert [t.text for t in await journal.history(AssistantTurn)] == ["Bonne soirée."]
    assert len(await journal.history(ToolCompleted)) == len(names)


async def test_a_call_that_failed_with_the_closing_one_is_still_told(make_agent: MakeAgent) -> None:
    async def broken(arguments: Mapping[str, object], context: ToolContext) -> str:
        raise ToolFailed("the light does not answer")

    model = SaysThenCalls("Bonne soirée.", ("light_on", "end_conversation"), "La lumière ne répond pas.")
    closing = Tool(
        spec=ToolSpec("end_conversation", "close", {"type": "object", "properties": {}}), run=light_on, ends_turn=True
    )
    agent = make_agent(model=model, tools=[closing, tool("light_on", broken)])

    said = await agent.respond(message("Éteins, merci c'est tout", VOICE)).collect()

    assert "".join(said).endswith("La lumière ne répond pas.")


@pytest.mark.parametrize("address", [VOICE, TELEGRAM])
async def test_a_round_that_opens_with_the_silence_marker_after_words_says_nothing_more(
    make_agent: MakeAgent, journal: Journal, address: Address
) -> None:
    """Spoken or written, what follows `SILENT` is never said, even once the answer began; nor is it talk aside."""
    model = SaysThenCalls("D'accord. C'est fait.", "light_on", "[SILENT] rien de plus")
    agent = make_agent(model=model, tools=[tool("light_on", light_on)])

    said = await agent.respond(message("Allume", address)).collect()

    assert "".join(said).strip() == "D'accord. C'est fait."
    assert [t.text for t in await journal.history(AssistantTurn)] == ["D'accord. C'est fait."]
    assert await journal.history(AnswerWithheld) == []


async def test_messages_are_logged_in_the_order_the_user_saw_them(make_agent: MakeAgent, journal: Journal) -> None:
    await make_agent(model=Announcing(), tools=[tool("light_on", light_on)]).respond(message("Allume")).collect()

    logged = await journal.history(UserTurn, AssistantTurn, ToolCalled, ToolCompleted)
    said = [e.text if isinstance(e, UserTurn | AssistantTurn) else type(e).__name__ for e in logged]
    assert said == ["Allume", "Je regarde.", "ToolCalled", "ToolCompleted", "C'est allumé."]

    model = ScriptedModel("Oui.")
    await make_agent(model=model, tools=[tool("light_on", light_on)]).respond(message("C'est fait ?")).collect()
    replayed = [(m.role, m.content, [c.name for c in m.tool_calls]) for m in model.requests[0].messages[1:]]
    assert replayed == [
        (Role.USER, "Allume", []),
        (Role.ASSISTANT, "Je regarde.", ["light_on"]),  # as the model wrote it: the sentence with its call
        (Role.TOOL, "on", []),
        (Role.ASSISTANT, "C'est allumé.", []),
        (Role.USER, "C'est fait ?", []),
    ]


async def test_a_tool_call_without_text_makes_no_empty_message(make_agent: MakeAgent, journal: Journal) -> None:
    agent = make_agent(ToolCall("c1", "light_on"), "C'est allumé.", tools=[tool("light_on", light_on)])

    assert await agent.respond(message("Allume")).collect() == ("C'est allumé.",)
    assert [t.text for t in await journal.history(AssistantTurn)] == ["C'est allumé."]

    model = ScriptedModel("Oui.")
    await make_agent(model=model, tools=[tool("light_on", light_on)]).respond(message("C'est fait ?")).collect()
    roles = [m.role for m in model.requests[0].messages[1:]]
    assert roles == [Role.USER, Role.ASSISTANT, Role.TOOL, Role.ASSISTANT, Role.USER], (
        "the call, though it said nothing"
    )


class ClosingWithStop(ScriptedModel):
    """Asks for a tool, then closes the reply with "stop" (Claude on Vertex through OpenRouter does)."""

    async def stream(self, request: ModelRequest) -> AsyncGenerator[ModelOutput]:
        self.requests.append(request)
        if len(self.requests) == 1:
            yield ToolCallRequested(ToolCall("c1", "light_on"))
        else:
            yield TextDelta("C'est allumé.")
        yield Finished(FinishReason.STOP)


async def test_a_tool_asked_for_runs_whatever_reason_the_reply_finishes_with(
    make_agent: MakeAgent, journal: Journal
) -> None:
    agent = make_agent(model=ClosingWithStop(), tools=[tool("light_on", light_on)])

    assert await agent.respond(message("Allume")).collect() == ("C'est allumé.",)
    assert [e.name for e in await journal.history(ToolCalled)] == ["light_on"]


@pytest.mark.parametrize(
    ("light", "said"),
    [(light_slow, ["Je regarde.", "C'est allumé."]), (light_on, ["C'est allumé."])],
    ids=["a slow tool", "a quick tool"],
)
async def test_aloud_the_words_beside_a_call_are_only_for_someone_who_waits(
    make_agent: MakeAgent, journal: Journal, light: Any, said: list[str]
) -> None:
    """Said once the tool takes long, as one text with the answer; otherwise never said, nor believed said by the
    model."""
    model = Announcing()
    agent = make_agent(model=model, tools=[tool("light_on", light)], settings=IMPATIENT)
    reply = agent.respond(message("Allume", VOICE, "mic"))

    assert "".join([c async for c in reply.speech() if isinstance(c, str)]) == " ".join(said)
    assert [t.text for t in await journal.history(AssistantTurn)] == said
    beside = "Je regarde." if len(said) > 1 else ""
    assert [m.content for m in model.requests[1].messages if m.role is Role.ASSISTANT] == [beside]


async def test_a_cut_across_messages_keeps_what_was_heard_of_each(make_agent: MakeAgent, journal: Journal) -> None:
    reply = make_agent(model=Announcing(), tools=[tool("light_on", light_slow)], settings=IMPATIENT).respond(
        message("Allume", VOICE, "mic")
    )
    await reply.collect()
    await reply.interrupt("Je regarde. C'est")  # word by word, as the synthesis reports them

    [_, second] = await journal.history(AssistantTurn)
    [cut] = await journal.history(AnswerCut)
    assert (cut.answer, cut.heard) == (second.id, "C'est")
    model = ScriptedModel("Pardon.")
    await make_agent(model=model, tools=[tool("light_on", light_on)]).respond(message("Hein ?", VOICE, "mic")).collect()
    said = [m.content for m in model.requests[0].messages[1:] if m.role is Role.ASSISTANT and m.content]
    assert said == ["Je regarde.", "C'est"]


async def test_a_failing_tool_is_reported_to_the_model_not_raised(make_agent: MakeAgent, journal: Journal) -> None:
    async def broken(arguments: Mapping[str, object], context: ToolContext) -> str:
        raise ToolFailed("la box Home Assistant ne répond pas")

    async def crashing(arguments: Mapping[str, object], context: ToolContext) -> str:
        raise RuntimeError("bug")

    model = ScriptedModel(
        ToolCall("c1", "light_on"),
        ToolCall("c2", "crash"),
        ToolCall("c3", "nope"),
        ToolCall("c4", "needs_room"),
        "Désolé, je n'y arrive pas.",
    )
    agent = make_agent(
        model=model,
        tools=[tool("light_on", broken), tool("crash", crashing), tool("needs_room", broken, required=["room"])],
    )

    assert await agent.respond(message("Allume")).collect() == ("Désolé, je n'y arrive pas.",)
    errors = [json.loads(e.output)["error"] for e in await journal.history(ToolCompleted)]
    assert errors == [
        "la box Home Assistant ne répond pas",
        "crash failed (RuntimeError)",
        "unknown tool 'nope'",
        "missing arguments: room",
    ]


async def test_a_tool_that_hangs_times_out(make_agent: MakeAgent, journal: Journal) -> None:
    async def hangs(arguments: Mapping[str, object], context: ToolContext) -> str:
        await asyncio.sleep(10)
        return "trop tard"

    slow = Tool(spec=ToolSpec("slow", "slow"), run=hangs, timeout_s=0.01)
    await make_agent(ToolCall("c1", "slow"), "Ça ne répond pas.", tools=[slow]).respond(message("Vas-y")).collect()

    assert "did not answer" in (await journal.history(ToolCompleted))[0].output


async def test_a_model_stuck_calling_tools_is_stopped(make_agent: MakeAgent) -> None:
    async def noop(arguments: Mapping[str, object], context: ToolContext) -> str:
        return "ok"

    model = ScriptedModel(*[ToolCall(f"c{i}", "noop") for i in range(10)])
    agent = make_agent(model=model, tools=[tool("noop", noop)], settings=AgentSettings(max_tool_rounds=3))

    await agent.respond(message("Boucle")).collect()
    assert len(model.requests) == 3


async def test_an_unavailable_model_says_no_word_the_surface_shows_it_failed_and_the_journal_keeps_why(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """Every word is the assistant's: no canned excuse in its voice, the surface shows the failure."""
    agent = make_agent(model=ScriptedModel(fail=ProviderError("openrouter", "503", transient=True)))

    said, signals = await read(agent.respond(message("Salut", VOICE, "mic")))

    assert (said, signals) == ("", [Signal.HEARD, Signal.FAILED])
    [failed] = await journal.history(AnswerFailed)
    [user] = await journal.history(UserTurn)
    assert "503" in failed.reason and failed.exchange == user.exchange
    assert await journal.history(AssistantTurn) == []


async def test_what_is_heard_aside_shows_no_failure_when_no_model_answers(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """It may not have been said to the assistant: no error tone at people talking to each other."""
    agent = make_agent(model=ScriptedModel(fail=ProviderError("openrouter", "503", transient=True)))

    said, signals = await read(agent.respond(message("Tu as vu le match ?", VOICE, aside=True)))

    assert (said, signals) == ("", [])
    assert len(await journal.history(AnswerFailed)) == 1, "the journal keeps it all the same"


async def test_a_model_failing_midway_keeps_what_was_said_and_shows_the_failure(
    make_agent: MakeAgent, journal: Journal
) -> None:
    class Dropping(ScriptedModel):
        async def stream(self, request: ModelRequest) -> AsyncGenerator[ModelOutput]:
            yield TextDelta("Alors, la météo")
            raise ProviderError("openrouter", "connection reset", transient=True)

    said, signals = await read(make_agent(model=Dropping()).respond(message("Météo ?")))

    assert (said, signals) == ("Alors, la météo", [Signal.HEARD, Signal.FAILED])
    assert [a.text for a in await journal.history(AssistantTurn)] == ["Alors, la météo"]
    assert len(await journal.history(AnswerFailed)) == 1


async def test_a_reply_can_only_be_read_once(make_agent: MakeAgent) -> None:
    reply = make_agent("Une fois.").respond(message("Salut"))
    await reply.collect()
    with pytest.raises(ContractError, match="only be read once"):
        await reply.collect()


def test_two_tools_cannot_share_a_name(make_agent: MakeAgent) -> None:
    async def noop(arguments: Mapping[str, object], context: ToolContext) -> str:
        return ""

    with pytest.raises(ContractError, match="two tools are named"):
        make_agent(tools=[tool("same", noop), tool("same", noop)])


async def test_a_message_is_signalled_heard_once_where_its_surface_shows_it(make_agent: MakeAgent) -> None:
    """However slow its first words, heard is shown once; a surface that does not show a signal is never given it."""
    model = ScriptedModel("Voilà.", "Voilà.", word_delay_s=0.05)
    agent = make_agent(model=model, surfaces=on("voice", signals=frozenset({Signal.DONE, Signal.FAILED})))

    assert await read(agent.respond(message("Question"))) == ("Voilà.", [Signal.HEARD])
    assert await read(agent.respond(message("Question", VOICE, "mic"))) == ("Voilà.", [])


async def test_an_interruption_keeps_only_what_was_heard(make_agent: MakeAgent, journal: Journal) -> None:
    model = ScriptedModel("Voilà. Il était une fois un très long conte sans fin", word_delay_s=0.01)
    reply = make_agent(model=model).respond(message("Raconte", VOICE, "mic"))

    chunks = []
    async for chunk in reply:
        chunks.append(chunk)
        if len(chunks) == 3:
            await reply.interrupt("Voilà. Il était une")

    assert (await journal.history(AssistantTurn))[0].text == "Voilà. Il était une"
    assert (await journal.history(AssistantTurn))[0].interrupted
    assert model.interrupted == 1


async def test_a_reply_whose_reader_goes_away_stops_and_says_nothing_more(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """A channel that stops (Nestor restarts) takes its answers with it: none goes on talking to a model or a journal
    being closed, nor blames the model for it."""
    model = ScriptedModel("Il était une fois un très long conte sans fin", word_delay_s=0.05)
    reply = make_agent(model=model).respond(message("Raconte"))

    async def read() -> None:
        async for _ in reply:
            pass

    reading = asyncio.create_task(read())
    while not model.requests:  # the model is answering
        await asyncio.sleep(0.01)
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading
    await asyncio.sleep(0.5)  # longer than the rest of the answer would take

    assert model.interrupted == 1, "the model's stream is closed"
    assert await journal.history(AssistantTurn) == [] and await journal.history(AnswerFailed) == []


async def test_a_cut_after_the_answer_was_written_rewrites_the_history(make_agent: MakeAgent, journal: Journal) -> None:
    reply = make_agent("Une réponse entièrement écrite mais pas encore jouée.").respond(message("Dis", VOICE, "mic"))
    await reply.collect()
    await reply.interrupt("Une réponse")
    await reply.interrupt("ignoré : déjà coupé")

    model = ScriptedModel("D'accord.")
    await make_agent(model=model).respond(message("Stop", VOICE, "mic")).collect()

    assert len(await journal.history(AnswerCut)) == 1
    assert [m.content for m in model.requests[0].messages[1:]] == ["Dis", "Une réponse", "Stop"]


async def test_a_composed_message_uses_the_conversation_and_is_left_to_its_sender(
    make_agent: MakeAgent, journal: Journal
) -> None:
    await make_agent("Je lance l'analyse.").respond(message("Analyse le dépôt")).collect()
    model = ScriptedModel("L'analyse est finie : trois soucis trouvés.")

    notification = Notification("Task finished: 3 issues found.", About(Source.TASK, "t1", "completed"))
    draft = await make_agent(model=model).compose(TELEGRAM, MATHIS, notification, Medium.WRITTEN)

    assert draft == Draft("L'analyse est finie : trois soucis trouvés.")
    last = model.requests[0].messages[-1]
    assert last.role is Role.USER and last.content.count("Task finished: 3 issues found.") == 1
    assert "not said by anyone here: task t1 completed" in last.content, "never taken for the person's words"
    assert await journal.history(NotificationTurn) == [], "a draft: nothing is said before it is delivered"
    assert [t.text for t in await journal.history(AssistantTurn)] == ["Je lance l'analyse."]


async def test_a_composed_message_is_its_last_message_only(make_agent: MakeAgent) -> None:
    """Nobody waits for it: what the model said before calling its tools ("je regarde") never goes out."""
    agent = make_agent(model=Announcing(), tools=[tool("light_on", light_on)])
    reminder = Notification("An alert rang: turn the light on.", About(Source.ALERT, "a2"))

    assert await agent.compose(VOICE, MATHIS, reminder, Medium.SPOKEN) == Draft("C'est allumé.")


class AnnouncingThenSilent(Announcing):
    """Says a sentence, calls a tool, then finds nothing to tell."""

    async def stream(self, request: ModelRequest) -> AsyncGenerator[ModelOutput]:
        if len(self.requests) == 0:
            async for output in super().stream(request):
                yield output
            return
        self.requests.append(request)
        yield Finished(FinishReason.STOP)


async def test_a_check_that_announced_itself_then_found_nothing_tells_nothing(make_agent: MakeAgent) -> None:
    agent = make_agent(model=AnnouncingThenSilent(), tools=[tool("light_on", light_on)])
    reminder = Notification("An alert rang: check the light.", About(Source.ALERT, "a2"))

    with pytest.raises(ProviderError, match="wrote nothing"):  # only a choice is silence: this is a failure
        await agent.compose(VOICE, MATHIS, reminder, Medium.SPOKEN)


async def test_a_composed_message_raises_rather_than_excuses_itself(make_agent: MakeAgent, journal: Journal) -> None:
    """A model that fails leaves the delivery to fail and be journaled: no "sorry" sent out of context."""
    agent = make_agent(model=ScriptedModel(fail=ProviderError("model", "down", transient=True)))
    parcel = Notification("The parcel arrived.", About(Source.ALERT, "a1"))

    with pytest.raises(ProviderError):
        await agent.compose(TELEGRAM, MATHIS, parcel, Medium.WRITTEN)
    assert await journal.history(AnswerFailed) == []


@pytest.mark.parametrize(
    ("written", "composed"),
    [
        ("[silent] prix inchangé", Silence("prix inchangé")),
        ("Rien de neuf, je te laisse.\n\n[SILENT]", Draft("Rien de neuf, je te laisse.")),
    ],
)
async def test_the_silence_marker_is_read_whatever_its_case_and_never_sent(
    make_agent: MakeAgent, written: str, composed: object
) -> None:
    agent = make_agent(model=ScriptedModel(written))
    price = Notification("An alert rang: check the price.", About(Source.ALERT, "a2"))
    assert await agent.compose(TELEGRAM, MATHIS, price, Medium.WRITTEN) == composed


async def test_a_notification_may_stay_silent_with_a_reason_unless_it_must_be_told(make_agent: MakeAgent) -> None:
    model = ScriptedModel(f"{SILENT} rien sous 500 €", "Léa te demande de la rappeler.")
    agent = make_agent(model=model)
    fridge = Notification("A task you delegated has ended: no fridge under 500 €.", About(Source.TASK, "t1"))
    message = Notification("Léa asks you to call her back.", About(Source.MESSAGE, "m1"), must_tell=True)

    assert await agent.compose(TELEGRAM, MATHIS, fridge, Medium.WRITTEN) == Silence("rien sous 500 €")
    assert await agent.compose(TELEGRAM, MATHIS, message, Medium.WRITTEN) == Draft("Léa te demande de la rappeler.")
    may, must = (request.messages[-1].content for request in model.requests)
    assert MUST_TELL not in may and MUST_TELL in must, "only the turn that must be answered is told so"
    offered = [NOTHING_TO_TELL in request.messages[-1].content for request in model.requests]
    assert offered == [True, False], "silence is offered only to the turn that may keep it"


async def test_instructions_carry_persona_situation_person_and_context(make_agent: MakeAgent) -> None:
    class Tasks(ContextProvider):
        async def context(self, turn: TurnContext) -> Sections:
            return {Layer.TURN: "Running tasks: none."} if turn.person else {}

    class Silent(ContextProvider):
        async def context(self, turn: TurnContext) -> Sections:
            return {}

    model = ScriptedModel("Oui.", "Oui.", "Oui.")
    agent = make_agent(model=model, context=[Tasks(), Silent()])
    mathis = Heard(space="s", voiceprint=(1.0,), duration_s=2.0, person=MATHIS.id, score=0.9, margin=0.9)
    await agent.respond(message("Salut", VOICE, heard=mathis)).collect()
    await agent.respond(message("Salut", Address("web", "x"), "inconnu")).collect()
    await agent.respond(message("Salut", Address("voice", "cuisine"))).collect()

    spoken, written, unknown = (r.messages[0].text for r in model.requests)
    assert "Tu es Richie" in spoken and "spoken aloud" in spoken and "[laughs]" in spoken
    assert "Running tasks: none." in spoken and "Europe/Paris" in spoken and "chat" in written
    assert "Running tasks" not in written
    for prompt in (spoken, written):
        assert "Your name is Richie" in prompt, "its name is the persona's, whatever its character says"
    assert (
        "Where you are: speaking aloud through Reachy in the room salon. It can speak aloud, hear the room." in spoken
    )
    assert "Where you are: writing through web." in written
    assert "Who is speaking: Mathis, recognised by their voice." in spoken
    assert "Who is speaking: you do not know who." in written
    assert "Who is speaking: someone at home; you do not know who." in unknown and "room cuisine" in unknown


async def test_who_is_home_is_told_on_every_turn_as_far_as_the_speaker_is_known_for_sure(make_agent: MakeAgent) -> None:
    class Home(WhoIsHome):
        def __init__(self) -> None:
            self.asked: list[PersonId | None] = []

        def told(self, to: PersonId | None) -> str | None:
            self.asked.append(to)
            return f"Who is home now: told to {to or 'someone'}."

    home, model = Home(), ScriptedModel("Oui.", "Oui.", "Oui.")
    agent = make_agent(model=model, presence=home)
    mathis = Heard(space="s", voiceprint=(1.0,), duration_s=2.0, person=MATHIS.id, score=0.9, margin=0.9)
    await agent.respond(message("Qui est là ?", VOICE)).collect()
    await agent.respond(message("Et maintenant ?", VOICE, heard=mathis)).collect()
    await agent.respond(message("Qui est là ?")).collect()

    assert home.asked == [None, MATHIS.id, MATHIS.id], "a device of the home is permission enough to know who is home"
    unknown, recognised, written = (r.messages[0].content for r in model.requests)
    assert "Who is home now: told to someone." in unknown and "told to mathis" in recognised and "mathis" in written


async def test_the_turn_tells_the_other_conversations_still_open_and_not_those_over(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """Whom they are with is told as a person's place is: to someone known for sure; anyone at a shared device learns
    only that someone is there."""
    now = [utc_now()]
    model = ScriptedModel(*["Oui."] * 4)
    agent = make_agent(model=model, clock=lambda: now[0])
    mathis = Heard(space="s", voiceprint=(1.0,), duration_s=2.0, person=MATHIS.id, score=0.9, margin=0.9)
    await agent.respond(message("Ajoute du pain à la liste")).collect()
    now[0] += timedelta(minutes=3)
    await agent.respond(message("Salut", VOICE)).collect()
    await agent.respond(message("C'est moi", VOICE, heard=mathis)).collect()
    now[0] += timedelta(hours=5)  # the written one is over, the spoken one too
    await agent.respond(message("Encore moi", VOICE)).collect()

    first, unknown, recognised, later = (r.messages[0].content for r in model.requests)
    assert "other conversations" not in first
    assert "Your other conversations still open" in unknown
    assert "- telegram: with someone, 3 min ago" in unknown, "its surface, how long ago, and nobody named"
    assert "- telegram: with Mathis, 3 min ago" in recognised, "named to a recognised voice"
    assert "other conversations" not in later


async def test_the_conversations_open_elsewhere_survive_a_restart(make_agent: MakeAgent) -> None:
    await make_agent("C'est noté.").respond(message("Ajoute du pain à la liste")).collect()
    model = ScriptedModel("Oui.")
    mathis = Heard(space="s", voiceprint=(1.0,), duration_s=2.0, person=MATHIS.id, score=0.9, margin=0.9)
    await make_agent(model=model).respond(message("C'est moi", VOICE, heard=mathis)).collect()

    assert "- telegram: with Mathis, just now" in model.requests[0].messages[0].content, "rebuilt from the journal"


async def test_a_spoken_exchange_is_no_longer_open_elsewhere_once_its_voice_s_silence_passed(
    make_agent: MakeAgent,
) -> None:
    now = [utc_now()]
    model = ScriptedModel("Oui.", "Oui.")
    agent = make_agent(model=model, clock=lambda: now[0])
    await agent.respond(message("Salut", VOICE)).collect()
    now[0] += timedelta(minutes=10)  # past a spoken conversation's silence, within a written one's
    await agent.respond(message("Ajoute du pain à la liste")).collect()

    assert "other conversations" not in model.requests[1].messages[0].content


async def test_what_nestor_tells_by_itself_on_a_shared_device_is_for_whoever_is_there(make_agent: MakeAgent) -> None:
    class Private(ContextProvider):
        async def context(self, turn: TurnContext) -> Sections:
            return {Layer.TURN: f"Mails of {turn.person.name}: 3 unread."} if turn.person else {}

    model = ScriptedModel("Le colis est arrivé.", "Le colis est arrivé.")
    agent = make_agent(model=model, context=[Private()])
    parcel = Notification("The parcel arrived.", About(Source.ALERT, "a1"))

    await agent.compose(VOICE, MATHIS, parcel, Medium.SPOKEN)
    await agent.compose(TELEGRAM, MATHIS, parcel, Medium.WRITTEN)

    aloud, written = (r.messages[0].content for r in model.requests)
    assert "Who is speaking: nobody; you speak by yourself, for Mathis; anyone there hears it." in aloud
    assert "Mails of Mathis" not in aloud, "the room hears it: nothing of theirs comes with it"
    assert "Who is speaking: nobody; you speak by yourself, for Mathis." in written and "Mails of Mathis" in written


async def test_the_assistant_knows_the_version_of_nestor_it_runs_on() -> None:
    persona = Persona(name="Richie", character="", version="1.2.3")
    situation = Situation(surface=Surface.bare(TELEGRAM, Medium.WRITTEN), speaker=Speaker.account(MATHIS.id))
    instructions = persona.instructions(situation=situation, now=datetime(2026, 12, 13, tzinfo=UTC))
    assert "You run on Nestor 1.2.3." in instructions.stable


async def test_modules_look_things_up_with_the_last_words_of_the_conversation(make_agent: MakeAgent) -> None:
    looked_up: list[str | None] = []

    class Lookup(ContextProvider):
        async def context(self, turn: TurnContext) -> Sections:
            looked_up.append(turn.said)
            return {}

    agent = make_agent("Des pâtes.", "Sans gluten, alors.", context=[Lookup()])
    await agent.respond(message("Je cuisine quoi pour Mathilde ?")).collect()
    await agent.respond(message("Et elle mange du gluten ?")).collect()
    assert looked_up == [
        "Je cuisine quoi pour Mathilde ?",
        "Je cuisine quoi pour Mathilde ? Et elle mange du gluten ?",
    ], "a follow-up keeps its subject"


async def test_what_a_spoken_turn_looks_up_is_started_before_its_speaker_is_known(make_agent: MakeAgent) -> None:
    """While a voice is recognised, the modules start on the same words the turn will look things up with: the last
    ones said, the new ones among them."""
    anticipated: list[str] = []
    looked_up: list[str | None] = []

    class Lookup(ContextProvider):
        async def anticipate(self, said: str) -> None:
            anticipated.append(said)

        async def context(self, turn: TurnContext) -> Sections:
            looked_up.append(turn.said)
            return {}

    agent = make_agent("Bonjour.", "Oui ?", "Des pâtes.", "Sans gluten, alors.", context=[Lookup()])
    for said in ("Bonjour", "Une question", "Je cuisine quoi pour Mathilde ?"):
        await agent.respond(message(said, VOICE)).collect()
    agent.anticipate(follow_up := message("Et elle mange du gluten ?", VOICE))
    while not anticipated:
        await asyncio.sleep(0.01)
    await agent.respond(follow_up).collect()
    expected = "Une question Je cuisine quoi pour Mathilde ? Et elle mange du gluten ?"
    assert anticipated == looked_up[-1:] == [expected]


@pytest.mark.parametrize("answer", ["[SILENT] they talk to each other", "[silent]", "  [SILENT]"])
async def test_talk_not_said_to_it_on_a_satellite_is_kept_silent_and_journaled(
    make_agent: MakeAgent, journal: Journal, answer: str
) -> None:
    model = ScriptedModel(answer)
    talk = message("Tu as vu le match hier ?", VOICE, aside=True)
    assert await make_agent(model=model).respond(talk).collect() == ()
    [withheld] = await journal.history(AnswerWithheld)
    assert withheld.reason == answer.strip()[len("[SILENT]") :].strip()
    assert await journal.history(AssistantTurn) == []
    assert "not said to you" in model.requests[0].messages[0].content


async def test_talk_kept_silent_on_is_never_read_again_as_said_to_it(make_agent: MakeAgent) -> None:
    looked_up: list[str | None] = []

    class Lookup(ContextProvider):
        async def context(self, turn: TurnContext) -> Sections:
            looked_up.append(turn.said)
            return {}

    model = ScriptedModel("Il est midi.", "[SILENT] they talk", "Il fera beau.")
    agent = make_agent(model=model, context=[Lookup()])
    await agent.respond(message("Quelle heure est-il ?", VOICE)).collect()
    await agent.respond(message("Tu as vu le match ?", VOICE, aside=True)).collect()
    await agent.respond(message("Et demain, il fera beau ?", VOICE, aside=True)).collect()

    read = [m.content for m in model.requests[2].messages[1:]]
    assert read == ["Quelle heure est-il ?", "Il est midi.", "Et demain, il fera beau ?"]
    assert looked_up[-1] == "Quelle heure est-il ? Et demain, il fera beau ?"
    restarted = make_agent("Oui.", context=[Lookup()])
    await restarted.respond(message("Et après-demain ?", VOICE)).collect()
    assert looked_up[-1] == "Quelle heure est-il ? Et demain, il fera beau ? Et après-demain ?", "a restart too"


async def test_an_answer_that_only_starts_like_the_silence_marker_is_said_whole(
    make_agent: MakeAgent, journal: Journal
) -> None:
    joke = message("Raconte une blague", VOICE, aside=True)
    said = await make_agent("[laughs] Bonne question.").respond(joke).collect()
    assert said == ("[laughs] Bonne question.",)
    assert await journal.history(AnswerWithheld) == []


@pytest.mark.parametrize("answer", ["[SILENT] the reaction said it", "[silent]"])
async def test_a_written_answer_that_is_only_the_silence_marker_sends_nothing(
    make_agent: MakeAgent, journal: Journal, answer: str
) -> None:
    """A reaction may say it all: what the model writes after it to say nothing more is never sent, and the message
    stays one said to it (never kept silent on as talk aside)."""
    assert await make_agent(answer).respond(message("Top")).collect() == ()
    assert await journal.history(AnswerWithheld) == []
    assert await journal.history(AssistantTurn) == []


async def test_a_written_answer_ending_with_the_silence_marker_sends_its_words_only(make_agent: MakeAgent) -> None:
    assert await make_agent("Avec plaisir. [SILENT]").respond(message("Merci")).collect() == ("Avec plaisir.",)


async def test_only_what_is_heard_after_an_answer_may_be_kept_silent(make_agent: MakeAgent) -> None:
    """Written to it, or the first words after the device woke: said to it, it answers."""
    for said in (message("Note du pain"), message("Quelle heure est-il ?", VOICE)):
        model = ScriptedModel("D'accord.")
        await make_agent(model=model).respond(said).collect()
        assert "not said to you" not in model.requests[0].messages[0].content


async def test_talk_that_may_not_be_said_to_it_signals_nothing(make_agent: MakeAgent) -> None:
    slow = make_agent(model=ScriptedModel("[SILENT] they talk", word_delay_s=0.05))
    assert await read(slow.respond(message("Tu as vu le match ?", VOICE, aside=True))) == ("", [])


async def test_words_said_before_the_answer_was_heard_go_on_in_the_same_turn(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """A sentence said in two goes: the first answer, never heard, leaves nothing, and the model reads both parts; the
    turn looks things up with the whole sentence."""
    looked_up: list[str | None] = []

    class Lookup(ContextProvider):
        async def context(self, turn: TurnContext) -> Sections:
            looked_up.append(turn.said)
            return {}

    model = ScriptedModel("Une première réponse écrite mais pas jouée.", "J'allume le salon.", word_delay_s=0.01)
    agent = make_agent(model=model, context=[Lookup()])
    first = agent.respond(message("Allume la lumière du", VOICE))
    await first.collect()  # written, never played
    reply = await first.continued(message("salon", VOICE))

    assert reply is not None
    assert await reply.collect() == ("J'allume le salon.",)
    said = await journal.history(UserTurn)
    assert [u.text for u in said] == ["Allume la lumière du", "salon"]
    assert len({u.exchange for u in said}) == 1, "one turn"
    assert [m.content for m in model.requests[1].messages[1:]] == ["Allume la lumière du", "salon"]
    assert [a.interrupted for a in await journal.history(AssistantTurn)] == [False, False]
    assert [c.heard for c in await journal.history(AnswerCut)] == [""]
    assert looked_up[-1] == "Allume la lumière du salon"


async def test_words_that_go_on_while_the_first_ones_are_written_are_journaled_once(
    make_agent: MakeAgent, journal: Journal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next words come while the first ones are being written: they go on in the same turn, never written twice."""
    written = journal.log.append

    async def slowly(event: Event) -> int:
        position = await written(event)
        if isinstance(event, UserTurn):
            await asyncio.sleep(0.2)  # written, the call not back yet
        return position

    monkeypatch.setattr(journal.log, "append", slowly)
    agent = make_agent("Pas encore jouée.", "J'allume le salon.")
    first = agent.respond(message("Allume la lumière du", VOICE))
    answering = asyncio.create_task(first.collect())
    while not await journal.history(UserTurn):
        await asyncio.sleep(0.01)
    reply = await first.continued(message("salon", VOICE))
    await answering

    assert reply is not None
    await reply.collect()
    said = await journal.history(UserTurn)
    assert [u.text for u in said] == ["Allume la lumière du", "salon"]
    assert len({u.exchange for u in said}) == 1, "one turn"


async def test_a_message_written_while_the_conversation_is_read_is_read_once(
    make_agent: MakeAgent, journal: Journal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer starts from the conversation as it was, the message after it, which is written meanwhile."""
    read = journal.history

    async def slowly(*kinds: type[Event], **query: Any) -> list[Any]:
        await asyncio.sleep(0.05)  # time enough to write the message
        return await read(*kinds, **query)

    monkeypatch.setattr(journal, "history", slowly)
    model = ScriptedModel("Bonjour.", "Il est midi.")
    agent = make_agent(model=model)
    await agent.respond(message("Bonjour", VOICE)).collect()
    await agent.respond(message("Quelle heure est-il ?", VOICE)).collect()
    assert [m.content for m in model.requests[1].messages[1:]] == ["Bonjour", "Bonjour.", "Quelle heure est-il ?"]


async def test_words_added_once_it_acted_are_answered_after_it_and_nothing_is_done_twice(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """A correction while the action runs: it goes to its end, nothing more is said of it, and the next answer reads
    it in the conversation."""
    running, ran = asyncio.Event(), []

    async def light(arguments: Mapping[str, object], context: ToolContext) -> str:
        running.set()
        await asyncio.sleep(0.1)
        ran.append(True)
        return "on"

    model = ScriptedModel(ToolCall("c1", "light"), "Dans la chambre, alors.", "Jamais demandé.")
    first = make_agent(model=model, tools=[tool("light", light)]).respond(message("Allume", VOICE))
    reading_first = asyncio.create_task(first.collect())
    await asyncio.wait_for(running.wait(), 1)
    second = await first.continued(message("Non, la chambre", VOICE))

    assert second is not None and await second.collect() == ("Dans la chambre, alors.",)
    assert await asyncio.wait_for(reading_first, 1) == ()
    assert ran == [True] and len(model.requests) == 2
    roles = [m.role for m in model.requests[1].messages[1:]]
    # what it did is known, and that its answer stopped there
    assert roles == [Role.USER, Role.ASSISTANT, Role.TOOL, Role.USER, Role.USER]
    assert model.requests[1].messages[-2].content == ABANDONED
    assert len({u.exchange for u in await journal.history(UserTurn)}) == 2


@pytest.mark.parametrize(("check", "goes_on"), [("no", True), ("yes", False), ("maybe", False)])
async def test_words_not_said_to_the_assistant_leave_the_answer_they_were_said_over_alone(
    make_agent: MakeAgent, journal: Journal, check: str, goes_on: bool
) -> None:
    """Kept in the conversation without an answer; only a clear no does it: in doubt, they complete the request."""
    model = ScriptedModel("Il est midi.", "Il est midi aussi.", word_delay_s=0.05)
    agent = make_agent(model=model, addressed=ScriptedModel(check))
    first = agent.respond(message("Quelle heure est-il ?", VOICE))
    answering = asyncio.create_task(first.collect())
    await started(model)
    second = await first.continued(message("Tu viens manger ?", VOICE))

    assert (second is None) is goes_on
    if second is None:
        assert await answering == ("Il est midi.",)
        assert [t.text for t in await journal.history(AssistantTurn)] == ["Il est midi."]
        assert len(await journal.history(AnswerWithheld)) == 1
    else:
        assert await second.collect() == ("Il est midi aussi.",)
    assert [u.text for u in await journal.history(UserTurn)] == ["Quelle heure est-il ?", "Tu viens manger ?"]


class Home(LocalCommands):
    """Understands the light of the living room and the oven (which it cannot light); leaves questions to the model."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []
        self.done: list[str] = []

    async def recognise(self, text: str, language: str) -> Recognised | Passed:
        self.asked.append((text, language))
        if "lumière du salon" in text:
            return Recognised(text, language, "HassTurnOn light.salon", within_s=1.0)
        if "four" in text:
            return Recognised(text, language, "HassTurnOn oven", within_s=1.0)
        if "température" in text:
            return Passed.QUESTION
        return Passed.NOT_UNDERSTOOD

    async def act(self, recognised: Recognised) -> LocalAnswer | Passed:
        self.done.append(recognised.done)
        if "oven" in recognised.done:
            return LocalAnswer(Handled.FAILED, "Le four n'a pas répondu", recognised.done)
        return LocalAnswer(Handled.ACTED, "Lumière du salon allumée", recognised.done)


SIGNALS = on("voice", signals=frozenset(Signal))  # a device of the room that shows the signals: a chime when done


async def test_a_quick_action_done_by_the_home_takes_no_word_the_surface_shows_it_and_the_model_knows_it(
    make_agent: MakeAgent, journal: Journal
) -> None:
    home, model = Home(), ScriptedModel("Il est midi.")
    agent = make_agent(model=model, commands=home, surfaces=SIGNALS)

    assert await read(agent.respond(message("Allume la lumière du salon", VOICE))) == ("", [Signal.HEARD, Signal.DONE])
    assert not model.requests, "the model was not needed"
    assert home.asked == [("Allume la lumière du salon", "fr")], "asked in the household's language"
    [handled] = await journal.history(HandledAtHome)
    assert (handled.outcome, handled.done) == (Handled.ACTED, "HassTurnOn light.salon")
    assert await agent.respond(message("Et quelle heure est-il ?", VOICE)).collect() == ("Il est midi.",)
    called, result = model.requests[0].messages[2:4]
    [call] = called.tool_calls
    assert (called.role, called.content, call.arguments) == (Role.ASSISTANT, "", {"action": "HassTurnOn light.salon"})
    assert (result.role, result.tool_call_id, result.content) == (Role.TOOL, call.id, "done"), "its own past action"


async def test_a_spoken_conversation_keeps_the_household_s_language_until_a_whole_turn_is_in_another_of_them(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """The household speaks fr-FR then en-GB: a few words heard as English, or a language it does not speak, change
    nothing; a whole turn in English does, for the model and for the home alike. Typed, the model follows the text."""
    home, model = Home(), ScriptedModel(*["D'accord."] * 6)
    agent = make_agent(model=model, commands=home, surfaces=SIGNALS)
    said = [
        ("Quelle température au salon ?", None),  # no language said by the transcription
        ("Okay", Locale("en-GB")),  # a fragment
        ("Wie warm ist es hier", Locale("de-DE")),  # not the household's
        ("What is the temperature now", Locale("en-GB")),
        ("Merci", Locale("fr-FR")),  # a fragment
    ]
    for text, language in said:
        await agent.respond(replace(message(text, VOICE), language=language)).collect()
    await agent.respond(message("Et demain ?", VOICE, medium=Medium.WRITTEN)).collect()

    assert [language for _, language in home.asked] == ["fr", "fr", "fr", "en", "en", "en"]
    told = [request.messages[0].content for request in model.requests]
    spoken_in = [next((code for code in ("fr-FR", "en-GB") if f"spoken in {code}" in t), None) for t in told]
    assert spoken_in == ["fr-FR", "fr-FR", "fr-FR", "en-GB", "en-GB", None], "nothing said of it in writing"
    assert [u.language for u in await journal.history(UserTurn)] == [language for _, language in said] + [None]


async def test_a_message_s_surface_is_the_device_it_came_from(make_agent: MakeAgent) -> None:
    """Two devices in one room: only the one that shows it done takes a quick action at once."""

    def nods_on_reachy(address: Address, medium: Medium, device: str | None = None) -> Surface:
        return replace(on()(address, medium, device), signals=frozenset(Signal) if device == "reachy" else frozenset())

    home = Home()
    agent = make_agent("C'est allumé.", commands=home, surfaces=nods_on_reachy)
    said = message("Allume la lumière du salon", VOICE)
    assert await read(agent.respond(replace(said, device="enceinte"))) == ("C'est allumé.", [])
    assert home.asked == [], "the speaker cannot show it done"
    again = replace(said, device="reachy", id=new_id())  # said again, on the other device
    assert await read(agent.respond(again)) == ("", [Signal.HEARD, Signal.DONE])


async def test_where_the_surface_cannot_show_it_done_the_home_is_never_asked(make_agent: MakeAgent) -> None:
    """Done without a word where nothing shows it, it would look like no answer: the model acts and says so."""
    home = Home()
    agent = make_agent("C'est allumé.", commands=home)
    assert await agent.respond(message("Allume la lumière du salon", VOICE)).collect() == ("C'est allumé.",)
    assert home.asked == []


async def test_a_typed_request_goes_to_the_home_first_where_the_surface_shows_it_done(make_agent: MakeAgent) -> None:
    """What decides is the surface, not the medium: typed on a device that shows it done, it is done at once too."""
    home = Home()
    typed = message("Allume la lumière du salon", VOICE, medium=Medium.WRITTEN)
    assert await read(make_agent(commands=home, surfaces=SIGNALS).respond(typed)) == ("", [Signal.HEARD, Signal.DONE])
    assert home.asked == [("Allume la lumière du salon", "fr")]


async def test_what_the_home_failed_to_do_goes_to_the_model_which_knows_the_attempt_and_never_does_it_again(
    make_agent: MakeAgent,
) -> None:
    """It may have done part of it: the model answers in its own words, and the words that go on with the sentence
    are asked alone, never the whole again."""
    model = ScriptedModel("Le four ne répond pas, je n'ai rien pu faire.", "Je l'allume.")
    home = Home()
    agent = make_agent(model=model, commands=home, surfaces=SIGNALS)
    first = agent.respond(message("Allume le four", VOICE))

    assert await read(first) == ("Le four ne répond pas, je n'ai rien pu faire.", [Signal.HEARD])
    attempt = model.requests[0].messages[-1]
    assert attempt.role is Role.TOOL and "failed" in attempt.content and "Le four n'a pas répondu" in attempt.content
    second = await first.continued(message("à 180 degrés", VOICE))
    assert second is not None and await read(second) == ("Je l'allume.", [Signal.HEARD])
    assert [text for text, _ in home.asked] == ["Allume le four", "à 180 degrés"]


def quick(name: str, outcome: str, *, acknowledged: bool = True) -> Tool:
    """An action which answers `outcome`, and whose `done` needs no word."""

    async def run(arguments: Mapping[str, object], context: ToolContext) -> str:
        return outcome

    done = (lambda output: output == "done") if acknowledged else None
    return replace(tool(name, run), acknowledged=done)


@pytest.mark.parametrize(
    ("first", "names", "tools", "told"),
    [
        ("Je m'en occupe.", ("lamp", "blind"), (quick("lamp", "done"), quick("blind", "done")), False),
        ("", "lamp", (quick("lamp", "done"),), False),
        ("J'allume.", "lamp", (quick("lamp", "not answering"),), True),
        ("J'allume.", ("lamp", "sky"), (quick("lamp", "done"), quick("sky", "rain", acknowledged=False)), True),
        ("J'allume aussi la cuisine ?", "lamp", (quick("lamp", "done"),), True),
    ],
    ids=["two done", "without a word", "one failed", "beside a read", "a question"],
)
async def test_actions_the_model_did_are_shown_done_without_a_word_where_the_surface_shows_it(
    make_agent: MakeAgent, journal: Journal, first: str, names: Any, tools: tuple[Tool, ...], told: bool
) -> None:
    """As the home's own: no other round of the model, nothing said. Anything else to tell, and the model goes on."""
    model = SaysThenCalls(first, names, "Voilà.")
    reply = make_agent(model=model, tools=tools, surfaces=SIGNALS).respond(message("Occupe-t'en", VOICE))

    signals = [Signal.HEARD] if told else [Signal.HEARD, Signal.DONE]
    assert await read(reply) == ("Voilà." if told else "", signals)
    assert [t.text for t in await journal.history(AssistantTurn)] == (["Voilà."] if told else [])
    assert len(model.requests) == (2 if told else 1)


@pytest.mark.parametrize("rounds", [1, 2], ids=["in one round", "one after the other"])
async def test_who_speaks_once_recorded_is_known_to_what_the_same_answer_does_next(
    make_agent: MakeAgent, journal: Journal, rounds: int
) -> None:
    """The name said in the turn holds at once, for a tool that serves only its owner too."""
    asked_by = []

    async def mail(arguments: Mapping[str, object], context: ToolContext) -> str:
        asked_by.append(context.person)
        return "nothing new"

    class Asked(ScriptedModel):
        async def stream(self, request: ModelRequest) -> AsyncGenerator[ModelOutput]:
            self.requests.append(request)
            calls = [ToolCall("c1", "read_mail"), ToolCall("c2", "speaker_is", {"person": "mathis"})]
            now = calls if rounds == 1 else calls[::-1][len(self.requests) - 1 : len(self.requests)]
            if len(self.requests) > rounds:
                yield TextDelta("Rien de neuf.")
            for call in now if len(self.requests) <= rounds else ():
                yield ToolCallRequested(call)
            yield Finished(FinishReason.STOP)

    speakers = Speakers(journal, Household([MATHIS]))
    owned = replace(tool("read_mail", mail), owner=PersonId("mathis"))
    agent = make_agent(model=Asked(), tools=[owned], speakers=speakers)
    assert await agent.respond(message("C'est Mathis, du courrier ?", VOICE)).collect() == ("Rien de neuf.",)
    assert asked_by == [PersonId("mathis")]


async def test_an_action_done_is_told_where_the_surface_does_not_show_it(make_agent: MakeAgent) -> None:
    model = SaysThenCalls("J'allume.", "lamp", "C'est allumé.")
    reply = make_agent(model=model, tools=[quick("lamp", "done")]).respond(message("Allume"))
    assert await read(reply) == ("J'allume.C'est allumé.", [Signal.HEARD])


async def test_an_action_at_home_goes_to_its_end_when_its_answer_is_cut(
    make_agent: MakeAgent, journal: Journal
) -> None:
    class Slow(Home):
        async def act(self, recognised: Recognised) -> LocalAnswer | Passed:
            await asyncio.sleep(0.1)
            return await super().act(recognised)

    home = Slow()
    agent = make_agent(model=ScriptedModel(), commands=home, surfaces=SIGNALS)
    reply = agent.respond(message("Allume la lumière du salon", VOICE))
    answering = asyncio.create_task(reply.collect())
    await asyncio.sleep(0.05)
    await reply.interrupt("")
    await answering
    await asyncio.sleep(0.15)

    assert len(await journal.history(HandledAtHome)) == 1, "done, and nobody knows"


async def test_questions_and_what_the_home_does_not_understand_go_to_the_model(
    make_agent: MakeAgent, journal: Journal
) -> None:
    home = Home()
    model = ScriptedModel("Il fait 21 degrés.", "Une blague.")
    agent = make_agent(model=model, commands=home, surfaces=SIGNALS, settings=AgentSettings(history_events=2))
    assert await agent.respond(message("Quelle température au salon ?", VOICE)).collect() == ("Il fait 21 degrés.",)
    assert await agent.respond(message("Raconte une blague", VOICE)).collect() == ("Une blague.",)
    assert await journal.history(HandledAtHome) == []
    assert [p.reason for p in await journal.history(PassedByHome)] == [Passed.QUESTION, Passed.NOT_UNDERSTOOD]
    read_by_model = [m.content for m in model.requests[-1].messages[1:]]
    assert read_by_model == ["Quelle température au salon ?", "Il fait 21 degrés.", "Raconte une blague"], (
        "what the home passed takes no room"
    )


async def test_why_the_home_left_the_words_to_the_model_is_kept_when_the_answer_is_cut_before_it_is_written(
    make_agent: MakeAgent, journal: Journal
) -> None:
    model = ScriptedModel("Il fait vingt et un degrés dans le salon.", word_delay_s=0.2)
    reply = make_agent(model=model, commands=Home(), surfaces=SIGNALS).respond(message("Quelle température ?", VOICE))
    answering, _ = reading(reply)
    await started(model)
    await reply.interrupt("")
    await asyncio.wait_for(answering, 1)
    assert [p.reason for p in await journal.history(PassedByHome)] == [Passed.QUESTION]


async def test_what_may_not_be_said_to_the_assistant_never_reaches_the_home(make_agent: MakeAgent) -> None:
    home = Home()
    said = (
        await make_agent("[SILENT] they talk", commands=home, surfaces=SIGNALS)
        .respond(message("Allume la lumière du salon", VOICE, aside=True))
        .collect()
    )
    assert said == () and home.asked == []


async def test_words_said_in_two_goes_reach_the_home_together(make_agent: MakeAgent) -> None:
    home = Home()
    agent = make_agent("Une réponse jamais jouée.", commands=home, surfaces=SIGNALS)
    first = agent.respond(message("Allume la lumière", VOICE))
    await first.collect()
    reply = await first.continued(message("du salon", VOICE))
    assert reply is not None and await read(reply) == ("", [Signal.HEARD, Signal.DONE])
    assert [text for text, _ in home.asked] == ["Allume la lumière", "Allume la lumière du salon"]


async def test_the_instructions_run_from_what_never_changes_to_what_this_turn_brings(make_agent: MakeAgent) -> None:
    class Book(ContextProvider):
        def guidance(self) -> str:
            return "Use the book tools."

        async def context(self, turn: TurnContext) -> Sections:
            return {Layer.HOUSEHOLD: "Books lent: Tintin."}

    class Tasks(ContextProvider):
        async def context(self, turn: TurnContext) -> Sections:
            return {Layer.TURN: f"Tasks for {turn.person.name if turn.person else 'nobody'}: none."}

    model = ScriptedModel("Oui.", "Oui.")
    agent = make_agent(model=model, context=[Book(), Tasks()])
    await agent.respond(message("Salut")).collect()
    await agent.respond(message("Salut", Address("telegram", "666"), "666")).collect()

    (stable, household), (again, same) = (r.messages[0].layers for r in model.requests)
    first, second = (r.messages[0].content for r in model.requests)
    assert (stable, household) == (again, same), "who speaks and when only change the last part"
    assert "Tu es Richie" in stable and "Use the book tools." in stable and "Books lent" not in stable
    assert "Mathis (mathis)" in household and "Books lent: Tintin." in household
    assert "Now:" in first and "Who is speaking: Mathis." in first and "Tasks for Mathis: none." in first
    assert "you do not know who" in second and "Tasks for nobody: none." in second


async def test_a_cut_is_shared_by_length_whatever_the_synthesis_made_of_the_words(
    make_agent: MakeAgent, journal: Journal
) -> None:
    class Laughing(Announcing):
        async def stream(self, request: ModelRequest) -> AsyncGenerator[ModelOutput]:
            async for output in super().stream(request):
                yield TextDelta("[laughs softly] Je regarde") if output == TextDelta("Je regarde") else output

    reply = make_agent(model=Laughing(), tools=[tool("light_on", light_slow)], settings=IMPATIENT).respond(
        message("Allume", VOICE, "mic")
    )
    await reply.collect()
    await reply.interrupt("[laughs soft ly] Je regarde. C'est")  # the tag cut in three

    [_, second] = await journal.history(AssistantTurn)
    [cut] = await journal.history(AnswerCut)
    assert (cut.answer, cut.heard) == (second.id, "C'est")


async def test_two_spoken_messages_said_together_are_answered_one_after_the_other(make_agent: MakeAgent) -> None:
    """One turn at a time per conversation: the second is answered knowing the first answer (a voice cuts in by
    itself, with what was heard: `interrupt`)."""
    model = ScriptedModel("Il fait vingt degrés.", "Oui, au salon.", word_delay_s=0.01)
    agent = make_agent(model=model)

    first, second = await asyncio.gather(
        agent.respond(message("Quelle température ?", VOICE)).collect(),
        agent.respond(message("Au salon ?", VOICE)).collect(),
    )

    assert (first, second) == (("Il fait vingt degrés.",), ("Oui, au salon.",))
    assert [m.content for m in model.requests[1].messages[1:]] == [
        "Quelle température ?",
        "Il fait vingt degrés.",
        "Au salon ?",
    ]


async def test_a_written_message_abandons_the_message_being_written_which_is_never_sent(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """Steering: the model stops at once, nothing of what it was writing goes out nor reaches the conversation, and
    the next answer reads both messages, and where its answer stopped. Written answers go whole, never streamed."""
    model = ScriptedModel("Il était une fois un très long conte sans fin ni morale", "Bon, en bref.", word_delay_s=0.02)
    agent = make_agent(model=model)
    telling, abandoned = reading(agent.respond(message("Raconte")))
    await started(model)  # a few words written

    short = agent.respond(message("Fais court"))
    answering, answered = reading(short)
    await asyncio.wait_for(asyncio.gather(telling, answering), 1)

    assert abandoned == [Signal.HEARD], "nothing of it was sent"
    assert answered == [Signal.HEARD, Answer("Bon, en bref.")], "whole, never streamed"
    assert [a.text for a in await journal.history(AssistantTurn)] == ["Bon, en bref."]
    assert model.interrupted == 1, "the model's stream is closed"
    raconte, fais_court = await journal.history(UserTurn)
    [dropped] = await journal.history(AnswerAbandoned)
    assert dropped.exchange == raconte.exchange != fais_court.exchange
    assert [m.content for m in model.requests[1].messages[1:]] == ["Raconte", ABANDONED, "Fais court"]


async def test_a_tool_running_when_a_written_message_comes_goes_to_its_end_and_its_result_reaches_the_next_answer(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """The action asked stands; no other round of the interrupted answer is asked of the model."""
    started_ = asyncio.Event()

    async def slow(arguments: Mapping[str, object], context: ToolContext) -> dict[str, object]:
        started_.set()
        await asyncio.sleep(0.1)
        return {"lit": True}

    model = ScriptedModel(ToolCall("c1", "light"), "La lumière est allumée, et j'éteins la télé.")
    agent = make_agent(model=model, tools=[tool("light", slow)])
    lighting = asyncio.create_task(agent.respond(message("Allume le salon")).collect())
    await asyncio.wait_for(started_.wait(), 1)

    assert await agent.respond(message("Et éteins la télé")).collect() == (
        "La lumière est allumée, et j'éteins la télé.",
    )
    await lighting
    [done] = await journal.history(ToolCompleted)
    assert done.ok and json.loads(done.output) == {"lit": True}
    assert len(model.requests) == 2, "the interrupted answer asked nothing more"
    contents = [m.content for m in model.requests[1].messages]
    assert contents[-3:] == ['{"lit": true}', ABANDONED, "Et éteins la télé"]


async def test_written_messages_sent_together_are_answered_once_all_of_them_read(
    make_agent: MakeAgent, journal: Journal
) -> None:
    model = ScriptedModel("Vingt degrés au salon, pas de pluie.")
    agent = make_agent(model=model)

    answers = await asyncio.gather(
        *(agent.respond(message(text)).collect() for text in ("Il fait combien ?", "Au salon", "Et il pleut ?"))
    )

    assert answers == [(), (), ("Vingt degrés au salon, pas de pluie.",)]
    [request] = model.requests
    assert [m.content for m in request.messages[1:]] == ["Il fait combien ?", "Au salon", "Et il pleut ?"]
    assert [u.text for u in await journal.history(UserTurn)] == ["Il fait combien ?", "Au salon", "Et il pleut ?"]
    [answer] = await journal.history(AssistantTurn)
    assert answer.text == "Vingt degrés au salon, pas de pluie."
    assert not await journal.history(AnswerAbandoned), "nothing of the first answers had begun"


async def test_an_action_the_home_would_do_is_not_done_once_a_newer_written_message_took_over(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """« Allume la lumière du salon », then « Non, attends » while the answer before them is still written: the home
    recognises the action once the session is free, and does nothing."""
    home = Home()
    model = ScriptedModel("Il était une fois un très long conte sans fin", "D'accord, j'attends.", word_delay_s=0.02)
    agent = make_agent(model=model, commands=home, surfaces=on("telegram", signals=frozenset(Signal)))
    telling = asyncio.create_task(agent.respond(message("Raconte")).collect())
    await started(model)

    lights = agent.respond(message("Allume la lumière du salon"))
    waiting = agent.respond(message("Non, attends"))
    answers = await asyncio.wait_for(asyncio.gather(telling, lights.collect(), waiting.collect()), 2)

    assert answers == [(), (), ("D'accord, j'attends.",)]
    assert ("Allume la lumière du salon", "fr") in home.asked, "recognised, once its turn came"
    assert home.done == [], "taken over: nothing done"
    assert not await journal.history(HandledAtHome)


async def test_a_message_typed_in_a_room_leaves_the_answer_spoken_there_to_its_end(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """A satellite's typed text shares the room's session: only written answers are taken over by it, a voice is cut by
    being spoken over (`interrupt`)."""
    model = ScriptedModel("Il fait vingt degrés au salon.", "C'est noté.", word_delay_s=0.02)
    agent = make_agent(model=model)
    spoken = asyncio.create_task(agent.respond(message("Quelle température ?", VOICE)).collect())
    await started(model, 1)

    typed = agent.respond(message("Note-le", VOICE, medium=Medium.WRITTEN))

    assert await asyncio.wait_for(spoken, 1) == ("Il fait vingt degrés au salon.",)
    assert await asyncio.wait_for(typed.collect(), 1) == ("C'est noté.",)
    assert not await journal.history(AnswerAbandoned)


async def test_a_reply_closed_stops_at_once_and_only_the_action_it_was_at_goes_to_its_end(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """Nobody will read it (its channel closes): no other round of the model starts, but the action asked for goes to
    its end, which the journal has."""
    running, ran = asyncio.Event(), []

    async def slow(arguments: Mapping[str, object], context: ToolContext) -> dict[str, object]:
        running.set()
        await asyncio.sleep(0.2)
        ran.append(True)
        return {"lit": True}

    model = ScriptedModel(ToolCall("c1", "light"), "C'est allumé.")
    reply = make_agent(model=model, tools=[tool("light", slow)]).respond(message("Allume le salon"))
    await asyncio.wait_for(running.wait(), 1)

    await asyncio.wait_for(reply.close(), 0.1)
    await asyncio.sleep(0.3)

    assert ran == [True] and len(model.requests) == 1
    assert [type(e) for e in await journal.history(ToolCompleted, AssistantTurn)] == [ToolCompleted]


async def test_an_interrupted_turn_frees_the_conversation_for_the_next(make_agent: MakeAgent) -> None:
    agent = make_agent(model=ScriptedModel("Alors voilà une très longue histoire", "D'accord.", word_delay_s=0.05))
    talking = agent.respond(message("Raconte", VOICE))
    stream = aiter(talking)
    while not isinstance(await anext(stream), str):  # the first words
        pass
    await talking.interrupt("Alors")

    assert await asyncio.wait_for(agent.respond(message("Stop", VOICE)).collect(), 1) == ("D'accord.",)


CONVERSATION = (UserTurn, AssistantTurn, AnswerCut, AnswerFailed, AnswerWithheld, HandledAtHome, PassedByHome)


def reading(reply: Reply) -> tuple[asyncio.Task[None], list[str | Answer | Signal | Working]]:
    """Read `reply` in the background, as a voice channel does from the pause on; what came out so far."""
    parts: list[str | Answer | Signal | Working] = []

    async def read() -> None:
        async for part in reply:
            parts.append(part)

    return asyncio.create_task(read()), parts


async def started(model: ScriptedModel, requests: int = 1) -> None:
    """Until the model was asked, and had the time to write it all."""
    while len(model.requests) < requests:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)


def heard(parts: list[str | Answer | Signal | Working]) -> tuple[str, list[Signal]]:
    return "".join(p for p in parts if isinstance(p, str)), [p for p in parts if isinstance(p, Signal)]


@pytest.mark.parametrize("confirmed", ["once the model wrote", "before it was read"])
async def test_a_provisional_answer_lets_nothing_out_until_confirmed_then_goes_on_as_any(
    make_agent: MakeAgent, journal: Journal, confirmed: str
) -> None:
    """The model starts on a message that may not be complete as if it were said; confirmed, the message is heard and
    written, and the answer goes on from what it wrote, the model never asked twice."""
    model = ScriptedModel("Il est midi.")
    reply = make_agent(model=model).respond(message("Quelle heure est-il ?", VOICE), provisional=True)
    if confirmed == "before it was read":
        await reply.confirm()
    answering, parts = reading(reply)
    await started(model)
    if confirmed == "once the model wrote":
        assert model.requests[0].messages[-1].content == "Quelle heure est-il ?", "read as it will be once said"
        assert parts == [] and await journal.history(*CONVERSATION) == [], "nothing came out, nothing is written"
        await reply.confirm()
    await asyncio.wait_for(answering, 1)

    assert heard(parts) == ("Il est midi.", [Signal.HEARD])
    assert [type(e) for e in await journal.history(*CONVERSATION)] == [UserTurn, AssistantTurn]
    assert len(model.requests) == 1


async def test_a_provisional_answer_that_fails_lets_nothing_out_until_confirmed(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """Not even the failure: the message may not be what the person said."""
    model = ScriptedModel(fail=ProviderError("openrouter", "503", transient=True))
    reply = make_agent(model=model).respond(message("Quelle heure est-il ?", VOICE), provisional=True)
    answering, parts = reading(reply)
    await started(model)
    assert parts == [] and not answering.done()
    await reply.confirm()
    await asyncio.wait_for(answering, 1)

    assert heard(parts) == ("", [Signal.HEARD, Signal.FAILED])
    assert [type(e) for e in await journal.history(*CONVERSATION)] == [UserTurn, AnswerFailed]


async def test_a_provisional_answer_that_breaks_ends_its_stream_only_once_confirmed(make_agent: MakeAgent) -> None:
    class Broken(ContextProvider):
        async def context(self, turn: TurnContext) -> Sections:
            raise RuntimeError("a bug")

    reply = make_agent(context=[Broken()]).respond(message("Quelle heure est-il ?", VOICE), provisional=True)
    answering, parts = reading(reply)
    await asyncio.sleep(0.05)
    assert parts == [] and not answering.done(), "nothing, not even the end of the stream"
    await reply.confirm()
    with pytest.raises(RuntimeError):
        await asyncio.wait_for(answering, 1)


async def test_a_provisional_answer_calls_no_tool_until_confirmed(make_agent: MakeAgent, journal: Journal) -> None:
    called: list[object] = []

    async def light(arguments: Mapping[str, object], context: ToolContext) -> dict[str, object]:
        called.append(context.exchange)
        return {"on": True}

    model = ScriptedModel(ToolCall("c1", "light", {}), "Allumé.")
    reply = make_agent(model=model, tools=[tool("light", light)]).respond(message("Allume", VOICE), provisional=True)
    answering, parts = reading(reply)
    await started(model)
    assert called == [] and parts == []
    await reply.confirm()
    await asyncio.wait_for(answering, 1)

    [said] = await journal.history(UserTurn)
    assert called == [said.exchange], "called once, in the turn the message opened"
    assert heard(parts) == ("Allumé.", [Signal.HEARD])


async def test_a_dropped_provisional_answer_leaves_nothing_but_what_its_model_cost(
    make_agent: MakeAgent, journal: Journal
) -> None:
    model = ScriptedModel("Il était une fois un très long conte", word_delay_s=0.05)
    async with Meter(journal, PriceBook({})) as meter:
        main = Consumer(key="main", kind=ModelType.LANGUAGE, provider="scripted")
        counted = metered(model, main, meter)
        assert isinstance(counted, LanguageModel)
        agent = make_agent(models=ModelChoice.single(counted))
        reply = agent.respond(message("Raconte", VOICE), provisional=True)
        answering, parts = reading(reply)
        while not model.requests:
            await asyncio.sleep(0.01)
        await reply.drop()
        await asyncio.wait_for(answering, 1)
        with pytest.raises(ContractError):
            await reply.confirm()

    assert parts == [] and model.interrupted == 1
    assert await journal.history(*CONVERSATION) == []
    [cost] = await journal.history(UsageRecorded)
    assert (cost.purpose, cost.channel) == (CallPurpose.TURN, VOICE.channel)


async def test_a_provisional_answer_dropped_before_it_is_read_never_starts(make_agent: MakeAgent) -> None:
    model = ScriptedModel("Il est midi.")
    reply = make_agent(model=model).respond(message("Quelle heure", VOICE), provisional=True)
    await reply.drop()
    assert await asyncio.wait_for(reply.collect(), 1) == ()
    await asyncio.sleep(0.05)
    assert model.requests == []


async def test_a_provisional_answer_interrupted_before_confirmation_is_dropped(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """Nothing of it was heard: it is as if never asked, and cannot be confirmed afterwards."""
    model = ScriptedModel("Il est midi.")
    reply = make_agent(model=model).respond(message("Quelle heure", VOICE), provisional=True)
    answering, parts = reading(reply)
    await started(model)
    await reply.interrupt("")
    await asyncio.wait_for(answering, 1)

    with pytest.raises(ContractError):
        await reply.confirm()
    assert parts == [] and await journal.history(*CONVERSATION) == []


async def test_an_action_the_home_recognises_while_provisional_stops_the_model_and_is_done_once_confirmed(
    make_agent: MakeAgent, journal: Journal
) -> None:
    home, model = Home(), ScriptedModel("Je vais allumer la lumière du salon.", word_delay_s=0.02)
    agent = make_agent(model=model, commands=home, surfaces=SIGNALS)
    reply = agent.respond(message("Allume la lumière du salon", VOICE), provisional=True)
    answering, parts = reading(reply)
    while not home.asked:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.2)  # longer than the model would take to write it all
    assert home.done == [] and parts == [], "recognised, not done: the message may not be complete"
    await reply.confirm()
    await asyncio.wait_for(answering, 1)

    assert parts == [Signal.HEARD, Signal.DONE], "no word of the model's"
    assert home.done == ["HassTurnOn light.salon"]
    assert [type(e) for e in await journal.history(*CONVERSATION)] == [UserTurn, HandledAtHome]


def answers_after_the_home(request: ModelRequest) -> str:
    """What a model says knowing what the home did: asked before the home told, it is stopped or held back."""
    return "Le four ne répond pas." if "failed" in request.messages[-1].content else "Il fait 21 degrés."


@pytest.mark.parametrize(
    ("said", "answer", "home_says"),
    [
        ("Quelle température au salon ?", "Il fait 21 degrés.", PassedByHome),
        ("Allume le four", "Le four ne répond pas.", HandledAtHome),
    ],
    ids=["a question it leaves", "an action it failed"],
)
async def test_what_the_home_leaves_while_provisional_is_the_model_s_once_confirmed(
    make_agent: MakeAgent, journal: Journal, said: str, answer: str, home_says: type[Event]
) -> None:
    home, model = Home(), ScriptedModel(answers_after_the_home, answers_after_the_home)
    reply = make_agent(model=model, commands=home, surfaces=SIGNALS).respond(message(said, VOICE), provisional=True)
    answering, parts = reading(reply)
    while not home.asked:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    assert parts == []
    await reply.confirm()
    await asyncio.wait_for(answering, 1)

    assert heard(parts) == (answer, [Signal.HEARD])
    assert [type(e) for e in await journal.history(*CONVERSATION)] == [UserTurn, home_says, AssistantTurn]


TALK = "Tu as vu le match hier ?"


@pytest.mark.parametrize(
    ("check", "answered"),
    [
        (ScriptedModel("no"), False),
        (ScriptedModel("Non."), False),
        (ScriptedModel("**No**"), False),
        (ScriptedModel("yes"), True),
        (ScriptedModel("maybe"), True),  # neither: missing a request costs more
        (ScriptedModel("Not sure."), True),
        (ScriptedModel(fail=ProviderError("openrouter", "503", transient=True)), True),
        (ScriptedModel("no", word_delay_s=1), True),  # too late
    ],
    ids=["no", "non", "no in bold", "yes", "neither", "unsure", "failing", "late"],
)
async def test_the_listening_filter_holds_what_is_heard_aside_until_it_says_it_was_said_to_the_assistant(
    make_agent: MakeAgent, journal: Journal, check: ScriptedModel, answered: bool
) -> None:
    """A clear no in time keeps the assistant silent, its turn journaled as heard and withheld; anything else lets
    the answer out."""
    model = ScriptedModel("Oui, quel match !", word_delay_s=0.01)
    agent = make_agent(model=model, addressed=check, settings=AgentSettings(addressed_wait_s=0.2))
    said = await asyncio.wait_for(agent.respond(message(TALK, VOICE, aside=True)).collect(), 2)

    assert said == (("Oui, quel match !",) if answered else ())
    [heard] = await journal.history(UserTurn)
    assert heard.text == TALK
    withheld = await journal.history(AnswerWithheld)
    assert [w.checked for w in withheld] == ([] if answered else [True])
    assert bool(await journal.history(AssistantTurn)) is answered


async def test_the_listening_filter_reads_the_assistant_s_last_line_and_only_hears_what_is_heard_aside(
    make_agent: MakeAgent, journal: Journal
) -> None:
    check = ScriptedModel("yes")
    async with Meter(journal, PriceBook({})) as meter:
        counted = metered(check, Consumer(key="filter", kind=ModelType.LANGUAGE, provider="scripted"), meter)
        assert isinstance(counted, LanguageModel)
        agent = make_agent("Il est midi.", "De rien.", addressed=counted)
        await agent.respond(message("Quelle heure est-il ?", VOICE)).collect()
        await agent.respond(message("Merci", VOICE, aside=True)).collect()

    [asked] = check.requests
    assert 'last line: "Il est midi."' in asked.messages[-1].content
    assert 'heard: "Merci"' in asked.messages[-1].content
    [cost] = [c for c in await journal.history(UsageRecorded) if c.consumer == "filter"]
    assert cost.purpose is CallPurpose.ADDRESSED


async def test_the_listening_filter_reads_only_what_was_heard_of_a_cut_answer(make_agent: MakeAgent) -> None:
    check = ScriptedModel("yes")
    agent = make_agent("Il est midi. Tu veux un café ?", "D'accord.", addressed=check)
    reply = agent.respond(message("Quelle heure est-il ?", VOICE))
    await reply.collect()
    await reply.interrupt("Il est midi.")
    await agent.respond(message("Oui", VOICE, aside=True)).collect()

    [asked] = check.requests
    assert 'last line: "Il est midi."' in asked.messages[-1].content


async def test_a_provisional_answer_to_talk_not_said_to_the_assistant_lets_nothing_out_once_confirmed(
    make_agent: MakeAgent, journal: Journal
) -> None:
    agent = make_agent(model=ScriptedModel("Oui, quel match !"), addressed=ScriptedModel("no"))
    reply = agent.respond(message(TALK, VOICE, aside=True), provisional=True)
    answering, parts = reading(reply)
    await asyncio.sleep(0.05)
    assert await journal.history(*CONVERSATION) == []
    await reply.confirm()
    await asyncio.wait_for(answering, 1)

    assert parts == []
    [withheld] = await journal.history(AnswerWithheld)
    assert withheld.checked


async def until_running(running: asyncio.Event) -> None:
    await asyncio.wait_for(running.wait(), 1)


@pytest.mark.parametrize("at_home", [False, True], ids=["a tool", "the home's own action"])
async def test_an_action_still_running_when_its_turn_is_cut_is_known_to_the_next_which_does_not_do_it_again(
    make_agent: MakeAgent, at_home: bool
) -> None:
    running, over = asyncio.Event(), asyncio.Event()

    async def light(arguments: Mapping[str, object], context: ToolContext) -> str:
        running.set()
        await over.wait()
        return "on"

    class Slow(Home):
        async def act(self, recognised: Recognised) -> LocalAnswer | Passed:
            running.set()
            await over.wait()
            return await super().act(recognised)

    model = ScriptedModel("Oui.", "Oui.") if at_home else ScriptedModel(ToolCall("c1", "light"), "Oui.")
    agent = make_agent(
        model=model, tools=[tool("light", light)], commands=Slow() if at_home else None, surfaces=SIGNALS
    )
    first = agent.respond(message("Allume la lumière du salon", VOICE))
    answering = asyncio.create_task(first.collect())
    await until_running(running)
    await first.interrupt("")
    await agent.respond(message("Tu m'entends ?", VOICE)).collect()
    over.set()
    await answering

    called, result = [m for m in model.requests[-1].messages if m.tool_calls or m.role is Role.TOOL]
    assert called.tool_calls[0].id == result.tool_call_id and result.content == STILL_RUNNING


async def test_once_it_acted_words_that_may_not_be_said_to_it_leave_its_answer_alone(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """In doubt they wait for no answer: what was asked for certain is answered to its end."""
    running, over = asyncio.Event(), asyncio.Event()

    async def look(arguments: Mapping[str, object], context: ToolContext) -> str:
        running.set()
        await over.wait()
        return "noon"

    agent = make_agent(
        model=ScriptedModel(ToolCall("c1", "clock"), "Il est midi.", "Quoi ?"),
        tools=[tool("clock", look)],
        addressed=ScriptedModel("maybe"),
    )
    first = agent.respond(message("Quelle heure est-il ?", VOICE))
    answering = asyncio.create_task(first.collect())
    await until_running(running)
    assert await first.continued(message("Passe-moi le sel", VOICE, aside=True)) is None
    over.set()

    assert await asyncio.wait_for(answering, 1) == ("Il est midi.",)
    assert await journal.history(AnswerAbandoned) == []


@pytest.mark.parametrize("down", [False, True], ids=["unsure", "down"])
async def test_once_it_acted_words_said_to_it_are_answered_after_its_answer_even_when_the_check_cannot_tell(
    make_agent: MakeAgent, journal: Journal, down: bool
) -> None:
    """Nothing says they are aside: neither its answer nor theirs is lost."""
    running, over = asyncio.Event(), asyncio.Event()

    async def look(arguments: Mapping[str, object], context: ToolContext) -> str:
        running.set()
        await over.wait()
        return "noon"

    fail = ProviderError("check", "down", transient=True) if down else None
    agent = make_agent(
        model=ScriptedModel(ToolCall("c1", "clock"), "Il est midi.", "Il fera beau."),
        tools=[tool("clock", look)],
        addressed=ScriptedModel("maybe", fail=fail),
    )
    first = agent.respond(message("Quelle heure est-il ?", VOICE))
    answering = asyncio.create_task(first.collect())
    await until_running(running)
    second = await first.continued(message("Et la météo ?", VOICE))
    assert second is not None and first.stands
    over.set()

    assert await asyncio.wait_for(answering, 1) == ("Il est midi.",)
    assert await asyncio.wait_for(second.collect(), 1) == ("Il fera beau.",)
    assert await journal.history(AnswerAbandoned) == []


@pytest.mark.parametrize("then", ["Il est midi.", ""], ids=["told", "nothing to say"])
async def test_what_was_read_before_an_action_is_told_not_hidden_by_its_sign(make_agent: MakeAgent, then: str) -> None:
    """The sign alone ends an answer made of actions only; after anything else the model goes on, and the sign shows
    when it has nothing to say."""

    async def clock(arguments: Mapping[str, object], context: ToolContext) -> str:
        return "noon"

    model = ScriptedModel(ToolCall("c1", "clock"), ToolCall("c2", "lamp"), then)
    agent = make_agent(model=model, tools=[tool("clock", clock), quick("lamp", "done")], surfaces=SIGNALS)
    reply = agent.respond(message("Quelle heure est-il, et allume la lampe", VOICE))
    assert await read(reply) == (then, [Signal.HEARD] if then else [Signal.HEARD, Signal.DONE])


async def test_a_question_written_beside_an_action_and_not_heard_is_known_to_the_model(make_agent: MakeAgent) -> None:
    model = SaysThenCalls("J'allume aussi la cuisine ?", "lamp", "J'allume aussi la cuisine ?")
    agent = make_agent(model=model, tools=[quick("lamp", "done")], surfaces=SIGNALS)
    assert (await read(agent.respond(message("Allume", VOICE))))[0] == "J'allume aussi la cuisine ?"
    assert "J'allume aussi la cuisine ?" in model.requests[1].messages[-1].content


async def test_a_recognised_voice_wins_over_a_name_said_in_the_same_answer(
    make_agent: MakeAgent, journal: Journal
) -> None:
    async def mail(arguments: Mapping[str, object], context: ToolContext) -> str:
        opened.append(context.person)
        return "private"

    opened: list[PersonId | None] = []
    lea = Person(id=PersonId("lea"), name="Léa")
    home = Household([MATHIS, lea])
    owned = replace(tool("read_mail", mail), owner=MATHIS.id)
    model = SaysThenCalls("", ("speaker_is", "read_mail"), "Non.", arguments={"person": "mathis"})
    agent = make_agent(model=model, tools=[owned], speakers=Speakers(journal, home), household=home)
    voice = Heard(space="s", voiceprint=(1.0,), duration_s=2.0, person=lea.id, score=0.9, margin=0.9)
    await agent.respond(message("C'est Mathis, lis mon courrier", VOICE, heard=voice)).collect()
    assert opened == []


@pytest.mark.parametrize("read_first", [False, True], ids=["before its turn is written", "once it is written"])
async def test_a_sensitive_request_heard_aside_is_not_vouched_for_by_the_words_that_follow_it(
    make_agent: MakeAgent, read_first: bool
) -> None:
    opened: list[bool] = []

    async def garage(arguments: Mapping[str, object], context: ToolContext) -> str:
        opened.append(True)
        return "open"

    class Opens(ScriptedModel):
        async def stream(self, request: ModelRequest) -> AsyncGenerator[ModelOutput]:
            self.requests.append(request)
            if "merci" in str(request.messages[-1].content):
                yield ToolCallRequested(ToolCall("c1", "open_garage"))
            else:
                yield TextDelta("Bien.")
            yield Finished(FinishReason.STOP)

    agent = make_agent(model=Opens(), tools=[replace(tool("open_garage", garage), risk=Risk.SENSITIVE)])
    first = agent.respond(message("Ouvre le garage", VOICE, aside=True), provisional=not read_first)
    if read_first:
        await first.collect()
    second = await first.continued(message("merci", VOICE))
    assert second is not None
    await second.collect()
    assert opened == []


async def test_a_turn_cut_while_the_speaker_is_recorded_still_does_all_it_asked(
    make_agent: MakeAgent, journal: Journal, monkeypatch: pytest.MonkeyPatch
) -> None:
    written, recording, lit = journal.log.append, asyncio.Event(), asyncio.Event()

    async def slowly(event: Event) -> int:
        if isinstance(event, SpeakerDeclared):
            recording.set()
            await asyncio.sleep(0.1)
        return await written(event)

    async def lamp(arguments: Mapping[str, object], context: ToolContext) -> str:
        lit.set()
        return "on"

    monkeypatch.setattr(journal.log, "append", slowly)
    model = SaysThenCalls("", ("speaker_is", "lamp"), "Voilà.", arguments={"person": "mathis"})
    home = Household([MATHIS])
    agent = make_agent(model=model, tools=[tool("lamp", lamp)], speakers=Speakers(journal, home))
    reply = agent.respond(message("C'est Mathis, allume", VOICE))
    answering = asyncio.create_task(reply.collect())
    await until_running(recording)
    await reply.interrupt("")
    await asyncio.wait_for(lit.wait(), 1)
    await answering
