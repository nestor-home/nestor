"""The core's side of a satellite's link, and the body it drives."""

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, cast

import pytest
from fastapi import WebSocket

from nestor.adapters.channels.satellites.gateway import Connection
from nestor.adapters.channels.satellites.link import RemoteBody, SatelliteLink
from nestor.adapters.channels.satellites.wake import Wakefulness, WakeListener
from nestor.core import Capability, Event, utc_now
from nestor.modules.behavior import EXPRESSION, HEAD_MOTION, Behavior, Body, Expression
from nestor.modules.journal import Journal
from nestor.modules.satellites import (
    AUDIO,
    PERSON_DETECTION,
    PROTOCOL,
    SPEECH_ACTIVITY,
    TEXT_INPUT,
    UPDATE,
    VIDEO_CAPTURE,
    Device,
    IceServers,
    LinkEnd,
    Manifest,
    PersonDetected,
    Satellite,
    SatelliteAudioConnected,
    SatelliteAudioDisconnected,
    SatelliteConnected,
    SatelliteDisconnected,
    SatelliteSlept,
    SatelliteWoke,
    Sleep,
    SleepReason,
    Software,
    UpdateState,
    UpdateStatus,
    Wake,
    WakeWordReport,
    WakeWords,
    wire,
)
from nestor.testing.behavior import BodyContract
from nestor.testing.journal import MemoryBlobStore, MemoryEventLog
from nestor.testing.satellites import SOFTWARE

from .voice.doubles import FakeLink

ALLOWED = frozenset({Capability("audio.capture"), EXPRESSION, PERSON_DETECTION, SPEECH_ACTIVITY, TEXT_INPUT})
CUISINE = Satellite(
    id="enceinte-cuisine",
    model="raspberry-pi-4",
    room="cuisine",
    capabilities=ALLOWED,
    token_hash="unused",
    paired_at=utc_now(),
    software=SOFTWARE,
    protocol=PROTOCOL,
)
MANIFEST = Manifest(Device(CUISINE.id, CUISINE.model, "cuisine"), software=Software("nestor-satellite", "0.5.0"))


class Socket:
    """A WebSocket whose device side is the test: what the core sends is kept, what the device sends
    is delivered by the test."""

    def __init__(self) -> None:
        self.sent: list[wire.Envelope] = []
        self._inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def receive(self) -> dict[str, Any]:
        return await self._inbox.get()

    async def send_text(self, text: str) -> None:
        self.sent.append(wire.decode(json.loads(text)))

    def deliver(self, data: Any) -> None:
        self._inbox.put_nowait(
            {"type": "websocket.receive", "text": data if isinstance(data, str) else json.dumps(data)}
        )

    def leave(self, code: int = 1000) -> None:
        self._inbox.put_nowait({"type": "websocket.disconnect", "code": code})

    def messages(self) -> list[wire.Message]:
        return [e.message for e in self.sent]


@pytest.fixture
def journal() -> Journal:
    return Journal(MemoryEventLog())


def _link(
    journal: Journal,
    socket: Socket,
    allowed: frozenset[Capability] = ALLOWED,
    reported: list[UpdateStatus | WakeWordReport] | None = None,
    **options: Any,
) -> SatelliteLink:
    """The kitchen's link over `socket`, the household's word Richie; `reported` collects what the device says about
    itself."""
    heard = reported if reported is not None else []

    async def report(status: UpdateStatus | WakeWordReport) -> None:
        heard.append(status)

    words = WakeWords(journal, MemoryBlobStore(), default="Richie")
    return SatelliteLink(
        Connection(cast(WebSocket, socket), allowed), CUISINE, MANIFEST, journal, wake_words=words, reported=report,
        **options,
    )  # fmt: skip


@asynccontextmanager
async def linked(
    journal: Journal,
    allowed: frozenset[Capability] = ALLOWED,
    typed: list[str] | None = None,
    reported: list[UpdateStatus | WakeWordReport] | None = None,
    **options: Any,
) -> AsyncGenerator[tuple[SatelliteLink, Socket]]:
    """A running link; `typed` collects the texts it answers, `reported` what the device says about itself. It ends
    when the device leaves."""
    socket = Socket()
    link = _link(journal, socket, allowed, reported, **options)

    async def answer(_link: SatelliteLink, text: str) -> None:
        if typed is not None:
            typed.append(text)

    running = asyncio.create_task(link.run(answer))
    await settle()
    try:
        yield link, socket
    finally:
        socket.leave()
        await asyncio.wait_for(running, 5)


