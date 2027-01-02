"""Paired satellites reaching the satellites channel: their link, their typed text and its answers,
their audio, and everyone else refused."""

import asyncio
import hashlib
import json
import socket
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import httpx
import pytest
import websockets

from nestor.adapters.channels.satellites.channel import SatellitesChannel
from nestor.adapters.channels.satellites.gateway import Close, Connection, SatelliteGateway
from nestor.adapters.channels.satellites.server import DeviceServer
from nestor.adapters.channels.satellites.turn import TurnServer
from nestor.adapters.channels.satellites.voice.audio import SatelliteVoice
from nestor.adapters.channels.satellites.voice.replay import ReplayTransport
from nestor.adapters.channels.satellites.voice.session import SessionSettings
from nestor.core import Capability, ContractError, PersonId, ProviderError
from nestor.modules.behavior import HEAD_MOTION, Behavior, Expression
from nestor.modules.channels import (
    Address,
    Answer,
    Assistant,
    InboundMessage,
    Medium,
    Reply,
    Sender,
    Signal,
    Surface,
)
from nestor.modules.cognition.tools import ToolContext
from nestor.modules.journal import Journal
from nestor.modules.satellites import (
    ACKNOWLEDGE,
    AUDIO_CAPTURE,
    AUDIO_PLAYBACK,
    CORE_PEER,
    DIRECT,
    TEXT_DISPLAY,
    TEXT_INPUT,
    TOOLS,
    VIDEO_CAPTURE,
    AttemptLimiter,
    AudioEnd,
    Device,
    DeviceTool,
    IceServers,
    LinkEnd,
    Manifest,
    Meaning,
    Pairing,
    PairingMethod,
    PersonDetected,
    SatelliteAudioConnected,
    SatelliteAudioDisconnected,
    SatelliteConnected,
    SatelliteDisconnected,
    SatelliteWakeWord,
    ToolRisk,
    WakeEngine,
    WakeSensitivity,
    WakeWords,
    wire,
)
from nestor.modules.satellites.types import DeclaredCapability
from nestor.testing.channels import ScriptedAssistant
from nestor.testing.journal import MemoryBlobStore, MemoryEventLog
from nestor.testing.satellites import SOFTWARE

from .reference import Faults, ReferenceSatellite
from .test_conformance import MANIFEST
from .voice.doubles import FakeAssistant, FakeSpeech, ScriptedSTT, ToneTTS

