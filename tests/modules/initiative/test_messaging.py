"""Messages passed on: to whom, where, once even across restarts, questions answered back, and who may
have the agent write to whom."""

import asyncio

import pytest

from nestor.core import PersonId
from nestor.modules.channels import Address, ChatChannel, Exchange, InboundMessage, Medium, Sender
from nestor.modules.cognition.model import ToolCall
from nestor.modules.cognition.tools import Toolbox, ToolContext, ToolFailed
from nestor.modules.conversation import (
    SILENT,
    Agent,
    AssistantTurn,
    Attachments,
    Layer,
    ModelChoice,
    Persona,
    TurnContext,
)
from nestor.modules.household import Account, Household, Person, Reach
from nestor.modules.identity import Speaker
from nestor.modules.initiative import (
    Courier,
    Delivered,
    DeliveryPolicy,
    DeliveryWithheld,
    MessageBook,
    MessageDelivered,
    MessageRequested,
    MessageTools,
    MessageUndelivered,
    Messenger,
)
from nestor.modules.journal import Journal
from nestor.testing.channels import InMemoryChannel
from nestor.testing.cognition import ScriptedModel
from nestor.testing.cognition.model import Reply
from nestor.testing.home import StaticPresence
from nestor.testing.journal import MemoryBlobStore, MemoryEventLog

# a Telegram bot named as the household calls it: a channel is asked for by its name or its kind
MATHIS_CHAT, MATHILDE_CHAT = Address("Bot", "42"), Address("Bot", "7")
MATHIS = Person(id=PersonId("mathis"), name="Mathis", accounts=(Account.parse("Bot:42"),), reach=MATHIS_CHAT)
MATHILDE = Person(id=PersonId("mathilde"), name="Mathilde", accounts=(Account.parse("Bot:7"),), reach=MATHILDE_CHAT)
LUCIE = Person(id=PersonId("lucie"), name="Lucie", may_message=("mathis",))
JULES = Person(id=PersonId("jules"), name="Jules", may_message=())  # may have the agent write to no one else
ODILE = Person(id=PersonId("odile"), name="Odile")  # no account anywhere: unreachable, unless she signs up to the admin


class Satellite(InMemoryChannel):
    media = frozenset({Medium.SPOKEN})
    room = "salon"


class Home:
    def __init__(self, *replies: Reply, presence: StaticPresence | None = None) -> None:
        self.journal = Journal(MemoryEventLog())
        self.household = Household([MATHIS, MATHILDE, LUCIE, ODILE, JULES])
        self.model = ScriptedModel(*replies)
        self.signed_up: set[PersonId] = set()  # who has an account to read the web
        self.build(presence or StaticPresence().set("mathilde", home=False).set("mathis", home=False))

    def build(self, presence: StaticPresence) -> None:
        self.book = MessageBook(self.journal)
        self.web = ChatChannel("web")
        reach = Reach(thread=self.web.thread, signed_up=self.signed_up.__contains__)
        kinds = {"Bot": "telegram", "voice": "satellites", "web": "web"}
        self.tools = MessageTools(self.book, self.household, channels=kinds, reach=reach)
        self.agent = Agent(
            attachments=Attachments(MemoryBlobStore()),
            models=ModelChoice.single(self.model),
            persona=Persona(name="Richie", character="Tu es Richie."),
            journal=self.journal,
            household=self.household,
            toolbox=Toolbox(self.journal, providers=[self.tools]),
            context=[self.tools],
        )
        self.voice, self.telegram = Satellite("voice"), InMemoryChannel("Bot")
        self.courier = Courier(
            self.journal,
            self.agent,
            [self.voice, self.telegram, self.web],
            policy=DeliveryPolicy(main_room="salon"),
            reach=reach,
            presence=presence,
        )
        self.messenger = Messenger(self.book, self.household, self.courier)

    async def __aenter__(self) -> "Home":
        for part in (self.courier, self.book, self.messenger):
            await part.__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> None:
        for part in (self.messenger, self.book, self.courier):
            await part.__aexit__(None, None, None)

    async def say(self, person: Person, text: str) -> tuple[str, ...]:
        address = person.reach or Address("voice", "salon")
        message = InboundMessage(address=address, sender=Sender(address.session.split(":")[-1]), text=text)
        return await self.agent.respond(message).collect()

    async def settled(self, count: int) -> None:
        """Wait until `count` messages were delivered or given up on."""
        for _ in range(200):
            if len(await self.journal.history(MessageDelivered, MessageUndelivered)) >= count:
                return
            await asyncio.sleep(0.01)
        raise AssertionError("the messages were not delivered")

    async def send(
        self, by: Person | None, at: Address = MATHIS_CHAT, live: bool = False, /, **arguments: object
    ) -> object:
        return await self.run("message_person", by, at, live, **arguments)

    async def run(
        self, name: str, by: Person | None, at: Address = MATHIS_CHAT, live: bool = False, /, **arguments: object
    ) -> object:
        """`live`: in a turn of the conversation at `at`, theirs on their account."""
        tool = next(t for t in self.tools.tools() if t.name == name)
        exchange = Exchange(conversation_id="c", turn_id="t") if live else None
        speaker = Speaker.account(by.id) if by else Speaker.unknown()
        return await tool.run(arguments, ToolContext(address=at, speaker=speaker, exchange=exchange))


