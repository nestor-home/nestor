"""The courier: presence-aware delivery, its logged reason, and the written follow-up of what is unprompted."""

import asyncio
from collections.abc import Callable
from datetime import timedelta

import pytest

from nestor.core import PersonId, ProviderError, utc_now
from nestor.core.i18n import Message
from nestor.modules.channels import Address, Attachment, AttachmentKind, InboundMessage, Medium, Sender, surfaces
from nestor.modules.cognition.tools import Toolbox
from nestor.modules.conversation import (
    SILENT,
    About,
    Agent,
    AssistantTurn,
    Attachments,
    ModelChoice,
    Notification,
    NotificationTurn,
    Persona,
    Source,
    UserTurn,
)
from nestor.modules.home import Granularity
from nestor.modules.household import Account, Household, Person
from nestor.modules.initiative import (
    Courier,
    Delivered,
    DeliveryConsidered,
    DeliveryFailed,
    DeliveryPolicy,
    DeliveryWithheld,
    DoNotDisturbBook,
    Sent,
)
from nestor.modules.initiative.delivery.courier import FILES_NOTICE
from nestor.modules.journal import FileRef, Journal
from nestor.testing.channels import OGG, InMemoryChannel, ScriptedSpeech
from nestor.testing.cognition import ScriptedModel
from nestor.testing.home import StaticPresence
from nestor.testing.household import NOWHERE
from nestor.testing.journal import MemoryBlobStore, MemoryEventLog

TELEGRAM = Address("telegram", "42")
SALON = Address("voice", "salon")
PARCEL = About(Source.ALERT, "colis")
PRICE = About(Source.ALERT, "prix")
MATHIS = Person(id=PersonId("mathis"), name="Mathis", accounts=(Account.parse("telegram:42"),), reach=TELEGRAM)


class Satellite(InMemoryChannel):
    media = frozenset({Medium.SPOKEN})
    room = "salon"


class Messaging(InMemoryChannel):
    sends = frozenset(AttachmentKind)
    refuses = False  # nothing written gets through

    async def send(
        self, to: Address, text: str, medium: Medium, attachments: tuple[Attachment, ...], *, listen: bool = False
    ) -> None:
        if self.refuses:
            raise ProviderError(self.channel_id, "unreachable", transient=True)
        await super().send(to, text, medium, attachments, listen=listen)


def courier(
    presence: StaticPresence,
    *,
    follow_up_after_s: float = 0.02,
    model: ScriptedModel | None = None,
    blobs: MemoryBlobStore | None = None,
    speech: ScriptedSpeech | None = None,
    journal: Journal | None = None,
    silenced: Callable[[str], bool] = lambda _room: False,
) -> tuple[Courier, Journal, Satellite, InMemoryChannel]:
    journal = journal or Journal(MemoryEventLog())
    voice, telegram = Satellite("voice"), Messaging("telegram")
    agent = Agent(
        attachments=Attachments(blobs or MemoryBlobStore(), speech=speech),
        surfaces=surfaces([voice, telegram]),
        models=ModelChoice.single(model or ScriptedModel(*["Ton colis est arrivé."] * 4)),
        persona=Persona(name="Richie", character="Tu es Richie."),
        journal=journal,
        household=Household([MATHIS]),
        toolbox=Toolbox(journal),
    )
    return (
        Courier(
            journal,
            agent,
            [voice, telegram],
            policy=DeliveryPolicy(main_room="salon"),
            reach=NOWHERE,
            presence=presence,
            silenced=silenced,
            follow_up_after_s=follow_up_after_s,
        ),
        journal,
        voice,
        telegram,
    )


async def followed(sender: Courier) -> None:
    """Wait until every follow-up has run (sent, or given up on a reaction), whatever the machine's load."""
    for _ in range(500):
        if not sender.scheduled():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the follow-ups did not run")


