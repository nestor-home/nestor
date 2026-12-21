"""What rings on a person's devices: a message Nestor writes on their thread on the web, an answer or one it brings by
itself, delivered by the courier as the runtime does. Nothing for what went to their `reach` (it rang there), nothing
for their own messages, nothing for an answer they stopped from the thread. Of a private message, only its subject.
A device its push service forgets is forgotten; one whose push service does not answer leaves the others notified."""

import asyncio
from datetime import UTC, datetime

import pytest

from nestor.core import PersonId
from nestor.core.i18n import Locale
from nestor.modules.accounts import Account, AccountDisabled, Role
from nestor.modules.channels import Address, ChatChannel, InboundMessage, Medium, Sender, surfaces
from nestor.modules.cognition.tools import Toolbox
from nestor.modules.conversation import (
    About,
    Agent,
    AnswerAbandoned,
    AssistantTurn,
    Attachments,
    ModelChoice,
    Notification,
    Persona,
    Source,
)
from nestor.modules.household import Account as ChannelAccount
from nestor.modules.household import Household, Person, Reach
from nestor.modules.initiative import Courier, DeliveryPolicy
from nestor.modules.journal import Journal
from nestor.modules.push import PushExpired, PushMessage, PushSent, PushUnsubscribed, WebPush
from nestor.testing.channels import InMemoryChannel
from nestor.testing.cognition import ScriptedModel
from nestor.testing.i18n import EchoLocalizer
from nestor.testing.journal import MemoryBlobStore, MemoryEventLog
from nestor.testing.push import InMemoryPushSubscriptions, RecordingPushService, subscription

