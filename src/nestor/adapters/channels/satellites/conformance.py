"""Black-box conformance of a satellite driver to `nestor.satellite/1`.

`check_satellite` runs a fake core (the real pairing service and satellite gateway, with no assistant
behind them) and launches the driver against it once per scenario. A driver is a Python coroutine
function taking a `Launch`, or a command where `{url}` is replaced by the core's URL and `{state}` by
a fresh folder for its token. The enrollment code is handed over in `NESTOR_PAIRING_URI` (environment
of a command, `Launch.pairing_uri` of a coroutine), the way a person would configure a headless
device. Each check names the rule of the standard (https://nestorhome.dev/docs/satellites/protocol/) it
proves; checks and what was seen instead are `Message`s of the `conformance.ftl` catalogue.
`nestor satellites conformance` runs the suite on a command and prints them.

1. device code (P1, P2, P8, I1, I2, L1-L5, T2, U1, U2, A1, A2, W1, W4, W5, W7, W8): it declares
   `enrollment.provisioning`, asks to pair, keeps polling after a pending identify, claims its token once a person types
   its code, opens its link with a `hello`, acknowledges each intent (`intent.identify` when it declared
   `device.identify`, `intent.acknowledge` of each meaning when it declared `device.acknowledge`, `intent.attention` of
   each level when it declared `audio.capture`, `intent.text` when it declared `text.display`, `intent.update`
   when it declared `device.update`), reports its software and never installs a version it did not report when it
   declared `device.update`, exchanges audio when it declared some, reconnects with the same token after the core closes
   its link, and pairs again once its token is refused. Its microphone goes through the wake cycle: only silence from
   its welcome (W1), `intent.listen` ignored while it played nothing (W5), its microphone once told to listen right
   after the core's voice ended, and silence again once told to sleep (W4, W5). Allowed `audio.capture`, it says how it
   listens for the household's wake word once welcomed, acknowledges a new word with its variants and listens for it,
   and given a model in a format no device reads, never fetches it and names the format in its error (W7);
2. enrollment code (P3, P4, A1): configured with a pairing URI that grants no audio, it pairs at once,
   with no code typed, and offers no audio;
3. refused codes, wrong, expired and already used (P5): it presents a refused code once, never
   again, and falls back to a device code so a person can still pair it;
4. rate limit (P6): told to wait (429, `Retry-After`), it waits, then pairs.

A device that exchanges audio, films or can be called gathers its WebRTC candidates with the servers the core gives it
(R1): the suite runs a TURN server, gives the device credentials of its own in `welcome.ice`, then others in
`intent.ice` once its voice was checked and it rests, and checks that each of its offers carries a candidate that
server relays for the credentials given last before it gathered. A device with audio makes its voice again with those
servers, at once since nothing engages it. The suite's own media connection is relayed only, through that server.

A device that films or can be called is also checked in the first scenario (M1, M2): it opens no media connection
unless asked, opens one when asked with what was asked (its camera's video, for a call its microphone while it plays
what the core sends), sends a still picture when asked, and ends the connection when told and at the session's longest
duration. A device that offers tools (D1, D2) answers a call of the first one it declares with one result for that call,
in time, and a call of a tool it never declared with an error.

Checking audio needs the `voice` extra (WebRTC), media and R1 the `media` extra (aiortc); the rest needs neither.

    report = await check_satellite(["./my-driver", "--core", "{url}", "--token-file", "{state}/token"])
    assert report.passed, report.failures()
"""

import asyncio
import contextlib
import json
import os
import secrets
import socket
import subprocess
import tempfile
import time
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import Request, WebSocket

from nestor.adapters.channels.satellites.gateway import AudioOffers, Close, Connection, SatelliteGateway, close_socket
from nestor.adapters.channels.satellites.server import DeviceServer
from nestor.adapters.channels.satellites.wake import CONFIRM_S
from nestor.core import Capability, ContractError, utc_now
from nestor.core.i18n import Message
from nestor.modules.behavior import EXPRESSION, HEAD_MOTION
from nestor.modules.journal import Journal
from nestor.modules.satellites import (
    AUDIO,
    AUDIO_CAPTURE,
    AUDIO_PLAYBACK,
    CORE_PEER,
    DIRECT,
    IDENTIFY,
    PERSON_DETECTION,
    SPEECH_ACTIVITY,
    TEXT_DISPLAY,
    TEXT_INPUT,
    UPDATE,
    VIDEO_CAPTURE,
    WEBRTC,
    AttemptLimiter,
    Device,
    IceServers,
    Manifest,
    Online,
    Pairing,
    PairingMethod,
    PairingState,
    PairingStatus,
    PairingTicket,
    Satellite,
    SleepReason,
    Software,
    Wake,
    WakeEngine,
    pairing_uri,
    wire,
)
from nestor.modules.satellites.codes import ALPHABET
from nestor.testing.journal import MemoryEventLog
from nestor.testing.satellites import WAKE_WORD, Findings, ProtocolProbe, SatelliteSession