async def test_an_unanswered_announcement_is_followed_by_a_message() -> None:
    sender, journal, voice, telegram = courier(StaticPresence().set("mathis", home=True))
    async with sender:
        assert await sender.deliver(MATHIS, Notification("Le colis est arrivé.", PARCEL), unprompted=True) == Sent(
            SALON, said=True
        )
        await followed(sender)
    assert [a for a, _ in voice.sent] == [SALON]
    assert [a for a, _ in telegram.sent] == [TELEGRAM]
    considered = (await journal.history(DeliveryConsidered))[0]
    assert considered.reason == Message.of("delivery-home-main-satellite", person="Mathis", room="salon")


@pytest.mark.parametrize(
    ("presence", "listens"),
    [
        (StaticPresence(Granularity.PERSON_ROOM).set("mathis", home=True, room="salon"), True),
        (StaticPresence().set("mathis", home=True), False),
    ],
    ids=["in the room", "only home"],
)
async def test_the_room_is_heard_for_the_answer_only_where_presence_places_the_person(
    presence: StaticPresence, listens: bool
) -> None:
    sender, journal, voice, _ = courier(presence, follow_up_after_s=10)
    async with sender:
        await sender.deliver(MATHIS, Notification("Tu as pris ton médicament ?", PARCEL), unprompted=True)
    assert voice.listened == [listens]
    [considered] = await journal.history(DeliveryConsidered)
    assert considered.listen is listens


async def test_a_private_message_is_only_announced_aloud_and_written_at_once() -> None:
    """Others may be in the room: they hear that something came, not what it says; the person there may answer."""
    presence = StaticPresence(Granularity.PERSON_ROOM).set("mathis", home=True, room="salon")
    sender, journal, voice, telegram = courier(presence, follow_up_after_s=10)
    async with sender:
        assert await sender.deliver(
            MATHIS,
            Notification("Mail de la banque.", About(Source.ALERT, "banque"), private="Relevé de décembre"),
            unprompted=True,
        ) == Sent(TELEGRAM, said=True)
        assert sender.scheduled() == (), "already written: no follow-up"
    assert [a for a, _ in voice.sent] == [SALON] and [a for a, _ in telegram.sent] == [TELEGRAM]
    [considered] = await journal.history(DeliveryConsidered)
    assert voice.listened == [considered.listen] == [True], "the journal says how it was said"


async def test_a_result_with_a_file_is_written_with_it_and_the_room_hears_what_it_brings() -> None:
    """A voice cannot carry a document: it would be lost if the result were only said."""
    blobs = MemoryBlobStore()
    devis = await blobs.put(b"%PDF devis", "application/pdf")
    model = ScriptedModel("Voici le devis corrigé.", "Le devis corrigé est arrivé, je te l'ai écrit.")
    sender, _, voice, telegram = courier(StaticPresence().set("mathis", home=True), model=model, blobs=blobs)
    async with sender:
        done = Notification(
            "Le devis est corrigé.", About(Source.TASK, "t1", "completed"), files=(FileRef(devis, "devis.pdf"),)
        )
        assert await sender.deliver(MATHIS, done, unprompted=True) == Sent(TELEGRAM, said=True)
    assert [a for a, _ in voice.sent] == [SALON] and [a for a, _ in telegram.sent] == [TELEGRAM]
    assert [(f.name, f.data) for f in telegram.files[0]] == [("devis.pdf", b"%PDF devis")]
    assert FILES_NOTICE in str(model.requests[1].messages[-1].content), "aloud, it says the files were written"


async def test_a_result_with_a_file_is_said_aloud_when_it_cannot_be_written() -> None:
    """What they asked for reaches them all the same, without what a voice cannot carry."""
    blobs = MemoryBlobStore()
    devis = await blobs.put(b"%PDF devis", "application/pdf")
    model = ScriptedModel("Voici le devis corrigé.", "Le devis corrigé est prêt.")
    sender, _, voice, telegram = courier(StaticPresence().set("mathis", home=True), model=model, blobs=blobs)
    assert isinstance(telegram, Messaging)
    telegram.refuses = True
    async with sender:
        done = Notification(
            "Le devis est corrigé.", About(Source.TASK, "t1", "completed"), files=(FileRef(devis, "devis.pdf"),)
        )
        assert await sender.deliver(MATHIS, done, unprompted=True) == Sent(SALON, said=True)
    assert voice.sent == [(SALON, "Le devis corrigé est prêt.")] and voice.files == [()]
    assert "devis.pdf" not in str(model.requests[-1].messages[0].content), "it is not told the file goes with it"


