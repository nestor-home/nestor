"""Sensitive actions and someone's own data, whoever asks: done at once when asked on a satellite, unless restricted,
which is refused there; asked in the conversation on one's account and confirmed by a later answer only; in writing
for an alert; someone's own data serves them only, and what a voice nobody recognised asked for is written to them
rather than said in the room."""

import asyncio
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nestor.core import PersonId
from nestor.modules.channels import Address, ChatChannel, Exchange, InboundMessage, Medium, Sender
from nestor.modules.cognition.model import ModelRequest, ToolCall, ToolSpec
from nestor.modules.cognition.tools import Risk, SensitiveWhen, Tool, Toolbox, ToolContext
from nestor.modules.conversation import SILENT, Agent, Attachments, ModelChoice, Persona, Source
from nestor.modules.household import Account, Household, Person, Reach
from nestor.modules.identity import Identified, Speaker
from nestor.modules.initiative import (
    Courier,
    DeliveryFailed,
    DeliveryWithheld,
    MessageBook,
    MessageRequested,
)
from nestor.modules.initiative.confirmations import ConfirmationAnswered, ConfirmationRequested, Confirmations
from nestor.modules.journal import Journal
from nestor.testing.channels import InMemoryChannel
from nestor.testing.cognition import ScriptedModel
from nestor.testing.cognition.model import Reply
from nestor.testing.journal import MemoryBlobStore, MemoryEventLog

CHAT = Address("telegram", "42")
WEB = Address("web", "mathis")  # another written conversation of his
SALON = Address("voice", "salon")  # the satellite's: shared
MATHIS = Person(id=PersonId("mathis"), name="Mathis", accounts=(Account.parse("telegram:42"),), reach=CHAT)
MAMIE = Person(id=PersonId("mamie"), name="Mamie")  # no written channel, unless she signs up to the admin


class Satellite(InMemoryChannel):
    media = frozenset({Medium.SPOKEN})
    room = "salon"


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 4, 18, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


class Home:
    def __init__(self, *replies: Reply, journal: Journal | None = None) -> None:
        """`journal`: another home's, to start again on what it wrote (a restart)."""
        self.journal = journal or Journal(MemoryEventLog())
        self.household = Household([MATHIS, MAMIE])
        self.opened: list[Mapping[str, object]] = []
        self.clock = Clock()
        self.signed_up: set[PersonId] = set()  # who has an account to read the web

        async def garage(arguments: Mapping[str, object], context: ToolContext) -> str:
            self.opened.append({**arguments, "by": context.person, "at": str(context.address)})
            return "ouvert"

        async def mail(arguments: Mapping[str, object], context: ToolContext) -> str:
            return "Facture EDF : 82 €"

        async def send(arguments: Mapping[str, object], context: ToolContext) -> str:
            self.opened.append({**arguments, "by": context.person, "at": str(context.address)})
            return "envoyé"

        garage_rule = SensitiveWhen("turn_on", {"device_class": ("garage",)})
        alarm_rule = SensitiveWhen("turn_on", {"domain": ("alarm_control_panel",)})

        def device(arguments: Mapping[str, object]) -> Risk:
            if alarm_rule.matches(arguments):
                return Risk.RESTRICTED
            return Risk.SENSITIVE if garage_rule.matches(arguments) else Risk.WRITE

        self.book = MessageBook(self.journal)
        self.confirmations = Confirmations(self.journal, self.household, self.book, clock=self.clock)
        self.toolbox = Toolbox(
            self.journal,
            [
                Tool(spec=ToolSpec("turn_on", "Turn a device on.", {"type": "object"}), run=garage, assess=device),
                Tool(
                    spec=ToolSpec("read_mail", "Read the latest mail.", {"type": "object"}), run=mail, owner=MATHIS.id
                ),
                Tool(
                    spec=ToolSpec("send_mail", "Send a mail.", {"type": "object"}),
                    run=send,
                    risk=Risk.SENSITIVE,
                    owner=MATHIS.id,
                ),
            ],
            [self.confirmations],
            in_writing=self.confirmations,
        )
        self.model = ScriptedModel(*replies)
        self.agent = Agent(
            attachments=Attachments(MemoryBlobStore()),
            models=ModelChoice.single(self.model),
            persona=Persona(name="Richie", character="Tu es Richie."),
            journal=self.journal,
            household=self.household,
            toolbox=self.toolbox,
            context=[self.confirmations],
        )
        self.voice, self.telegram, self.web = Satellite("voice"), InMemoryChannel("telegram"), InMemoryChannel("web")
        reach = Reach(thread=ChatChannel("web").thread, signed_up=self.signed_up.__contains__)
        self.courier = Courier(self.journal, self.agent, [self.voice, self.telegram, self.web], reach=reach)

        async def confirmed(call: ToolCall, context: ToolContext) -> str:
            return (await self.toolbox.call(call, context, confirmed=True)).output

        self.confirmations.attach(self.courier, confirmed)

    async def __aenter__(self) -> "Home":
        for part in (self.courier, self.book, self.confirmations):
            await part.__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> None:
        for part in (self.confirmations, self.book, self.courier):
            await part.__aexit__(None, None, None)

    async def call(
        self,
        name: str,
        arguments: Mapping[str, object],
        speaker: Speaker,
        at: Address = SALON,
        live: bool = True,
        turn: str = "t",
        aside: bool = False,
    ) -> Any:
        """`live`: asked in a conversation someone takes part in (in its `turn`), not an alert; at `SALON`, on the
        satellite there; `aside`: only overheard there."""
        exchange = Exchange(conversation_id="c", turn_id=turn) if live else None
        context = ToolContext(
            address=at, speaker=speaker, exchange=exchange, asked=live, shared=at == SALON, aside=aside
        )
        output = (await self.toolbox.call(ToolCall("c", name, dict(arguments)), context)).output
        return json.loads(output) if output.startswith("{") else output

    async def written(self, count: int) -> list[str]:
        for _ in range(200):
            if len(self.telegram.sent) >= count:
                return [text for _, text in self.telegram.sent]
            await asyncio.sleep(0.01)
        raise AssertionError(f"expected {count} written messages, got {self.telegram.sent}")


