"""The central agent: answers, tools, fallbacks, interruptions and history, with doubles only."""

import asyncio
import json
from collections.abc import AsyncGenerator, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from nestor.core import ContractError, Event, PersonId, ProviderError, utc_now
from nestor.modules.channels import Address, InboundMessage, Medium, Sender, Surface
from nestor.modules.cognition.model import (
    Finished,
    FinishReason,
    ModelOutput,
    ModelRequest,
    Role,
    TextDelta,
    ToolCall,
    ToolCallRequested,
    ToolSpec,
)
from nestor.modules.cognition.tools import Tool, ToolCalled, ToolCompleted, ToolContext, ToolFailed, ToolProvider
from nestor.modules.conversation import (
    SILENT,
    About,
    AgentSettings,
    AnswerCut,
    AnswerWithheld,
    AssistantTurn,
    ContextProvider,
    Draft,
    FallbackReason,
    FallbackSpoken,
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
    Sections,
    Silence,
    Situation,
    Source,
    TurnContext,
    UserTurn,
    WhoIsHome,
)
from nestor.modules.conversation.persona import MUST_TELL
from nestor.modules.identity import Heard, Speaker
from nestor.modules.journal import Journal
from nestor.testing.cognition.model import ScriptedModel

from .conftest import MATHIS, TELEGRAM, VOICE, MakeAgent, message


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


async def test_text_before_a_tool_call_is_a_message_of_its_own_handed_over_before_the_tool_runs(
    make_agent: MakeAgent,
) -> None:
    first_read = asyncio.Event()

    async def light(arguments: Mapping[str, object], context: ToolContext) -> str:
        await first_read.wait()  # the tool cannot end before the first message is out
        return "on"

    messages = make_agent(model=Announcing(), tools=[tool("light_on", light)]).respond(message("Allume")).messages()

    assert await asyncio.wait_for(anext(messages), 1) == "Je regarde."
    first_read.set()
    assert [m async for m in messages] == ["C'est allumé."]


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


async def test_voice_speaks_the_messages_as_one_text(make_agent: MakeAgent) -> None:
    reply = make_agent(model=Announcing(), tools=[tool("light_on", light_on)]).respond(message("Allume", VOICE, "mic"))

    assert "".join([chunk async for chunk in reply.speech()]) == "Je regarde. C'est allumé."


async def test_a_cut_across_messages_keeps_what_was_heard_of_each(make_agent: MakeAgent, journal: Journal) -> None:
    reply = make_agent(model=Announcing(), tools=[tool("light_on", light_on)]).respond(message("Allume", VOICE, "mic"))
    await reply.collect()
    await reply.interrupt("Je regarde. C'est")  # word by word, as the synthesis reports them

    [_, second] = await journal.history(AssistantTurn)
    [cut] = await journal.history(AnswerCut)
    assert (cut.answer, cut.heard) == (second.id, "C'est")
    model = ScriptedModel("Pardon.")
    await make_agent(model=model, tools=[tool("light_on", light_on)]).respond(message("Hein ?", VOICE, "mic")).collect()
    assert [m.content for m in model.requests[0].messages[1:] if m.role is Role.ASSISTANT] == ["Je regarde.", "C'est"]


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


async def test_an_unavailable_model_is_excused_aloud_and_logged(make_agent: MakeAgent, journal: Journal) -> None:
    agent = make_agent(model=ScriptedModel(fail=ProviderError("openrouter", "503", transient=True)))

    answer = await agent.respond(message("Salut", VOICE, "mic")).collect()

    assert answer == ("Désolé, j'ai un trou de connexion. Tu peux répéter ?",)
    assert [e.reason for e in await journal.history(FallbackSpoken)] == [FallbackReason.MODEL_UNAVAILABLE]