async def test_a_private_message_that_cannot_be_written_is_never_said_aloud_in_full() -> None:
    """Others may hear: it waits for a place to write, tried again later."""
    sender, journal, voice, telegram = courier(StaticPresence().set("mathis", home=True), follow_up_after_s=10)
    assert isinstance(telegram, Messaging)
    telegram.refuses = True
    async with sender:
        bank = Notification("Mail de la banque.", About(Source.ALERT, "banque"), private="Relevé de décembre")
        assert await sender.deliver(MATHIS, bank, unprompted=True) is None
    assert voice.sent == [] and len(await journal.history(DeliveryFailed)) == 1


async def test_a_private_message_with_nothing_to_tell_is_neither_written_nor_announced() -> None:
    """Its content decides, not the announcement: the room hears nothing either."""
    model = ScriptedModel(f"{SILENT} une publicité", "Mail de la banque.")
    sender, journal, voice, telegram = courier(StaticPresence().set("mathis", home=True), model=model)
    async with sender:
        bank = Notification("Mail de la banque.", About(Source.ALERT, "banque"), private="Relevé de décembre")
        assert await sender.deliver(MATHIS, bank, unprompted=True) == Sent(TELEGRAM, said=False)
    assert voice.sent == telegram.sent == [] and len(model.requests) == 1
    assert [w.reason for w in await journal.history(DeliveryWithheld)] == ["une publicité"]


async def test_an_answer_said_in_the_room_joins_the_announcement_and_cancels_the_follow_up() -> None:
    """The person heard it and answers aloud (waking the device): the answer is a turn of the conversation the
    announcement opened, and nothing is written after."""
    sender, journal, _, telegram = courier(StaticPresence().set("mathis", home=True))
    async with sender:
        await sender.deliver(MATHIS, Notification("Le colis est arrivé.", PARCEL), unprompted=True)
        heard = InboundMessage(address=SALON, sender=None, text="Super, merci", medium=Medium.SPOKEN)
        await sender.agent.respond(heard).collect()
        await followed(sender)
    assert telegram.sent == []
    [announced] = await journal.history(NotificationTurn)
    [answer] = await journal.history(UserTurn)
    assert answer.session == announced.address.session == SALON.session
    assert answer.exchange.conversation_id == announced.exchange.conversation_id


async def test_closing_drops_pending_follow_ups() -> None:
    sender, _, _, telegram = courier(StaticPresence().set("mathis", home=True), follow_up_after_s=10)
    async with sender:
        await sender.deliver(MATHIS, Notification("Le colis est arrivé.", PARCEL), unprompted=True)
    assert telegram.sent == []


async def test_someone_away_gets_a_message_straight_away() -> None:
    sender, _, voice, telegram = courier(StaticPresence(Granularity.HOME).set("mathis", home=False))
    async with sender:
        assert await sender.deliver(MATHIS, Notification("Le colis est arrivé.", PARCEL), unprompted=True) == Sent(
            TELEGRAM, said=True
        )
    assert voice.sent == [] and len(telegram.sent) == 1


async def test_a_pending_follow_up_is_listed_until_it_is_sent() -> None:
    sender, _, _, _ = courier(StaticPresence().set("mathis", home=True), follow_up_after_s=0.05)
    async with sender:
        await sender.deliver(MATHIS, Notification("Le colis est arrivé.", PARCEL), unprompted=True)
        (pending,) = sender.scheduled()
        assert (pending.about, pending.person, pending.spoken, pending.written) == (
            PARCEL,
            "mathis",
            SALON,
            TELEGRAM,
        )
        await followed(sender)