GARAGE = {"name": "Porte", "device_class": "garage"}
ALARM = {"name": "Alarme", "domain": "alarm_control_panel"}  # restricted
VOICE_OF_MATHIS = Speaker(MATHIS.id, Identified.VOICE, 0.9)
ALERT: dict[str, Any] = {"speaker": Speaker.account(MATHIS.id), "at": WEB, "live": False}  # one for him, drafted


@pytest.mark.parametrize(
    ("tool", "arguments", "speaker", "at", "live", "outcome"),
    [
        ("turn_on", GARAGE, Speaker.unknown(), SALON, True, "ouvert"),
        ("turn_on", GARAGE, Speaker.unknown(), SALON, False, "no written channel"),
        ("send_mail", {"to": "Léa"}, VOICE_OF_MATHIS, SALON, True, "waiting for a confirmation in writing"),
        ("turn_on", ALARM, VOICE_OF_MATHIS, SALON, True, "never done from a satellite"),
        ("turn_on", ALARM, Speaker.unknown(), SALON, False, "never done from a satellite"),
        ("turn_on", ALARM, Speaker.account(MATHIS.id), CHAT, True, "waiting for Mathis to confirm"),
    ],
    ids=[
        "sensitive-asked-on-a-satellite",
        "sensitive-in-an-alert-on-a-satellite",
        "sensitive-on-someones-own-account-asked-on-a-satellite",
        "restricted-asked-on-a-satellite",
        "restricted-in-an-alert-on-a-satellite",
        "restricted-on-ones-account",
    ],
)
async def test_a_satellite_vouches_for_what_is_asked_there_whoever_speaks_but_never_for_what_is_restricted(
    tool: str, arguments: dict[str, str], speaker: Speaker, at: Address, live: bool, outcome: str
) -> None:
    """The place, never a person: what acts on someone's own account still waits for them in writing."""
    home = Home("Mathis, tu confirmes ?")
    async with home:
        said = await home.call(tool, arguments, speaker, at=at, live=live)
        waiting = home.confirmations.pending()
    assert outcome in json.dumps(said, ensure_ascii=False)
    ran = outcome == "ouvert"
    assert home.opened == ([{**arguments, "by": None, "at": str(SALON)}] if ran else [])
    assert len(waiting) == (outcome.startswith("waiting")), "only one's account confirms"