async def test_a_model_failing_midway_keeps_what_was_said_and_excuses_the_cut(
    make_agent: MakeAgent, journal: Journal
) -> None:
    class Dropping(ScriptedModel):
        async def stream(self, request: ModelRequest) -> AsyncGenerator[ModelOutput]:
            yield TextDelta("Alors, la météo")
            raise ProviderError("openrouter", "connection reset", transient=True)

    (answer,) = await make_agent(model=Dropping()).respond(message("Météo ?")).collect()

    assert answer == "Alors, la météo Désolé, j'ai un trou de connexion. Tu peux répéter ?"
    assert (await journal.history(AssistantTurn))[0].text == answer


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


async def test_a_slow_model_gets_a_filler_on_voice_only(make_agent: MakeAgent, journal: Journal) -> None:
    settings = AgentSettings(slow_after_s=0.02)
    spoken = (
        await make_agent(model=ScriptedModel("Voilà.", word_delay_s=0.05), settings=settings)
        .respond(message("Question", VOICE, "mic"))
        .collect()
    )
    written = (
        await make_agent(model=ScriptedModel("Voilà.", word_delay_s=0.05), settings=settings)
        .respond(message("Question"))
        .collect()
    )
    typed_on_voice = (
        await make_agent(model=ScriptedModel("Voilà.", word_delay_s=0.05), settings=settings)
        .respond(message("Question", VOICE, "mic", Medium.WRITTEN))
        .collect()
    )

    assert spoken == ("Hmm, je rame un peu, laisse-moi une seconde. Voilà.",)
    assert written == typed_on_voice == ("Voilà.",)
    assert [e.reason for e in await journal.history(FallbackSpoken)] == [FallbackReason.MODEL_SLOW]


async def test_a_composed_message_said_aloud_gets_no_filler(make_agent: MakeAgent, journal: Journal) -> None:
    """A draft is sent once written: "give me a second" would go out with it, to someone who asked nothing."""
    slow = make_agent(model=ScriptedModel("Voilà.", word_delay_s=0.05), settings=AgentSettings(slow_after_s=0.02))
    parcel = Notification("The parcel arrived.", About(Source.ALERT, "a1"))

    assert await slow.compose(VOICE, MATHIS, parcel, Medium.SPOKEN) == Draft("Voilà.")
    assert await journal.history(FallbackSpoken) == []


async def test_an_interruption_keeps_only_what_was_heard(make_agent: MakeAgent, journal: Journal) -> None:
    model = ScriptedModel("Il était une fois un très long conte sans fin", word_delay_s=0.01)
    reply = make_agent(model=model).respond(message("Raconte", VOICE, "mic"))

    chunks = []
    async for chunk in reply:
        chunks.append(chunk)
        if len(chunks) == 3:
            await reply.interrupt("Il était une")

    assert (await journal.history(AssistantTurn))[0].text == "Il était une"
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
    while not await journal.history(UserTurn):
        await asyncio.sleep(0.01)
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading
    await asyncio.sleep(0.5)  # longer than the rest of the answer would take

    assert model.interrupted == 1, "the model's stream is closed"
    assert await journal.history(AssistantTurn) == [] and await journal.history(FallbackSpoken) == []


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
    assert last.role is Role.USER and last.content.endswith("Task finished: 3 issues found.")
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
    assert await journal.history(FallbackSpoken) == []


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
    may, must = (request.messages[0].content for request in model.requests)
    assert MUST_TELL not in may and MUST_TELL in must, "only the turn that must be answered is told so"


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
        assert "the language the person speaks or writes to you, French unless" in prompt
    assert (
        "Where you are: speaking aloud through Reachy in the room salon. Anyone at home may use it: it tells the "
        "place, never who speaks. It can speak aloud, hear the room." in spoken
    )
    assert "Where you are: writing through web." in written and "Anyone at home may use it" not in written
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
    now = [utc_now()]  # the journal dates its events itself
    model = ScriptedModel(*["Oui."] * 4)
    agent = make_agent(model=model, clock=lambda: now[0])
    await agent.respond(message("Ajoute du pain à la liste")).collect()
    now[0] += timedelta(minutes=3, seconds=30)
    await agent.respond(message("Salut", VOICE)).collect()
    now[0] += timedelta(hours=5)  # the written one is over, the spoken one too
    await agent.respond(message("Encore moi", VOICE)).collect()

    first, while_open, later = (r.messages[0].content for r in model.requests[:3])
    assert "other conversations" not in first
    assert "Your other conversations still open" in while_open
    assert "- telegram: with Mathis, 3 min ago" in while_open, "its surface, with whom, how long ago"
    assert "other conversations" not in later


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
    """While a voice is recognised, the modules start on the same words the turn will look things up with."""
    anticipated: list[str] = []
    looked_up: list[str | None] = []

    class Lookup(ContextProvider):
        async def anticipate(self, said: str) -> None:
            anticipated.append(said)

        async def context(self, turn: TurnContext) -> Sections:
            looked_up.append(turn.said)
            return {}

    agent = make_agent("Des pâtes.", "Sans gluten, alors.", context=[Lookup()])
    await agent.respond(message("Je cuisine quoi pour Mathilde ?", VOICE)).collect()
    agent.anticipate(follow_up := message("Et elle mange du gluten ?", VOICE))
    while not anticipated:
        await asyncio.sleep(0.01)
    await agent.respond(follow_up).collect()
    assert anticipated == looked_up[-1:] == ["Je cuisine quoi pour Mathilde ? Et elle mange du gluten ?"]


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