async def test_a_notification_waits_for_the_answer_being_written() -> None:
    """Never in the middle of a turn: the message that comes by itself follows the answer in progress."""
    sender, journal, _, telegram = courier(StaticPresence())
    sender.agent.models = ModelChoice.single(
        ScriptedModel("Je regarde ça tout de suite.", "Ton colis est arrivé.", word_delay_s=0.02)
    )
    asked = InboundMessage(address=TELEGRAM, sender=Sender("42"), text="Tu as vu mes mails ?")
    async with sender:
        reply = asyncio.create_task(sender.agent.respond(asked).collect())
        await asyncio.sleep(0.01)  # the answer is being written
        assert await sender.deliver(MATHIS, Notification("Le colis est arrivé.", PARCEL), unprompted=True) == Sent(
            TELEGRAM, said=True
        )
        await reply

    turns = await journal.history(UserTurn, NotificationTurn, AssistantTurn)
    assert [type(t).__name__ for t in turns] == ["UserTurn", "AssistantTurn", "NotificationTurn", "AssistantTurn"]
    assert [text for _, text in telegram.sent] == ["Ton colis est arrivé."]


async def test_a_check_that_found_nothing_is_withheld_with_its_reason_in_the_journal() -> None:
    """Nothing reaches the person, nothing enters the conversation, and the journal shows that it ran, and why."""
    sender, journal, voice, telegram = courier(StaticPresence(Granularity.HOME).set("mathis", home=False))
    sender.agent.models = ModelChoice.single(ScriptedModel(f"{SILENT} toujours 1 799 €, au-dessus du seuil"))
    async with sender:
        reminder = Notification("An alert rang: check the price of the TV.", PRICE)
        assert await sender.deliver(MATHIS, reminder, unprompted=True) == Sent(TELEGRAM, said=False)

    assert voice.sent == telegram.sent == []
    (withheld,) = await journal.history(DeliveryWithheld)
    assert (withheld.about, withheld.address) == (PRICE, TELEGRAM)
    assert withheld.reason == "toujours 1 799 €, au-dessus du seuil"
    assert await journal.history(Delivered, DeliveryFailed, NotificationTurn, AssistantTurn) == []


async def test_a_notification_that_must_be_told_is_never_dropped_silently() -> None:
    """Saying nothing to a message someone asked to pass on is a failure: the next place is tried, then it is
    journaled."""
    sender, journal, voice, telegram = courier(
        StaticPresence().set("mathis", home=True), model=ScriptedModel(SILENT, "")
    )
    async with sender:
        message = Notification("Léa asks you to call her back.", PARCEL, must_tell=True)
        assert await sender.deliver(MATHIS, message, unprompted=True) is None

    assert voice.sent == telegram.sent == []
    assert await journal.history(DeliveryWithheld) == []
    (failed,) = await journal.history(DeliveryFailed)
    assert (failed.about, failed.tried) == (PARCEL, (SALON, TELEGRAM))


async def test_a_model_down_fails_the_delivery_instead_of_sending_an_excuse() -> None:
    sender, journal, _, telegram = courier(
        StaticPresence(Granularity.HOME).set("mathis", home=False),
        model=ScriptedModel(fail=ProviderError("model", "down", transient=True)),
    )
    async with sender:
        assert await sender.deliver(MATHIS, Notification("Le colis est arrivé.", PARCEL), unprompted=True) is None

    assert telegram.sent == []
    assert [f.about for f in await journal.history(DeliveryFailed)] == [PARCEL]


