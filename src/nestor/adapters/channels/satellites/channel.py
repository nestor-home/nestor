"""The satellites channel: paired devices people talk with, in writing, aloud or both.

Each device holds a link (`link`) through which it types and shows text; a device allowed audio also
speaks through the voice (`voice`, only when configured). A device's conversation is its room's,
`<channel>:<room>`, whatever the medium: a typed follow-up to a spoken question stays in it. A device is a
place, not an account: whoever is there may speak, and who it is comes from their voice or their words.

- A typed turn is answered in writing on a device allowed `text.display`, otherwise aloud (T3).
- A device's own tools (`device.tools`) are offered in its room's conversation (`tools`).
- A turn names the device it came from (`InboundMessage.device`): that device is its surface, what it was allowed to
  do, whether it listens, the signals it shows (`device.acknowledge`), which go to it. The tools are the room's
  devices'. The answer goes where the conversation is: the room's.
- An unprompted message in writing goes to every device of the room that shows text; aloud, to the
  most recent voice session of the room.
"""

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from nestor.adapters.channels.satellites.gateway import Connection, SatelliteGateway
from nestor.adapters.channels.satellites.link import SatelliteLink
from nestor.adapters.channels.satellites.server import DeviceServer
from nestor.adapters.channels.satellites.tools import DeviceTools
from nestor.core import Capability, ContractError, ProviderError
from nestor.modules.behavior import EXPRESSION, HEAD_MOTION
from nestor.modules.channels import (
    Address,
    Assistant,
    Attachment,
    Channel,
    InboundMessage,
    Medium,
    MessageEnd,
    Signal,
    Surface,
)
from nestor.modules.cognition.tools import ToolProvider
from nestor.modules.journal import Journal, Subscription
from nestor.modules.satellites import (
    ACKNOWLEDGE,
    AUDIO,
    AUDIO_CAPTURE,
    AUDIO_PLAYBACK,
    DIRECT,
    MEDIA_INDICATOR,
    PERSON_DETECTION,
    TEXT_DISPLAY,
    TEXT_INPUT,
    VIDEO_CAPTURE,
    IceServers,
    Manifest,
    MediaEnd,
    Pairing,
    Satellite,
    SatelliteHost,
    WakeModelAdded,
    WakeModelRemoved,
    WakeWords,
    WakeWordSet,
    wire,
)

if TYPE_CHECKING:
    from nestor.adapters.channels.satellites.media import SatelliteMedia
    from nestor.adapters.channels.satellites.voice.audio import SatelliteVoice

logger = logging.getLogger(__name__)

PROVIDER = "satellites"
VOICE = frozenset({AUDIO_CAPTURE, AUDIO_PLAYBACK})  # what a device does only when the core talks with it
ABILITIES = {  # what a device allowed a capability lets the assistant do there, as the model is told
    AUDIO_PLAYBACK: "speak aloud",
    AUDIO_CAPTURE: "hear the room",
    TEXT_DISPLAY: "show text",
    TEXT_INPUT: "read what people type on it",
    HEAD_MOTION: "move its head",
    EXPRESSION: "show emotions with its body",
    VIDEO_CAPTURE: "see the room through a camera",
    PERSON_DETECTION: "notice people nearby",
}