# What the enrolled device may do: anything it declares but audio (A1: it must not offer any).
SILENT = (TEXT_INPUT, TEXT_DISPLAY, SPEECH_ACTIVITY, PERSON_DETECTION, EXPRESSION, HEAD_MOTION, IDENTIFY, UPDATE)
AUDIO_RATE = 48000
PAIRING_URI = "NESTOR_PAIRING_URI"
IDENTIFY_WAIT_S = 5.0  # how long the person waits for a pending device to see its identify
NO_AUDIO_WAIT_S = 2.0  # how long a device allowed no audio is watched for an offer
SILENCE_WATCH_S = 1.5  # how long a microphone is watched for sound where it must send only silence
SLEEP_GRACE_S = 1.0  # what a device may take to stop its microphone once told to sleep
LOUD = 500  # peak, in 16-bit samples, above which a frame carries sound rather than silence
TONE_S = 1.0  # the core's voice the device plays before it is asked to listen
REPORT_WAIT_S = 8.0  # a receiver report: RTCP's interval for audio is 5 s, drawn between 2.5 and 7.5 s (RFC 3550)
MEDIA_MAX_S = 8  # the longest the checked media session lasts, room for gathering before the offer: it ends it (M2)
MEDIA_OFFER_WAIT_S = 30.0  # a device's media offer: ICE gathering alone takes seconds on some hosts
NEW_WAKE_WORD = "Hey Nestor"  # the word the check changes to (W7)
NEW_VARIANTS = ("Hey Nester", "Hay Nestor")  # their variants (W7)
UNSUPPORTED_FORMAT = "nestor-conformance-unknown"  # a model format no device has an engine for (W7)
UNREADABLE_MODEL = wire.WakeModelFile(format=UNSUPPORTED_FORMAT, sha256="0" * 64, size=1)  # never served (W7)
UNDECLARED_TOOL = "nestor_conformance_unknown"  # a tool no device declares (D2)
TURN_SECRET = "nestor-conformance"  # shared with the suite's TURN server
RENEWED_TTL_S = 7200  # the credentials of `intent.ice`: their expiry tells them from the welcome's (R1)
RENEWAL_GRACE_S = 5.0  # an offer gathered just before `intent.ice` reached the device still takes the earlier servers


@dataclass(frozen=True, slots=True)
class Launch:
    """What a driver is started with: the core, the enrollment code if a person gave one, and a fresh
    folder where it may keep its token."""

    url: str
    pairing_uri: str | None
    state: Path


type Driver = Callable[[Launch], Coroutine[Any, Any, None]] | Sequence[str]


@dataclass(slots=True)
class _Attempt:
    at: float
    code: str | None
    manifest: Manifest


class _Clock:
    def __init__(self) -> None:
        self.offset = timedelta()

    def __call__(self) -> datetime:
        return utc_now() + self.offset


class _WatchedPairing(Pairing):
    """The pairing service, watched: every request and poll is noted, and the household member who
    types the device code (when `approve_after_s` is set) and asks a pending device to identify."""

    def __init__(self, *, approve_after_s: float | None, limiter: AttemptLimiter | None = None) -> None:
        self.clock = _Clock()
        super().__init__(Journal(MemoryEventLog()), limiter=limiter, clock=self.clock)
        self._approve_after_s = approve_after_s
        self.attempts: list[_Attempt] = []
        self.requested = asyncio.Event()
        self.fell_back = asyncio.Event()  # a request without a code came after one with a code
        self.claimed = asyncio.Event()
        self.polled_after_identify = asyncio.Event()
        self.identify_seen = False  # the device received the pending identify in a poll answer
        self.limit_first_code = False  # rate-limit the first enrollment code, wherever it comes from
        self._approvals: set[asyncio.Task[None]] = set()

    async def request(
        self,
        manifest: Manifest,
        *,
        enrollment_code: str | None = None,
        method: PairingMethod | None = None,
        source: str = "unknown",
    ) -> PairingTicket:
        self.attempts.append(_Attempt(time.monotonic(), enrollment_code, manifest))
        if enrollment_code is not None and self.limit_first_code:
            self.limit_first_code = False
            self._limiter.failed(source, self.clock())  # as if someone had just tried a wrong code from there
        if enrollment_code is None and any(a.code for a in self.attempts):
            self.fell_back.set()
        self.requested.set()
        ticket = await super().request(manifest, enrollment_code=enrollment_code, method=method, source=source)
        if ticket.device_code is not None and self._approve_after_s is not None:
            task = asyncio.create_task(self._person(ticket, manifest))
            self._approvals.add(task)
            task.add_done_callback(self._approvals.discard)
        return ticket

    def poll(self, pairing_id: str) -> PairingState:
        state = super().poll(pairing_id)
        if state.identify:
            self.identify_seen = True
        elif self.identify_seen and state.status is PairingStatus.PENDING:
            self.polled_after_identify.set()
        if state.token is not None:
            self.claimed.set()
        return state

    async def _person(self, ticket: PairingTicket, manifest: Manifest) -> None:
        """Asks a device that can identify to do so, waits until it polled past it (or a while), then
        types its code."""
        assert self._approve_after_s is not None and ticket.device_code is not None
        if IDENTIFY in manifest.names:
            await self.identify_pending(ticket.id)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.polled_after_identify.wait(), IDENTIFY_WAIT_S)
        await asyncio.sleep(self._approve_after_s)
        await self.approve(ticket.device_code, pairing_id=ticket.id)