async def test_an_answer_that_only_starts_like_the_silence_marker_is_said_whole(
    make_agent: MakeAgent, journal: Journal
) -> None:
    joke = message("Raconte une blague", VOICE, aside=True)
    said = await make_agent("[laughs] Bonne question.").respond(joke).collect()
    assert said == ("[laughs] Bonne question.",)
    assert await journal.history(AnswerWithheld) == []


async def test_only_what_is_heard_after_an_answer_may_be_kept_silent(make_agent: MakeAgent) -> None:
    """Written to it, or the first words after the device woke: said to it, it answers."""
    for said in (message("Note du pain"), message("Quelle heure est-il ?", VOICE)):
        model = ScriptedModel("D'accord.")
        await make_agent(model=model).respond(said).collect()
        assert "not said to you" not in model.requests[0].messages[0].content


async def test_talk_that_may_not_be_said_to_it_gets_no_filler(make_agent: MakeAgent, journal: Journal) -> None:
    slow = make_agent(
        model=ScriptedModel("[SILENT] they talk", word_delay_s=0.05), settings=AgentSettings(slow_after_s=0.02)
    )
    assert await slow.respond(message("Tu as vu le match ?", VOICE, aside=True)).collect() == ()
    assert await journal.history(FallbackSpoken) == []


async def test_words_said_before_the_answer_was_heard_go_on_in_the_same_turn(
    make_agent: MakeAgent, journal: Journal
) -> None:
    """A sentence said in two goes: the first answer, never heard, leaves nothing, and the model reads both parts."""
    model = ScriptedModel("Une première réponse écrite mais pas jouée.", "J'allume le salon.", word_delay_s=0.01)
    agent = make_agent(model=model)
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


async def test_an_answer_that_acted_does_not_take_more_words(make_agent: MakeAgent) -> None:
    async def light(arguments: Mapping[str, object], context: ToolContext) -> dict[str, object]:
        return {"on": True}

    agent = make_agent(ToolCall("c1", "light", {}), "Allumé.", tools=[tool("light", light)])
    first = agent.respond(message("Allume", VOICE))
    await first.collect()
    assert await first.continued(message("le salon", VOICE)) is None