async def logged(journal: Journal, *types: type[Event]) -> list[Event]:
    return list(await journal.history(*types))


async def settle() -> None:
    """Let the link read and write what is waiting."""
    for _ in range(10):
        await asyncio.sleep(0)


async def test_the_device_is_welcomed_with_its_paired_room_and_what_it_may_do(journal: Journal) -> None:
    async with linked(journal, frozenset({EXPRESSION})) as (_, socket):
        pass
    assert socket.messages() == [wire.Welcome(device_id=CUISINE.id, room="cuisine", capabilities=(EXPRESSION,))]
    connected, disconnected = await logged(journal, SatelliteConnected, SatelliteDisconnected)
    assert isinstance(connected, SatelliteConnected) and isinstance(disconnected, SatelliteDisconnected)
    assert (connected.room, disconnected.room) == ("cuisine", "cuisine")
    assert (connected.software, connected.protocol) == (MANIFEST.software, "nestor.satellite/1")


TURN = IceServers(turn=("turn:turn.example.org:3478?transport=udp",), secret="shared", ttl_s=2)


@pytest.mark.parametrize(
    ("allowed", "given"),
    [(frozenset({Capability("audio.capture")}), True), (frozenset({VIDEO_CAPTURE}), True), (ALLOWED - AUDIO, False)],
    ids=["hears", "films", "neither"],
)
async def test_a_device_that_opens_webrtc_gathers_with_credentials_of_its_own_renewed_halfway(
    journal: Journal, allowed: frozenset[Capability], given: bool
) -> None:
    """R1: its welcome names the core's servers, made for it; fresh ones follow halfway through their life."""
    async with linked(journal, allowed, ice=TURN) as (_, socket):
        await asyncio.sleep(1.5)
    welcome, *after = socket.messages()
    assert isinstance(welcome, wire.Welcome)
    if not given:
        assert welcome.ice is None and not any(isinstance(m, wire.IceIntent) for m in after)
        return
    assert welcome.ice is not None
    [server] = welcome.ice
    assert server.urls == TURN.turn and server.username and server.username.endswith(f":{CUISINE.id}")
    [renewed] = [m for m in after if isinstance(m, wire.IceIntent)]
    assert renewed.servers[0].username != server.username, "credentials that expire later"


async def test_a_second_hello_on_a_link_is_ignored(journal: Journal) -> None:
    hello = wire.Hello(manifest=Manifest(Device("reachy-salon", "x", "salon"), software=SOFTWARE), token="nst1_x")
    async with linked(journal) as (_, socket):
        socket.deliver(wire.encode(hello))
        await settle()
    assert [type(m) for m in socket.messages()] == [wire.Welcome]


async def test_observations_are_journaled_as_coming_from_the_paired_device_and_room(journal: Journal) -> None:
    """Speech activity is only state (`wake.talking`, for waiting for quiet): it changes every few seconds, and the
    journal would fill with it."""
    async with linked(journal) as (link, socket):
        socket.deliver(wire.encode(wire.PersonObservation(count=2, confidence=0.8)))
        socket.deliver(wire.encode(wire.SpeechActivityObservation(active=True)))
        await settle()
        assert link.wake.talking

    [person] = await logged(journal, PersonDetected)
    assert isinstance(person, PersonDetected)
    assert (person.device_id, person.room, person.count, person.confidence) == (CUISINE.id, "cuisine", 2, 0.8)


async def test_typed_text_becomes_turns_in_order_when_allowed(journal: Journal) -> None:
    typed: list[str] = []
    async with linked(journal, typed=typed) as (_, socket):
        socket.deliver(wire.encode(wire.TextInput(text="Allume la cuisine")))
        socket.deliver(wire.encode(wire.TextInput(text="Et le salon")))
        await settle()
    assert typed == ["Allume la cuisine", "Et le salon"]

    silent: list[str] = []
    async with linked(journal, ALLOWED - {TEXT_INPUT}, typed=silent) as (_, socket):
        socket.deliver(wire.encode(wire.TextInput(text="Allume la cuisine")))
        await settle()
    assert not silent, "a device not allowed to type is not heard"