async def test_a_message_passed_on_is_only_told_and_what_comes_back_goes_to_whoever_asked() -> None:
    """Passing Mathis's decision on to Mathilde, Nestor acted on her task in her name and asked her to confirm what she
    never asked for. Delivering a message only tells it; what she says back goes to Mathis, without ids to match."""
    home = Home(
        ToolCall("c1", "message_person", {"person": "mathilde", "text": "Tu veux manger quoi ce soir ?"}),
        "Je lui demande.",
        "Mathis demande ce que tu veux manger ce soir, je lui transmets ta réponse.",  # composed for Mathilde
        ToolCall("c2", "message_person", {"person": "mathis", "text": "Des pâtes !"}),
        "Je lui dis.",
        "Mathilde répond : des pâtes !",  # composed for Mathis
    )
    async with home:
        assert await home.say(MATHIS, "Demande à Mathilde ce qu'elle veut manger ce soir") == ("Je lui demande.",)
        await home.settled(1)
        assert await home.say(MATHILDE, "Des pâtes !") == ("Je lui dis.",)
        await home.settled(2)

    assert home.telegram.sent == [
        (MATHILDE_CHAT, "Mathis demande ce que tu veux manger ce soir, je lui transmets ta réponse."),
        (MATHIS_CHAT, "Mathilde répond : des pâtes !"),
    ]
    delivering = home.model.requests[2]
    assert (
        "Mathis asked you to pass this on to Mathilde: Tu veux manger quoi ce soir ?" in delivering.messages[-1].content
    )
    assert "What Mathilde says back about it, you pass on to Mathis" in delivering.messages[-1].content
    assert delivering.tools == (), "only told: whoever decided acts in their own conversation"
    assert home.model.requests[3].tools, "her own message: she may have things done"


async def test_a_message_asked_for_before_a_restart_is_delivered_once_after_it() -> None:
    home = Home(*["Ton colis est là."] * 3)
    await home.book.__aenter__()
    await home.send(MATHIS, person="mathilde", text="Ton colis est arrivé.")
    await home.book.__aexit__(None, None, None)  # stopped before the messenger could deliver it

    home.build(StaticPresence().set("mathilde", home=False))
    async with home:
        await home.settled(1)
    assert [a for a, _ in home.telegram.sent] == [MATHILDE_CHAT]
    home.build(StaticPresence().set("mathilde", home=False))
    async with home:
        await asyncio.sleep(0.05)
    assert home.telegram.sent == [], "the second start finds nothing left to deliver"
    assert len(await home.journal.history(MessageDelivered)) == 1