class _Link(SatelliteSession, Online):
    """A device's link, as the probe sees it: the messages after its accepted `hello`. The probe sends
    the intents itself: the pairing service only learns the device is online. The socket is read all along (`pump`),
    whether a check waits for a message or not: a server pauses reading a socket whose messages wait to be taken,
    and would miss the device's answers to its pings (L4)."""

    def __init__(
        self, socket: WebSocket, satellite: Satellite, allowed: frozenset[Capability], manifest: Manifest
    ) -> None:
        self.socket, self.satellite, self.allowed, self.manifest = socket, satellite, allowed, manifest
        self._outbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.ended = asyncio.Event()
        self.unread: list[Any] = []  # read ahead by a check, still to be judged by the probe
        self._inbox: asyncio.Queue[Any] = asyncio.Queue()  # what came, for the checks to read

    async def receive(self) -> Any:
        return self.unread.pop(0) if self.unread else await self.read()

    async def read(self) -> Any:
        """The next message off the socket, whatever was read ahead; once the link is gone, nothing more comes."""
        return await self._inbox.get()

    async def pump(self) -> None:
        """Read the socket until the device leaves."""
        while True:
            try:
                received = await self.socket.receive()
            except RuntimeError:
                received = {"type": "websocket.disconnect"}
            if received["type"] == "websocket.disconnect":
                self.ended.set()
                return
            if (text := received.get("text")) is not None:
                try:
                    self._inbox.put_nowait(json.loads(text))
                except ValueError:
                    self._inbox.put_nowait(text)  # off-contract: the probe says so

    def send(self, data: dict[str, Any]) -> None:
        self._outbox.put_nowait(data)

    async def write(self) -> None:
        while True:
            data = await self._outbox.get()
            with contextlib.suppress(Exception):
                await self.socket.send_text(json.dumps(data))

    async def close(self, code: Close) -> None:
        await close_socket(self.socket, code)
        self.ended.set()

    def identify(self) -> None:
        pass

    def update(self, version: str) -> None:
        pass

    def revoke(self) -> None:
        pass


type Offered = Callable[[str, str, bool], None]  # a device's id, the SDP of an offer it made, whether for its voice


class _Audio(AudioOffers):
    """Answers audio offers with a real WebRTC peer (the `voice` extra), each connection queued for
    the checks; `None` without the extra."""

    def __init__(self, ice: IceServers, offered: Offered) -> None:
        from nestor.adapters.channels.satellites.voice.webrtc import PeerConnections

        self._peers, self._ice = PeerConnections(), ice
        self._offered = offered
        self.connections: asyncio.Queue[Any] = asyncio.Queue()

    async def offer(self, device_id: str, body: dict[str, Any]) -> dict[str, Any]:
        self._offered(device_id, str(body.get("sdp", "")), True)

        async def connected(connection: Any) -> None:
            await connection.connect()
            self.connections.put_nowait(connection)

        return await self._peers.answer(body, connected, self._ice)

    async def patch(self, device_id: str, body: dict[str, Any]) -> None:
        await self._peers.patch(body)

    async def close(self) -> None:
        await self._peers.close()


def _audio(ice: IceServers, offered: Offered) -> tuple[_Audio | None, str | None]:
    """The audio checker, or the missing module that prevents it."""
    try:
        return _Audio(ice, offered), None
    except ModuleNotFoundError as missing:
        return None, (missing.name or "pipecat").partition(".")[0]


