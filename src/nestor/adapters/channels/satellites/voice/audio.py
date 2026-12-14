"""The audio of linked satellites: each device allowed audio offers WebRTC once welcomed, and its
voice session runs on that connection until it or its link ends (A1-A3).

A session's address is `<channel>:<room>`, the device's paired room, so a conversation continues
across reconnections and with what is typed there. Whoever is in the room may speak; who it is comes from
their voice when voices are recognised. Unprompted messages go to the most recent session of a room.
"""

import asyncio
import contextlib
import logging
from collections.abc import Callable, Mapping
from typing import Any

from pipecat.transports.base_transport import BaseTransport, TransportParams
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport

from nestor.adapters.channels.satellites.gateway import AudioOffers
from nestor.adapters.channels.satellites.link import RemoteBody, SatelliteLink
from nestor.adapters.channels.satellites.rtc import Reached, established
from nestor.adapters.channels.satellites.voice.session import SessionSettings, VoiceSession
from nestor.adapters.channels.satellites.voice.speech import Speech
from nestor.adapters.channels.satellites.voice.webrtc import PeerConnections
from nestor.core import ContractError, ProviderError
from nestor.modules.channels import Address, Assistant
from nestor.modules.satellites import ACKNOWLEDGE, DIRECT, TEXT_DISPLAY, IceServers, Sleep, wire

logger = logging.getLogger(__name__)

PROVIDER = "voice"