class SatellitesChannel(Channel, SatelliteHost):
    """`serve` runs the HTTP server and answers every device until closed. Without a voice, devices are
    allowed no audio on their link, whatever their pairing granted."""

    name = "satellites"
    brand = "satellites"

    def __init__(
        self,
        channel_id: str,
        *,
        host: str = "localhost",
        port: int,
        public_url: str | None = None,
        voice: "SatelliteVoice | None" = None,
        ice: IceServers = DIRECT,
        style: str = "",
        send_timeout_s: float = 30.0,
        conversation_ends_after_s: float | None = None,
    ) -> None:
        super().__init__(channel_id, conversation_ends_after_s=conversation_ends_after_s)
        self.media = frozenset({Medium.WRITTEN, Medium.SPOKEN}) if voice else frozenset({Medium.WRITTEN})
        self.style = style
        self._host, self._port, self._public_url = host, port, public_url
        self._voice = voice
        self._ice = ice
        self._send_timeout_s = send_timeout_s
        self._assistant: Assistant | None = None
        self._hosting: tuple[Pairing, Journal, WakeWords] | None = None
        self._links: dict[str, SatelliteLink] = {}  # device id → its current link
        self._media = _media(self._links, voice, ice)
        self._tools = DeviceTools(channel_id, self._links)
        self._gateway: SatelliteGateway | None = None
        self._server: DeviceServer | None = None
        self._closed = asyncio.Event()

    def host_satellites(self, pairing: Pairing, journal: Journal, wake_words: WakeWords) -> None:
        self._hosting = (pairing, journal, wake_words)

    def satellite_url(self, seen_as: str) -> str | None:
        if self._hosting is None:
            return None
        if self._public_url:
            return self._public_url.rstrip("/")
        host = seen_as if self._host in ("0.0.0.0", "::", "") else self._host
        return f"http://{f'[{host}]' if ':' in host else host}:{self._port}"

    def allowed(self, satellite: Satellite) -> frozenset[Capability]:
        """What a paired device is granted on its link: its pairing's capabilities the core can serve. Audio serves
        the voice and calls (without a voice, `welcome` says the core does not talk: no voice offers); filming and
        its indicator only media. Its link adds `device.tools` when its `hello` declares tools."""
        served = {VIDEO_CAPTURE: bool(self._media), MEDIA_INDICATOR: bool(self._media)}
        served |= dict.fromkeys(AUDIO, bool(self._voice or self._media))
        return frozenset(c for c in satellite.capabilities if served.get(c, True))

    def tool_providers(self) -> Sequence[ToolProvider]:
        if self._voice is None:
            return (self._tools,)
        from nestor.adapters.channels.satellites.voice.closing import ConversationClosing

        return (self._tools, ConversationClosing(self._voice))

    async def serve(self, assistant: Assistant) -> None:
        if self._hosting is None:
            raise ContractError("the runtime hosts satellites before serving the channel")
        self._assistant = assistant
        if self._voice is not None:
            calling = self._media.calling if self._media else None
            self._voice.serve(assistant, self._links, ice=self._ice, calling=calling)
        if self._closed.is_set():
            return
        offer = self._media.device_offer if self._media else None
        pairing, journal, wake_words = self._hosting
        gateway = SatelliteGateway(
            pairing,
            on_link=self._linked,
            allowed=self.allowed,
            audio=self._voice,
            media=offer,
            wake_model=wake_words.model_file,
        )
        self._gateway = gateway
        self._server = DeviceServer(host=self._host, port=self._port, gateway=gateway)
        logger.info("satellites: %s serving on http://%s:%d", self.channel_id, self._host, self._port)
        changes = journal.subscribe(WakeWordSet, WakeModelAdded, WakeModelRemoved)
        telling = asyncio.create_task(self._tell_wake_word(changes, wake_words), name="satellites wake word")
        try:
            await self._server.serve()
        finally:
            changes.close()
            await telling

    def surface(self, address: Address, medium: Medium, device: str | None = None) -> Surface:
        """The device a turn came from (`device`), or every device linked in the room `address` names: what they are
        called, what they were allowed to do, whether they listen, and the tools the room's devices offer. The device
        of a turn shows its signals when it was allowed `device.acknowledge`; a room as a whole shows none."""
        room = address.conversation
        if device is None:
            in_room = (link for link in self._links.values() if link.satellite.room == room)
            links = sorted(in_room, key=lambda link: link.satellite.id)
        else:  # gone since, or moved to another room: nothing of it there
            links = [link] if (link := self._links.get(device)) and link.satellite.room == room else []
        names = [link.satellite.name or link.satellite.model for link in links]
        does = {c for link in links for c in link.allowed if link.voice or c not in VOICE}
        state = [
            f"{name + ': ' if len(links) > 1 else ''}{'listening' if link.wake.awake else 'not listening'}"
            for name, link in zip(names, links, strict=True)
            if link.voice and AUDIO_CAPTURE in link.allowed
        ]
        return replace(
            super().surface(address, medium),
            name=", ".join(names) or "a satellite",
            room=room,
            shared=True,
            abilities=tuple(phrase for capability, phrase in ABILITIES.items() if capability in does),
            tools=self._tools.names(room),
            state=tuple(state) if links else ("no device connected",),
            signals=frozenset(Signal) if device and links and ACKNOWLEDGE in links[0].allowed else frozenset(),
        )

    @property
    def rooms(self) -> frozenset[str]:
        """Rooms where someone can hear the assistant right now."""
        return self._voice.rooms if self._voice else frozenset()

    def reachable(self, to: Address, medium: Medium) -> bool:
        if to.channel != self.channel_id:
            return False
        if medium is Medium.SPOKEN:
            return self._voice is not None and self._voice.reachable(to)
        return bool(self._showing(to.conversation))

    async def send(
        self, to: Address, text: str, medium: Medium, attachments: tuple[Attachment, ...], *, listen: bool = False
    ) -> None:
        """Says or shows `text`; a satellite shows no file."""
        self.check_serves(to, medium)
        if medium is Medium.SPOKEN:
            assert self._voice is not None
            await self._voice.say(to, text, self._send_timeout_s, listen=listen)
            return
        showing = self._showing(to.conversation)
        if not showing:
            raise ProviderError(PROVIDER, f"no screen is connected in {to}", transient=True)
        for link in showing:
            link.show(text)

    def media_relay(self) -> "SatelliteMedia | None":
        """What watching and calling through the devices go through: `None` without aiortc (the `media` extra)."""
        return self._media

    async def close(self) -> None:
        self._closed.set()
        if self._media is not None:
            await self._media.close()
        if self._voice is not None:
            await self._voice.close()
        if self._gateway is not None:
            await self._gateway.close()  # links learn the core stops (1001) before the server goes
        if self._server is not None:
            self._server.stop()

    async def _tell_wake_word(self, changes: Subscription, words: WakeWords) -> None:
        """Each time the household's wake word changes, tell every linked device allowed `audio.capture` (W7)."""
        told = words.current
        async for _ in changes:
            if (wake := words.current) == told:  # a change in two events (a word that drops its model) is told once
                continue
            told, intent = wake, wire.WakeWordIntent.of(wake)
            for link in self._links.values():
                if AUDIO_CAPTURE in link.allowed:
                    link.send(intent)

    def _showing(self, room: str) -> list[SatelliteLink]:
        return [link for link in self._links.values() if link.satellite.room == room and TEXT_DISPLAY in link.allowed]

    async def _linked(self, connection: Connection, satellite: Satellite, manifest: Manifest) -> None:
        assert self._hosting is not None
        pairing, journal, wake_words = self._hosting
        if previous := self._links.get(satellite.id):  # replaced: the gateway closed it, its end is told first
            await previous.ended.wait()
        link = SatelliteLink(
            connection,
            satellite,
            manifest,
            journal,
            wake_words=wake_words,
            voice=self._voice is not None,
            ice=self._ice,
            reported=lambda status: pairing.reported(satellite.id, status),
            awaits_answers=lambda: (pairing.satellite(satellite.id) or satellite).awaits_answers,
        )
        self._links[satellite.id] = link
        try:
            with pairing.online(satellite.id, link, manifest):
                await link.run(self._typed)
        finally:
            if self._links.get(satellite.id) is link:
                del self._links[satellite.id]
                if self._media is not None:
                    revoked = pairing.satellite(satellite.id) is None  # it left because its access did
                    await self._media.left(satellite.id, MediaEnd.ACCESS_CHANGED if revoked else MediaEnd.DEVICE_LEFT)
            if self._voice is not None:  # replaced too: its session follows this link's wake, asleep for good
                await self._voice.hang_up(link)

    async def _typed(self, link: SatelliteLink, text: str) -> None:
        """A typed turn: answered in writing where it shows text, otherwise aloud (T3); its signals shown by the
        device it was typed on, when it was allowed to."""
        assert self._assistant is not None
        address = Address(self.channel_id, link.satellite.room)
        shows = TEXT_DISPLAY in link.allowed
        if not shows and not (self._voice and self._voice.reachable(address)):
            logger.warning("satellites: %s typed, but can neither show nor say an answer", link.satellite.id)
            return
        medium = Medium.WRITTEN if shows else Medium.SPOKEN
        # answered aloud, it is the room's voice that answers: the device typed on is not where the assistant speaks
        device = link.satellite.id if shows else None
        reply = self._assistant.respond(
            InboundMessage(address=address, sender=None, text=text, medium=medium, device=device)
        )
        written: list[str] = []
        said: list[str] = []
        async for part in reply:  # each message shown as soon as it ends, as a messaging channel does
            if isinstance(part, Signal):
                if ACKNOWLEDGE in link.allowed:
                    link.signal(part)
            elif isinstance(part, MessageEnd):
                message, written = "".join(written).strip(), []
                if message and shows:
                    link.show(message, final=part.last)
                elif message:
                    said.append(message)
            elif isinstance(part, str):
                written.append(part)
        if not shows and (spoken := " ".join(said)):
            assert self._voice is not None
            await self._voice.say(address, spoken, self._send_timeout_s)


def _media(links: dict[str, SatelliteLink], voice: "SatelliteVoice | None", ice: IceServers) -> "SatelliteMedia | None":
    """The media relay, when aiortc is installed (the `media` extra); a call ends the device's voice session."""
    try:
        from nestor.adapters.channels.satellites.media import SatelliteMedia
    except ImportError:
        logger.info("satellites: install the media extra to watch and call through devices")
        return None
    return SatelliteMedia(links, ice=ice, on_call=voice.hang_up if voice else None)