class _Media:
    """The core's side of media sessions, with aiortc (the `media` extra): it takes the device's connection for the
    session the check opened, and keeps what it receives. With a TURN server, its connection is relayed only."""

    def __init__(self, ice: IceServers, offered: Offered) -> None:
        from aiortc import RTCPeerConnection, RTCSessionDescription

        from nestor.adapters.channels.satellites.media import Forwarded
        from nestor.adapters.channels.satellites.rtc import configuration

        settings = configuration(ice.servers(CORE_PEER), relay_only=bool(ice.turn))
        self._connection = lambda: RTCPeerConnection(settings)
        self._description, self._played, self._offered = RTCSessionDescription, Forwarded, offered
        self.waiting: str | None = None  # the session the check opened
        self.connections: asyncio.Queue[tuple[Any, list[Any]]] = asyncio.Queue()
        self.unasked = 0  # offers for no session the core opened (M1)

    async def offer(self, device_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if body.get("session") != self.waiting or self.waiting is None:
            self.unasked += 1
            raise PermissionError("no session waits for this connection")
        self.waiting = None
        self._offered(device_id, str(body.get("sdp", "")), False)
        connection, tracks = self._connection(), []
        connection.on("track", tracks.append)
        await connection.setRemoteDescription(self._description(sdp=body["sdp"], type=body["type"]))
        for transceiver in connection.getTransceivers():
            if transceiver.kind == "audio":
                connection.addTrack(self._played())  # what the core plays on a device in a call: silence
        await connection.setLocalDescription(await connection.createAnswer())
        self.connections.put_nowait((connection, tracks))
        return {"sdp": connection.localDescription.sdp, "type": connection.localDescription.type}


def _media(ice: IceServers, offered: Offered) -> tuple[_Media | None, str | None]:
    """The media checker, or the missing module that prevents it."""
    try:
        return _Media(ice, offered), None
    except ModuleNotFoundError as missing:
        return None, (missing.name or "aiortc").partition(".")[0]


@dataclass(slots=True)
class _Core:
    """One fake core, serving one scenario."""

    pairing: _WatchedPairing
    url: str = ""
    links: asyncio.Queue[_Link] = field(default_factory=asyncio.Queue)
    refusals: list[tuple[Close, str]] = field(default_factory=list)
    audio_offers: int = 0  # every audio offer received, allowed or not
    audio: _Audio | None = None
    missing: str | None = None  # the module audio checks need, when missing
    media: _Media | None = None
    media_missing: str | None = None  # the module media checks need, when missing
    wake_model_fetched: bool = False  # a device asked for a wake word model: the suite never offers one it can read
    turn: Any = None  # the suite's TURN server (aiortc's aioice), when installed
    ice: IceServers = DIRECT
    given: dict[str, list[tuple[str, float]]] = field(default_factory=dict)  # device id → TURN usernames, when (R1)
    offers: int = 0  # WebRTC offers judged against R1
    astray: Message | None = None  # the first offer not gathered with the servers given last
    voiced: set[str] = field(default_factory=set)  # the TURN usernames a voice offer was relayed for

    @contextlib.asynccontextmanager
    async def serving(self) -> Any:
        with contextlib.suppress(ModuleNotFoundError):
            from nestor.adapters.channels.satellites.turn import TurnServer

            self.turn = TurnServer(TURN_SECRET)
            await self.turn.start()
            # TURN only: a STUN request from an interface that cannot reach the loopback waits seconds for nothing
            at = f"{self.turn.host}:{self.turn.port}"
            self.ice = IceServers(turn=(f"turn:{at}?transport=udp",), secret=TURN_SECRET)
        self.audio, self.missing = _audio(self.ice, self._offered)
        self.media, self.media_missing = _media(self.ice, self._offered)
        port = _free_port()
        gateway = SatelliteGateway(
            self.pairing,
            on_link=self._linked,
            audio=self.audio,
            media=self.media.offer if self.media else None,
            wake_model=self._wake_model,
            refused=lambda _device, code, why: self.refusals.append((code, why)),
        )
        server = DeviceServer(host="127.0.0.1", port=port, gateway=gateway)

        @server.app.middleware("http")
        async def count_offers(request: Request, call_next: Any) -> Any:
            if request.method == "POST" and request.url.path.endswith("/audio"):
                self.audio_offers += 1
            return await call_next(request)

        serving = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.01)
        self.url = f"http://127.0.0.1:{port}"
        try:
            yield self
        finally:
            server.stop()
            await serving
            if self.audio is not None:
                await self.audio.close()
            if self.turn is not None:
                self.turn.close()

    def servers(self, link: "_Link", ttl_s: int | None = None) -> tuple[wire.IceServer, ...]:
        """The ICE servers to give a device that may open WebRTC, noting its TURN username (R1)."""
        if not link.allowed & WEBRTC or not self.ice.turn:
            return ()
        ice = replace(self.ice, ttl_s=ttl_s) if ttl_s else self.ice
        servers = ice.servers(link.satellite.id)
        username = next(s.username for s in servers if s.username)
        self.given.setdefault(link.satellite.id, []).append((username, time.monotonic()))
        return servers

    def _offered(self, device_id: str, sdp: str, voice: bool) -> None:
        """R1: an offer carries a candidate the suite's TURN server relays for the username given last before the
        device gathered it."""
        if self.turn is None:
            return
        history = self.given.get(device_id, [])
        candidates = _relay_candidates(sdp)
        relayed = {username for username, _ in history if candidates & self.turn.relayed(username)}
        since = time.monotonic() - RENEWAL_GRACE_S
        current = {
            u for (u, _), after in zip(history, [*history[1:], None], strict=True) if after is None or after[1] >= since
        }
        self.offers += 1
        if voice:
            self.voiced |= relayed
        if not relayed & current and self.astray is None:
            last = history[-1][0] if history else ""
            self.astray = Message.of("conformance-no-relay-candidate", username=last)

    async def _wake_model(self, _sha256: str) -> bytes | None:
        self.wake_model_fetched = True
        return None

    async def _linked(self, connection: Connection, satellite: Satellite, manifest: Manifest) -> None:
        link = _Link(connection.socket, satellite, connection.allowed, manifest)
        writer, reader = asyncio.create_task(link.write()), asyncio.create_task(link.pump())
        try:
            with self.pairing.online(satellite.id, link, manifest):
                self.links.put_nowait(link)
                await link.ended.wait()
        finally:
            writer.cancel()
            reader.cancel()


