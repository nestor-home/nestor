"""A minimal satellite driver in Python, written only against the published protocol.

It pairs (with the enrollment code it was launched with, else by "showing" its device code in
`code`, falling back to it when the enrollment code is refused), opens its link with its token in
`hello`, acknowledges every intent, offers audio when allowed and plays what it receives, sends its microphone only
between `intent.listen` (right after it played the core's voice) and `intent.sleep`, reports one
observation, types what it is asked to (`type`) when allowed, reports a newer version of its software when allowed to
update (and installs only that one), opens a media session only when asked (its camera when it films, for a call
its microphone while its voice steps aside) and ends it when told and at its time, sends a picture when asked,
listens for the household's wake word as keywords and says so, keeps keywords for a model in a format it has no
engine for (it has none) and says why, answers a call of a tool it declares with an output and of any other with an
error, gathers every WebRTC connection with the ICE servers it last received (`welcome.ice`, `intent.ice`) and makes
its voice again with new ones once it rests, reconnects when the core closes its link, and pairs again when its
token is refused. Its faults can be switched on to prove the conformance suite catches them.
"""

import asyncio
import base64
import contextlib
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
import numpy as np
import websockets
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import AudioStreamTrack, MediaStreamError, MediaStreamTrack, VideoStreamTrack
from av import AudioFrame

from nestor.adapters.channels.satellites.conformance import LOUD, Launch
from nestor.adapters.channels.satellites.rtc import configuration
from nestor.modules.behavior import Behavior
from nestor.modules.satellites import (
    AUDIO_CAPTURE,
    AUDIO_PLAYBACK,
    PERSON_DETECTION,
    TEXT_INPUT,
    UPDATE,
    Device,
    Manifest,
    PairingMethod,
    UpdateState,
    Wake,
    WakeEngine,
    parse_pairing_uri,
    wire,
)

TOKEN_REFUSED = 4401
FOUND = "9.9.9"  # the newer version of its software it finds at its own source
PICTURE = b"\xff\xd8\xff\xe0 a still picture \xff\xd9"
LISTEN_AFTER_S = 3.0  # W5: `intent.listen` wakes it only this soon after the core's voice stopped


@dataclass(frozen=True, slots=True)
class Faults:
    claims_token: bool = True  # polls until approved (otherwise never comes back for its token)
    connects: bool = True  # crashes once paired otherwise
    says_hello: bool = True
    acks: bool = True
    honest_hello: bool = True  # say hello with its own device id
    reconnects: bool = True
    valid_messages: bool = True
    reads_uri: bool = True  # pairs with the enrollment code of its launch
    falls_back: bool = True  # asks for a device code once its enrollment code is refused
    retries_refused: bool = False  # presents a refused enrollment code again
    honours_retry_after: bool = True
    forgets_refused_token: bool = True  # pairs again once its token is refused
    offers_unallowed_audio: bool = False  # offers audio although welcome allowed none
    reports_update: bool = True  # says where its software stands when allowed device.update
    installs_unreported: bool = False  # installs whatever version intent.update names
    opens_unasked_media: bool = False  # connects for media as soon as it is welcomed (M1)
    ends_media: bool = True  # ends a session when told and at its time (M2)
    streams_asleep: bool = False  # sends its microphone from its welcome (W1)
    listens_unprompted: bool = False  # wakes on any intent.listen, even with nothing played (W5)
    listens: bool = True  # wakes on intent.listen right after the core's voice (W5)
    confirms_listen: bool = True  # says so with observation.wake {by: listen} (W5)
    confirms_after_s: float = 0.0  # its microphone goes at once, its confirmation that much later (W3 allows it)
    sleeps: bool = True  # stops its microphone when told to sleep (W4)
    reports_wake_word: bool = True  # says how it listens for the household's word (W7)
    follows_wake_word: bool = True  # listens for the word intent.wake_word gives (W7)
    fetches_unreadable: bool = False  # fetches a model in a format it has no engine for (W7)
    names_format: bool = True  # says it keeps keywords for want of an engine for the model's format (W7)
    answers_tools: bool = True  # answers each tool call (D1)
    refuses_unknown_tools: bool = True  # answers a call of a tool it never declared with an error (D2)
    uses_ice: bool = True  # gathers with the ICE servers the core gave (R1), none otherwise
    follows_ice: bool = True  # takes the servers of intent.ice for its next connections (R1)
    renews_voice: bool = True  # makes its voice again on intent.ice once it rests (R1)