TELEGRAM = Address("telegram", "mathis")  # a conversation named like him: only the channel tells it apart
LEA = Person(id=PersonId("lea"), name="Léa")  # no reach: she reads Nestor on the web
MATHIS = Person(
    id=PersonId("mathis"), name="Mathis", accounts=(ChannelAccount.parse("telegram:mathis"),), reach=TELEGRAM
)
ACCOUNTS = {
    p.id: Account(
        id=f"acc-{p.id}", login=str(p.id), role=Role.MEMBER, person=p.id, created_at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    for p in (LEA, MATHIS)
}
PHONE, LAPTOP = "https://push.example/send/phone", "https://push.example/send/laptop"


class Home:
    """Nestor as the runtime assembles it, small: the web and Telegram, the courier, the notifications."""

    def __init__(self, *replies: str, word_delay_s: float = 0.0) -> None:
        self.journal = Journal(MemoryEventLog())
        self.web, telegram = ChatChannel("web"), InMemoryChannel("telegram")
        household = Household([LEA, MATHIS])
        self.agent = Agent(
            attachments=Attachments(MemoryBlobStore()),
            surfaces=surfaces([self.web, telegram]),
            models=ModelChoice.single(ScriptedModel(*replies, word_delay_s=word_delay_s)),
            persona=Persona(name="Richie", character="Tu es Richie."),
            journal=self.journal,
            household=household,
            toolbox=Toolbox(self.journal),
        )
        reach = Reach(thread=self.web.thread, signed_up=lambda person: person in ACCOUNTS)
        self.courier = Courier(self.journal, self.agent, [self.web, telegram], policy=DeliveryPolicy(), reach=reach)
        self.devices, self.push_service = InMemoryPushSubscriptions(), RecordingPushService()
        self.push = WebPush(
            self.journal,
            self.devices,
            self.push_service,
            web=self.web,
            account_of=ACCOUNTS.get,
            localizer=EchoLocalizer(),
            locale=Locale("fr-FR"),
            title="Richie",
        )

    async def __aenter__(self) -> "Home":
        self.serving = asyncio.create_task(self.web.serve(self.agent))
        await asyncio.sleep(0)  # serving
        await self.courier.__aenter__()
        await self.push.__aenter__()
        for endpoint in (PHONE, LAPTOP):
            await self.devices.add(subscription("acc-lea", endpoint))
        await self.devices.add(subscription("acc-mathis", "https://push.example/send/mathis"))
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.push.close()
        await self.courier.close()
        await self.web.close()
        await self.serving

    async def tell(self, person: Person, text: str, *, private: str | None = None) -> None:
        await self.courier.deliver(
            person, Notification(text, About(Source.ALERT, "a1"), private=private), unprompted=True
        )

    async def rung(self, count: int) -> list[PushSent]:
        """The notifications journaled, once there are `count` of them."""
        async with asyncio.timeout(5):
            while len(found := await self.journal.history(PushSent)) < count:
                await asyncio.sleep(0.01)
        return found

    def shown(self) -> list[tuple[str, PushMessage]]:
        return self.push_service.sent


async def test_a_message_brought_on_the_thread_rings_every_device_with_its_words() -> None:
    async with Home("Ton colis est arrivé, il est chez la voisine.") as home:
        await home.tell(LEA, "Le colis de Léa est arrivé.")
        [sent] = await home.rung(1)
    [answer] = await home.journal.history(AssistantTurn)
    assert answer.address == Address("web", "lea"), "written on her thread: she has no reach"
    message = PushMessage(
        title="Richie",
        body="Ton colis est arrivé, il est chez la voisine.",
        url="/chat",
        tag=answer.id,
    )
    assert home.shown() == [("phone", message), ("laptop", message)]
    assert (sent.person, sent.answer, sent.reached, sent.failed) == ("lea", answer.id, ("phone", "laptop"), ())


async def test_a_long_message_shows_shortened_and_a_private_one_only_its_subject() -> None:
    long = "Voici le résumé de ta semaine : " + "beaucoup de choses " * 40
    async with Home(long, "La banque t'écrit : ton relevé de décembre montre un débit de 1 240 € chez Darty.") as home:
        await home.tell(LEA, "Résume sa semaine.")
        await home.tell(LEA, "Mail de la banque : débit de 1 240 € chez Darty.", private="Relevé de décembre")
        await home.rung(2)
    shortened, private = (m.body for i, m in home.shown() if i == "phone")
    assert len(shortened) <= 240 and shortened.startswith("Voici le résumé") and shortened.endswith("…")
    assert private == "Relevé de décembre", "a locked phone shows the mail's subject, nothing of what it says"


async def test_nothing_rings_for_a_message_written_to_reach() -> None:
    async with Home("Ton colis est arrivé.") as home:
        await home.tell(MATHIS, "Le colis de Mathis est arrivé.")  # written on Telegram, which rang
        [answer] = await home.journal.history(AssistantTurn)
        await asyncio.sleep(0.05)
    assert answer.address == TELEGRAM
    assert home.shown() == [] and await home.journal.history(PushSent) == []


async def test_nothing_rings_for_their_own_words_nor_an_answer_they_stopped() -> None:
    """Stopped from the thread: whoever stopped it is looking at it."""
    async with Home("Je regarde ça tout de suite pour toi, un instant.", word_delay_s=0.05) as home:
        live = home.web.say(
            InboundMessage(address=Address("web", "lea"), sender=Sender("lea", person=LEA.id), text="Merci")
        )
        await asyncio.sleep(0.1)  # a few words written
        await live.stop()
        await asyncio.sleep(0.05)
    assert await home.journal.history(AssistantTurn) == []
    assert len(await home.journal.history(AnswerAbandoned)) == 1
    assert home.shown() == [] and await home.journal.history(PushSent) == []


async def test_an_answer_to_what_they_wrote_rings_and_their_words_do_not() -> None:
    async with Home("Le salon est allumé.") as home:
        live = home.web.say(
            InboundMessage(
                address=Address("web", "lea"),
                sender=Sender("lea", person=LEA.id),
                text="Allume le salon",
                medium=Medium.WRITTEN,
            )
        )
        await home.rung(1)
        assert live.over
    assert [m.body for _, m in home.shown()] == ["Le salon est allumé."] * 2


@pytest.mark.parametrize("status", [404, 410])
async def test_a_device_its_push_service_forgot_is_forgotten_and_the_others_still_ring(status: int) -> None:
    async with Home("Premier.", "Second.") as home:
        home.push_service.answers[PHONE] = status
        await home.tell(LEA, "Un.")
        [first] = await home.rung(1)
        await home.tell(LEA, "Deux.")
        await home.rung(2)
    assert first.reached == ("laptop",) and first.failed == ()
    [expired] = await home.journal.history(PushExpired)
    assert (expired.account_id, expired.subscription_id) == ("acc-lea", "phone")
    assert [i for i, _ in home.shown()] == ["laptop", "laptop"], "never sent to the phone again"


async def test_a_push_service_that_does_not_answer_keeps_its_device_and_never_stops_the_next() -> None:
    async with Home("Premier.", "Second.") as home:
        home.push_service.answers[PHONE] = 503
        await home.tell(LEA, "Un.")
        [first] = await home.rung(1)
        home.push_service.answers.clear()
        await home.tell(LEA, "Deux.")
        second = (await home.rung(2))[1]
    assert (first.reached, first.failed) == (("laptop",), ("phone",))
    assert second.reached == ("phone", "laptop"), "the push service answers again: the phone still rings"
    assert await home.journal.history(PushExpired) == []


async def test_a_disabled_account_loses_its_devices_and_nothing_rings_there_once_enabled_again() -> None:
    """A lost phone is why an account is disabled: enabled again, it rings only on the devices turned on since."""
    async with Home("Ton colis est arrivé.") as home:
        await home.journal.publish(AccountDisabled(source="test", account_id="acc-lea"))
        async with asyncio.timeout(5):
            while len(await home.journal.history(PushUnsubscribed)) < 2:
                await asyncio.sleep(0.01)
        assert await home.devices.of("acc-lea") == []
        assert len(await home.devices.of("acc-mathis")) == 1, "only hers"