class FakeCore:
    def __init__(self, *, deadline_s: float = 10.0, approve_after_s: float = 0.5):
        self.deadline_s = deadline_s
        self.probe = ProtocolProbe()
        self._approve_after_s = approve_after_s

    async def check(self, driver: Driver) -> Findings:
        findings = Findings()
        await self._device_code(driver, findings)
        if not findings.passed:
            return findings  # the other scenarios build on pairing and linking
        await self._enrollment(driver, findings)
        for refusal in ("wrong", "expired", "used"):
            await self._refused(driver, findings, refusal)
        await self._rate_limited(driver, findings)
        return findings

    async def _device_code(self, driver: Driver, findings: Findings) -> None:
        core = _Core(_WatchedPairing(approve_after_s=self._approve_after_s))
        async with core.serving(), _running(driver, core.url, None, findings):
            pairing = core.pairing
            if not findings.add(Message.of("conformance-asks-to-pair"),
                                await _within(pairing.requested.wait(), self.deadline_s)):  # fmt: skip
                return
            manifest = pairing.attempts[0].manifest
            findings.add(
                Message.of("conformance-declares-provisioning"), PairingMethod.PROVISIONING in manifest.pairing_methods
            )
            if not findings.add(Message.of("conformance-claims-token"),
                                await _within(pairing.claimed.wait(), self.deadline_s)):  # fmt: skip
                return
            if IDENTIFY in manifest.names:
                findings.add(Message.of("conformance-polls-after-identify"),
                             pairing.identify_seen and pairing.polled_after_identify.is_set(),
                             Message.of("conformance-never-polled-after-identify"))  # fmt: skip
            first = await self._next(core, findings, Message.of("conformance-connects"))
            if first is None:
                return
            self.probe.welcome(first, first.satellite, first.allowed, core.servers(first))
            await self._check_wake_word(core, first, findings)
            if not await self._check_audio(core, first, findings):
                self._renew_ice(core, first)  # the media session takes these (R1)
            await self._check_media(core, first, findings)
            if core.offers:
                findings.add(Message.of("conformance-gathers-with-core-ice"), *_held(core.astray))
            await self._check_tools(first, findings)
            await self.probe.run(first, first.satellite, findings)
            await first.close(Close.STOPPING)
            again = await self._next(core, findings, Message.of("conformance-reconnects"))
            if again is None:
                return
            self.probe.welcome(again, again.satellite, again.allowed, core.servers(again))
            await self.probe.run(again, again.satellite, findings, connection="reconnected")
            asked = len(pairing.attempts)
            await pairing.revoke(again.satellite.id)
            await again.close(Close.STOPPING)
            findings.add(Message.of("conformance-pairs-again"),
                         await _within(_until(lambda: len(pairing.attempts) > asked), self.deadline_s),
                         Message.of("conformance-never-asked-again"))  # fmt: skip

    async def _enrollment(self, driver: Driver, findings: Findings) -> None:
        core = _Core(_WatchedPairing(approve_after_s=None))
        async with core.serving():
            started = await core.pairing.start_addition(PairingMethod.PROVISIONING, capabilities=SILENT)
            assert started.code is not None
            async with _running(driver, core.url, pairing_uri(core.url, started.code), findings):
                claimed = await _within(core.pairing.claimed.wait(), self.deadline_s)
                sent = any(a.code for a in core.pairing.attempts)
                seen = Message.of("conformance-no-code-sent" if claimed else "conformance-no-token")
                findings.add(Message.of("conformance-enrolls", variable=PAIRING_URI), claimed and sent, seen)
                if not claimed:
                    return
                link = await self._next(core, findings, Message.of("conformance-connects-enrolled"))
                if link is None:
                    return
                self.probe.welcome(link, link.satellite, link.allowed)
                await self.probe.run(link, link.satellite, findings, connection="enrolled")
                if core.pairing.attempts[-1].manifest.names & AUDIO:
                    await asyncio.sleep(NO_AUDIO_WAIT_S)
                    findings.add(Message.of("conformance-no-unallowed-audio"), core.audio_offers == 0,
                                 Message.of("conformance-audio-offers", count=core.audio_offers))  # fmt: skip
                await link.close(Close.STOPPING)

    async def _refused(self, driver: Driver, findings: Findings, refusal: str) -> None:
        core = _Core(_WatchedPairing(approve_after_s=None))
        async with core.serving():
            code = await _refused_code(core.pairing, refusal)
            async with _running(driver, core.url, pairing_uri(core.url, code), findings):
                fell_back = await _within(core.pairing.fell_back.wait(), self.deadline_s)
                await asyncio.sleep(1.0)  # time to retry, if it wrongly would
                findings.add(Message.of("conformance-falls-back", refusal=refusal), fell_back)
                tries = sum(a.code is not None for a in core.pairing.attempts)
                findings.add(Message.of("conformance-refused-once", refusal=refusal), tries == 1,
                             Message.of("conformance-tries", count=tries))  # fmt: skip

    async def _rate_limited(self, driver: Driver, findings: Findings) -> None:
        limiter = AttemptLimiter(per_source=1, window_s=1.5)
        core = _Core(_WatchedPairing(approve_after_s=None, limiter=limiter))
        async with core.serving():
            started = await core.pairing.start_addition(PairingMethod.PROVISIONING)
            assert started.code is not None
            core.pairing.limit_first_code = True
            async with _running(driver, core.url, pairing_uri(core.url, started.code), findings):
                paired = await _within(core.pairing.claimed.wait(), self.deadline_s + limiter.window_s)
                coded = [a.at for a in core.pairing.attempts if a.code is not None]
                waited = len(coded) >= 2 and coded[1] - coded[0] >= 1.0
                seen = (
                    Message.of("conformance-attempts", times=", ".join(f"{t - coded[0]:.2f}" for t in coded))
                    if coded
                    else Message.of("conformance-no-attempt")
                )
                findings.add(Message.of("conformance-waits-retry-after"), waited, seen)
                findings.add(Message.of("conformance-pairs-after-limit"), paired)

    async def _next(self, core: _Core, findings: Findings, check: Message) -> _Link | None:
        try:
            link = await asyncio.wait_for(core.links.get(), self.deadline_s)
        except TimeoutError:
            if core.refusals:
                code, why = core.refusals[-1]
                findings.add(check, False, Message.of("conformance-link-refused", code=int(code), why=why))
            else:
                findings.add(check, False, Message.of("conformance-no-link", seconds=self.deadline_s))
            return None
        findings.add(check, True)
        return link

    async def _check_wake_word(self, core: _Core, link: _Link, findings: Findings) -> None:
        """W7: how it listens for the word it was welcomed with; then a new word with its variants and a model in a
        format no device has an engine for: acknowledged, the new word reported, the model never fetched, and the
        format named in its error, with keywords or no engine. Which engines and formats a device has is its own: the
        suite never asks for a model it can read."""
        if AUDIO_CAPTURE not in link.allowed:
            return
        acks: set[str] = set()
        first = await _read_until(link, acks, _is_wake_word_report, self.deadline_s)
        if not findings.add(Message.of("conformance-reports-wake-word"),
                            *_held(_wake_word_seen(first, WAKE_WORD, deadline_s=self.deadline_s))):  # fmt: skip
            return
        intent = wire.WakeWordIntent(word=NEW_WAKE_WORD, variants=NEW_VARIANTS, sensitivity=0.7, model=UNREADABLE_MODEL)
        sent = wire.encode(intent)
        link.send(sent)
        after = await _read_until(link, acks, _is_wake_word_report, self.deadline_s)
        seen = _wake_word_seen(after, NEW_WAKE_WORD, deadline_s=self.deadline_s)
        acknowledged = (
            sent["id"] in acks
            or await _read_until(link, acks, lambda _message: sent["id"] in acks, self.probe.ack_deadline_s) is not None
        )
        if seen is None and not acknowledged:
            seen = Message.of("conformance-no-wake-word-ack")
        if not findings.add(Message.of("conformance-follows-wake-word"), *_held(seen)):
            return
        assert isinstance(after, wire.WakeWordObservation)  # its word was seen
        if core.wake_model_fetched:
            seen = Message.of("conformance-fetched-unreadable-model")
        elif after.engine is WakeEngine.MODEL or UNSUPPORTED_FORMAT not in (after.error or ""):
            seen = _reported(after)
        else:
            seen = None
        findings.add(Message.of("conformance-ignores-unreadable-model"), *_held(seen))

    async def _check_audio(self, core: _Core, link: _Link, findings: Findings) -> bool:
        """A1, W1, W4, W5, then R1 on its voice: whether it was given fresh ICE servers meanwhile."""
        wanted = link.allowed & AUDIO
        if not wanted:
            return False
        if core.audio is None:
            findings.add(Message.of("conformance-exchanges-audio"), False,
                         Message.of("conformance-voice-missing", module=core.missing or "pipecat"))  # fmt: skip
            return False
        try:
            connection = await asyncio.wait_for(core.audio.connections.get(), self.deadline_s)
        except TimeoutError:
            findings.add(Message.of("conformance-exchanges-audio"), False,
                         Message.of("conformance-no-audio-offer", seconds=self.deadline_s))  # fmt: skip
            return False
        from nestor.adapters.channels.satellites.rtc import Reached, established

        if await established(connection.pc) is not Reached.UP:  # its sound is judged once it can flow
            await connection.disconnect()
            findings.add(Message.of("conformance-exchanges-audio"), False,
                         Message.of("conformance-audio-not-up", seconds=wire.ESTABLISH_S))  # fmt: skip
            return False
        microphone = _Microphone(connection.audio_input_track()) if AUDIO_CAPTURE in wanted else None
        confirmations = _Confirmations(link) if microphone is not None else None
        reception: asyncio.Future[bool] | None = None
        try:
            if microphone is not None and confirmations is not None:  # W1, then W5 before it played the core's voice
                findings.add(Message.of("conformance-silent-asleep"), *_held(await microphone.silence()))
                asked = time.monotonic()
                link.send(wire.encode(wire.ListenIntent()))
                seen = await microphone.silence()
                if seen is None and confirmations.since(asked):
                    seen = Message.of("conformance-confirmed-unasked")
                findings.add(Message.of("conformance-ignores-unprompted-listen"), *_held(seen))
            if AUDIO_PLAYBACK in wanted:
                import numpy as np
                from pipecat.transports.smallwebrtc.transport import RawAudioTrack

                track = RawAudioTrack(AUDIO_RATE)
                connection.replace_audio_track(track)
                t = np.arange(int(AUDIO_RATE * TONE_S)) / AUDIO_RATE
                track.add_audio_bytes((6000 * np.sin(2 * np.pi * 440 * t)).astype(np.int16).tobytes())
                played = time.monotonic() + TONE_S
                # the receiver report may come late: the listen is asked right after the voice all the same (W5)
                reception = asyncio.ensure_future(_within(_reports_reception(connection), REPORT_WAIT_S))
                if microphone is not None and confirmations is not None:  # W5 right after the voice, then W4
                    await asyncio.sleep(max(0.0, played + 0.2 - time.monotonic()))
                    asked = time.monotonic()
                    link.send(wire.encode(wire.ListenIntent()))
                    heard = await _within(microphone.sound_after(asked), 3.0)
                    seen = None if heard else Message.of("conformance-only-silence")
                    # the confirmation goes by the link, the sound by WebRTC: either may come first (W3)
                    confirm_s = max(0.0, asked + CONFIRM_S - time.monotonic())  # as long as the core waits for it
                    if seen is None and not await _within(confirmations.after(asked), confirm_s):
                        seen = Message.of("conformance-no-confirmation")
                    findings.add(Message.of("conformance-sends-audio"), *_held(seen))
                    link.send(wire.encode(wire.SleepIntent(reason=SleepReason.ENDED)))
                    await asyncio.sleep(SLEEP_GRACE_S)
                    findings.add(Message.of("conformance-silent-after-sleep"), *_held(await microphone.silence()))
                findings.add(Message.of("conformance-receives-audio"), await reception,
                             Message.of("conformance-no-receiver-report"))  # fmt: skip
            if (renewed := self._renew_ice(core, link)) is None:
                return False
            # asleep, nothing engaging it: it makes its voice again with them at once (R1)
            findings.add(Message.of("conformance-renews-voice"),
                         await _within(_until(lambda: renewed in core.voiced), self.deadline_s),
                         Message.of("conformance-voice-not-renewed", seconds=self.deadline_s))  # fmt: skip
            return True
        finally:
            if reception is not None:
                reception.cancel()
            if confirmations is not None:
                await confirmations.close()
            if microphone is not None:
                await microphone.close()
            await connection.disconnect()

    def _renew_ice(self, core: _Core, link: _Link) -> str | None:
        """Give the device fresh ICE servers (`intent.ice`, R1): the TURN username they carry, `None` without one."""
        if not (renewed := core.servers(link, RENEWED_TTL_S)):
            return None
        link.send(wire.encode(wire.IceIntent(servers=renewed)))
        return core.given[link.satellite.id][-1][0]

    async def _check_media(self, core: _Core, link: _Link, findings: Findings) -> None:
        """M1, M2: nothing unasked; what was asked when asked; a picture; the end when told and at its time."""
        films, call = VIDEO_CAPTURE in link.allowed, link.allowed >= AUDIO
        if not films and not call:
            return
        if core.media is None:
            findings.add(Message.of("conformance-opens-media"), False,
                         Message.of("conformance-media-missing", module=core.media_missing or "aiortc"))  # fmt: skip
            return
        from nestor.adapters.channels.satellites.rtc import established

        media = core.media
        await asyncio.sleep(NO_AUDIO_WAIT_S)
        findings.add(Message.of("conformance-no-unasked-media"), media.unasked == 0,
                     Message.of("conformance-media-offers", count=media.unasked))  # fmt: skip
        for session, max_s, told in (("check-1", 60, True), ("check-2", MEDIA_MAX_S, False)):
            media.waiting = session
            opening = wire.MediaOpenIntent(session=session, video=films, audio=call, max_s=max_s)
            link.send(wire.encode(opening))
            try:
                connection, tracks = await asyncio.wait_for(media.connections.get(), MEDIA_OFFER_WAIT_S)
            except TimeoutError:
                findings.add(Message.of("conformance-opens-media"), False,
                             Message.of("conformance-no-media-offer", seconds=MEDIA_OFFER_WAIT_S))  # fmt: skip
                return
            await established(connection, self.deadline_s)  # what it sends is judged once it can flow
            if told:
                findings.add(Message.of("conformance-opens-media"), True)
                if films:
                    video = next((t for t in tracks if t.kind == "video"), None)
                    findings.add(Message.of("conformance-sends-video"),
                                 video is not None and await _within(video.recv(), 5.0),
                                 Message.of("conformance-no-video-frame"))  # fmt: skip
                if call:
                    audio = next((t for t in tracks if t.kind == "audio"), None)
                    findings.add(Message.of("conformance-calls"),
                                 audio is not None and await _within(audio.recv(), 5.0),
                                 Message.of("conformance-no-audio-frame"))  # fmt: skip
                link.send(wire.encode(wire.MediaCloseIntent(session=session)))
                findings.add(Message.of("conformance-ends-media-when-told"),
                             await _within(_closed(connection), self.deadline_s),
                             Message.of("conformance-media-still-open"))  # fmt: skip
            else:
                findings.add(Message.of("conformance-ends-media-in-time", seconds=max_s),
                             await _within(_closed(connection), max_s + self.deadline_s),
                             Message.of("conformance-media-still-open"))  # fmt: skip
            await connection.close()
        if films:
            link.send(wire.encode(wire.SnapshotIntent()))
            findings.add(Message.of("conformance-sends-picture"),
                         await _within(_picture(link), self.deadline_s),
                         Message.of("conformance-no-picture"))  # fmt: skip

    async def _check_tools(self, link: _Link, findings: Findings) -> None:
        """D1, D2: one result for each call, in time: for its first tool, and an error for a tool it never declared."""
        if not link.manifest.tools:
            return
        first = link.manifest.tools[0].name
        for check, name in (("conformance-answers-tool", first), ("conformance-refuses-unknown-tool", UNDECLARED_TOOL)):
            call = wire.ToolCallIntent(call_id=f"check-{name}", name=name, arguments={})
            link.send(wire.encode(call))
            result = await _read_until(link, set(), lambda m, c=call: _answers(m, c), wire.TOOL_WAIT_S)
            if not isinstance(result, wire.ToolResult):
                seen = Message.of("conformance-no-tool-result", seconds=wire.TOOL_WAIT_S)
            elif name == UNDECLARED_TOOL and result.error is None:
                seen = Message.of("conformance-tool-output-instead")
            else:
                seen = None
            findings.add(Message.of(check, tool=name, seconds=wire.TOOL_WAIT_S), *_held(seen))