KITCHEN = Address("satellites", "cuisine")
SCREEN = Manifest(
    Device("ecran-cuisine", "tablet", "cuisine"),
    (DeclaredCapability(TEXT_INPUT), DeclaredCapability(TEXT_DISPLAY)),
    software=SOFTWARE,
)
SPEAKER = Manifest(  # types on a keypad, has no screen
    Device("enceinte-cuisine", "raspberry-pi-4", "cuisine"),
    tuple(DeclaredCapability(c) for c in (AUDIO_CAPTURE, AUDIO_PLAYBACK, HEAD_MOTION, TEXT_INPUT)),
    software=SOFTWARE,
)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _answers(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


async def _until(condition: Callable[[], bool], timeout_s: float = 10) -> None:
    async with asyncio.timeout(timeout_s):
        while not condition():
            await asyncio.sleep(0.05)


@asynccontextmanager
async def home(
    *,
    voice: bool = True,
    assistant: Assistant | None = None,
    words: WakeWords | None = None,
    ice: IceServers = DIRECT,
) -> AsyncGenerator[tuple[SatellitesChannel, Pairing, Journal, str]]:
    """`words`: the household's wake word, on the journal it gives (by default Richie); `ice`: the core's servers."""
    journal = words.journal if words else Journal(MemoryEventLog())
    pairing = Pairing(journal)
    words = words or WakeWords(journal, MemoryBlobStore(), default="Richie")
    port = _free_port()
    replay = ReplayTransport([])
    speech = FakeSpeech(lambda: ScriptedSTT(replay, []), lambda: ToneTTS(replay.clock, secs_per_char=0.02))
    said = SatelliteVoice("satellites", speech=speech, settings=SessionSettings())
    channel = SatellitesChannel("satellites", host="127.0.0.1", port=port, voice=said if voice else None, ice=ice)
    channel.host_satellites(pairing, journal, words)
    async with pairing, words, channel:
        serving = asyncio.create_task(channel.serve(assistant or FakeAssistant([])))
        await _until(lambda: _answers(port))
        try:
            yield channel, pairing, journal, f"http://127.0.0.1:{port}"
        finally:
            await channel.close()
            await serving


async def paired(pairing: Pairing, manifest: Manifest, *, withheld: Iterable[Capability] = ()) -> str:
    """Pair `manifest`'s device as a person does; its token."""
    ticket = await pairing.request(manifest)
    assert ticket.device_code is not None
    await pairing.approve(ticket.device_code, withheld=withheld)
    token = pairing.poll(ticket.id).token
    assert token
    return token


NOWHERE = "192.0.2.1"  # TEST-NET-1: no path leads there


def stranded(sdp: str) -> str:
    """An offer whose candidates nobody can reach: a peer on a network with no path to the core."""
    lines = []
    for line in sdp.splitlines():
        if line.startswith("a=candidate:"):
            fields = line.split()
            line = " ".join([*fields[:4], NOWHERE, *fields[5:]])
        lines.append(line)
    return "\r\n".join(lines) + "\r\n"


def link_url(url: str, device_id: str) -> str:
    return url.replace("http", "ws", 1) + f"/satellites/{device_id}/link"


MALFORMED_TOOL = replace(
    SCREEN,
    capabilities=(*SCREEN.capabilities, DeclaredCapability(TOOLS)),
    tools=(
        DeviceTool(name="nod", description="Nod once.", risk=ToolRisk.WRITE,
                   parameters={"type": "object", "properties": {"times": {"type": "count"}}}),
    ),
)  # fmt: skip


NOD = DeviceTool(name="nod", description="Nod once.", parameters={"type": "object"}, risk=ToolRisk.WRITE)
# SPEAKER updated to a version that offers a tool
ROBOT = replace(SPEAKER, capabilities=(*SPEAKER.capabilities, DeclaredCapability(TOOLS)), tools=(NOD,))


def hello(manifest: Manifest, token: str) -> str:
    return json.dumps(wire.encode(wire.Hello(manifest=manifest, token=token)))


async def ended(journal: Journal) -> list[LinkEnd]:
    """Why each link ended, once one did."""
    found: list[LinkEnd] = []

    async def look() -> bool:
        found[:] = [e.reason for e in await journal.history(SatelliteDisconnected)]
        return bool(found)

    async with asyncio.timeout(10):
        while not await look():
            await asyncio.sleep(0.05)
    return found


async def received(link: Any) -> wire.Message:
    return wire.decode(json.loads(await asyncio.wait_for(link.recv(), 10))).message


async def test_a_paired_satellite_speaks_in_its_room_and_its_body_follows_the_played_laugh() -> None:
    async with home() as (channel, pairing, journal, url):
        satellite = ReferenceSatellite(url, MANIFEST)
        running = asyncio.create_task(satellite.run())
        await satellite.code_shown.wait()
        assert satellite.code is not None
        await pairing.approve(satellite.code)
        await asyncio.wait_for(satellite.welcomed.wait(), 10)
        await _until(lambda: channel.reachable(KITCHEN, Medium.SPOKEN))
        assert channel.rooms == {"cuisine"}
        await pairing.identify("enceinte-cuisine")
        await _until(lambda: satellite.identified == 1)
        assert not channel.reachable(Address("satellites", "salon"), Medium.SPOKEN), "it speaks in its paired room"

        await channel.send(KITCHEN, "[laughs] Ah, celle-là je ne l'avais pas vue.", Medium.SPOKEN, ())
        await _until(lambda: wire.BehaviorIntent(behavior=Behavior.IDLE) in satellite.intents)

        intents = satellite.intents
        speaking = intents.index(wire.BehaviorIntent(behavior=Behavior.SPEAKING))
        laugh = intents.index(wire.ExpressionIntent(expression=Expression.JOY))
        assert speaking < laugh < intents.index(wire.BehaviorIntent(behavior=Behavior.IDLE))
        assert sum(isinstance(i, wire.BeatIntent) for i in intents) == 7, "one beat per word played"
        await _until(lambda: wire.TextIntent(text="[laughs] Ah, celle-là je ne l'avais pas vue.") in intents)
        assert satellite.audio_frames > 0, "the satellite received the spoken audio"
        seen = await journal.history(PersonDetected)
        assert seen and {(e.device_id, e.room) for e in seen} == {("enceinte-cuisine", "cuisine")}

        running.cancel()
        await _until(lambda: not channel.reachable(KITCHEN, Medium.SPOKEN))
        kinds = [type(e) for e in await journal.history(SatelliteConnected, SatelliteDisconnected)]
        assert kinds == [SatelliteConnected, SatelliteDisconnected]


async def test_typed_text_is_answered_in_writing_on_a_screen() -> None:
    assistant = FakeAssistant(["Il fait 21 degrés."], ttft_s=0.01)
    async with home(voice=False, assistant=assistant) as (_, pairing, _, url):
        token = await paired(pairing, SCREEN)
        async with websockets.connect(link_url(url, SCREEN.device.id)) as link:
            await link.send(hello(SCREEN, token))
            welcome = await received(link)
            assert isinstance(welcome, wire.Welcome) and set(welcome.capabilities) == {"text.input", "text.display"}
            await link.send(json.dumps(wire.encode(wire.TextInput(text="Quelle température ?"))))
            answer = await received(link)
    assert answer == wire.TextIntent(text="Il fait 21 degrés.")
    (message,) = assistant.messages
    assert (message.address, message.text, message.medium) == (KITCHEN, "Quelle température ?", Medium.WRITTEN)


@pytest.mark.parametrize(("ending", "meaning"), [(Signal.DONE, Meaning.DONE), (Signal.FAILED, Meaning.FAILED)])
async def test_a_turn_s_surface_is_the_device_it_came_from_which_shows_its_signals(
    ending: Signal, meaning: Meaning
) -> None:
    """Not its room: a plain speaker beside it takes nothing from a device allowed `device.acknowledge` (nor, so, a
    quick action done without a word)."""
    showing = replace(SCREEN, capabilities=(*SCREEN.capabilities, DeclaredCapability(ACKNOWLEDGE)))
    assistant = ScriptedAssistant(lambda _: ending, heard=False)
    async with home(assistant=assistant) as (channel, pairing, _, url):
        tokens = {SPEAKER.device.id: await paired(pairing, SPEAKER), showing.device.id: await paired(pairing, showing)}
        async with (
            websockets.connect(link_url(url, showing.device.id)) as screen,
            websockets.connect(link_url(url, SPEAKER.device.id)) as speaker,
        ):
            for link, manifest in ((screen, showing), (speaker, SPEAKER)):
                await link.send(hello(manifest, tokens[manifest.device.id]))
                await received(link)
            await screen.send(json.dumps(wire.encode(wire.TextInput(text="Allume la lumière"))))
            shown = await received(screen)
            [message] = assistant.messages
            on_screen = channel.surface(KITCHEN, Medium.WRITTEN, message.device)
            on_speaker = channel.surface(KITCHEN, Medium.SPOKEN, SPEAKER.device.id)
            room = channel.surface(KITCHEN, Medium.SPOKEN)
    assert message.device == showing.device.id
    assert (on_screen.name, on_screen.signals) == ("tablet", frozenset({Signal.DONE, Signal.FAILED})), "never heard"
    assert (on_speaker.name, on_speaker.signals) == ("raspberry-pi-4", frozenset()), "it cannot show them"
    assert (room.name, room.signals) == ("tablet, raspberry-pi-4", frozenset()), "a room as a whole shows none"
    assert shown == wire.AcknowledgeIntent(meaning=meaning)


async def test_typed_text_on_a_device_without_a_screen_is_answered_aloud() -> None:
    assistant = FakeAssistant(["Il fait 21 degrés."], ttft_s=0.01)
    async with home(assistant=assistant) as (channel, pairing, _, url):
        satellite = ReferenceSatellite(url, SPEAKER)
        running = asyncio.create_task(satellite.run())
        await satellite.code_shown.wait()
        assert satellite.code is not None
        await pairing.approve(satellite.code)
        await _until(lambda: channel.reachable(KITCHEN, Medium.SPOKEN))
        await satellite.type("Quelle température ?")
        await _until(lambda: wire.BehaviorIntent(behavior=Behavior.IDLE) in satellite.intents)
        running.cancel()

    (message,) = assistant.messages
    assert (message.address, message.text, message.medium) == (KITCHEN, "Quelle température ?", Medium.SPOKEN)
    assert message.device is None, "the room's voice answers: the room is where the assistant speaks"
    assert wire.BehaviorIntent(behavior=Behavior.SPEAKING) in satellite.intents
    assert sum(isinstance(i, wire.BeatIntent) for i in satellite.intents) == 4, "one beat per word played"
    assert not any(isinstance(i, wire.TextIntent) for i in satellite.intents), "nothing to show it on"


class LookingUp(Assistant):
    """Says it looks something up, then answers once the tool returned: two messages, one turn."""

    def identify(self, address: Address, sender: Sender) -> PersonId | None:
        return PersonId(sender.id)

    def respond(self, message: InboundMessage, *, provisional: bool = False) -> Reply:
        class Written(Reply):
            async def __aiter__(self) -> AsyncIterator[Answer]:
                yield Answer("Je regarde.", last=False)
                await asyncio.sleep(0.05)
                yield Answer("Il fait 21 degrés.")

            async def interrupt(self, heard: str) -> None: ...

        return Written()


async def test_each_message_of_an_answer_is_shown_as_it_ends_final_on_the_last() -> None:
    async with home(voice=False, assistant=LookingUp()) as (_, pairing, _, url):
        token = await paired(pairing, SCREEN)
        async with websockets.connect(link_url(url, SCREEN.device.id)) as link:
            await link.send(hello(SCREEN, token))
            await received(link)
            await link.send(json.dumps(wire.encode(wire.TextInput(text="Quelle température ?"))))
            first, second = await received(link), await received(link)
    assert first == wire.TextIntent(text="Je regarde.", final=False)
    assert second == wire.TextIntent(text="Il fait 21 degrés.", final=True)


async def test_an_unprompted_message_in_writing_goes_to_the_screens_of_the_room() -> None:
    async with home(voice=False) as (channel, pairing, _, url):
        assert channel.media == {Medium.WRITTEN}, "without a voice, satellites only write"
        assert not channel.reachable(KITCHEN, Medium.WRITTEN)
        with pytest.raises(ProviderError):
            await channel.send(KITCHEN, "Ta lessive est terminée.", Medium.WRITTEN, ())
        token = await paired(pairing, SCREEN)
        async with websockets.connect(link_url(url, SCREEN.device.id)) as link:
            await link.send(hello(SCREEN, token))
            await received(link)
            await _until(lambda: channel.reachable(KITCHEN, Medium.WRITTEN))
            await channel.send(KITCHEN, "Ta lessive est terminée.", Medium.WRITTEN, ())
            assert await received(link) == wire.TextIntent(text="Ta lessive est terminée.")
        with pytest.raises(ContractError):
            await channel.send(KITCHEN, "Ta lessive est terminée.", Medium.SPOKEN, ())


async def test_the_agent_sees_the_room_s_linked_devices_by_name_and_what_they_may_do() -> None:
    async with home() as (channel, pairing, _, url):
        alone = channel.surface(KITCHEN, Medium.SPOKEN)
        tokens = {ROBOT.device.id: await paired(pairing, ROBOT), SCREEN.device.id: await paired(pairing, SCREEN)}
        async with (
            websockets.connect(link_url(url, ROBOT.device.id)) as moving,
            websockets.connect(link_url(url, SCREEN.device.id)) as showing,
        ):
            for link, manifest in ((moving, ROBOT), (showing, SCREEN)):
                await link.send(hello(manifest, tokens[manifest.device.id]))
                await received(link)
            surface = channel.surface(KITCHEN, Medium.SPOKEN)
            [nod] = [t for p in channel.tool_providers() for t in p.tools_for(ToolContext(address=KITCHEN))]
            elsewhere = channel.surface(Address("satellites", "salon"), Medium.WRITTEN)

    assert (alone.name, alone.abilities) == ("a satellite", ())
    assert surface == Surface(
        name="tablet, raspberry-pi-4",
        medium=Medium.SPOKEN,
        room="cuisine",
        shared=True,
        abilities=("speak aloud", "hear the room", "show text", "read what people type on it", "move its head"),
    )
    assert "raspberry-pi-4" in nod.spec.description, "the one of the two that runs it"
    assert elsewhere.abilities == (), "a room is only its own devices"


async def test_a_device_s_update_applies_as_it_links_but_what_a_person_withheld_stays_withheld() -> None:
    """Paired as a plain speaker, it now also offers a tool, shows signals and films."""
    added = (TOOLS, ACKNOWLEDGE, VIDEO_CAPTURE)
    updated = replace(
        ROBOT,
        device=replace(SPEAKER.device, model="raspberry-pi-5"),
        capabilities=(*SPEAKER.capabilities, *map(DeclaredCapability, added)),
    )
    async with home() as (channel, pairing, journal, url):
        token = await paired(pairing, SPEAKER, withheld=[VIDEO_CAPTURE, HEAD_MOTION])
        for _ in range(2):  # at every link
            async with websockets.connect(link_url(url, SPEAKER.device.id)) as link:
                await link.send(hello(updated, token))
                welcome = await received(link)
                assert isinstance(welcome, wire.Welcome)
                assert set(welcome.capabilities) == {AUDIO_CAPTURE, AUDIO_PLAYBACK, TEXT_INPUT, TOOLS, ACKNOWLEDGE}
                surface = channel.surface(KITCHEN, Medium.SPOKEN, SPEAKER.device.id)
                assert surface.signals == frozenset({Signal.DONE, Signal.FAILED})
                context = ToolContext(address=KITCHEN)
                assert [t.name for p in channel.tool_providers() for t in p.tools_for(context)] == ["device_nod"]
        connected = await journal.history(SatelliteConnected)
    declared = {(e.model, frozenset(e.capabilities)) for e in connected}
    assert declared == {("raspberry-pi-5", updated.names)}, "what it declares, for a restart"


async def _revoked(pairing: Pairing) -> None:
    await pairing.revoke(ROBOT.device.id)


async def _paired_again(pairing: Pairing) -> None:
    await paired(pairing, ROBOT)


@pytest.mark.parametrize(
    ("over", "why"), [(_revoked, LinkEnd.REVOKED), (_paired_again, LinkEnd.PAIRED_AGAIN)], ids=["revoked", "again"]
)
async def test_a_link_ends_with_its_pairing_at_once_and_with_it_its_tools(
    over: Callable[[Pairing], Awaitable[None]], why: LinkEnd
) -> None:
    async with home() as (channel, pairing, journal, url):
        token = await paired(pairing, ROBOT)
        async with websockets.connect(link_url(url, ROBOT.device.id)) as link:
            await link.send(hello(ROBOT, token))
            await received(link)
            await over(pairing)
            with pytest.raises(websockets.ConnectionClosed) as closed:
                await asyncio.wait_for(link.recv(), 10)
        assert await ended(journal) == [why]
        offered = [t.spec.name for p in channel.tool_providers() for t in p.tools_for(ToolContext(address=KITCHEN))]

    assert closed.value.rcvd is not None and closed.value.rcvd.code == Close.TOKEN_REFUSED
    assert offered == []


async def test_without_a_voice_the_core_does_not_talk_and_audio_only_serves_calls() -> None:
    async with home(voice=False) as (channel, pairing, _, url):
        token = await paired(pairing, MANIFEST)
        async with websockets.connect(link_url(url, MANIFEST.device.id)) as link:
            await link.send(hello(MANIFEST, token))
            welcome = await received(link)
            assert isinstance(welcome, wire.Welcome)
            assert {"audio.capture", "audio.playback"} <= set(welcome.capabilities), "a person may call through it"
            assert welcome.voice is False, "so it offers no voice"
            surface = channel.surface(KITCHEN, Medium.WRITTEN)
            assert "speak aloud" not in surface.abilities, "the agent is told it does not talk"
            async with httpx.AsyncClient(base_url=url) as client:
                assert (await _offer(client, MANIFEST.device.id, token)).status_code == 403


@pytest.mark.parametrize(
    ("first", "code"),
    [
        (
            lambda token: hello(
                Manifest(Device("quelqu-un", "x", "salon"), SCREEN.capabilities, software=SOFTWARE), token
            ),
            4400,
        ),
        (lambda token: hello(SCREEN, "nst1_guessed"), 4401),
        (lambda token: hello(MALFORMED_TOOL, token), 4400),
        (lambda token: json.dumps(wire.encode(wire.Ack(of="x"))), 4400),
        (lambda token: "pas du JSON", 4400),
    ],
    ids=[
        "someone else's hello",
        "a guessed token",
        "a tool whose parameters are no JSON Schema",
        "no hello first",
        "not JSON",
    ],
)
async def test_a_link_without_a_valid_hello_is_closed_with_its_reason(first: Callable[[str], str], code: int) -> None:
    async with home(voice=False) as (_, pairing, _, url):
        token = await paired(pairing, SCREEN)
        async with websockets.connect(link_url(url, SCREEN.device.id)) as link:
            await link.send(first(token))
            with pytest.raises(websockets.ConnectionClosed) as closed:
                await asyncio.wait_for(link.recv(), 10)
    assert closed.value.rcvd is not None and closed.value.rcvd.code == code


async def test_a_new_link_of_a_satellite_replaces_the_previous_one() -> None:
    async with home(voice=False) as (channel, pairing, journal, url):
        token = await paired(pairing, SCREEN)
        async with websockets.connect(link_url(url, SCREEN.device.id)) as old:
            await old.send(hello(SCREEN, token))
            await received(old)
            async with websockets.connect(link_url(url, SCREEN.device.id)) as new:
                await new.send(hello(SCREEN, token))
                await received(new)
                with pytest.raises(websockets.ConnectionClosed) as closed:
                    await asyncio.wait_for(old.recv(), 10)
                assert closed.value.rcvd is not None and closed.value.rcvd.code == 4409
                await channel.send(KITCHEN, "Toujours là.", Medium.WRITTEN, ())
                assert await received(new) == wire.TextIntent(text="Toujours là.")
                assert await ended(journal) == [LinkEnd.REPLACED]
                kinds = [type(e) for e in await journal.history(SatelliteConnected, SatelliteDisconnected)]
                assert kinds == [SatelliteConnected, SatelliteDisconnected, SatelliteConnected], (
                    "the old one ends first"
                )


async def test_a_device_closing_its_link_is_journaled_as_gone_by_itself() -> None:
    async with home(voice=False) as (_, pairing, journal, url):
        token = await paired(pairing, SCREEN)
        async with websockets.connect(link_url(url, SCREEN.device.id)) as link:
            await link.send(hello(SCREEN, token))
            await received(link)
        assert await ended(journal) == [LinkEnd.LEFT]


async def test_stopping_the_channel_closes_every_link_so_devices_come_back() -> None:
    async with home(voice=False) as (channel, pairing, journal, url):
        token = await paired(pairing, SCREEN)
        async with websockets.connect(link_url(url, SCREEN.device.id)) as link:
            await link.send(hello(SCREEN, token))
            await received(link)
            await channel.close()
            with pytest.raises(websockets.ConnectionClosed) as closed:
                await asyncio.wait_for(link.recv(), 10)
        assert await ended(journal) == [LinkEnd.STOPPED]
    assert closed.value.rcvd is not None and closed.value.rcvd.code == 1001


async def test_a_satellite_renegotiates_its_own_audio_only() -> None:
    async with home() as (channel, pairing, _, url):
        satellite = ReferenceSatellite(url, MANIFEST, faults=Faults(reconnects=False))
        running = asyncio.create_task(satellite.run())
        await satellite.code_shown.wait()
        assert satellite.code is not None
        await pairing.approve(satellite.code)
        await _until(lambda: channel.reachable(KITCHEN, Medium.SPOKEN))
        assert satellite.token is not None
        async with httpx.AsyncClient(base_url=url) as client:
            answer = await _offer(client, MANIFEST.device.id, satellite.token)
            assert answer.status_code == 200
            candidates = {"pc_id": answer.json()["pc_id"], "candidates": []}
            headers = {"Authorization": f"Bearer {satellite.token}"}
            patched = await client.patch(f"/satellites/{MANIFEST.device.id}/audio", json=candidates, headers=headers)
            assert patched.json() == {"status": "success"}, "a device renegotiates its own connection"
            foreign = await _offer(client, MANIFEST.device.id, satellite.token, pc_id="SmallWebRTCConnection#0-x")
            assert foreign.status_code == 403
        running.cancel()


async def _offer(
    client: httpx.AsyncClient, device_id: str, token: str | None, *, reachable: bool = True, **body: Any
) -> httpx.Response:
    """A device's audio offer; `reachable`: from a network with a path to the core."""
    from aiortc import RTCConfiguration, RTCPeerConnection
    from aiortc.mediastreams import AudioStreamTrack

    peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    peer.addTrack(AudioStreamTrack())
    await peer.setLocalDescription(await peer.createOffer())
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    sdp = peer.localDescription.sdp
    offer = {"sdp": sdp if reachable else stranded(sdp), "type": "offer", **body}
    try:
        return await client.post(f"/satellites/{device_id}/audio", json=offer, headers=headers)
    finally:
        await peer.close()


async def test_audio_with_no_path_to_the_core_is_journaled_unreachable_after_the_core_gathered_with_its_servers() -> (
    None
):
    """R2 and the deadline: the core's side gathers with its relay, and a connection never up is told apart."""
    turn = TurnServer("shared")
    await turn.start()
    ice = IceServers(turn=(f"turn:{turn.host}:{turn.port}?transport=udp",), secret="shared")
    try:
        async with home(ice=ice) as (_, pairing, journal, url), httpx.AsyncClient(base_url=url) as client:
            token = await paired(pairing, SPEAKER)
            async with websockets.connect(link_url(url, SPEAKER.device.id)) as link:
                await link.send(hello(SPEAKER, token))
                await received(link)
                assert (await _offer(client, SPEAKER.device.id, token, reachable=False)).status_code == 200
                assert [u for u in turn.allocated if u.endswith(f":{CORE_PEER}")], "R2"
                async with asyncio.timeout(wire.ESTABLISH_S + 5):
                    while not (gone := await journal.history(SatelliteAudioDisconnected)):
                        await asyncio.sleep(0.1)
            assert [g.reason for g in gone][:1] == [AudioEnd.UNREACHABLE]
            assert not await journal.history(SatelliteAudioConnected), "never up"
    finally:
        turn.close()


async def test_a_device_making_its_voice_again_is_heard_on_the_new_connection_and_journaled_as_it_happened() -> None:
    """R1: on fresh servers a resting device opens a new audio connection, then closes the one made with the old: the
    new one takes over, and its audio never went down: nothing is journaled of the swap, nothing unreachable."""
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
    from aiortc.mediastreams import AudioStreamTrack

    async def voice(client: httpx.AsyncClient, token: str) -> RTCPeerConnection:
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        peer.addTrack(AudioStreamTrack())
        await peer.setLocalDescription(await peer.createOffer())
        offer = {"sdp": peer.localDescription.sdp, "type": "offer"}
        headers = {"Authorization": f"Bearer {token}"}
        answer = (await client.post(f"/satellites/{SPEAKER.device.id}/audio", json=offer, headers=headers)).json()
        await peer.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
        return peer

    async def audio(journal: Journal, count: int) -> list[tuple[str, AudioEnd | None]]:
        async with asyncio.timeout(wire.ESTABLISH_S):
            while True:
                seen = await journal.history(SatelliteAudioConnected, SatelliteAudioDisconnected)
                found = [(e.event_type, getattr(e, "reason", None)) for e in seen]
                if len(found) >= count:
                    return found
                await asyncio.sleep(0.05)

    async with home() as (channel, pairing, journal, url), httpx.AsyncClient(base_url=url) as client:
        token = await paired(pairing, SPEAKER)
        async with websockets.connect(link_url(url, SPEAKER.device.id)) as link:
            await link.send(hello(SPEAKER, token))
            await received(link)
            old = await voice(client, token)
            await audio(journal, 1)
            new = await voice(client, token)
            await _until(lambda: new.connectionState == "connected")
            await asyncio.sleep(0.5)  # the core's side takes it over once up
            await old.close()
            await asyncio.sleep(1.0)  # whatever the old connection's end would journal
            assert await audio(journal, 1) == [("satellite.audio.connected", None)]
            assert channel.reachable(KITCHEN, Medium.SPOKEN), "heard on the new connection"
            await new.close()
            assert (await audio(journal, 2))[1:] == [("satellite.audio.disconnected", AudioEnd.CLOSED)]


async def test_a_device_offering_again_before_its_audio_is_up_is_heard_on_that_connection() -> None:
    """An offer again on the device's connection (`pc_id`) renegotiates it, whatever else the body asks: the core
    keeps watching the connection it answered, which comes up and carries the voice."""
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
    from aiortc.mediastreams import AudioStreamTrack

    async with home() as (channel, pairing, journal, url), httpx.AsyncClient(base_url=url) as client:
        token = await paired(pairing, SPEAKER)
        headers = {"Authorization": f"Bearer {token}"}
        async with websockets.connect(link_url(url, SPEAKER.device.id)) as link:
            await link.send(hello(SPEAKER, token))
            await received(link)
            peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
            peer.addTrack(AudioStreamTrack())
            await peer.setLocalDescription(await peer.createOffer())
            offer = {"sdp": peer.localDescription.sdp, "type": "offer"}
            first = (await client.post(f"/satellites/{SPEAKER.device.id}/audio", json=offer, headers=headers)).json()
            again = {**offer, "pc_id": first["pc_id"], "restart_pc": True}
            answer = (await client.post(f"/satellites/{SPEAKER.device.id}/audio", json=again, headers=headers)).json()
            await peer.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
            await _until(lambda: channel.reachable(KITCHEN, Medium.SPOKEN), 10)
            assert not await journal.history(SatelliteAudioDisconnected)
            await peer.close()


async def test_audio_is_refused_without_a_valid_token_or_a_link() -> None:
    async with home() as (channel, pairing, _, url), httpx.AsyncClient(base_url=url) as client:
        token = await paired(pairing, MANIFEST)
        assert (await _offer(client, MANIFEST.device.id, None)).status_code == 401
        assert (await _offer(client, MANIFEST.device.id, "nst1_guessed")).status_code == 401
        assert (await _offer(client, "reachy-salon", token)).status_code == 401, "a token opens its own device only"
        assert (await _offer(client, MANIFEST.device.id, token)).status_code == 403, "no link up"
        await pairing.revoke(MANIFEST.device.id)
        refused = await _offer(client, MANIFEST.device.id, token)
        assert refused.status_code == 401 and refused.headers["www-authenticate"].startswith("Bearer")
        assert not channel.rooms


async def test_a_device_allowed_audio_is_given_the_household_word_told_its_changes_and_sent_its_model() -> None:
    model = b"a model trained for Richie"
    words = WakeWords(Journal(MemoryEventLog()), MemoryBlobStore(), default="Richie")
    async with (
        home(voice=False, words=words) as (_, pairing, journal, url),
        httpx.AsyncClient(base_url=url) as client,
    ):
        speaker, screen = await paired(pairing, MANIFEST), await paired(pairing, SCREEN)
        async with (
            websockets.connect(link_url(url, MANIFEST.device.id)) as link,
            websockets.connect(link_url(url, SCREEN.device.id)) as shown,
        ):
            await link.send(hello(MANIFEST, speaker))
            await shown.send(hello(SCREEN, screen))
            welcome, screen_welcome = await received(link), await received(shown)
            assert isinstance(welcome, wire.Welcome) and isinstance(screen_welcome, wire.Welcome)
            assert welcome.wake == wire.WakeSettings(word="Richie", variants=(), sensitivity=0.5)
            assert screen_welcome.wake is None, "a device that hears nothing has no word to listen for"

            await words.set_word("Richie", ["Ritchie"], WakeSensitivity.HIGH)
            told = await received(link)
            assert told == wire.WakeWordIntent(word="Richie", variants=("Ritchie",), sensitivity=0.7)

            await words.add_model(model, "livekit-v2")

            told = await received(link)
            assert isinstance(told, wire.WakeWordIntent) and told.model is not None
            assert (told.word, told.variants, told.model.format) == ("Richie", ("Ritchie",), "livekit-v2")
            fetched = f"/satellites/{MANIFEST.device.id}/wake-model/{told.model.sha256}"
            answer = await client.get(fetched, headers={"Authorization": f"Bearer {speaker}"})
            assert answer.status_code == 200 and answer.content == model
            assert answer.headers["x-content-type-options"] == "nosniff"
            assert hashlib.sha256(answer.content).hexdigest() == told.model.sha256 and told.model.size == len(model)
            assert (await client.get(fetched)).status_code == 401
            other = f"/satellites/{MANIFEST.device.id}/wake-model/{'0' * 64}"
            assert (await client.get(other, headers={"Authorization": f"Bearer {speaker}"})).status_code == 404
            unheard = f"/satellites/{SCREEN.device.id}/wake-model/{told.model.sha256}"
            assert (await client.get(unheard, headers={"Authorization": f"Bearer {screen}"})).status_code == 403

            await words.set_word("Jeeves", [], WakeSensitivity.HIGH)  # the model goes with the word: told once
            told = await received(link)
            assert told == wire.WakeWordIntent(word="Jeeves", variants=(), sensitivity=0.7)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(link.recv(), 0.3)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(shown.recv(), 0.3)

            observed = wire.WakeWordObservation(word="Jeeves", engine=WakeEngine.KEYWORDS)
            await link.send(json.dumps(wire.encode(observed)))
            await _until(lambda: pairing.wake_report(MANIFEST.device.id) is not None)
            (journaled,) = await journal.history(SatelliteWakeWord)
            assert (journaled.device_id, journaled.room, journaled.engine) == (
                MANIFEST.device.id,
                "cuisine",
                "keywords",
            )


async def test_a_device_whose_link_dropped_unseen_is_linked_again_and_the_core_still_stops() -> None:
    """Replacing a link whose socket is already gone, and closing it as the core stops, are no-ops."""
    pairing = Pairing(Journal(MemoryEventLog()))
    held: list[Connection] = []

    async def holding(connection: Connection, *_: object) -> None:
        held.append(connection)
        await asyncio.Event().wait()  # never reads it: the drop goes unnoticed until a write

    port = _free_port()
    server = DeviceServer(host="127.0.0.1", port=port, gateway=SatelliteGateway(pairing, on_link=holding))
    serving = asyncio.create_task(server.serve())
    await _until(lambda: _answers(port))
    url, token = f"http://127.0.0.1:{port}", await paired(pairing, SCREEN)
    first = await websockets.connect(link_url(url, SCREEN.device.id))
    await first.send(hello(SCREEN, token))
    await _until(lambda: len(held) == 1)
    first.transport.abort()  # gone, without a closing handshake
    await asyncio.sleep(0.2)
    async with websockets.connect(link_url(url, SCREEN.device.id)) as second:
        await second.send(hello(SCREEN, token))
        await _until(lambda: len(held) == 2)
        server.stop()
        await asyncio.wait_for(serving, 10)


def _gateway_client(pairing: Pairing) -> httpx.AsyncClient:
    async def linked(*_: object) -> None: ...

    server = DeviceServer(host="127.0.0.1", port=0, gateway=SatelliteGateway(pairing, on_link=linked))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://core")


async def test_pairing_over_http_hands_out_the_token_once() -> None:
    pairing = Pairing(Journal(MemoryEventLog()))
    async with _gateway_client(pairing) as client:
        asked = await client.post("/satellites/pairings", json={"manifest": MANIFEST.to_json()})
        assert asked.status_code == 201
        ticket = asked.json()
        assert ticket["status"] == "pending" and len(ticket["device_code"]) == 6
        poll = f"/satellites/pairings/{ticket['pairing_id']}"
        await pairing.identify_pending(ticket["pairing_id"])
        assert (await client.get(poll)).json() == {"status": "pending", "identify": True}
        assert (await client.get(poll)).json() == {"status": "pending"}

        await pairing.approve(ticket["device_code"])
        approved, claimed = (await client.get(poll)).json(), (await client.get(poll)).json()
    assert approved["status"] == "approved" and approved["token"].startswith("nst1_")
    assert approved["room"] == "cuisine" and "expression.emotion" in approved["capabilities"]
    assert claimed["status"] == "claimed" and "token" not in claimed


async def test_a_device_with_an_enrollment_code_is_approved_in_its_first_answer() -> None:
    pairing = Pairing(Journal(MemoryEventLog()))
    started = await pairing.start_addition(PairingMethod.PROVISIONING)
    async with _gateway_client(pairing) as client:
        body = {"manifest": MANIFEST.to_json(), "enrollment_code": started.code, "method": "enrollment.provisioning"}
        ticket = (await client.post("/satellites/pairings", json=body)).json()
        assert ticket["status"] == "approved" and "device_code" not in ticket
        state = (await client.get(f"/satellites/pairings/{ticket['pairing_id']}")).json()
        assert state["status"] == "approved" and state["token"]

        again = await client.post("/satellites/pairings", json=body)
    assert again.status_code == 403
    assert again.json() | {"detail": ""} == {"error": "enrollment_refused", "reason": "used", "detail": ""}


async def test_a_pending_device_proves_itself_with_an_enrollment_code_once() -> None:
    pairing = Pairing(Journal(MemoryEventLog()))
    started = await pairing.start_addition(PairingMethod.PROVISIONING)
    async with _gateway_client(pairing) as client:
        ticket = (await client.post("/satellites/pairings", json={"manifest": MANIFEST.to_json()})).json()
        enroll = f"/satellites/pairings/{ticket['pairing_id']}/enrollment"
        proof = {"enrollment_code": started.code, "method": "enrollment.provisioning"}
        approved = await client.post(enroll, json=proof)
        assert approved.status_code == 200 and approved.json()["status"] == "approved"
        late = await client.post(enroll, json=proof)
        assert late.status_code == 409 and late.json()["error"] == "not_pending"
        invalid = await client.post(enroll, json={"enrollment_code": started.code})
        assert invalid.status_code == 422 and invalid.json()["error"] == "invalid_request"


async def test_wrong_enrollment_codes_are_rate_limited_with_retry_after() -> None:
    pairing = Pairing(Journal(MemoryEventLog()), limiter=AttemptLimiter(per_source=1))
    async with _gateway_client(pairing) as client:
        body = {"manifest": MANIFEST.to_json(), "enrollment_code": "ZZZZZZZZ", "method": "enrollment.provisioning"}
        assert (await client.post("/satellites/pairings", json=body)).json()["reason"] == "unknown"
        limited = await client.post("/satellites/pairings", json=body)
    assert limited.status_code == 429 and limited.json()["error"] == "too_many_attempts"
    assert int(limited.headers["retry-after"]) == limited.json()["retry_after_s"] >= 1


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ({"manifest": {"protocol": "nestor.satellite/1"}}, "invalid_request"),
        ({"manifest": {**MANIFEST.to_json(), "protocol": "nestor.satellite/99"}}, "protocol_unsupported"),
        (MANIFEST.to_json(), "invalid_request"),
    ],
    ids=["no device", "another protocol version", "a bare manifest"],
)
async def test_an_invalid_request_is_refused(body: dict[str, Any], error: str) -> None:
    async with _gateway_client(Pairing(Journal(MemoryEventLog()))) as client:
        answer = await client.post("/satellites/pairings", json=body)
    assert (answer.status_code, answer.json()["error"]) == (422, error)