async def test_a_channel_asked_for_is_where_it_is_written_whoever_is_home() -> None:
    home = Home("Les nouvelles du jour : …", presence=StaticPresence().set("mathis", home=True))
    async with home:
        salon = Address("voice", "salon")  # "send me the news on Telegram", said in the living room
        await home.send(MATHIS, salon, person="mathis", text="Les nouvelles du jour.", channel="telegram")
        await home.settled(1)
    assert [a for a, _ in home.telegram.sent] == [MATHIS_CHAT] and home.voice.sent == []


async def test_what_someone_asks_sent_to_their_phone_is_written_there_at_once() -> None:
    """Said aloud, "send me that on my phone" is written on their channel, wherever presence says they are; it needs to
    know who asks, and they are told where they read."""
    home = Home("La recette des crêpes : …", presence=StaticPresence().set("mathis", home=True))
    async with home:
        salon = Address("voice", "salon")
        with pytest.raises(ToolFailed, match="do not know whose"):
            await home.run("send_to", None, salon, channel="telegram", text="La recette des crêpes.")
        await home.run("send_to", MATHIS, salon, channel="telegram", text="La recette des crêpes.")
        await home.settled(1)
        turn = TurnContext(person=MATHIS, speaker=Speaker.account(MATHIS.id), address=salon, said=None)
        told = await home.tools.context(turn)
    assert [a for a, _ in home.telegram.sent] == [MATHIS_CHAT] and home.voice.sent == []
    assert told == {Layer.TURN: "Mathis reads you in writing on: Bot (telegram)."}


async def test_someone_nobody_recognised_has_a_message_passed_on_signed_by_the_room() -> None:
    home = Home("Quelqu'un au salon te fait dire que le dîner est prêt.")
    async with home:
        await home.send(None, Address("voice", "salon"), person="mathilde", text="Le dîner est prêt.")
        await home.settled(1)
    assert home.telegram.sent == [(MATHILDE_CHAT, "Quelqu'un au salon te fait dire que le dîner est prêt.")]
    composed = home.model.requests[0].messages[-1].content
    assert "Someone at home, in salon, asked you to pass this on to Mathilde: Le dîner est prêt." in composed
    assert "Mathis" not in composed, "nobody is named who did not ask"


async def test_a_message_to_pass_on_is_never_withheld() -> None:
    """The model may not decide that a message someone asked for has nothing to tell: answering with the silence
    marker leaves it undelivered, and whoever asked is told."""
    home = Home(f"{SILENT} rien à dire", "Je n'ai pas pu prévenir Mathilde.")
    async with home:
        await home.send(MATHIS, person="mathilde", text="Rappelle-moi.")
        await home.settled(1)
    assert await home.journal.history(DeliveryWithheld) == []
    assert len(await home.journal.history(MessageUndelivered)) == 1
    assert home.telegram.sent == [(MATHIS_CHAT, "Je n'ai pas pu prévenir Mathilde.")]


async def test_a_message_that_cannot_get_through_is_told_to_whoever_asked() -> None:
    home = Home("Je n'ai pas pu joindre Odile.")
    async with home:
        await home.send(MATHIS, person="odile", text="Pense au gâteau.")
        await home.settled(1)
    assert len(await home.journal.history(MessageUndelivered)) == 1
    assert home.telegram.sent == [(MATHIS_CHAT, "Je n'ai pas pu joindre Odile.")]
    assert "could not reach Odile" in home.model.requests[0].messages[-1].content