class _Microphone:
    """Reads what a device's microphone sends, from now on, and notes when sound came through."""

    def __init__(self, track: Any) -> None:
        self._track = track
        self.frames = 0
        self.loud: list[float] = []  # when each frame with sound came, monotonic
        self._reading = asyncio.create_task(self._read(), name="conformance microphone")

    async def silence(self) -> Message | None:
        """Watch that only silence comes for a while, frames included; what came instead."""
        since, frames = time.monotonic(), self.frames
        await asyncio.sleep(SILENCE_WATCH_S)
        sound = [t for t in self.loud if t >= since]
        if sound:
            return Message.of("conformance-sound", seconds=round(sound[0] - since, 1))
        return Message.of("conformance-no-audio-frame") if self.frames == frames else None

    async def sound_after(self, since: float) -> None:
        while not any(t >= since for t in self.loud):
            await asyncio.sleep(0.05)

    async def close(self) -> None:
        self._reading.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._reading

    async def _read(self) -> None:
        import numpy as np

        with contextlib.suppress(Exception):  # the connection ended
            while True:
                frame = await self._track.recv()
                self.frames += 1
                if np.abs(frame.to_ndarray()).max() > LOUD:
                    self.loud.append(time.monotonic())


class _Confirmations:
    """Reads the link while the microphone is checked, and notes when the device confirmed `intent.listen`
    (`observation.wake {by: listen}`); what it read is left for the probe to judge."""

    def __init__(self, link: _Link) -> None:
        self.at: list[float] = []  # monotonic
        self._came = asyncio.Event()
        self._reading = asyncio.create_task(
            _read_until(link, set(), self._confirmed, None), name="conformance confirmations"
        )

    def since(self, moment: float) -> bool:
        return any(t >= moment for t in self.at)

    async def after(self, moment: float) -> None:
        """Until a confirmation comes after `moment`."""
        while not self.since(moment):
            self._came.clear()
            await self._came.wait()

    async def close(self) -> None:
        self._reading.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._reading

    def _confirmed(self, message: wire.Message) -> bool:
        if isinstance(message, wire.WakeObservation) and message.by is Wake.LISTEN:
            self.at.append(time.monotonic())
            self._came.set()
        return False  # reads on until closed