async def test_a_sensitive_action_an_alert_calls_for_is_confirmed_in_writing_then_runs_where_it_was_asked() -> None:
    def confirm(request: ModelRequest) -> ToolCall:
        found = request.messages[0].text.split("- [", 1)[1].split("]", 1)[0]  # the confirmation waiting
        return ToolCall("a1", "answer_confirmation", {"confirmation_id": found, "approve": True})

    home = Home("Mathis, tu confirmes l'ouverture du garage ?", confirm, "C'est ouvert.", "Le garage s'ouvre.")
    async with home:
        waiting = await home.call("turn_on", GARAGE, **ALERT)
        assert waiting["status"] == "waiting for a confirmation in writing" and home.opened == []
        assert await home.written(1) == ["Mathis, tu confirmes l'ouverture du garage ?"]
        answer = InboundMessage(address=CHAT, sender=Sender("42"), text="Oui vas-y")
        assert await home.agent.respond(answer).collect() == ("C'est ouvert.",)
        for _ in range(200):
            if home.web.sent:
                break
            await asyncio.sleep(0.01)
    assert [text for _, text in home.web.sent] == ["Le garage s'ouvre."], "told where it was asked"
    assert home.opened == [{**GARAGE, "by": MATHIS.id, "at": str(WEB)}], "as theirs, where it was asked"
    assert home.voice.sent == []
    assert [e.approved for e in await home.journal.history(ConfirmationAnswered)] == [True]


async def test_a_confirmation_to_ask_for_is_never_withheld() -> None:
    """The model may not decide that asking for a confirmation has nothing to tell: it stays undelivered, visibly."""
    home = Home(f"{SILENT} rien à dire", f"{SILENT} rien à dire")
    async with home:
        await home.call("turn_on", GARAGE, **ALERT)
        for _ in range(200):
            if await home.journal.history(DeliveryFailed):
                break
            await asyncio.sleep(0.01)
    assert await home.journal.history(DeliveryWithheld) == []
    assert [f.about.source for f in await home.journal.history(DeliveryFailed)] == [Source.CONFIRMATION]


async def test_a_light_is_not_confirmed_and_a_refusal_does_nothing() -> None:
    home = Home("Confirmes-tu ?")
    async with home:
        light = await home.call("turn_on", {"name": "Salon", "device_class": "light"}, **ALERT)
        await home.call("turn_on", GARAGE, **ALERT)
        [request] = await home.journal.history(ConfirmationRequested)
        refuse = {"confirmation_id": request.confirmation_id, "approve": False}
        refused = await home.call("answer_confirmation", refuse, Speaker.account(MATHIS.id), at=CHAT)
        again = await home.call("answer_confirmation", refuse, Speaker.account(MATHIS.id), at=CHAT)
    assert light == "ouvert" and len(home.opened) == 1, "a light needs no confirmation, the garage does"
    assert refused == {"status": "refused: nothing was done"} and "nothing waits" in again["error"]


async def test_only_the_person_asked_answers_on_their_account_before_it_expires() -> None:
    home = Home("Confirmes-tu ?")
    async with home:
        await home.call("turn_on", GARAGE, **ALERT)
        [request] = await home.journal.history(ConfirmationRequested)
        yes = {"confirmation_id": request.confirmation_id, "approve": True}
        aloud = await home.call("answer_confirmation", yes, VOICE_OF_MATHIS)
        home.clock.now += timedelta(minutes=6)
        late = await home.call("answer_confirmation", yes, Speaker.account(MATHIS.id), at=CHAT)
        assert home.confirmations.waiting(MATHIS.id) == ()
    assert "on their account" in aloud["error"] and "expired" in late["error"] and home.opened == []


async def test_a_confirmation_still_waiting_when_nestor_stops_is_answered_after_it_restarts() -> None:
    home = Home("Confirmes-tu ?", "Confirmes-tu ?")
    async with home:
        await home.call("turn_on", GARAGE, **ALERT)
        await home.call("turn_on", {**GARAGE, "name": "Portail"}, **ALERT)
        waiting, refused = await home.journal.history(ConfirmationRequested)
        no = {"confirmation_id": refused.confirmation_id, "approve": False}
        await home.call("answer_confirmation", no, Speaker.account(MATHIS.id), at=CHAT)

    restarted = Home("Le garage s'ouvre.", journal=home.journal)
    async with restarted:
        assert [c.confirmation_id for c in restarted.confirmations.waiting(MATHIS.id)] == [waiting.confirmation_id]
        yes = {"confirmation_id": waiting.confirmation_id, "approve": True}
        done = await restarted.call("answer_confirmation", yes, Speaker.account(MATHIS.id), at=CHAT)
        again = await restarted.call(
            "answer_confirmation", {**no, "approve": True}, Speaker.account(MATHIS.id), at=CHAT
        )
    assert done["status"] == "done" and restarted.opened == [{**GARAGE, "by": MATHIS.id, "at": str(WEB)}]
    assert "nothing waits" in again["error"], "an answered confirmation stays answered"