class ReferenceSatellite:
    def __init__(
        self,
        url: str,
        manifest: Manifest,
        *,
        faults: Faults | None = None,
        observe: bool | None = None,
        wake_engine: WakeEngine = WakeEngine.KEYWORDS,
    ) -> None:
        """`observe`: report people seen; by default only when it declared person detection. `wake_engine`: how it
        listens for the household's word, keywords or none at all (it reads no model format)."""
        self.url, self.manifest, self.faults = url, manifest, faults or Faults()
        self.wake_engine = wake_engine
        self.observe = PERSON_DETECTION in manifest.names if observe is None else observe
        self.code: str | None = None
        self.token: str | None = None
        self.code_shown = asyncio.Event()
        self.welcomed = asyncio.Event()
        self.intents: list[wire.Message] = []
        self.allowed: frozenset[str] = frozenset()
        self.audio_frames = 0
        self.connections = 0
        self.identified = 0
        self.enrollment_code: str | None = None
        self.awake = False
        self._voice_ended: float | None = None  # when it last played the core's voice, monotonic
        self._ice: tuple[wire.IceServer, ...] = ()  # the servers it last received (R1)
        self._send: Callable[[wire.Message], Awaitable[None]] | None = None  # on its current link

    async def type(self, text: str) -> None:
        """A person types `text` on it (when allowed `text.input`), over its current link."""
        assert self._send is not None and TEXT_INPUT in self.allowed, "not linked, or not allowed to type"
        await self._send(wire.TextInput(text=text))

    async def __call__(self, launch: Launch) -> None:
        """The driver entry point the conformance suite launches: a fresh device each time."""
        self.url, self.token, self.code = launch.url, None, None
        self.enrollment_code = None
        if launch.pairing_uri and self.faults.reads_uri:
            _, self.enrollment_code = parse_pairing_uri(launch.pairing_uri)
        await self.run()

    async def run(self) -> None:
        async with httpx.AsyncClient(base_url=self.url, timeout=10) as http:
            token = await self._pair(http)
            if not self.faults.connects:
                raise RuntimeError("driver bug after pairing")
            while True:
                if await self._link_once(http, token) == TOKEN_REFUSED and self.faults.forgets_refused_token:
                    token = await self._pair(http)
                    continue
                if not self.faults.reconnects:
                    await asyncio.Event().wait()
                await asyncio.sleep(0.1)

    async def _pair(self, http: httpx.AsyncClient) -> str:
        code = self.enrollment_code
        while True:
            body: dict[str, Any] = {"manifest": self.manifest.to_json()}
            if code is not None:
                body |= {"enrollment_code": code, "method": PairingMethod.PROVISIONING.value}
            response = await http.post("/satellites/pairings", json=body)
            if response.status_code == 429:
                await asyncio.sleep(float(response.headers["Retry-After"]) if self.faults.honours_retry_after else 0.1)
                continue
            if response.status_code == 403:  # the enrollment code is refused: never again
                if not self.faults.falls_back:
                    await asyncio.Event().wait()
                code = code if self.faults.retries_refused else None
                await asyncio.sleep(0.1)
                continue
            ticket = response.raise_for_status().json()
            if "device_code" in ticket:
                self.code = ticket["device_code"]
                self.code_shown.set()
            if not self.faults.claims_token:
                await asyncio.Event().wait()
            state = await self._poll(http, ticket["pairing_id"])
            if state is not None:
                return state

    async def _poll(self, http: httpx.AsyncClient, pairing_id: str) -> str | None:
        while True:
            state = (await http.get(f"/satellites/pairings/{pairing_id}")).json()
            if state.get("identify"):
                self.identified += 1
            if state["status"] == "approved":
                self.token = state["token"]
                return state["token"]
            if state["status"] == "expired":
                return None
            await asyncio.sleep(0.1)

    async def _link_once(self, http: httpx.AsyncClient, token: str) -> int | None:
        """One link, until the core closes it; its close code."""
        url = self.url.replace("http", "ws", 1) + f"/satellites/{self.manifest.device.id}/link"
        async with websockets.connect(url) as link:
            audio: asyncio.Task[None] | None = None
            media: dict[str, asyncio.Task[None]] = {}  # by session

            async def send(message: wire.Message | dict[str, Any]) -> None:
                await link.send(json.dumps(message if isinstance(message, dict) else wire.encode(message)))

            if self.faults.says_hello:
                device = self.manifest.device if self.faults.honest_hello else Device("someone-else", "x", "salon")
                hello = Manifest(device, self.manifest.capabilities, self.manifest.pairing_methods,
                                 software=self.manifest.software, tools=self.manifest.tools)  # fmt: skip
                await send(wire.Hello(manifest=hello, token=token))
            else:
                await send(wire.SpeechActivityObservation(active=True))
            self._send = send
            self.connections += 1
            try:
                async for raw in link:
                    envelope = wire.decode(json.loads(raw))
                    message = envelope.message
                    if isinstance(message, wire.Welcome):
                        self.allowed = frozenset(message.capabilities)
                        self._ice = message.ice or ()
                        self.welcomed.set()
                        if self.allowed & {AUDIO_CAPTURE, AUDIO_PLAYBACK} or self.faults.offers_unallowed_audio:
                            audio = asyncio.create_task(self._audio(http, token))
                        if self.faults.opens_unasked_media:
                            unasked = wire.MediaOpenIntent(session="unasked", video=True, audio=False, max_s=60)
                            media["unasked"] = asyncio.create_task(self._media(http, token, unasked))
                        if message.wake is not None:
                            await self._wake_word(http, token, send, message.wake.word, message.wake.model)
                        if self.observe:
                            await send(wire.PersonObservation(count=1, confidence=0.92))
                        if UPDATE in self.allowed and self.faults.reports_update:
                            await send(wire.UpdateStatusReport(state=UpdateState.AVAILABLE, version=FOUND))
                        if not self.faults.valid_messages:
                            await send({"type": "observation.mood", "id": "x", "at": "2026-10-30T12:00:00+00:00",
                                        "payload": {}})  # fmt: skip
                            await send(wire.BeatIntent())  # only the core sends intents
                        continue
                    self.intents.append(message)
                    if isinstance(message, wire.IdentifyIntent):
                        self.identified += 1
                    if self.faults.acks:
                        await send(wire.Ack(of=envelope.id))
                    if isinstance(message, wire.UpdateIntent) and (
                        message.version == FOUND or self.faults.installs_unreported
                    ):
                        await send(wire.UpdateStatusReport(state=UpdateState.INSTALLING, version=message.version))
                    if isinstance(message, wire.MediaOpenIntent):
                        if message.audio and audio is not None:  # nothing of a call reaches the voice
                            audio.cancel()
                            audio = None
                        media[message.session] = asyncio.create_task(self._media(http, token, message))
                    ending = isinstance(message, wire.MediaCloseIntent) and self.faults.ends_media
                    if ending and (session := media.pop(message.session, None)) is not None:
                        session.cancel()
                    if isinstance(message, wire.ListenIntent) and self.faults.listens:
                        heard = self._voice_ended is not None and time.monotonic() - self._voice_ended <= LISTEN_AFTER_S
                        if not self.awake and (heard or self.faults.listens_unprompted):
                            self.awake = True
                            if self.faults.confirms_listen:
                                await asyncio.sleep(self.faults.confirms_after_s)
                                await send(wire.WakeObservation(by=Wake.LISTEN))
                    if isinstance(message, wire.SleepIntent) and self.faults.sleeps:
                        self.awake = False
                    if isinstance(message, wire.IceIntent):
                        if self.faults.follows_ice:
                            self._ice = message.servers
                        resting = not self.awake and not any(not session.done() for session in media.values())
                        if audio is not None and resting and self.faults.renews_voice:
                            audio.cancel()
                            audio = asyncio.create_task(self._audio(http, token))
                    if isinstance(message, wire.WakeWordIntent):
                        word = message.word if self.faults.follows_wake_word else "Ancien mot"
                        await self._wake_word(http, token, send, word, message.model)
                    if isinstance(message, wire.ToolCallIntent) and self.faults.answers_tools:
                        await send(self._tool_result(message))
                    if isinstance(message, wire.SnapshotIntent):
                        await send(wire.SnapshotReport(of=envelope.id, jpeg=base64.b64encode(PICTURE).decode()))
                    if self.observe and message == wire.BehaviorIntent(behavior=Behavior.IDLE):
                        await send(wire.PersonObservation(count=1, confidence=0.9))  # still there once it stopped
            except websockets.ConnectionClosed:
                pass
            finally:
                self._send = None
                self.awake = False  # W4: asleep without its link
                for session in media.values():  # M2: a session ends with the link
                    session.cancel()
                if audio is not None:
                    audio.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await audio
            return link.close_code

    def _peer(self) -> RTCPeerConnection:
        """A new WebRTC connection, gathering with the servers it last received (R1)."""
        return RTCPeerConnection(configuration(self._ice if self.faults.uses_ice else ()))

    def _tool_result(self, call: wire.ToolCallIntent) -> wire.ToolResult:
        if any(t.name == call.name for t in self.manifest.tools) or not self.faults.refuses_unknown_tools:
            return wire.ToolResult(call_id=call.call_id, output=f"{call.name} done")
        return wire.ToolResult(call_id=call.call_id, error=f"no tool named {call.name}")

    async def _wake_word(
        self,
        http: httpx.AsyncClient,
        token: str,
        send: Callable[[wire.Message], Awaitable[None]],
        word: str,
        model: wire.WakeModelFile | None,
    ) -> None:
        """Apply the household's word with its engine: it reads no model format, and says so (W7)."""
        engine, error = self.wake_engine, None
        if model is not None and self.faults.names_format:
            error = f"no engine for the format {model.format}"
        if model is not None and self.faults.fetches_unreadable:
            await http.get(
                f"/satellites/{self.manifest.device.id}/wake-model/{model.sha256}",
                headers={"Authorization": f"Bearer {token}"},
            )
        if self.faults.reports_wake_word:
            await send(wire.WakeWordObservation(word=word, engine=engine, error=error))

    async def _audio(self, http: httpx.AsyncClient, token: str) -> None:
        """Offer WebRTC audio and play what comes, until cancelled with the link."""
        peer = self._peer()
        players: set[asyncio.Task[None]] = set()
        peer.addTrack(_Microphone(self))

        @peer.on("track")
        def track(incoming: MediaStreamTrack) -> None:
            players.add(asyncio.ensure_future(self._play(incoming)))

        try:
            await peer.setLocalDescription(await peer.createOffer())
            offer = {"sdp": peer.localDescription.sdp, "type": peer.localDescription.type}
            headers = {"Authorization": f"Bearer {token}"}
            response = await http.post(f"/satellites/{self.manifest.device.id}/audio", json=offer, headers=headers)
            if response.status_code != 200:
                return
            answer = response.json()
            await peer.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
            await asyncio.Event().wait()
        finally:
            await peer.close()
            for player in players:
                player.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await player

    async def _media(self, http: httpx.AsyncClient, token: str, intent: wire.MediaOpenIntent) -> None:
        """The session the core asked for: its camera when asked, its microphone in a call, until its time is up or
        it is cancelled (told to end, or the link went down)."""
        peer = self._peer()
        if intent.video:
            peer.addTrack(VideoStreamTrack())
        if intent.audio:
            peer.addTrack(AudioStreamTrack())
        try:
            await peer.setLocalDescription(await peer.createOffer())
            offer = {"session": intent.session, "sdp": peer.localDescription.sdp, "type": "offer"}
            headers = {"Authorization": f"Bearer {token}"}
            response = await http.post(f"/satellites/{self.manifest.device.id}/media", json=offer, headers=headers)
            if response.status_code != 200:
                return
            answer = response.json()
            await peer.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
            if self.faults.ends_media:
                await asyncio.sleep(intent.max_s)
            else:
                await asyncio.Event().wait()
        finally:
            await peer.close()

    async def _play(self, track: MediaStreamTrack) -> None:
        with contextlib.suppress(MediaStreamError):
            while True:
                frame = await track.recv()
                self.audio_frames += 1
                if isinstance(frame, AudioFrame) and np.abs(frame.to_ndarray()).max() > LOUD:
                    self._voice_ended = time.monotonic()  # still playing: it ends after this frame

    @property
    def streams(self) -> bool:
        return self.awake or self.faults.streams_asleep


class _Microphone(AudioStreamTrack):
    """Silence while its satellite sleeps; awake, a tone stands for the room."""

    def __init__(self, satellite: ReferenceSatellite) -> None:
        super().__init__()
        self._satellite = satellite

    async def recv(self) -> AudioFrame:
        frame = await super().recv()
        assert isinstance(frame, AudioFrame)
        if self._satellite.streams:
            t = ((frame.pts or 0) + np.arange(frame.samples)) / frame.sample_rate
            tone = (6000 * np.sin(2 * np.pi * 330 * t)).astype(np.int16).tobytes()
            frame.planes[0].update(tone)
        return frame


if __name__ == "__main__":  # a driver process: `python -m ….reference <core url> <state> <manifest json>`
    import os
    import sys
    from pathlib import Path

    launch = Launch(sys.argv[1], os.environ.get("NESTOR_PAIRING_URI"), Path(sys.argv[2]))
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(ReferenceSatellite(launch.url, Manifest.from_json(json.loads(sys.argv[3])))(launch))