async def _read_until(
    link: _Link, acks: set[str], stop: Callable[[wire.Message], bool], deadline_s: float | None
) -> wire.Message | None:
    """Reads the link ahead, noting the acknowledged intents in `acks`, until a message meets `stop`: that message;
    `None` past the deadline. What it read is left for the probe to judge."""

    async def read() -> wire.Message:
        while True:
            data = await link.read()
            link.unread.append(data)
            with contextlib.suppress(ContractError):
                message = wire.decode(data).message
                if isinstance(message, wire.Ack):
                    acks.add(message.of)
                if stop(message):
                    return message

    try:
        return await asyncio.wait_for(read(), deadline_s)
    except TimeoutError:
        return None


def _answers(message: wire.Message, call: wire.ToolCallIntent) -> bool:
    return isinstance(message, wire.ToolResult) and message.call_id == call.call_id


def _is_wake_word_report(message: wire.Message) -> bool:
    return isinstance(message, wire.WakeWordObservation)


def _wake_word_seen(report: wire.Message | None, word: str, *, deadline_s: float) -> Message | None:
    """What was seen instead of a report of `word`."""
    if not isinstance(report, wire.WakeWordObservation):
        return Message.of("conformance-no-wake-word-report", seconds=deadline_s)
    return None if report.word == word else _reported(report)