class Home(LocalCommands):
    """Understands the light of the living room, the temperature and the oven (which it cannot light); serves what is
    said aloud."""

    def __init__(self, *, speech: bool = True) -> None:
        self.asked: list[str] = []
        self._speech = speech

    def serves(self, address: Address, medium: Medium) -> bool:
        return medium is Medium.SPOKEN

    async def handle(self, text: str) -> LocalAnswer | Passed:
        self.asked.append(text)
        if "lumière du salon" in text:
            return LocalAnswer(
                Handled.ACTED, "Lumière du salon allumée" if self._speech else "", "HassTurnOn light.salon"
            )
        if "four" in text:
            return LocalAnswer(Handled.FAILED, "Le four n'a pas répondu" if self._speech else "", "HassTurnOn oven")
        if "température" in text:
            return LocalAnswer(Handled.ANSWERED, "Il fait 21 degrés")
        return Passed.NOT_UNDERSTOOD


def nodding(text: str, *, aside: bool = False) -> InboundMessage:
    """Said to a satellite that shows a quick action done with a sign."""
    return replace(message(text, VOICE, aside=aside), acknowledges=True)


async def test_a_quick_action_done_by_the_home_is_acknowledged_without_a_word_and_the_model_knows_it(
    make_agent: MakeAgent, journal: Journal
) -> None:
    home, model = Home(speech=False), ScriptedModel("Il est midi.")
    agent = make_agent(model=model, commands=home)
    reply = agent.respond(nodding("Allume la lumière du salon"))

    assert await reply.collect() == () and reply.acknowledged
    assert not model.requests, "the model was not needed"
    [handled] = await journal.history(HandledAtHome)
    assert (handled.outcome, handled.done, handled.told) == (Handled.ACTED, "HassTurnOn light.salon", False)
    assert await agent.respond(nodding("Et quelle heure est-il ?")).collect() == ("Il est midi.",)
    note = model.requests[0].messages[2]
    assert note.role is Role.USER, "a note from the home, not words of the assistant"
    assert "without a word: HassTurnOn light.salon" in note.content


@pytest.mark.parametrize(
    ("speech", "said"), [(True, "Lumière du salon allumée"), (False, "C'est fait.")], ids=["its words", "none"]
)
async def test_where_no_sign_can_show_it_a_quick_action_done_is_said(
    make_agent: MakeAgent, journal: Journal, speech: bool, said: str
) -> None:
    reply = make_agent(commands=Home(speech=speech)).respond(message("Allume la lumière du salon", VOICE))
    assert await reply.collect() == (said,) and not reply.acknowledged
    [handled] = await journal.history(HandledAtHome)
    assert handled.told


@pytest.mark.parametrize(
    ("speech", "said"),
    [(True, "Le four n'a pas répondu"), (False, "Je n'ai pas pu le faire.")],
    ids=["its words", "none"],
)
async def test_what_the_home_failed_to_do_is_said_and_never_done_again(
    make_agent: MakeAgent, speech: bool, said: str
) -> None:
    """It may have done part of it: the words that go on with the sentence never make the model do it again."""
    agent = make_agent("Je l'allume.", commands=Home(speech=speech))
    first = agent.respond(nodding("Allume le four"))
    assert await first.collect() == (said,) and not first.acknowledged
    assert await first.continued(nodding("à 180 degrés")) is None