async def test_a_result_for_someone_speaking_by_voice_message_goes_back_as_one() -> None:
    """They asked by voice message and are still talking that way (driving, say): what comes back while the
    conversation is open is heard too, written as well; asked in writing, it stays written."""
    for kind, voiced in ((AttachmentKind.VOICE, True), (AttachmentKind.FILE, False)):
        model = ScriptedModel("C'est lancé.", "La mise à jour est finie.")
        sender, _, _, telegram = courier(
            StaticPresence().set("mathis", home=False), model=model, speech=ScriptedSpeech()
        )
        asked = Attachment(kind=kind, data=b"lance la mise a jour", media_type="audio/ogg", name="demande")
        async with sender:
            await sender.agent.respond(
                InboundMessage(address=TELEGRAM, sender=Sender("42"), text="", attachments=(asked,))
            ).collect()
            done = Notification("The update is finished.", About(Source.TASK, "t1", "completed"))
            assert await sender.deliver(MATHIS, done, unprompted=False) == Sent(TELEGRAM, said=True)
        assert telegram.sent[-1] == (TELEGRAM, "La mise à jour est finie.")
        recorded = [(f.kind, f.data) for f in telegram.files[-1]]
        assert recorded == ([(AttachmentKind.VOICE, OGG + "La mise à jour est finie.".encode())] if voiced else []), (
            kind
        )


async def test_a_result_asked_in_writing_goes_back_there_while_that_conversation_goes_on() -> None:
    """Asked in the admin's chat while in a room with a satellite: the result is written in that chat, not said in
    the room nor sent to their phone."""
    model = ScriptedModel("C'est lancé.", "La mise à jour est finie.")
    in_salon = StaticPresence().set("mathis", home=True, room="salon")
    sender, journal, voice, telegram = courier(in_salon, model=model)
    web, chat = Messaging("web"), Address("web", "mathis")
    here = Courier(
        journal, sender.agent, [voice, telegram, web], policy=DeliveryPolicy(), reach=NOWHERE, presence=in_salon
    )
    async with here:
        await sender.agent.respond(
            InboundMessage(address=chat, sender=Sender("mathis", person=MATHIS.id), text="Lance la mise à jour")
        ).collect()
        done = Notification("The update is finished.", About(Source.TASK, "t1", "completed"))
        assert await here.deliver(MATHIS, done, origin=chat, unprompted=False) == Sent(chat, said=True)
    assert web.sent == [(chat, "La mise à jour est finie.")] and voice.sent == telegram.sent == []


async def test_under_do_not_disturb_nothing_is_said_there_it_is_written() -> None:
    journal = Journal(MemoryEventLog())
    async with DoNotDisturbBook(journal) as quiet:
        await quiet.begin({"salon"}, utc_now() + timedelta(hours=1))
        sender, _, voice, telegram = courier(
            StaticPresence().set("mathis", home=True), journal=journal, silenced=quiet.silenced
        )
        async with sender:
            assert await sender.deliver(MATHIS, Notification("Le colis est arrivé.", PARCEL), unprompted=True) == Sent(
                TELEGRAM, said=True
            )
    assert voice.sent == [] and [a for a, _ in telegram.sent] == [TELEGRAM]
    [considered] = await journal.history(DeliveryConsidered)
    assert considered.reason == Message.of("delivery-do-not-disturb", person="Mathis", room="salon")


async def test_an_answer_said_where_it_was_asked_is_never_followed_up_in_writing() -> None:
    """A slow tool's result comes back to the spoken conversation it was asked in: nobody answering it is no reason to
    write it again, it answered them where they asked."""
    sender, _, voice, telegram = courier(StaticPresence().set("mathis", home=True))
    async with sender:
        asked = InboundMessage(address=SALON, sender=None, text="Le colis arrive quand ?", medium=Medium.SPOKEN)
        await sender.agent.respond(asked).collect()
        done = Notification("The parcel is in the letterbox.", About(Source.TOOL, "c1", "returned"))
        assert await sender.deliver(MATHIS, done, origin=SALON, unprompted=False) == Sent(SALON, said=True)
        assert sender.scheduled() == ()
        await asyncio.sleep(0.05)  # longer than the follow-up's delay
    assert [a for a, _ in voice.sent] == [SALON] and telegram.sent == []