def _reported(report: wire.WakeWordObservation) -> Message:
    return Message.of("conformance-wake-word-report", word=report.word, engine=report.engine.value,
                      error=report.error or "none")  # fmt: skip


def _held(seen: Message | None) -> tuple[bool, Message | None]:
    """A finding's outcome from what was seen instead of what was checked."""
    return seen is None, seen


async def _closed(connection: Any) -> None:
    """Until the device ends the connection (it closes it, or stops answering)."""
    while connection.connectionState not in ("closed", "failed", "disconnected"):
        await asyncio.sleep(0.1)


async def _picture(link: _Link) -> None:
    """Until the device sends a still picture (`media.snapshot`)."""
    while True:
        data = await link.receive()
        if isinstance(data, dict) and data.get("type") == "media.snapshot":
            return


def _relay_candidates(sdp: str) -> set[tuple[str, int]]:
    """The relayed addresses among an SDP's candidates."""
    from aioice import Candidate

    candidates = (Candidate.from_sdp(line[2:]) for line in sdp.splitlines() if line.startswith("a=candidate:"))
    return {(c.host, c.port) for c in candidates if c.type == "relay"}


async def _until(condition: Callable[[], bool]) -> None:
    while not condition():
        await asyncio.sleep(0.05)


async def check_satellite(driver: Driver, **options: Any) -> Findings:
    return await FakeCore(**options).check(driver)


async def _refused_code(pairing: Pairing, refusal: str) -> str:
    """An enrollment code the core refuses for `refusal`: wrong, expired or used."""
    if refusal == "wrong":
        return "".join(secrets.choice(ALPHABET) for _ in range(8))
    started = await pairing.start_addition(PairingMethod.PROVISIONING, ttl_s=60)
    assert started.code is not None
    if refusal == "expired":
        assert isinstance(pairing, _WatchedPairing)
        pairing.clock.offset = timedelta(seconds=61)
    else:
        other = Manifest(Device("deja-appaire", "test", "salon"), pairing_methods=(PairingMethod.PROVISIONING,),
                         software=Software("nestor-conformance", "1.0.0"))  # fmt: skip
        await Pairing.request(pairing, other, enrollment_code=started.code, method=PairingMethod.PROVISIONING)
    return started.code


async def _reports_reception(connection: Any) -> None:
    sender = connection.pc.getTransceivers()[0].sender
    while not any(s.type == "remote-inbound-rtp" for s in (await sender.getStats()).values()):
        await asyncio.sleep(0.1)


async def _within(work: Coroutine[Any, Any, Any], timeout_s: float) -> bool:
    try:
        await asyncio.wait_for(work, timeout_s)
    except TimeoutError:
        return False
    return True


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@contextlib.asynccontextmanager
async def _running(driver: Driver, url: str, uri: str | None, findings: Findings) -> Any:
    """The driver, running for the scenario; a crash before it is stopped is a failure."""
    with tempfile.TemporaryDirectory(prefix="nestor-satellite-") as state:
        launch = Launch(url, uri, Path(state))
        task, process = None, None
        if isinstance(driver, Sequence):
            env = {k: v for k, v in os.environ.items() if k != PAIRING_URI} | ({PAIRING_URI: uri} if uri else {})
            command = [part.replace("{url}", url).replace("{state}", state) for part in driver]
            process = subprocess.Popen(command, env=env)
        else:
            task = asyncio.create_task(driver(launch), name="satellite under test")
        try:
            yield launch
        finally:
            if crash := await _stop(task, process):
                findings.add(Message.of("conformance-runs"), False, crash)


async def _stop(task: asyncio.Task[None] | None, process: subprocess.Popen[bytes] | None) -> Message | None:
    """Stop the driver; how it crashed, if it did before being stopped."""
    if task is not None:
        if task.done() and not task.cancelled() and (error := task.exception()):
            return Message.of("conformance-raised", error=repr(error))
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    if process is not None:
        if (code := process.poll()) is not None:
            return Message.of("conformance-exited", status=code)
        process.terminate()
        await asyncio.to_thread(process.wait, 10)
    return None