class SatelliteVoice(AudioOffers):
    """`serve` lends it the assistant, the channel's links and ICE servers; then each answered offer runs a voice
    session once its connection, gathering with those servers (R2), is up (`ESTABLISH_S`)."""

    def __init__(self, channel_id: str, *, speech: Speech, settings: SessionSettings) -> None:
        self.speech = speech
        self._channel_id = channel_id
        self._settings = settings
        self._assistant: Assistant | None = None
        self._peers = PeerConnections()
        self._ice = DIRECT
        self._links: Mapping[str, SatelliteLink] = {}  # device id → its link, while it is up
        self._owners: dict[str, str] = {}  # peer connection id → device id
        self._sessions: dict[str, VoiceSession] = {}  # device id → its current session
        self._by_transport: dict[BaseTransport, VoiceSession] = {}
        self._closed = False
        self._running: set[asyncio.Task[None]] = set()
        self._calling: Callable[[str], bool] = lambda _device_id: False

    def serve(
        self,
        assistant: Assistant,
        links: Mapping[str, SatelliteLink],
        *,
        ice: IceServers,
        calling: Callable[[str], bool] | None = None,
    ) -> None:
        """Answer with `assistant` the devices whose link is up in `links` (device id → its link), their connections
        gathering with `ice`, but those in a call (`calling`): nothing of a call reaches the assistant."""
        self._assistant, self._links, self._ice = assistant, links, ice
        if calling is not None:
            self._calling = calling

    async def hang_up(self, link: SatelliteLink) -> None:
        """The device's `link` ended, or a call takes its audio: the voice session of that link ends (A3), and the
        device's answered offers are forgotten unless a newer link of it took over (they are that link's)."""
        device = link.satellite.id
        if self._links.get(device) in (None, link):
            self._owners = {pc: owner for pc, owner in self._owners.items() if owner != device}
        if (session := self._sessions.get(device)) and session.wake is link.wake:
            await session.stop()

    async def offer(self, device_id: str, body: dict[str, Any]) -> dict[str, Any]:
        link = self._link(device_id, body.get("pc_id"))

        async def connected(connection: SmallWebRTCConnection) -> None:
            task = asyncio.create_task(self._run(connection, link), name=f"voice {link.satellite.id}")
            self._running.add(task)
            task.add_done_callback(self._running.discard)

        answer = await self._peers.answer(body, connected, self._ice)
        self._owners[answer["pc_id"]] = device_id
        return answer

    async def patch(self, device_id: str, body: dict[str, Any]) -> None:
        self._link(device_id, body["pc_id"])
        await self._peers.patch(body)

    @property
    def rooms(self) -> frozenset[str]:
        """Rooms where someone can hear the assistant right now."""
        return frozenset(s.address.conversation for s in self._sessions.values())

    def reachable(self, to: Address) -> bool:
        return any(s.address == to for s in self._sessions.values())

    def listening(self, at: Address) -> bool:
        """Whether a conversation is open aloud at `at`: a device of that room is awake."""
        return any(s.address == at and s.wake.awake for s in self._sessions.values())

    async def end(self, at: Address) -> None:
        """Close the conversation open aloud at `at`: each awake device of the room sleeps once its reply is played."""
        await asyncio.gather(*(s.end() for s in self._sessions.values() if s.address == at))

    async def say(self, to: Address, text: str, timeout_s: float, *, listen: bool = False) -> None:
        """Speak an unprompted message in a room once nobody is speaking there; `listen`: said to the person known to
        be there, who may answer a question it ends with without waking the device."""
        sessions = [s for s in self._sessions.values() if s.address == to]
        if not sessions:
            raise ProviderError(PROVIDER, f"nobody is connected in {to}", transient=True)
        try:
            async with asyncio.timeout(timeout_s):
                await sessions[-1].say(text, listen=listen)
        except TimeoutError:
            raise ProviderError(PROVIDER, f"nobody stopped speaking in {to}", transient=True) from None

    async def close(self) -> None:
        """End every session (their pending messages fail) and refuse new ones."""
        self._closed = True
        await asyncio.gather(*(session.stop() for session in self._sessions.values()))
        await self._peers.close()
        await asyncio.gather(*self._running, return_exceptions=True)

    async def converse(self, transport: BaseTransport, link: SatelliteLink) -> None:
        """Run the voice session of a linked device on `transport` until it ends (the device leaves,
        `leave`, a newer session of the device, closing); nothing once closed."""
        if self._assistant is None:
            raise ContractError("serve the satellites channel before a voice session starts")
        if self._closed:
            return
        device = link.satellite
        handed = False  # a newer connection of the same link takes over (R1): its audio never went down
        if previous := self._sessions.pop(device.id, None):  # its own end leaves the device to this one
            await previous.stop()
            if handed := previous.wake is link.wake:
                await link.wake.sleep(Sleep.LOST)  # what the earlier connection heard is not this one's
            else:
                await previous.wake.audio(False)  # its earlier connection is gone: the device sleeps (W4)
        body = RemoteBody(link)
        shown = link.show if TEXT_DISPLAY in link.allowed else None
        signal = link.signal if ACKNOWLEDGE in link.allowed else None
        session = VoiceSession(
            transport,
            speech=self.speech,
            assistant=self._assistant,
            address=Address(self._channel_id, device.room),
            device=device.id,
            settings=self._settings,
            wake=link.wake,
            body=body,
            shown=shown,
            signal=signal,
        )
        self._sessions[device.id] = session
        self._by_transport[transport] = session
        if not handed:
            await link.wake.audio(True)
        try:
            await session.run()
        finally:
            await body.close()
            del self._by_transport[transport]
            if self._sessions.get(device.id) is session:
                del self._sessions[device.id]
                await link.wake.audio(False)

    async def leave(self, transport: BaseTransport) -> None:
        """The client behind `transport` left: its session ends."""
        if session := self._by_transport.get(transport):
            await session.stop()

    def _link(self, device_id: str, pc_id: str | None) -> SatelliteLink:
        link = self._links.get(device_id)
        if link is None:
            raise PermissionError("this device has no link up")
        if self._calling(device_id):
            raise PermissionError("this device is in a call")
        if pc_id is not None and self._owners.get(pc_id) != device_id:
            raise PermissionError("this peer connection belongs to no session of this device")
        return link

    async def _run(self, connection: SmallWebRTCConnection, link: SatelliteLink) -> None:
        """One audio connection of a linked device, once it is up: it replaces the previous (reconnection). One that is
        not up in time is journaled unreachable and dropped."""
        try:
            match await established(connection.pc):
                case Reached.CLOSED:  # closed here before it was up: the core stops, or the device renegotiated
                    return
                case Reached.UNREACHABLE:
                    logger.warning(
                        "satellite %s: its audio was not up within %g s", link.satellite.id, wire.ESTABLISH_S
                    )
                    await link.wake.unreachable()
                    return
            transport = SmallWebRTCTransport(connection, TransportParams(audio_in_enabled=True, audio_out_enabled=True))

            async def disconnected(_transport: BaseTransport, _client: object) -> None:
                await self.leave(transport)

            transport.add_event_handler("on_client_disconnected", disconnected)
            await self.converse(transport, link)
        finally:
            self._owners.pop(connection.pc_id, None)
            with contextlib.suppress(Exception):
                await connection.disconnect()