@pytest.mark.parametrize(
    "data",
    [
        {"type": "observation.mood", "id": "1", "at": "2026-10-30T12:00:00+00:00", "payload": {}},
        wire.encode(wire.BehaviorIntent(behavior=Behavior.IDLE)),  # only the core sends intents
        "ping",
    ],
    ids=["unknown observation", "an intent", "not json"],
)
async def test_off_contract_messages_are_ignored(data: Any, journal: Journal) -> None:
    async with linked(journal) as (_, socket):
        socket.deliver(data)
        await settle()
    assert [type(m) for m in socket.messages()] == [wire.Welcome]
    assert not await logged(journal, PersonDetected)


async def test_an_observation_the_device_was_not_allowed_is_ignored(journal: Journal) -> None:
    async with linked(journal, frozenset({EXPRESSION})) as (_, socket):
        socket.deliver(wire.encode(wire.PersonObservation(count=1, confidence=0.9)))
        await settle()
    assert not await logged(journal, PersonDetected)


async def test_acknowledged_intents_are_settled_and_overdue_ones_forgotten(journal: Journal) -> None:
    async with linked(journal, ack_timeout_s=60) as (link, socket):
        link.send(wire.BehaviorIntent(behavior=Behavior.SPEAKING))
        link.send(wire.BeatIntent())
        await settle()
        socket.deliver(wire.encode(wire.Ack(of=socket.sent[1].id)))
        await settle()
        assert link.unacknowledged == ["intent.beat"]

    impatient = _link(journal, Socket(), ack_timeout_s=0)
    impatient.send(wire.BeatIntent())
    impatient.send(wire.BeatIntent())
    assert impatient.unacknowledged == ["intent.beat"], "the first beat was given up on"


class BrokenLink(FakeLink):
    def send(self, message: wire.Message) -> None:
        raise ConnectionError("the device is gone")


def body_for(capabilities: frozenset[Capability], link: FakeLink | None = None) -> tuple[RemoteBody, FakeLink]:
    link = link or FakeLink(*capabilities)
    return RemoteBody(cast(SatelliteLink, link)), link


class TestRemoteBody(BodyContract):
    def body(self) -> Body:
        return body_for(frozenset({EXPRESSION, HEAD_MOTION}))[0]


async def test_a_body_sends_what_the_device_was_allowed_and_rests_when_closed() -> None:
    expressive, link = body_for(frozenset({EXPRESSION}))
    expressive.set_behavior(Behavior.SPEAKING)
    expressive.set_behavior(Behavior.SPEAKING)
    expressive.express(Expression.JOY)
    expressive.beat()  # no head to nod with
    await expressive.close()
    expressive.express(Expression.JOY)

    assert [m.message_type for m in link.sent] == ["intent.behavior", "intent.expression", "intent.behavior"]
    assert link.sent[-1] == wire.BehaviorIntent(behavior=Behavior.IDLE)

    nodding, link = body_for(frozenset({HEAD_MOTION}))
    nodding.express(Expression.JOY)
    nodding.beat()
    assert [m.message_type for m in link.sent] == ["intent.beat"]


async def test_a_lost_device_never_breaks_the_conversation() -> None:
    body, _ = body_for(frozenset({EXPRESSION, HEAD_MOTION}), BrokenLink(EXPRESSION, HEAD_MOTION))
    body.set_behavior(Behavior.LISTENING)
    body.express(Expression.SIGH)
    body.beat()