@pytest.mark.parametrize(
    ("person", "arguments", "error"),
    [
        (LUCIE, {"person": "mathilde", "text": "Coucou"}, "Lucie may not have you write to Mathilde"),
        (JULES, {"person": "mathis", "text": "Coucou"}, "Jules may not have you write to Mathis"),
        (MATHIS, {"person": "Gaston", "text": "Coucou"}, "no one called Gaston"),
        (MATHIS, {"person": "odile", "text": "Coucou", "channel": "telegram"}, "Odile reads you on no channel"),
        (
            MATHIS,
            {"person": "mathilde", "text": "Coucou", "channel": "signal"},
            r"does not read you on signal; their channels: Bot \(telegram\)",
        ),
    ],
)
async def test_a_message_that_may_not_be_sent_is_refused_and_nothing_is_asked(
    person: Person | None, arguments: dict[str, object], error: str
) -> None:
    home = Home("Lucie est rentrée.")
    async with home:
        with pytest.raises(ToolFailed, match=error):
            await home.send(person, **arguments)
        assert await home.send(LUCIE, person="Mathis", text="Je suis rentrée.") is not None, "a name works too"
        await home.settled(1)
    assert [m.to for m in await home.journal.history(MessageRequested)] == ["mathis"]


async def test_anyone_may_have_a_message_written_to_themselves_whoever_else_they_may_write_to() -> None:
    home = Home()
    async with home:
        assert await home.send(JULES, person="jules", text="Pense au pain.") is not None
    assert [m.to for m in await home.journal.history(MessageRequested)] == ["jules"]


async def test_a_message_to_whom_the_answer_already_reaches_is_not_sent_twice() -> None:
    """Passing on a task's question to Mathis in his own conversation, Nestor also messaged him: he got it twice. In a
    group, or on another channel, it still goes to him alone."""
    home = Home("C'est noté.", "C'est noté.", "C'est noté.")
    async with home:
        here = await home.send(MATHIS, MATHIS_CHAT, False, person="mathis", text="Quel modèle ?")  # Nestor's own turn
        web = Address("web", "mathis")
        elsewhere = await home.send(MATHIS, web, True, person="mathis", text="Le lien", channel="telegram")
        group = await home.send(MATHIS, Address("Bot", "-100"), True, person="mathis", text="Le code wifi")
        to_her = await home.send(MATHIS, MATHIS_CHAT, True, person="mathilde", text="Dîner à 20 h.")
        await home.settled(3)
    assert here == {"status": "not sent: this answer already reaches Mathis here, write it in your answer"}
    assert elsewhere is not None and group is not None and to_her is not None
    assert [m.to for m in await home.journal.history(MessageRequested)] == ["mathis", "mathis", "mathilde"]


async def test_someone_with_no_other_written_channel_is_written_to_on_the_web_once_they_have_an_account() -> None:
    """The web is the written channel of whoever has an account: messages reach Odile there, and she can ask for
    something sent there. Before she has one, a message for her finds nowhere and is never tried again."""
    home = Home("Je n'ai pas pu joindre Odile.", "Le gâteau est prêt, Odile.", "La recette du gâteau : …")
    async with home:
        await home.send(MATHIS, person="odile", text="Le gâteau est prêt.")
        await home.settled(1)
        home.signed_up.add(ODILE.id)  # invited to the admin
        await home.send(MATHIS, person="odile", text="Le gâteau est prêt.")
        await home.settled(2)
        thread = Address("web", ODILE.id)
        turn = TurnContext(person=ODILE, speaker=Speaker.account(ODILE.id), address=thread, said=None)
        told = await home.tools.context(turn)
        await home.run("send_to", ODILE, Address("voice", "salon"), channel="web", text="La recette du gâteau.")
        await home.settled(3)
    home.build(StaticPresence())
    async with home:  # a restart
        await asyncio.sleep(0.05)

    assert told == {Layer.TURN: "Odile reads you in writing on: web."}
    written = [t.text for t in await home.journal.history(AssistantTurn, session=thread.session)]
    assert written == ["Le gâteau est prêt, Odile.", "La recette du gâteau : …"]
    assert [d.address for d in await home.journal.history(Delivered)] == [MATHIS_CHAT, thread, thread]
    assert len(await home.journal.history(MessageUndelivered)) == 1 and len(home.model.requests) == 3