async def test_on_ones_account_it_is_asked_there_and_only_a_later_answer_confirms_it() -> None:
    """The model never confirms for the person: in the turn that asked, an approval is refused; the person's next
    message carries it, and the action runs there without a second notice."""
    home = Home()
    async with home:
        asked = await home.call("turn_on", GARAGE, Speaker.account(MATHIS.id), at=CHAT)
        yes = {"confirmation_id": asked["confirmation_id"], "approve": True}
        at_once = await home.call("answer_confirmation", yes, Speaker.account(MATHIS.id), at=CHAT)
        assert home.opened == [] and "not answered yet" in at_once["error"]
        answered = await home.call("answer_confirmation", yes, Speaker.account(MATHIS.id), at=CHAT, turn="t2")
    assert asked["status"] == "waiting for Mathis to confirm" and answered["status"] == "done"
    assert home.opened == [{**GARAGE, "by": MATHIS.id, "at": str(CHAT)}] and home.telegram.sent == []
    spec = next(s for s in home.toolbox.specs() if s.name == "turn_on")
    assert "may wait for the person's confirmation" in spec.description and "confirmed" not in str(spec.parameters)


async def test_a_turn_nestor_opens_by_itself_neither_confirms_nor_approves_for_the_person() -> None:
    """An alert asks in writing; the turn that writes that question, or any other notification, may not approve it:
    only a message of theirs can."""
    home = Home("Confirmes-tu ?")
    async with home:
        asked = await home.call("turn_on", GARAGE, Speaker.account(MATHIS.id), at=CHAT, live=False)
        [request] = await home.journal.history(ConfirmationRequested)
        yes = {"confirmation_id": request.confirmation_id, "approve": True}
        drafted = await home.call("answer_confirmation", yes, Speaker.account(MATHIS.id), at=CHAT, live=False)
    assert asked["status"] == "waiting for a confirmation in writing" and home.opened == []
    assert "a message of theirs" in drafted["error"]


async def test_what_a_satellite_only_overheard_is_never_done_at_once() -> None:
    """The television may say it: whoever is heard, the person is asked who they are, or confirms in writing."""
    home = Home("Mathis, tu confirmes ?")
    async with home:
        unknown = await home.call("turn_on", GARAGE, Speaker.unknown(), aside=True)
        mathis = await home.call("turn_on", GARAGE, VOICE_OF_MATHIS, aside=True)
    assert "ask who is asking" in unknown["error"]
    assert mathis["status"] == "waiting for a confirmation in writing" and home.opened == []


async def test_an_alert_for_nobody_known_or_without_a_written_channel_cannot_open_the_garage() -> None:
    """Once Mamie has an account, her thread on the web is where she is asked."""
    home = Home("Mamie, tu confirmes l'ouverture du garage ?")
    async with home:
        nobody = await home.call("turn_on", GARAGE, Speaker.unknown(), at=WEB, live=False)
        mamie = await home.call("turn_on", GARAGE, Speaker(MAMIE.id, Identified.SAID), at=WEB, live=False)
        home.signed_up.add(MAMIE.id)
        signed_up = await home.call("turn_on", GARAGE, Speaker(MAMIE.id, Identified.SAID), at=WEB, live=False)
        [asked] = await home.journal.history(ConfirmationRequested)
    assert "nobody known has no written channel" in nobody["error"] and "Mamie has no written channel" in mamie["error"]
    assert signed_up["status"] == "waiting for a confirmation in writing"
    assert asked.session == Address("web", MAMIE.id).session
    assert home.opened == []


@pytest.mark.parametrize(
    ("speaker", "said"),
    [
        (Speaker.account(MATHIS.id), "Facture EDF : 82 €"),
        (VOICE_OF_MATHIS, "Facture EDF : 82 €"),
    ],
)
async def test_someones_mail_is_read_to_them_on_their_account_or_to_their_voice(speaker: Speaker, said: str) -> None:
    home = Home()
    async with home:
        assert await home.call("read_mail", {}, speaker) == said


async def test_someones_mail_asked_by_name_only_is_written_to_them_and_others_get_nothing() -> None:
    home = Home()
    async with home:
        by_name = await home.call("read_mail", {}, Speaker(MATHIS.id, Identified.SAID))
        nobody = await home.call("read_mail", {}, Speaker.unknown())
        mamie = await home.call("read_mail", {}, Speaker(MAMIE.id, Identified.VOICE))
        [written] = await home.journal.history(MessageRequested)
    assert by_name == {"status": "written to them, not said in the room", "to": "Mathis"}
    assert written.to == MATHIS.id and written.in_writing and "Facture EDF" in written.text
    assert "ask who is asking" in nobody["error"] and "belongs to mathis" in mamie["error"]