async def test_a_long_answer_is_shown_in_messages_the_protocol_allows(journal: Journal) -> None:
    words = ("mot " * (wire.SHOWN_MAX // 4 + 10)).strip()
    async with linked(journal) as (link, socket):
        link.show(words)
        link.show("  Court.  ")
        await settle()
    shown = [m for m in socket.messages() if isinstance(m, wire.TextIntent)]
    assert [m.final for m in shown] == [False, True, True]
    assert all(len(m.text) <= wire.SHOWN_MAX for m in shown)
    assert " ".join(m.text for m in shown[:2]) == words, "cut between words, nothing lost"
    assert shown[2].text == "Court."


async def test_what_a_device_reports_about_its_software_goes_to_the_pairing_service(journal: Journal) -> None:
    available = wire.UpdateStatusReport(state=UpdateState.AVAILABLE, version="0.6.0", notes="https://x.org/0.6.0")
    reported: list[UpdateStatus | WakeWordReport] = []
    async with linked(journal, ALLOWED | {UPDATE}, reported=reported) as (link, socket):
        socket.deliver(wire.encode(available))
        await settle()
        link.update("0.6.0")
        await settle()
    assert reported == [UpdateStatus(UpdateState.AVAILABLE, "0.6.0", "https://x.org/0.6.0")]
    assert wire.UpdateIntent(version="0.6.0") in socket.messages()


async def test_a_device_not_allowed_to_update_is_not_heard_about_its_software(journal: Journal) -> None:
    reported: list[UpdateStatus | WakeWordReport] = []
    async with linked(journal, reported=reported) as (_, socket):
        socket.deliver(wire.encode(wire.UpdateStatusReport(state=UpdateState.AVAILABLE, version="0.6.0")))
        await settle()
    assert not reported


async def test_the_device_sleeps_from_its_welcome_and_wakes_and_sleeps_as_it_says(journal: Journal) -> None:
    """C7: asleep at welcome; awake on its word, asleep when the person cuts it or its audio or link goes down; a wake
    while its audio is down opens nothing, and the device is told to sleep."""
    async with linked(journal) as (link, socket):
        assert not link.wake.awake
        await link.wake.audio(True)
        socket.deliver(wire.encode(wire.WakeObservation(by=Wake.WORD, word="hey jarvis", score=0.83)))
        await settle()
        assert link.wake.awake
        socket.deliver(wire.encode(wire.WakeCancelled()))
        await settle()
        assert not link.wake.awake
        socket.deliver(wire.encode(wire.WakeObservation(by=Wake.MANUAL)))
        await settle()
        await link.wake.audio(False)
        assert not link.wake.awake
        socket.deliver(wire.encode(wire.WakeObservation(by=Wake.MANUAL)))
        await settle()
        assert not link.wake.awake, "nothing could hear it"
        await link.wake.audio(True)
        socket.deliver(wire.encode(wire.WakeObservation(by=Wake.MANUAL)))
        await settle()

    woke = await logged(journal, SatelliteWoke)
    assert [(e.by, e.word, e.score) for e in woke if isinstance(e, SatelliteWoke)] == [
        (Wake.WORD, "hey jarvis", 0.83), (Wake.MANUAL, None, None), (Wake.MANUAL, None, None)
    ]  # fmt: skip
    slept = await logged(journal, SatelliteSlept)
    assert [e.reason for e in slept if isinstance(e, SatelliteSlept)] == [Sleep.CANCELLED, Sleep.LOST, Sleep.LOST]
    audio = await logged(journal, SatelliteAudioConnected, SatelliteAudioDisconnected)
    assert [type(e) for e in audio] == [SatelliteAudioConnected, SatelliteAudioDisconnected, SatelliteAudioConnected]
    [ended] = await logged(journal, SatelliteDisconnected)
    assert isinstance(ended, SatelliteDisconnected) and ended.reason is LinkEnd.LEFT
    told = [m for m in socket.messages() if isinstance(m, wire.SleepIntent)]
    assert told == [wire.SleepIntent(reason=SleepReason.NO_SPEECH)], "only the wake nothing could hear is put to sleep"


async def test_a_device_not_allowed_its_microphone_never_wakes(journal: Journal) -> None:
    async with linked(journal, frozenset({TEXT_INPUT})) as (link, socket):
        socket.deliver(wire.encode(wire.WakeObservation(by=Wake.MANUAL)))
        await settle()
        assert not link.wake.awake
        link.wake.listen()
        await settle()
        asked = [m for m in socket.messages() if isinstance(m, wire.ListenIntent)]
        assert not asked, "the core never asks for a microphone it was not allowed"
    assert not await logged(journal, SatelliteWoke)


async def test_a_link_that_breaks_is_told_apart_from_a_device_leaving_and_says_why(
    journal: Journal, caplog: pytest.LogCaptureFixture
) -> None:
    """A link the server closed for a ping left unanswered (1011) reads as such in the logs, not as nothing."""
    socket = Socket()
    link = _link(journal, socket)
    running = asyncio.create_task(link.run(lambda _link, _text: asyncio.sleep(0)))
    await settle()
    socket.leave(1011)
    await asyncio.wait_for(running, 5)
    [ended] = await logged(journal, SatelliteDisconnected)
    assert isinstance(ended, SatelliteDisconnected) and ended.reason is LinkEnd.LOST
    assert "link lost (1011: the device did not answer the core's ping in time" in caplog.text


async def test_a_device_whose_audio_only_serves_calls_never_wakes(journal: Journal) -> None:
    """Without a voice the core does not talk (`welcome.voice` false): nothing listens to a wake."""
    async with linked(journal, voice=False) as (link, socket):
        socket.deliver(wire.encode(wire.WakeObservation(by=Wake.MANUAL)))
        await settle()
        assert not link.wake.awake
    assert not await logged(journal, SatelliteWoke)


async def test_a_listening_opens_only_when_the_device_confirms_one_the_core_asked_for(journal: Journal) -> None:
    """W5: the device says it took `intent.listen`; a confirmation nobody asked for, or too late, opens nothing and
    puts the device back to sleep, so it never stays listening for a core that drops its audio."""
    async with linked(journal) as (link, socket):
        await link.wake.audio(True)
        socket.deliver(wire.encode(wire.WakeObservation(by=Wake.LISTEN)))
        await settle()
        assert not link.wake.awake, "unasked"
        await settle()
        told = [m for m in socket.messages() if isinstance(m, wire.SleepIntent)]
        assert told == [wire.SleepIntent(reason=SleepReason.NO_SPEECH)], "the device that took it closes it again"
        link.wake.listen()
        await settle()
        assert [m for m in socket.messages() if isinstance(m, wire.ListenIntent)] == [wire.ListenIntent()]
        assert not link.wake.awake, "asked, not confirmed yet"
        socket.deliver(wire.encode(wire.WakeObservation(by=Wake.LISTEN)))
        await settle()
        assert link.wake.awake
    [woke] = await logged(journal, SatelliteWoke)
    assert isinstance(woke, SatelliteWoke) and woke.by is Wake.LISTEN
    assert [m for m in socket.messages() if isinstance(m, wire.ListenIntent)] == [wire.ListenIntent()]


class _HeldSleep(Journal):
    """Holds the journaling of a sleep until `release` is set."""

    def __init__(self) -> None:
        super().__init__(MemoryEventLog())
        self.release = asyncio.Event()

    async def publish(self, event: Event) -> None:
        if isinstance(event, SatelliteSlept):
            await self.release.wait()
        await super().publish(event)


class _Told(WakeListener):
    def __init__(self) -> None:
        self.told: list[str] = []

    async def woke(self, by: Wake) -> None:
        self.told.append("woke")

    async def slept(self, reason: Sleep) -> None:
        self.told.append("slept")


async def test_a_wake_while_a_sleep_is_being_journaled_leaves_the_device_awake_and_followed() -> None:
    """The voice session hears the state the device ends in, whatever order the journal settles them."""
    journal, listener = _HeldSleep(), _Told()
    link = FakeLink()
    wake = Wakefulness(link.satellite, journal, lambda _: None, hears=True, awaits_answers=lambda: True,
                       wake_word=lambda: link.wake_word)  # fmt: skip
    wake.listener = listener
    await wake.audio(True)
    await wake.wake(Wake.MANUAL)
    sleeping = asyncio.create_task(wake.sleep(Sleep.NO_SPEECH))
    await settle()
    await wake.wake(Wake.WORD, word="hey jarvis", score=0.9)
    journal.release.set()
    await sleeping
    assert wake.awake and listener.told == ["woke", "woke"], listener.told