async def test_too_many_waiting_devices_are_told_to_come_back_later() -> None:
    async with _gateway_client(Pairing(Journal(MemoryEventLog()), max_pending=1)) as client:
        await client.post("/satellites/pairings", json={"manifest": MANIFEST.to_json()})
        other = {**MANIFEST.to_json(), "device": {"id": "x", "model": "esp32", "room": "salon"}}
        answer = await client.post("/satellites/pairings", json={"manifest": other})
    assert answer.status_code == 429 and answer.json()["error"] == "too_many_pending" and answer.headers["retry-after"]


def test_the_channel_says_where_satellites_reach_it() -> None:
    def channel(host: str, port: int, public_url: str | None = None, *, hosting: bool = True) -> SatellitesChannel:
        satellites = SatellitesChannel("satellites", host=host, port=port, public_url=public_url)
        if hosting:
            journal = Journal(MemoryEventLog())
            satellites.host_satellites(
                Pairing(journal), journal, WakeWords(journal, MemoryBlobStore(), default="Richie")
            )
        return satellites

    assert channel("0.0.0.0", 8471).satellite_url("nestor.local") == "http://nestor.local:8471"
    assert channel("::", 8471).satellite_url("fd00::4") == "http://[fd00::4]:8471"
    assert channel("192.168.1.4", 7870).satellite_url("nestor.local") == "http://192.168.1.4:7870"
    assert channel("0.0.0.0", 8471, "https://n.example.org/").satellite_url("x") == "https://n.example.org"
    assert channel("0.0.0.0", 8471, hosting=False).satellite_url("nestor.local") is None