async def test_what_the_home_answers_is_said_and_what_it_leaves_goes_to_the_model(
    make_agent: MakeAgent, journal: Journal
) -> None:
    home = Home()
    model = ScriptedModel("Je ne sais pas.", "Je ne sais pas.", "Une blague.")
    agent = make_agent(model=model, commands=home, settings=AgentSettings(history_events=2))
    answered = agent.respond(nodding("Quelle température au salon ?"))
    assert await answered.collect() == ("Il fait 21 degrés",) and not answered.acknowledged
    assert await agent.respond(nodding("Raconte une blague")).collect() == ("Je ne sais pas.",)
    assert await agent.respond(message("Allume la lumière du salon")).collect() == ("Je ne sais pas.",), "typed"
    assert await agent.respond(nodding("Une autre")).collect() == ("Une blague.",)
    assert [h.outcome for h in await journal.history(HandledAtHome)] == [Handled.ANSWERED]
    passed = await journal.history(PassedByHome)
    assert [p.reason for p in passed] == [Passed.NOT_UNDERSTOOD, Passed.NOT_UNDERSTOOD]
    assert home.asked == ["Quelle température au salon ?", "Raconte une blague", "Une autre"]
    read = [m.content for m in model.requests[-1].messages[1:]]
    assert read == ["Je ne sais pas.", "Une autre"], "what the home passed takes no room in what the model reads"


async def test_what_may_not_be_said_to_the_assistant_never_reaches_the_home(make_agent: MakeAgent) -> None:
    home = Home()
    said = (
        await make_agent("[SILENT] they talk", commands=home)
        .respond(nodding("Allume la lumière du salon", aside=True))
        .collect()
    )
    assert said == () and home.asked == []


async def test_words_said_in_two_goes_reach_the_home_together(make_agent: MakeAgent) -> None:
    home = Home()
    agent = make_agent("Une réponse jamais jouée.", commands=home)
    first = agent.respond(nodding("Allume la lumière"))
    await first.collect()
    reply = await first.continued(nodding("du salon"))
    assert reply is not None and await reply.collect() == () and reply.acknowledged
    assert home.asked == ["Allume la lumière", "Allume la lumière du salon"]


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
    assert household == "The household: Mathis.\n\nBooks lent: Tintin."
    assert "Now:" in first and "Who is speaking: Mathis." in first and "Tasks for Mathis: none." in first
    assert "you do not know who" in second and "Tasks for nobody: none." in second


async def test_a_cut_is_shared_by_length_whatever_the_synthesis_made_of_the_words(
    make_agent: MakeAgent, journal: Journal
) -> None:
    class Laughing(Announcing):
        async def stream(self, request: ModelRequest) -> AsyncGenerator[ModelOutput]:
            async for output in super().stream(request):
                yield TextDelta("[laughs softly] Je regarde") if output == TextDelta("Je regarde") else output

    reply = make_agent(model=Laughing(), tools=[tool("light_on", light_on)]).respond(message("Allume", VOICE, "mic"))
    await reply.collect()
    await reply.interrupt("[laughs soft ly] Je regarde. C'est")  # the tag cut in three

    [_, second] = await journal.history(AssistantTurn)
    [cut] = await journal.history(AnswerCut)
    assert (cut.answer, cut.heard) == (second.id, "C'est")


async def test_two_messages_sent_together_are_answered_one_after_the_other(make_agent: MakeAgent) -> None:
    """One turn at a time per conversation: the second message is answered knowing the first answer."""
    model = ScriptedModel("Il fait vingt degrés.", "Oui, au salon.", word_delay_s=0.01)
    agent = make_agent(model=model)

    first, second = await asyncio.gather(
        agent.respond(message("Quelle température ?")).collect(), agent.respond(message("Au salon ?")).collect()
    )

    assert (first, second) == (("Il fait vingt degrés.",), ("Oui, au salon.",))
    assert [m.content for m in model.requests[1].messages[1:]] == [
        "Quelle température ?",
        "Il fait vingt degrés.",
        "Au salon ?",
    ]


async def test_an_interrupted_turn_frees_the_conversation_for_the_next(make_agent: MakeAgent) -> None:
    agent = make_agent(model=ScriptedModel("Alors voilà une très longue histoire", "D'accord.", word_delay_s=0.05))
    talking = agent.respond(message("Raconte", VOICE))
    stream = aiter(talking)
    await anext(stream)
    await talking.interrupt("Alors")

    assert await asyncio.wait_for(agent.respond(message("Stop", VOICE)).collect(), 1) == ("D'accord.",)
